"""``tmux-snapshot restore`` up to the point where it builds: which file, which session, and what stops it."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tmux_tools import restore, snapshot, tmux
from tmux_tools.commands import snapshot as command
from tmux_tools.restore import Restored
from tmux_tools.snapshot import PaneSnapshot, SessionSnapshot, Snapshot, WindowSnapshot


def session(name: str) -> SessionSnapshot:
    pane = PaneSnapshot(index=0, cwd="/home/you", active=True)
    return SessionSnapshot(name, (WindowSnapshot(0, "zsh", True, "layout", False, True, False, 80, 24, (pane,)),))


def taken(*names: str) -> Snapshot:
    return Snapshot(datetime(2026, 1, 2, tzinfo=UTC), "tmux 3.4", None, tuple(session(name) for name in names))


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """Snapshots in a state dir of the test's own, and a restore that records what it would build."""
    names: list[str] = []
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(tmux, "require_installed", lambda: None)
    monkeypatch.setattr(tmux, "session_exists", lambda name: name == "beta")
    monkeypatch.setattr(tmux, "_socket_name", None)
    monkeypatch.setattr(restore, "preflight", lambda chosen: [])

    def build(chosen: SessionSnapshot) -> Restored:
        names.append(chosen.name)
        return Restored(windows=1, panes=1, claude_started=0, programs_typed=0)

    monkeypatch.setattr(restore, "build", build)
    return names


def store(snap: Snapshot, name: str) -> Path:
    path = snapshot.snapshots_dir() / name
    snapshot.write(snap, path)
    return path


def test_the_newest_snapshot_is_used_and_a_number_picks_the_session(
    built: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store(taken("old"), "20260101T000000Z.json")
    store(taken("alpha", "beta"), "20260102T000000Z.json")
    monkeypatch.setattr(command, "interactive", lambda: True)

    result = CliRunner().invoke(command.app, ["restore", "--no-attach"], input="2\n")
    assert result.exit_code == 0, result.output
    assert built == ["beta"]
    assert "alpha  1 window, 0 Claude Code sessions" in result.output
    assert "beta  1 window, 0 Claude Code sessions [exists]" in result.output


def test_a_name_picks_the_session_too(built: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    store(taken("alpha", "beta"), "20260102T000000Z.json")
    monkeypatch.setattr(command, "interactive", lambda: True)
    result = CliRunner().invoke(command.app, ["restore", "--no-attach"], input="alpha\n")
    assert result.exit_code == 0, result.output
    assert built == ["alpha"]


def test_without_a_terminal_it_asks_for_session_and_lists_the_names(
    built: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store(taken("alpha", "beta"), "20260102T000000Z.json")
    monkeypatch.setattr(command, "interactive", lambda: False)
    result = CliRunner().invoke(command.app, ["restore", "--no-attach"])
    assert result.exit_code == 1
    assert "Name the session to restore with --session. The snapshot holds: alpha, beta." in result.output
    assert built == []


def test_an_unknown_session_is_refused(built: list[str], tmp_path: Path) -> None:
    path = tmp_path / "elsewhere.json"
    snapshot.write(taken("alpha"), path)
    result = CliRunner().invoke(command.app, ["restore", "--from", str(path), "--session", "gamma", "--no-attach"])
    assert result.exit_code == 1
    assert "No session 'gamma' in the snapshot. It holds: alpha." in result.output
    assert built == []


def test_no_snapshot_says_where_it_looked(built: list[str]) -> None:
    result = CliRunner().invoke(command.app, ["restore", "--session", "alpha", "--no-attach"])
    assert result.exit_code == 1
    assert f"No snapshot in {snapshot.snapshots_dir()}." in result.output


def test_problems_stop_the_restore_before_anything_is_built(
    built: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "elsewhere.json"
    snapshot.write(taken("alpha"), path)
    monkeypatch.setattr(restore, "preflight", lambda chosen: ["first problem", "second problem"])
    result = CliRunner().invoke(command.app, ["restore", "--from", str(path), "-s", "alpha", "--no-attach"])
    assert result.exit_code == 1
    assert "first problem" in result.output and "second problem" in result.output
    assert built == []


def test_inside_tmux_on_another_server_the_attach_command_is_printed(
    built: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "elsewhere.json"
    snapshot.write(taken("alpha"), path)
    monkeypatch.setenv("TMUX", "/tmp/tmux-0/default,1,0")
    monkeypatch.setattr(tmux, "socket_path", lambda: "/tmp/tmux-0/scratch")
    result = CliRunner().invoke(command.app, ["restore", "--from", str(path), "-s", "alpha", "-L", "scratch"])
    assert result.exit_code == 0, result.output
    assert "tmux -L scratch attach -t '=alpha'" in result.output


def test_inside_tmux_on_the_same_server_the_client_switches(
    built: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "elsewhere.json"
    snapshot.write(taken("alpha"), path)
    switched: list[str] = []
    monkeypatch.setenv("TMUX", "/tmp/tmux-0/default,1,0")
    monkeypatch.setattr(tmux, "socket_path", lambda: "/tmp/tmux-0/default")
    monkeypatch.setattr(tmux, "switch_client", switched.append)
    result = CliRunner().invoke(command.app, ["restore", "--from", str(path), "-s", "alpha"])
    assert result.exit_code == 0, result.output
    assert switched == ["=alpha"]


def test_outside_tmux_it_attaches(built: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "elsewhere.json"
    snapshot.write(taken("alpha"), path)
    attached: list[str] = []

    def exec_attach(target: str) -> None:
        attached.append(target)
        raise SystemExit(0)

    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.setattr(tmux, "exec_attach", exec_attach)
    result = CliRunner().invoke(command.app, ["restore", "--from", str(path), "-s", "alpha"])
    assert result.exit_code == 0, result.output
    assert attached == ["=alpha"]
