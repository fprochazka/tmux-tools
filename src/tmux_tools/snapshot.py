"""A snapshot of a tmux server: its sessions, windows and panes, and the programs running in them.

A snapshot is one JSON file. The ``version`` field says which shape the rest has, and a reader
refuses a version it does not know rather than guess.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import tmux
from .claude_sessions import ClaudeSession
from .config import CONFIG_DIR
from .processes import PROC, Process, foreground_process

VERSION = 1

SNAPSHOTS_DIR = "snapshots"

# The file name is the UTC time of the snapshot, so sorting the names sorts the snapshots by age.
_FILE_TIME = "%Y%m%dT%H%M%SZ"
_FILE_NAME = re.compile(r"[0-9]{8}T[0-9]{6}Z\.json")


class SnapshotError(Exception):
    """A snapshot file that cannot be read: missing, not JSON, or of a shape this version does not know."""


@dataclass(frozen=True)
class ProcessSnapshot:
    """A program that ran in the foreground of a pane, other than Claude Code."""

    argv: tuple[str, ...]
    cwd: str | None


@dataclass(frozen=True)
class ClaudeSnapshot:
    """A Claude Code session that ran in a pane, with what it takes to resume it.

    ``session_id`` and ``cwd`` are the session's current ones, from the session registry.
    ``profile``, ``role`` and ``config_dir`` are how claude-code-auth-switch started it, each
    ``None`` when it did not. ``argv`` is the command line of the process, kept for reference.
    """

    session_id: str
    cwd: str | None
    profile: str | None
    role: str | None
    config_dir: str | None
    argv: tuple[str, ...]


@dataclass(frozen=True)
class PaneSnapshot:
    """A pane: where it stood, and what ran in it. Both ``process`` and ``claude`` are ``None`` for an idle shell."""

    index: int
    cwd: str
    active: bool
    process: ProcessSnapshot | None = None
    claude: ClaudeSnapshot | None = None


@dataclass(frozen=True)
class WindowSnapshot:
    index: int
    name: str
    automatic_rename: bool
    layout: str
    zoomed: bool
    active: bool
    last: bool
    width: int
    height: int
    panes: tuple[PaneSnapshot, ...]


@dataclass(frozen=True)
class SessionSnapshot:
    name: str
    windows: tuple[WindowSnapshot, ...]


@dataclass(frozen=True)
class Snapshot:
    """The whole file. ``active_session`` is the session ``store`` ran in, ``None`` when it ran outside tmux."""

    created_at: datetime
    tmux_version: str
    active_session: str | None
    sessions: tuple[SessionSnapshot, ...]
    version: int = VERSION

    @property
    def windows(self) -> int:
        return sum(len(session.windows) for session in self.sessions)

    @property
    def claude_sessions(self) -> int:
        return sum(1 for session in self.sessions for window in session.windows for pane in window.panes if pane.claude)


def snapshots_dir() -> Path:
    """Where ``store`` writes and ``restore`` looks by default, whether or not anything is there yet."""
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / CONFIG_DIR / SNAPSHOTS_DIR


def file_name(created_at: datetime) -> str:
    """The name of a snapshot taken at ``created_at``, such as ``20261207T093000Z.json``."""
    return created_at.astimezone(UTC).strftime(_FILE_TIME) + ".json"


def newest_snapshot(directory: Path) -> Path | None:
    """The newest snapshot in ``directory`` by its file name, ``None`` when there is none.

    Files with other names are not snapshots ``store`` wrote, and are not considered.
    """
    try:
        names = sorted(entry.name for entry in directory.iterdir() if _FILE_NAME.fullmatch(entry.name))
    except OSError:
        return None
    return directory / names[-1] if names else None


def expired_snapshots(directory: Path, *, min_count: int, max_age: timedelta, now: datetime) -> list[Path]:
    """The snapshots in ``directory`` older than ``max_age`` at ``now``, oldest first, without the newest ``min_count``.

    The age comes from the file name. The modification time says when the file was last copied or
    touched, not when the snapshot was taken. Symlinks, folders and files with other names are not
    snapshots ``store`` wrote: they are not returned, and do not count among the newest ones.

    A missing ``directory`` holds no snapshots. Any other failure to read it is an :class:`OSError`.
    """
    taken: list[tuple[datetime, Path]] = []
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                created_at = _file_time(entry.name)
                if created_at is not None and entry.is_file(follow_symlinks=False):
                    taken.append((created_at, directory / entry.name))
    except FileNotFoundError:
        return []

    taken.sort(reverse=True)
    return [path for created_at, path in reversed(taken[min_count:]) if now - created_at > max_age]


def _file_time(name: str) -> datetime | None:
    """The time in a snapshot's file name, ``None`` for a name :func:`file_name` does not write."""
    # strptime alone also takes months, days and hours of a single digit
    if not _FILE_NAME.fullmatch(name):
        return None
    try:
        return datetime.strptime(name, f"{_FILE_TIME}.json").replace(tzinfo=UTC)
    except ValueError:
        return None


