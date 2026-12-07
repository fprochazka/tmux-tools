"""Everything this package asks of the tmux binary, plus the pane matching built on it."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import NoReturn

from .console import die
from .entrypoint import exec_process

_PANE_FORMAT = "#{session_name}\t#{pane_current_path}"
_SESSION_FORMAT = "#{session_name}\t#{session_path}"

# The listings a snapshot reads separate their fields with a tab. The unit separator would be
# the cleaner choice, but tmux prints a literal one in a format as the text \037. A tab can
# still turn up inside a value: session names and names given to rename-window are stored with
# their control characters escaped, but a window name given to new-session -n or new-window -n
# keeps a raw tab or newline, and so can a path. So the one free-text field of each line, the
# window name or the path, comes last and the line is split only as many times as there are
# fields before it. A raw newline still cuts such a value short.
_SEPARATOR = "\t"
_WINDOW_FIELDS = (
    "session_name",
    "window_index",
    "automatic-rename",
    "window_layout",
    "window_zoomed_flag",
    "window_active",
    "window_last_flag",
    "window_width",
    "window_height",
    "window_name",
)
_WINDOW_FORMAT = _SEPARATOR.join(f"#{{{name}}}" for name in _WINDOW_FIELDS)
_PANE_DETAIL_FIELDS = (
    "session_name",
    "window_index",
    "pane_index",
    "pane_id",
    "pane_active",
    "pane_pid",
    "pane_start_command",
    "pane_current_path",
)
_PANE_DETAIL_FORMAT = _SEPARATOR.join(f"#{{{name}}}" for name in _PANE_DETAIL_FIELDS)

# The tmux server this process talks to: ``None`` for the default one, or the name ``tmux -L``
# takes. Set once from a command line option, and read by every local tmux call.
_socket_name: str | None = None

# What a tmux command runs behind. Nothing for the tmux binary on this machine, ssh and its
# options for a tmux on another one.
Prefix = tuple[str, ...]
LOCAL: Prefix = ()


@dataclass(frozen=True)
class Pane:
    """One line of ``tmux list-panes``: the session a pane belongs to and its current path."""

    session: str
    path: str


@dataclass(frozen=True)
class Session:
    """One line of ``tmux list-sessions``: a session and the directory it was started in."""

    name: str
    path: str


@dataclass(frozen=True)
class WindowInfo:
    """One line of ``tmux list-windows -a``, with what it takes to build the window again."""

    session: str
    index: int
    name: str
    automatic_rename: bool
    layout: str
    zoomed: bool
    active: bool
    last: bool
    width: int
    height: int


@dataclass(frozen=True)
class PaneInfo:
    """One line of ``tmux list-panes -a``, with what it takes to find the program running in it.

    ``start_command`` is the command the pane was created with. It is empty for a pane that runs
    the default shell, and otherwise the pane has no shell: ``pid`` is the program itself.
    """

    session: str
    window_index: int
    index: int
    id: str
    active: bool
    pid: int
    start_command: str
    path: str


def set_socket_name(name: str | None) -> None:
    """Talk to the tmux server ``tmux -L name`` reaches from now on, or the default one for ``None``."""
    global _socket_name
    _socket_name = name or None


def _tmux() -> list[str]:
    """``tmux`` with the socket option, when one was set, right behind it."""
    return ["tmux", "-L", _socket_name] if _socket_name else ["tmux"]


def command(args: list[str], prefix: Prefix = LOCAL) -> list[str]:
    """The argv that runs ``tmux args``, on this machine or behind ``prefix``.

    ssh takes everything after the host name, joins it with spaces and hands the result to a
    login shell on the other side. Arguments that mean something to a shell, such as the tab
    inside a format string, arrive as two words unless they are quoted for it first.

    The socket name from :func:`set_socket_name` applies to the tmux on this machine only. A
    server on another machine is the default one there.
    """
    if not prefix:
        return [*_tmux(), *args]
    return [*prefix, shlex.join(["tmux", *args])]


def _run(
    args: list[str], *, prefix: Prefix = LOCAL, capture: bool = True, quiet: bool = False
) -> subprocess.CompletedProcess[str]:
    """Run tmux. ``capture`` keeps stdout, ``quiet`` drops stderr the way ``2> /dev/null`` does.

    Output that is not UTF-8, such as a path in another encoding, is decoded the way Python
    decodes file names, so it fails nothing and encodes back to the same bytes.
    """
    return subprocess.run(
        command(args, prefix),
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.DEVNULL if quiet else None,
        text=True,
        errors="surrogateescape",
        check=False,
    )


def _run_or_exit(args: list[str], *, capture: bool = True) -> str:
    """Run tmux and leave with its exit code if it fails, letting its own message through."""
    result = _run(args, capture=capture)
    if result.returncode != 0:
        sys.exit(result.returncode)
    return result.stdout.rstrip("\n") if capture else ""


def require_installed() -> None:
    if shutil.which("tmux") is None:
        die("tmux is not installed.")


def inside_tmux() -> bool:
    return bool(os.environ.get("TMUX"))


def current_session() -> str:
    """Name of the session this process runs in, empty outside tmux."""
    if not inside_tmux():
        return ""
    return _run_or_exit(["display-message", "-p", "#{session_name}"])


def server_running() -> bool:
    """False when no tmux server is up, which means no sessions rather than a failure."""
    return _run(["has-session"], quiet=True).returncode == 0


def session_exists(name: str) -> bool:
    # The "=" prefix asks tmux for an exact name, without its usual prefix matching.
    return _run(["has-session", f"-t={name}"], quiet=True).returncode == 0


def list_panes(prefix: Prefix = LOCAL) -> list[Pane]:
    """Every pane of every session, in the order tmux reports them."""
    panes: list[Pane] = []
    for raw in _run(["list-panes", "-a", "-F", _PANE_FORMAT], prefix=prefix).stdout.splitlines():
        fields = _fields(raw)
        if fields is not None:
            panes.append(Pane(*fields))
    return panes


def list_sessions_command(prefix: Prefix = LOCAL) -> list[str]:
    """The argv of a session listing, for a caller that has to watch the output as it arrives."""
    return command(["list-sessions", "-F", _SESSION_FORMAT], prefix)


def list_sessions(prefix: Prefix = LOCAL) -> list[Session]:
    """Every session, in the order tmux reports them, empty when no server is running.

    No server is not a failure here. tmux says so on stderr and exits non-zero, and both are
    dropped, because a machine with nothing running is a machine with no sessions to offer.
    """
    sessions: list[Session] = []
    for raw in _run(["list-sessions", "-F", _SESSION_FORMAT], prefix=prefix, quiet=True).stdout.splitlines():
        session = parse_session(raw)
        if session is not None:
            sessions.append(session)
    return sessions


def parse_session(raw: str) -> Session | None:
    """One line of ``tmux list-sessions``, or ``None`` when the line is not one."""
    fields = _fields(raw)
    return Session(*fields) if fields is not None else None


def _fields(raw: str) -> tuple[str, str] | None:
    """Split a ``#{name}\t#{path}`` line, or ``None`` when the line does not have that shape.

    A listing read over ssh arrives mixed with everything else the connection printed, so a
    line counts only when the tab is there and something stands in front of it.
    """
    name, tab, path = raw.partition("\t")
    if not tab or not name:
        return None
    return name, path


def version() -> str:
    """What ``tmux -V`` says, such as ``tmux 3.4``, or an empty string when it says nothing."""
    return _run(["-V"], quiet=True).stdout.strip()


def socket_path() -> str:
    """The socket path of the server, as the first field of ``TMUX`` spells it for its clients."""
    return _run(["display-message", "-p", "#{socket_path}"], quiet=True).stdout.strip()


def list_windows() -> list[WindowInfo]:
    """Every window of every session, in the order tmux reports them: by session, then by index."""
    windows: list[WindowInfo] = []
    for raw in _run(["list-windows", "-a", "-F", _WINDOW_FORMAT], quiet=True).stdout.splitlines():
        window = parse_window(raw)
        if window is not None:
            windows.append(window)
    return windows


def parse_window(raw: str) -> WindowInfo | None:
    """One line of the window listing, or ``None`` when the line is not one."""
    fields = raw.split(_SEPARATOR, len(_WINDOW_FIELDS) - 1)
    if len(fields) != len(_WINDOW_FIELDS):
        return None
    session, index, automatic_rename, layout, zoomed, active, last, width, height, name = fields
    try:
        return WindowInfo(
            session=session,
            index=int(index),
            name=name,
            automatic_rename=_flag(automatic_rename),
            layout=layout,
            zoomed=_flag(zoomed),
            active=_flag(active),
            last=_flag(last),
            width=int(width),
            height=int(height),
        )
    except ValueError:
        return None


def list_pane_details() -> list[PaneInfo]:
    """Every pane of every session, in the order tmux reports them: by session, window and index."""
    panes: list[PaneInfo] = []
    for raw in _run(["list-panes", "-a", "-F", _PANE_DETAIL_FORMAT], quiet=True).stdout.splitlines():
        pane = parse_pane_detail(raw)
        if pane is not None:
            panes.append(pane)
    return panes


def parse_pane_detail(raw: str) -> PaneInfo | None:
    """One line of the detailed pane listing, or ``None`` when the line is not one."""
    fields = raw.split(_SEPARATOR, len(_PANE_DETAIL_FIELDS) - 1)
    if len(fields) != len(_PANE_DETAIL_FIELDS):
        return None
    session, window_index, index, pane_id, active, pid, start_command, path = fields
    try:
        return PaneInfo(
            session=session,
            window_index=int(window_index),
            index=int(index),
            id=pane_id,
            active=_flag(active),
            pid=int(pid),
            start_command=start_command,
            path=path,
        )
    except ValueError:
        return None


def _flag(value: str) -> bool:
    """A tmux flag or boolean option, which formats as ``1`` or ``0``."""
    return value == "1"


def is_within(path: str, root: str) -> bool:
    """True when ``path`` is ``root`` itself or sits below it.

    The comparison is segment aware, so ``/foo/bar`` does not count as below ``/foo/ba``.
    """
    return path == root or path.startswith(root + "/")


def sessions_in(panes: list[Pane], roots: tuple[str, ...]) -> list[Pane]:
    """Sessions with at least one pane under any of ``roots``, one entry each.

    A session is represented by its first pane that matches, not by its first pane overall,
    and the result keeps the order tmux listed the panes in.
    """
    matches: list[Pane] = []
    seen: set[str] = set()
    for pane in panes:
        if not pane.session or pane.session in seen:
            continue
        if any(is_within(pane.path, root) for root in roots):
            seen.add(pane.session)
            matches.append(pane)
    return matches


class TmuxFailed(Exception):
    """A tmux command that changes something failed, with what tmux said about it."""


def _change(args: list[str]) -> str:
    """Run a tmux command that changes something, and return what it printed.

    Unlike ``_run_or_exit`` this raises, so that a caller halfway through building a session can
    say how far it got before it leaves.
    """
    result = subprocess.run(command(args), capture_output=True, text=True, errors="surrogateescape", check=False)
    if result.returncode != 0:
        message = result.stderr.strip() or f"exit code {result.returncode}"
        raise TmuxFailed(f"tmux {args[0]}: {message}")
    return result.stdout.rstrip("\n")


def _exact(session: str, window: int | None = None) -> str:
    """A target for exactly this session, and this window of it: tmux's ``=`` turns off prefix matching."""
    return f"={session}:" if window is None else f"={session}:{window}"


