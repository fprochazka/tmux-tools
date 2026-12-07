"""The snapshot file: what capture puts in it, writing and reading it back, and finding the newest one."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_processes import fake_process
from typer.testing import CliRunner

from tmux_tools import snapshot, tmux
from tmux_tools.claude_sessions import ClaudeSession
from tmux_tools.commands import snapshot as command
from tmux_tools.snapshot import (
    ClaudeSnapshot,
    PaneSnapshot,
    ProcessSnapshot,
    SessionSnapshot,
    Snapshot,
    SnapshotError,
    WindowSnapshot,
)
from tmux_tools.tmux import PaneInfo, WindowInfo

SESSION = "00000000-0000-4000-8000-000000000001"
STALE = "00000000-0000-4000-8000-000000000002"
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

SAMPLE = Snapshot(
    created_at=NOW,
    tmux_version="tmux 3.4",
    active_session="notes",
    sessions=(
        SessionSnapshot(
            name="notes",
            windows=(
                WindowSnapshot(
                    index=1,
                    name="build\tlogs",
                    automatic_rename=False,
                    layout="b25d,80x24,0,0{40x24,0,0,1,39x24,41,0,2}",
                    zoomed=True,
                    active=True,
                    last=False,
                    width=80,
                    height=24,
                    panes=(
                        PaneSnapshot(index=0, cwd="/home/you/notes", active=True),
                        PaneSnapshot(
                            index=1,
                            cwd="/home/you/notes",
                            active=False,
                            process=ProcessSnapshot(argv=("tail", "-f", "a log"), cwd="/home/you/notes"),
                        ),
                        PaneSnapshot(
                            index=2,
                            cwd="/home/you/notes",
                            active=False,
                            claude=ClaudeSnapshot(
                                session_id=SESSION,
                                cwd="/home/you/notes/sub",
                                profile="work",
                                role=None,
                                config_dir=None,
                                argv=("claude", "--name", "notes-p1"),
                            ),
                        ),
                    ),
                ),
            ),
        ),
    ),
)


def test_a_snapshot_reads_back_the_way_it_was_written(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "snap.json"
    snapshot.write(SAMPLE, path)
    assert snapshot.read(path) == SAMPLE
    assert SAMPLE.windows == 1
    assert SAMPLE.claude_sessions == 1


def test_an_unknown_version_is_refused_with_a_clear_message(tmp_path: Path) -> None:
    path = tmp_path / "snap.json"
    data = snapshot.to_json(SAMPLE)
    data["version"] = 2
    path.write_text(json.dumps(data))
    with pytest.raises(SnapshotError, match="Unknown snapshot version 2"):
        snapshot.read(path)


def test_a_file_of_another_shape_says_what_does_not_fit(tmp_path: Path) -> None:
    path = tmp_path / "snap.json"
    data = snapshot.to_json(SAMPLE)
    data["sessions"][0]["windows"][0]["index"] = "1"
    path.write_text(json.dumps(data))
    with pytest.raises(SnapshotError, match="index is not a number"):
        snapshot.read(path)


def test_a_file_that_is_not_json_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "snap.json"
    path.write_text("{")
    with pytest.raises(SnapshotError, match="not a JSON file"):
        snapshot.read(path)


def test_the_file_name_is_the_utc_time() -> None:
    assert snapshot.file_name(NOW) == "20260102T030405Z.json"


def test_the_newest_snapshot_is_the_last_name_and_other_files_do_not_count(tmp_path: Path) -> None:
    for name in ("20260102T030405Z.json", "20261231T235959Z.json", "20260601T000000Z.json", "zzz.json"):
        (tmp_path / name).write_text("{}")
    assert snapshot.newest_snapshot(tmp_path) == tmp_path / "20261231T235959Z.json"


def test_no_snapshot_directory_means_no_newest_snapshot(tmp_path: Path) -> None:
    assert snapshot.newest_snapshot(tmp_path / "missing") is None


def test_the_snapshots_directory_follows_xdg_state_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert snapshot.snapshots_dir() == tmp_path / "fprochazka-tmux-tools" / "snapshots"


def window(session: str, index: int) -> WindowInfo:
    return WindowInfo(session, index, "zsh", True, "layout", False, index == 0, False, 80, 24)


def pane(session: str, window_index: int, index: int, pid: int) -> PaneInfo:
    return PaneInfo(session, window_index, index, f"%{pid}", index == 0, pid, "", f"/home/you/{session}")


def test_capture_joins_claude_sessions_by_pid_and_takes_the_id_from_the_registry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(tmux, "list_windows", lambda: [window("alpha", 0), window("beta", 0)])
    monkeypatch.setattr(
        tmux, "list_pane_details", lambda: [pane("alpha", 0, 0, 100), pane("alpha", 0, 1, 110), pane("beta", 0, 0, 120)]
    )
    monkeypatch.setattr(tmux, "version", lambda: "tmux 3.4")
    monkeypatch.setattr(os, "getpgrp", lambda: 999)

    # alpha.0 runs Claude through a launcher, alpha.1 a plain program, beta.0 is an idle shell
    fake_process(tmp_path, 100, pgrp=100, tpgid=200)
    fake_process(
        tmp_path,
        200,
        pgrp=200,
        tpgid=200,
        argv=("claude", "--resume", STALE),
        environ={"FP_CC_AUTH_SWITCH_PROFILE": "work", "FP_CC_AUTH_SWITCH_ROLE": "launched-role"},
    )
    fake_process(tmp_path, 110, pgrp=110, tpgid=210)
    fake_process(tmp_path, 210, pgrp=210, tpgid=210, argv=("vim", "notes.md"))
    fake_process(tmp_path, 120, pgrp=120, tpgid=120)

    claude = {200: ClaudeSession(pid=200, session_id=SESSION, cwd="/home/you/alpha/sub", role=None)}
    taken = snapshot.capture(claude, active_session="beta", proc=tmp_path, now=NOW)

    assert [session.name for session in taken.sessions] == ["alpha", "beta"]
    assert taken.active_session == "beta"
    alpha_panes = taken.sessions[0].windows[0].panes
    assert alpha_panes[0].claude == ClaudeSnapshot(
        session_id=SESSION,
        cwd="/home/you/alpha/sub",
        profile="work",
        role="launched-role",
        config_dir=None,
        argv=("claude", "--resume", STALE),
    )
    assert alpha_panes[0].process is None
    assert alpha_panes[1].process == ProcessSnapshot(argv=("vim", "notes.md"), cwd="/home/you")
    assert taken.sessions[1].windows[0].panes == (PaneSnapshot(index=0, cwd="/home/you/beta", active=True),)


def test_capture_prefers_the_logged_role_and_skips_its_own_process_group(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(tmux, "list_windows", lambda: [window("alpha", 0)])
    monkeypatch.setattr(tmux, "list_pane_details", lambda: [pane("alpha", 0, 0, 100), pane("alpha", 0, 1, 110)])
    monkeypatch.setattr(tmux, "version", lambda: "tmux 3.4")
    monkeypatch.setattr(os, "getpgrp", lambda: 210)

    fake_process(tmp_path, 100, pgrp=100, tpgid=200)
    fake_process(tmp_path, 200, pgrp=200, tpgid=200, argv=("claude",), environ={"FP_CC_AUTH_SWITCH_ROLE": "env-role"})
    fake_process(tmp_path, 110, pgrp=110, tpgid=210)
    fake_process(tmp_path, 210, pgrp=210, tpgid=210, argv=("tmux-snapshot", "store"))

    claude = {200: ClaudeSession(pid=200, session_id=SESSION, cwd=None, role="logged-role")}
    taken = snapshot.capture(claude, active_session="gone", proc=tmp_path, now=NOW)

    panes = taken.sessions[0].windows[0].panes
    assert panes[0].claude is not None
    assert panes[0].claude.role == "logged-role"
    assert panes[0].claude.profile is None
    assert panes[0].claude.cwd == "/home/you"
    assert panes[1].process is None
    assert taken.active_session is None


def test_a_path_and_arguments_that_are_not_utf8_survive_a_store_byte_for_byte(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    latin1 = os.fsdecode(b"/home/you/caf\xe9")
    proc = tmp_path / "proc"
    monkeypatch.setattr(tmux, "list_windows", lambda: [window("alpha", 0)])
    panes = [
        PaneInfo("alpha", 0, 0, "%1", True, 100, "", latin1),
        PaneInfo("alpha", 0, 1, "%2", False, 110, "", latin1),
    ]
    monkeypatch.setattr(tmux, "list_pane_details", lambda: panes)
    monkeypatch.setattr(tmux, "version", lambda: "tmux 3.4")
    monkeypatch.setattr(os, "getpgrp", lambda: 999)

    fake_process(proc, 100, pgrp=100, tpgid=200)
    fake_process(proc, 200, pgrp=200, tpgid=200, argv=("vim", latin1), cwd=latin1)
    fake_process(proc, 110, pgrp=110, tpgid=210)
    fake_process(proc, 210, pgrp=210, tpgid=210, argv=("claude",), environ={"CLAUDE_CONFIG_DIR": latin1})

    claude = {210: ClaudeSession(pid=210, session_id=SESSION, cwd=latin1, role=None)}
    taken = snapshot.capture(claude, active_session=None, proc=proc, now=NOW)
    path = tmp_path / "snap.json"
    snapshot.write(taken, path)

    restored = snapshot.read(path)
    assert restored == taken
    stored = restored.sessions[0].windows[0].panes
    assert stored[0].process is not None
    assert os.fsencode(stored[0].process.argv[1]) == b"/home/you/caf\xe9"
    assert os.fsencode(stored[0].cwd) == b"/home/you/caf\xe9"
    assert stored[1].claude is not None
    assert stored[1].claude.config_dir == latin1


def test_without_overwrite_an_existing_snapshot_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "20260102T030405Z.json"
    snapshot.write(SAMPLE, path, overwrite=False)
    later = Snapshot(NOW, "tmux 9.9", None, ())
    with pytest.raises(FileExistsError):
        snapshot.write(later, path, overwrite=False)
    assert snapshot.read(path) == SAMPLE
    assert [entry.name for entry in tmp_path.iterdir()] == [path.name]


def test_a_store_in_the_same_second_refuses_to_replace_the_snapshot_of_that_second(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(tmux, "require_installed", lambda: None)
    monkeypatch.setattr(tmux, "server_running", lambda: True)
    monkeypatch.setattr(tmux, "_socket_name", None)
    monkeypatch.setattr(command, "active_claude_sessions", lambda: {})
    monkeypatch.setattr(command, "_active_session", lambda: None)
    monkeypatch.setattr(snapshot, "capture", lambda claude, active_session: SAMPLE)

    first = CliRunner().invoke(command.app, ["store"])
    assert first.exit_code == 0, first.output
    stored = snapshot.snapshots_dir() / snapshot.file_name(NOW)
    assert snapshot.read(stored) == SAMPLE

    monkeypatch.setattr(snapshot, "capture", lambda claude, active_session: Snapshot(NOW, "tmux 9.9", None, ()))
    second = CliRunner().invoke(command.app, ["store"])
    assert second.exit_code == 1
    assert "A snapshot from this second already exists" in second.output
    assert snapshot.read(stored) == SAMPLE

    elsewhere = tmp_path / "chosen.json"
    for _ in range(2):
        assert CliRunner().invoke(command.app, ["store", "--to", str(elsewhere)]).exit_code == 0