def capture(
    claude: Mapping[int, ClaudeSession],
    *,
    active_session: str | None,
    proc: Path = PROC,
    now: datetime | None = None,
) -> Snapshot:
    """Read the tmux server and ``/proc`` into a snapshot, joining the Claude sessions by process pid.

    The process group this runs in is left out: the pane that runs ``tmux-snapshot store`` is an
    idle shell as far as the snapshot is concerned, not a command to type in again.
    """
    own_group = os.getpgrp()
    panes: dict[tuple[str, int], list[PaneSnapshot]] = {}
    for pane in tmux.list_pane_details():
        found = foreground_process(pane.pid, has_shell=not pane.start_command, proc=proc)
        if found is not None and found.pid == own_group:
            found = None
        panes.setdefault((pane.session, pane.window_index), []).append(_pane(pane, found, claude))

    sessions: dict[str, list[WindowSnapshot]] = {}
    for window in tmux.list_windows():
        sessions.setdefault(window.session, []).append(
            WindowSnapshot(
                index=window.index,
                name=window.name,
                automatic_rename=window.automatic_rename,
                layout=window.layout,
                zoomed=window.zoomed,
                active=window.active,
                last=window.last,
                width=window.width,
                height=window.height,
                panes=tuple(panes.get((window.session, window.index), [])),
            )
        )

    return Snapshot(
        created_at=(now or datetime.now(UTC)).replace(microsecond=0),
        tmux_version=tmux.version(),
        active_session=active_session if active_session in sessions else None,
        sessions=tuple(SessionSnapshot(name, tuple(windows)) for name, windows in sessions.items()),
    )


def _pane(pane: tmux.PaneInfo, found: Process | None, claude: Mapping[int, ClaudeSession]) -> PaneSnapshot:
    if found is None:
        return PaneSnapshot(index=pane.index, cwd=pane.path, active=pane.active)

    session = claude.get(found.pid)
    if session is None:
        return PaneSnapshot(
            index=pane.index, cwd=pane.path, active=pane.active, process=ProcessSnapshot(found.argv, found.cwd)
        )

    return PaneSnapshot(
        index=pane.index,
        cwd=pane.path,
        active=pane.active,
        claude=ClaudeSnapshot(
            session_id=session.session_id,
            cwd=session.cwd or found.cwd,
            profile=found.environ.get("FP_CC_AUTH_SWITCH_PROFILE") or None,
            # The role the start hook logged wins: the variable is what the launcher was given,
            # and a role picked inside the session is in the log only.
            role=session.role or found.environ.get("FP_CC_AUTH_SWITCH_ROLE") or None,
            config_dir=found.environ.get("CLAUDE_CONFIG_DIR") or None,
            argv=found.argv,
        ),
    )


