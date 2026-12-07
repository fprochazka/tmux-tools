"""``tmux-snapshot``: save the tmux sessions of this machine, with the Claude Code sessions running in them."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

import typer

from .. import snapshot, tmux
from ..claude_sessions import ClaudeSession, active_claude_sessions
from ..console import die, err, line, warn
from ..entrypoint import bootstrap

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
    """Save the tmux sessions of this machine, and the Claude Code sessions running in them."""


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
    snapshots stay there until you delete them.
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
    if not tmux.inside_tmux():
        return None
    # TMUX is "<socket path>,<server pid>,<session id>" of the server this terminal is attached to
    if os.environ.get("TMUX", "").split(",")[0] != tmux.socket_path():
        return None
    return tmux.current_session() or None


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def main() -> None:
    bootstrap()
    app()
