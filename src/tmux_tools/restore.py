"""Building one session of a snapshot again on a tmux server, after checking that nothing is in the way."""

from __future__ import annotations

import os
import shlex
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from . import claude_sessions, tmux
from .claude_sessions import claude_command
from .snapshot import PaneSnapshot, SessionSnapshot, WindowSnapshot


@dataclass(frozen=True)
class Typed:
    """A command typed into a pane. ``run`` says whether Enter was pressed after it."""

    command: str
    run: bool


@dataclass(frozen=True)
class Restored:
    """What restoring a session did, for the summary printed before attaching."""

    windows: int
    panes: int
    claude_started: int
    programs_typed: int
    layouts_failed: tuple[str, ...] = ()


def pane_directory(pane: PaneSnapshot) -> str:
    """The directory a pane is created in: a Claude Code session's own, since it has to resume there."""
    if pane.claude is not None and pane.claude.cwd:
        return pane.claude.cwd
    return pane.cwd


def shell_join(argv: Sequence[str]) -> str:
    """``argv`` as one command line a POSIX shell such as bash or zsh splits back into the same words.

    ``shlex.join`` leaves a word bare when every character in it is safe for sh. zsh still expands
    a bare word that starts with ``=`` into the path of a command (its EQUALS option), and a
    leading ``~`` or ``%`` means something to zsh or bash too, so such words are quoted as well.
    """
    words = []
    for word in argv:
        quoted = shlex.quote(word)
        if quoted == word and word[:1] in ("=", "~", "%"):
            # A word shlex left bare holds no quote, so wrapping it is enough
            quoted = f"'{word}'"
        words.append(quoted)
    return " ".join(words)


def resume_argv(pane: PaneSnapshot) -> list[str] | None:
    """The command that resumes the pane's Claude Code session, ``None`` for a pane without one."""
    if pane.claude is None:
        return None
    claude = pane.claude
    return claude_command(
        session_id=claude.session_id,
        argv=claude.argv,
        profile=claude.profile,
        role=claude.role,
        config_dir=claude.config_dir,
    )


def pane_command(pane: PaneSnapshot) -> Typed | None:
    """What gets typed into a pane: a Claude Code session is resumed, any other program is only typed."""
    resume = resume_argv(pane)
    if resume is not None:
        return Typed(shell_join(resume), run=True)
    if pane.process is not None:
        return Typed(shell_join(pane.process.argv), run=False)
    return None


def preflight(
    session: SessionSnapshot,
    *,
    session_exists: Callable[[str], bool] | None = None,
    running_session_ids: Callable[[], set[str]] | None = None,
    which: Callable[[str], str | None] | None = None,
    is_dir: Callable[[str], bool] | None = None,
) -> list[str]:
    """Everything that stands in the way of restoring ``session``, one message each, empty when nothing does.

    All of it is collected before anything changes, so one run reports every problem there is:
    the session name is taken on the target server, a Claude Code session from the snapshot runs
    right now, a pane's directory is gone, or the command that starts Claude Code is not on PATH.

    Each check defaults to the real one, looked up when this runs: the tmux server, the sessions
    cc-blackbox finds, ``shutil.which`` and ``os.path.isdir``. Running sessions that cannot be
    read are a problem too, because resuming a session twice is what this check is for.

    ``which`` looks at the PATH of this process. A tmux server that already runs may have
    started with another one, and its panes use that.
    """
    session_exists = session_exists or tmux.session_exists
    running_session_ids = running_session_ids or claude_sessions.running_session_ids
    which = which or shutil.which
    is_dir = is_dir or os.path.isdir

    problems: list[str] = []
    if session_exists(session.name):
        problems.append(f"A session named '{session.name}' already exists on the tmux server.")

    panes = [(window, pane) for window in session.windows for pane in window.panes]
    claude_panes = [(window, pane) for window, pane in panes if pane.claude is not None]

    if claude_panes:
        try:
            running = running_session_ids()
        except Exception as failure:
            problems.append(f"Cannot read the running Claude Code sessions to check for duplicates: {failure}")
        else:
            for window, pane in claude_panes:
                assert pane.claude is not None
                if pane.claude.session_id in running:
                    problems.append(
                        f"Claude Code session {pane.claude.session_id} of {_where(session, window, pane)} "
                        "is running right now."
                    )

    for window, pane in panes:
        directory = pane_directory(pane)
        if not is_dir(directory):
            problems.append(f"The directory of {_where(session, window, pane)} is gone: {directory}")

    missing: dict[str, list[str]] = {}
    for window, pane in claude_panes:
        resume = resume_argv(pane)
        assert resume is not None
        program = _program(resume)
        if which(program) is None:
            missing.setdefault(program, []).append(_where(session, window, pane))
    for program, wheres in missing.items():
        problems.append(f"{program} is not on PATH. It starts Claude Code in {', '.join(wheres)}.")

    return problems