def write(snapshot: Snapshot, path: Path, *, overwrite: bool = True) -> None:
    """Write the snapshot to ``path``, through a temporary file, so a reader never sees half of it.

    Without ``overwrite`` an existing file at ``path`` is kept, and :class:`FileExistsError` is
    raised instead. The file appears under its name in one step either way.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        # Paths and arguments are bytes to the kernel. One that is not UTF-8 arrives here the way
        # Python decodes file names, and goes back to the file as the bytes it was read from.
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as file:
            json.dump(to_json(snapshot), file, indent=2, ensure_ascii=False)
            file.write("\n")
        if overwrite:
            os.replace(temporary, path)
        else:
            # A hard link fails when the name is taken, where a rename would replace the file
            os.link(temporary, path)
            os.unlink(temporary)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def read(path: Path) -> Snapshot:
    """Read a snapshot file, or raise :class:`SnapshotError` saying what is wrong with it."""
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="surrogateescape"))
    except OSError as failure:
        raise SnapshotError(f"Cannot read {path}: {failure.strerror or failure}") from failure
    except ValueError as failure:
        raise SnapshotError(f"{path} is not a JSON file: {failure}") from failure

    try:
        return from_json(data)
    except SnapshotError as failure:
        raise SnapshotError(f"{path}: {failure}") from failure


def to_json(snapshot: Snapshot) -> dict[str, Any]:
    return {
        "version": snapshot.version,
        "created_at": snapshot.created_at.isoformat(),
        "tmux_version": snapshot.tmux_version,
        "active_session": snapshot.active_session,
        "sessions": [
            {"name": session.name, "windows": [_window_json(window) for window in session.windows]}
            for session in snapshot.sessions
        ],
    }


def _window_json(window: WindowSnapshot) -> dict[str, Any]:
    return {
        "index": window.index,
        "name": window.name,
        "automatic_rename": window.automatic_rename,
        "layout": window.layout,
        "zoomed": window.zoomed,
        "active": window.active,
        "last": window.last,
        "width": window.width,
        "height": window.height,
        "panes": [_pane_json(pane) for pane in window.panes],
    }


def _pane_json(pane: PaneSnapshot) -> dict[str, Any]:
    data: dict[str, Any] = {"index": pane.index, "cwd": pane.cwd, "active": pane.active}
    if pane.process is not None:
        data["process"] = {"argv": list(pane.process.argv), "cwd": pane.process.cwd}
    if pane.claude is not None:
        data["claude"] = {
            "session_id": pane.claude.session_id,
            "cwd": pane.claude.cwd,
            "profile": pane.claude.profile,
            "role": pane.claude.role,
            "config_dir": pane.claude.config_dir,
            "argv": list(pane.claude.argv),
        }
    return data


def from_json(data: Any) -> Snapshot:
    """The snapshot ``data`` describes, or :class:`SnapshotError` naming the first thing that does not fit."""
    root = _object(data, "the file")
    version = root.get("version")
    if version != VERSION:
        raise SnapshotError(f"Unknown snapshot version {version!r}, this tmux-snapshot reads version {VERSION}.")

    try:
        created_at = datetime.fromisoformat(_str(root, "created_at"))
    except ValueError as failure:
        raise SnapshotError(f"created_at is not a time: {failure}") from failure

    return Snapshot(
        created_at=created_at,
        tmux_version=_str(root, "tmux_version"),
        active_session=_optional_str(root, "active_session"),
        sessions=tuple(
            SessionSnapshot(
                name=_str(session, "name"),
                windows=tuple(_window(window) for window in _objects(session, "windows")),
            )
            for session in _objects(root, "sessions")
        ),
    )


def _window(data: Mapping[str, Any]) -> WindowSnapshot:
    return WindowSnapshot(
        index=_int(data, "index"),
        name=_str(data, "name"),
        automatic_rename=_bool(data, "automatic_rename"),
        layout=_str(data, "layout"),
        zoomed=_bool(data, "zoomed"),
        active=_bool(data, "active"),
        last=_bool(data, "last"),
        width=_int(data, "width"),
        height=_int(data, "height"),
        panes=tuple(_pane_from(pane) for pane in _objects(data, "panes")),
    )


def _pane_from(data: Mapping[str, Any]) -> PaneSnapshot:
    process = data.get("process")
    claude = data.get("claude")
    return PaneSnapshot(
        index=_int(data, "index"),
        cwd=_str(data, "cwd"),
        active=_bool(data, "active"),
        process=_process(_object(process, "process")) if process is not None else None,
        claude=_claude(_object(claude, "claude")) if claude is not None else None,
    )


def _process(data: Mapping[str, Any]) -> ProcessSnapshot:
    return ProcessSnapshot(argv=_argv(data), cwd=_optional_str(data, "cwd"))


def _claude(data: Mapping[str, Any]) -> ClaudeSnapshot:
    return ClaudeSnapshot(
        session_id=_str(data, "session_id"),
        cwd=_optional_str(data, "cwd"),
        profile=_optional_str(data, "profile"),
        role=_optional_str(data, "role"),
        config_dir=_optional_str(data, "config_dir"),
        argv=_argv(data),
    )


def _object(value: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise SnapshotError(f"{what} is not a JSON object.")
    return value


def _objects(data: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
    value = data.get(key)
    if not isinstance(value, list):
        raise SnapshotError(f"{key} is not a list.")
    return [_object(item, f"an entry of {key}") for item in value]


def _str(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise SnapshotError(f"{key} is not a string.")
    return value


def _optional_str(data: Mapping[str, Any], key: str) -> str | None:
    return None if data.get(key) is None else _str(data, key)


def _int(data: Mapping[str, Any], key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise SnapshotError(f"{key} is not a number.")
    return value


def _bool(data: Mapping[str, Any], key: str) -> bool:
    value = data.get(key)
    if not isinstance(value, bool):
        raise SnapshotError(f"{key} is not true or false.")
    return value


def _argv(data: Mapping[str, Any]) -> tuple[str, ...]:
    value = data.get("argv")
    if not isinstance(value, list) or not all(isinstance(arg, str) for arg in value):
        raise SnapshotError("argv is not a list of strings.")
    return tuple(value)