def create_session(name: str, *, cwd: str, width: int, height: int, window_name: str | None) -> tuple[int, str]:
    """Start a detached session at the given size, and return the index and pane id of its window.

    ``window_name`` is passed only for a window that had automatic-rename off, because ``-n``
    turns it off.
    """
    args = ["new-session", "-d", "-s", name, "-x", str(width), "-y", str(height), "-c", cwd]
    if window_name is not None:
        args += ["-n", window_name]
    index, _, pane = _change([*args, "-P", "-F", "#{window_index} #{pane_id}"]).partition(" ")
    return int(index), pane


def move_window(session: str, source: int, target: int) -> None:
    _change(["move-window", "-s", _exact(session, source), "-t", _exact(session, target)])


def create_window(session: str, index: int, *, cwd: str, window_name: str | None) -> str:
    """Add a window at ``index``, without switching to it, and return the id of its pane."""
    args = ["new-window", "-d", "-t", _exact(session, index), "-c", cwd]
    if window_name is not None:
        args += ["-n", window_name]
    return _change([*args, "-P", "-F", "#{pane_id}"])


def split_pane(pane: str, *, cwd: str) -> str:
    """Split ``pane``, without selecting the new one, and return the new pane's id.

    The new pane comes right after ``pane`` in the window's order, so splitting each new pane in
    turn keeps the panes in the order they were created.
    """
    return _change(["split-window", "-d", "-t", pane, "-c", cwd, "-P", "-F", "#{pane_id}"])


