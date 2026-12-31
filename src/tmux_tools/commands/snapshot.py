"""``tmux-snapshot``: save the tmux sessions, bring one back with its Claude Code sessions, delete old snapshots."""

from __future__ import annotations

import os
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

import typer
from rich.text import Text

from .. import restore as restoring
from .. import snapshot, tmux
from ..claude_sessions import ClaudeSession, active_claude_sessions
from ..console import ask, die, err, line, warn
from ..entrypoint import bootstrap
from ..snapshot import SessionSnapshot, Snapshot

# bash tests a selection with ^[0-9]+$; str.isdigit() would also accept "²" and then fail on int()
_NUMBER = re.compile(r"[0-9]+")

_AGE = re.compile(r"([0-9]+)([dhm])")
_AGE_UNITS = {"d": timedelta(days=1), "h": timedelta(hours=1), "m": timedelta(minutes=1)}

app = typer.Typer(add_completion=False, rich_markup_mode=None, no_args_is_help=True)

SocketName = Annotated[
    str | None,
    typer.Option(
        "-L",
        "--socket-name",
        metavar="NAME",
        help="The tmux server to talk to, as tmux -L names it. The default server without it.",
    ),
]


@app.callback()
def snapshots() -> None:
    """Save the tmux sessions of this machine, and bring one back with its Claude Code sessions resumed.

    Old snapshots stay until you delete them, for example with gc.
    """


@app.command("store")
def store(
    to: Annotated[
        Path | None,
        typer.Option("--to", metavar="FILE", help="Write the snapshot here instead of the snapshots directory."),
    ] = None,
    socket_name: SocketName = None,
) -> None:
    """Save every session of the tmux server into a new snapshot file.

    The snapshot holds each session's windows with their names, order and pane layout, the
    working directory of each pane, and the program running in its foreground. A pane running
    Claude Code keeps the session's current id and how it was started, so that it can be resumed.

    Without --to, the file goes to $XDG_STATE_HOME/fprochazka-tmux-tools/snapshots/, or to
    ~/.local/state/fprochazka-tmux-tools/snapshots/, named by the UTC time it was taken. Older
    snapshots stay there until you delete them, for example with tmux-snapshot gc.
    """
    tmux.require_installed()
    tmux.set_socket_name(socket_name)
    if not tmux.server_running():
        die("no tmux server is running")

    taken = snapshot.capture(_claude_sessions(), active_session=_active_session())
    path = to or snapshot.snapshots_dir() / snapshot.file_name(taken.created_at)
    try:
        # A file named by the second it was taken in is never replaced: store does not delete snapshots
        snapshot.write(taken, path, overwrite=to is not None)
    except FileExistsError:
        die(f"A snapshot from this second already exists at {path}. Run tmux-snapshot store again.")
    except OSError as failure:
        die(f"Cannot write {path}: {failure.strerror or failure}")

    # The path is the result and goes to stdout, the counts are about the run and go to stderr
    line(str(path))
    err.print(
        f"{_count(len(taken.sessions), 'session')}, {_count(taken.windows, 'window')}, "
        f"{_count(taken.claude_sessions, 'Claude Code session')}."
    )


def _claude_sessions() -> dict[int, ClaudeSession]:
    """The running Claude Code sessions, or none with a warning when they cannot be read.

    A snapshot without them still restores every window, so a failure here is no reason to save nothing.
    """
    try:
        return active_claude_sessions()
    except Exception as failure:
        warn(f"Cannot read the running Claude Code sessions, their panes are saved as plain programs: {failure}")
        return {}


def _active_session() -> str | None:
    """The session ``store`` runs in, when it runs inside tmux on the server it saves."""
    if not tmux.inside_tmux() or not _same_server():
        return None
    return tmux.current_session() or None


@app.command("restore")
def restore(
    source: Annotated[
        Path | None,
        typer.Option("--from", metavar="FILE", help="Restore from this snapshot instead of the newest one."),
    ] = None,
    session_name: Annotated[
        str | None,
        typer.Option("--session", "-s", metavar="NAME", help="The session to restore, instead of asking."),
    ] = None,
    socket_name: SocketName = None,
    no_attach: Annotated[bool, typer.Option("--no-attach", help="Restore the session and stay where you are.")] = False,
) -> None:
    """Restore one session of a snapshot and attach to it.

    Without --from, the newest snapshot in the snapshots directory is used. Without --session,
    the sessions of the snapshot are listed and you pick one by its number or name.

    The session gets its windows at their stored indices with their names and pane layout, and
    each pane starts in its stored directory. A pane that ran Claude Code resumes its session:
    through the same claude-<profile> launcher with --resume and the session's id, or with
    claude and its original arguments plus --resume. A pane that ran any other program gets its
    command line typed in without Enter, so it is one keypress away.

    Nothing is changed when anything stands in the way: the session name is taken, a Claude Code
    session of the snapshot runs right now, a pane's directory is gone, or the command that
    starts Claude Code is not on PATH. Each problem is listed, and the exit code is 1.

    Outside tmux this then attaches to the session. Inside tmux it switches the client to it,
    unless -L names another server than the one you are in, in which case it prints the
    command that attaches.
    """
    tmux.require_installed()
    tmux.set_socket_name(socket_name)

    path, taken = _load(source)
    session = _pick(taken, session_name)

    problems = restoring.preflight(session)
    if problems:
        for problem in problems:
            err.print(Text(problem, style="red"))
        die(f"Nothing was restored from {path}.")

    try:
        restored = restoring.build(session)
    except tmux.TmuxFailed as failure:
        die(f"Restoring session '{session.name}' stopped halfway, what was built so far is left in place: {failure}")

    for failed in restored.layouts_failed:
        warn(f"The stored layout did not fit {failed}")
    err.print(
        f"Restored session '{session.name}' from {path}: {_count(restored.windows, 'window')}, "
        f"{_count(restored.panes, 'pane')}, {_count(restored.claude_started, 'Claude Code session')} resumed, "
        f"{_count(restored.programs_typed, 'command')} typed without Enter."
    )

    if not no_attach:
        _attach(session.name, socket_name)