def _program(argv: list[str]) -> str:
    """The program a command runs, past an ``env NAME=value`` in front of it."""
    if argv and argv[0] == "env":
        rest = [arg for arg in argv[1:] if "=" not in arg]
        return rest[0] if rest else "env"
    return argv[0] if argv else ""


def _where(session: SessionSnapshot, window: WindowSnapshot, pane: PaneSnapshot) -> str:
    return f"pane {session.name}:{window.index}.{pane.index}"


def build(session: SessionSnapshot) -> Restored:
    """Create ``session`` on the tmux server, detached, with its windows, panes and commands.

    Every window is created at its stored index, and its panes are split in their stored order,
    each one addressed by the pane id tmux returned for it. The stored layout is applied once all
    panes of a window exist. Claude Code commands are typed and run, other programs are typed
    without Enter, so that they are one keypress away. Zoom and the active pane, the last window
    and the active window come last.

    Raises :class:`~tmux_tools.tmux.TmuxFailed` when a tmux command fails, leaving what was
    built so far in place.
    """
    if not session.windows:
        raise tmux.TmuxFailed(f"session '{session.name}' has no windows in the snapshot")

    first, *others = session.windows
    created_index, first_pane = tmux.create_session(
        session.name,
        cwd=pane_directory(first.panes[0]) if first.panes else os.path.expanduser("~"),
        width=first.width,
        height=first.height,
        window_name=_name(first),
    )
    if created_index != first.index:
        tmux.move_window(session.name, created_index, first.index)

    window_panes: list[tuple[WindowSnapshot, list[str]]] = [(first, [first_pane])]
    for window in others:
        cwd = pane_directory(window.panes[0]) if window.panes else os.path.expanduser("~")
        pane = tmux.create_window(session.name, window.index, cwd=cwd, window_name=_name(window))
        window_panes.append((window, [pane]))

    layouts_failed: list[str] = []
    for window, ids in window_panes:
        for stored in window.panes[1:]:
            ids.append(tmux.split_pane(ids[-1], cwd=pane_directory(stored)))
            # Each split halves a pane; spreading them out again keeps the next split from running out of room
            tmux.select_layout(ids[0], "tiled")
        if len(ids) > 1:
            try:
                tmux.select_layout(ids[0], window.layout)
            except tmux.TmuxFailed as failure:
                layouts_failed.append(f"window {session.name}:{window.index}: {failure}")

    claude_started = programs_typed = 0
    for window, ids in window_panes:
        for stored, pane_id in zip(window.panes, ids, strict=False):
            typed = pane_command(stored)
            if typed is None:
                continue
            tmux.type_keys(pane_id, typed.command)
            if typed.run:
                tmux.press_enter(pane_id)
                claude_started += 1
            else:
                programs_typed += 1

    for window, ids in window_panes:
        active = _active_pane(window, ids)
        if active is None:
            continue
        tmux.select_pane(active)
        # Zooming the active pane last: selecting another pane of a zoomed window would undo it
        if window.zoomed:
            tmux.zoom_pane(active)

    last = next((window for window in session.windows if window.last), None)
    if last is not None:
        tmux.select_window(session.name, last.index)
    active_window = next((window for window in session.windows if window.active), None)
    if active_window is not None:
        tmux.select_window(session.name, active_window.index)

    return Restored(
        windows=len(session.windows),
        panes=sum(len(ids) for _, ids in window_panes),
        claude_started=claude_started,
        programs_typed=programs_typed,
        layouts_failed=tuple(layouts_failed),
    )


def _name(window: WindowSnapshot) -> str | None:
    """The name to pass to ``-n``: only for a window whose name was set by hand, since ``-n`` freezes it.

    The name goes back exactly as tmux listed it. A raw tab survives that way, and a name tmux
    had stored escaped is passed in its escaped form, which tmux keeps as it is.
    """
    return None if window.automatic_rename else window.name


def _active_pane(window: WindowSnapshot, ids: list[str]) -> str | None:
    for stored, pane_id in zip(window.panes, ids, strict=False):
        if stored.active:
            return pane_id
    return None