def select_layout(pane: str, layout: str) -> None:
    """Lay out the window of ``pane``: a layout name such as ``tiled``, or a layout string tmux printed."""
    _change(["select-layout", "-t", pane, layout])


def type_keys(pane: str, text: str) -> None:
    """Type ``text`` into the pane as it is, without pressing Enter."""
    # "--" ends the options, so a text such as "-bash" is typed rather than read as one
    _change(["send-keys", "-t", pane, "-l", "--", text])


def press_enter(pane: str) -> None:
    _change(["send-keys", "-t", pane, "Enter"])


def select_pane(pane: str) -> None:
    _change(["select-pane", "-t", pane])


def zoom_pane(pane: str) -> None:
    _change(["resize-pane", "-Z", "-t", pane])


def select_window(session: str, index: int) -> None:
    _change(["select-window", "-t", _exact(session, index)])


def switch_client(name: str) -> None:
    _run_or_exit(["switch-client", "-t", name], capture=False)


def new_session_detached(name: str, path: str) -> None:
    _run_or_exit(["new-session", "-d", "-s", name, "-c", path], capture=False)


def exec_attach(name: str) -> NoReturn:
    _exec([*_tmux(), "attach", "-t", name])


def exec_new_session(name: str, path: str) -> NoReturn:
    _exec([*_tmux(), "new-session", "-s", name, "-c", path])


def _exec(argv: list[str]) -> NoReturn:
    try:
        exec_process(argv)
    except OSError:
        die("tmux is not installed.")