def _load(source: Path | None) -> tuple[Path, Snapshot]:
    """The snapshot file to restore from, and what it holds."""
    if source is None:
        directory = snapshot.snapshots_dir()
        newest = snapshot.newest_snapshot(directory)
        if newest is None:
            die(f"No snapshot in {directory}. tmux-snapshot store makes one.")
        source = newest
    try:
        return source, snapshot.read(source)
    except snapshot.SnapshotError as failure:
        die(str(failure))


def _pick(taken: Snapshot, name: str | None) -> SessionSnapshot:
    """The session to restore: the one named, or the one picked from a numbered list."""
    if not taken.sessions:
        die("The snapshot holds no session.")

    if name is not None:
        for session in taken.sessions:
            if session.name == name:
                return session
        die(f"No session '{name}' in the snapshot. It holds: {_names(taken)}.")

    if not interactive():
        die(f"Name the session to restore with --session. The snapshot holds: {_names(taken)}.")

    line()
    for index, session in enumerate(taken.sessions, start=1):
        row = Text(f"  {index:2d}) ")
        row.append(session.name, style="green")
        claude = sum(1 for window in session.windows for pane in window.panes if pane.claude)
        row.append(f"  {_count(len(session.windows), 'window')}, {_count(claude, 'Claude Code session')}", style="dim")
        if tmux.session_exists(session.name):
            row.append(" ")
            row.append("[exists]", style="yellow")
        line(row)
    line()

    answer = ask("Enter number or session name to restore (Ctrl+C to cancel): ")
    if _NUMBER.fullmatch(answer):
        number = int(answer) - 1
        if number < 0 or number >= len(taken.sessions):
            die(f"Selection out of range: {answer}")
        return taken.sessions[number]
    for session in taken.sessions:
        if session.name == answer:
            return session
    die(f"Invalid selection: {answer}")


def interactive() -> bool:
    """Whether someone can answer a prompt: stdin is a terminal."""
    return sys.stdin.isatty()


def _names(taken: Snapshot) -> str:
    return ", ".join(session.name for session in taken.sessions)


def _attach(name: str, socket_name: str | None) -> None:
    """Hand the terminal over to the restored session.

    Inside tmux the client switches, as long as it is a client of the server the session was
    restored on. A client of another server cannot switch to it, so the command that attaches
    is printed instead, quoted so that zsh leaves the ``=`` of the target alone.
    """
    target = f"={name}"
    if not tmux.inside_tmux():
        tmux.exec_attach(target)

    if _same_server():
        tmux.switch_client(target)
        return

    line(restoring.shell_join(["tmux", *(["-L", socket_name] if socket_name else []), "attach", "-t", target]))


def _same_server() -> bool:
    # TMUX is "<socket path>,<server pid>,<session id>" of the server this terminal is attached to
    return os.environ.get("TMUX", "").split(",")[0] == tmux.socket_path()


def _age(value: str) -> timedelta:
    """Parse ``--max-age``. A refused value is a usage error."""
    match = _AGE.fullmatch(value)
    if match is None:
        raise typer.BadParameter(f"'{value}' is not a whole number followed by d, h or m, such as 7d, 12h or 90m.")
    try:
        age = int(match[1]) * _AGE_UNITS[match[2]]
    except (OverflowError, ValueError):
        # timedelta has a largest value, and int() refuses thousands of digits
        raise typer.BadParameter("The age is too large.") from None
    if not age:
        raise typer.BadParameter(f"The age has to be at least 1{match[2]}.")
    return age


@app.command("gc")
def gc(
    min_count: Annotated[
        int,
        typer.Option("--min-count", metavar="N", min=1, help="Always keep the newest N snapshots, however old."),
    ],
    max_age: Annotated[
        timedelta,
        typer.Option(
            "--max-age",
            metavar="AGE",
            parser=_age,
            help="Keep every snapshot up to this age: a whole number followed by d, h or m, such as 7d, 12h or 90m.",
        ),
    ],
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print the snapshots that would be deleted, and delete nothing.")
    ] = False,
) -> None:
    """Delete old snapshots from the snapshots directory.

    A snapshot is deleted only when it is older than --max-age and not among the newest
    --min-count. The count wins over the age: when no new snapshot was stored for a long time,
    the newest N are still there.

    The age comes from the UTC time in the file name. Only files named the way store names them
    are deleted or counted. Symlinks, folders and all other files are left alone.

    The path of each deleted snapshot goes to stdout. Nothing is asked, and having nothing to
    delete is a success. When a snapshot cannot be deleted, the rest still are, and the exit
    code is 1.
    """
    directory = snapshot.snapshots_dir()
    try:
        expired = snapshot.expired_snapshots(directory, min_count=min_count, max_age=max_age, now=_now())
    except OSError as failure:
        die(f"Cannot read {directory}: {failure.strerror or failure}")

    failed = False
    for path in expired:
        if not dry_run:
            try:
                path.unlink()
            except FileNotFoundError:
                # Someone else deleted it since the directory was read
                continue
            except OSError as failure:
                warn(f"Cannot delete {path}: {failure.strerror or failure}")
                failed = True
                continue
        line(str(path))
    if failed:
        raise SystemExit(1)


def _now() -> datetime:
    return datetime.now(UTC)


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def main() -> None:
    bootstrap()
    app()
