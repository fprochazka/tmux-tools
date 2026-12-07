"""``tmux-snapshot store`` against a real tmux server of its own, never the one you work in."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tmux_tools import tmux
from tmux_tools.claude_sessions import ClaudeSession
from tmux_tools.commands import snapshot as command
from tmux_tools.processes import ENVIRON_KEYS
from tmux_tools.snapshot import ClaudeSnapshot, ProcessSnapshot, read

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")

SESSION = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A tmux server on a socket of its own, with no config file and /bin/sh for a shell.

    TMUX is removed so that nothing can fall back to the server of the terminal running the
    tests, every call below names the socket, and TMUX_TMPDIR puts the socket in a directory of
    the test's own. The variables that say how a Claude Code session was started are removed
    too, because the shells in the panes would inherit them from whoever runs the tests. The
    server is killed whatever the test did.
    """
    name = f"tmux-tools-test-{uuid.uuid4().hex[:12]}"
    # A short directory: a socket path longer than about 100 bytes cannot be bound
    sockets = tempfile.mkdtemp(prefix="tmux-tools-")
    monkeypatch.setenv("TMUX_TMPDIR", sockets)
    for variable in ("TMUX", "TMUX_PANE", *ENVIRON_KEYS):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(tmux, "_socket_name", None)
    try:
        yield name
    finally:
        subprocess.run(["tmux", "-L", name, "kill-server"], stderr=subprocess.DEVNULL, check=False)
        shutil.rmtree(sockets, ignore_errors=True)


def run(server: str, *args: str) -> str:
    """Run tmux on the scratch server. Whichever call starts the server, it starts with no config file."""
    result = subprocess.run(
        ["tmux", "-L", server, "-f", "/dev/null", *args], capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def foreground_pid(pane_pid: int, timeout: float = 5.0) -> int:
    """The pid of the job a pane's shell runs in its foreground, once it has started one."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        stat = Path(f"/proc/{pane_pid}/stat").read_text()
        fields = stat.rpartition(")")[2].split()
        pgrp, tpgid = int(fields[2]), int(fields[5])
        if tpgid not in (pgrp, -1) and Path(f"/proc/{tpgid}/cmdline").read_bytes().startswith(b"sleep"):
            return tpgid
        time.sleep(0.05)
    raise AssertionError("the pane never started its job")


def test_store_saves_every_session_with_its_layout_and_programs(
    server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A tab in a path is the one tab a listing can hold
    one, two = tmp_path / "one", tmp_path / "two\tdir"
    one.mkdir()
    two.mkdir()

    run(server, "new-session", "-d", "-s", "first", "-x", "120", "-y", "40", "-c", str(one))
    run(server, "split-window", "-h", "-t", "=first:", "-c", str(two))
    run(server, "new-window", "-d", "-t", "=first:5", "-n", "named", "-c", str(two))
    run(server, "new-session", "-d", "-s", "second", "-x", "100", "-y", "30", "-c", str(two))

    sleeper_pane = run(server, "display-message", "-p", "-t", "=first:0.1", "#{pane_pid}")
    run(server, "send-keys", "-t", "=first:0.1", "sleep 4242", "Enter")
    foreground_pid(int(sleeper_pane))
    claude_pane = run(server, "display-message", "-p", "-t", "=second:", "#{pane_pid}")
    run(server, "send-keys", "-t", "=second:", "sleep 4343", "Enter")
    claude = foreground_pid(int(claude_pane))

    fake = {claude: ClaudeSession(pid=claude, session_id=SESSION, cwd=str(two), role="tester")}
    monkeypatch.setattr(command, "active_claude_sessions", lambda: fake)

    target = tmp_path / "out" / "snapshot.json"
    result = CliRunner().invoke(command.app, ["store", "-L", server, "--to", str(target)])
    assert result.exit_code == 0, result.output
    assert str(target) in result.output

    taken = read(target)
    assert taken.tmux_version.startswith("tmux ")
    assert taken.active_session is None
    assert [session.name for session in taken.sessions] == ["first", "second"]

    first, second = taken.sessions
    assert [(window.index, window.automatic_rename) for window in first.windows] == [(0, True), (5, False)]
    assert first.windows[1].name == "named"
    split = first.windows[0]
    assert (split.width, split.height) == (120, 40)
    assert split.layout == run(server, "display-message", "-p", "-t", "=first:0", "#{window_layout}")
    assert [pane.cwd for pane in split.panes] == [str(one), str(two)]
    assert split.panes[0].process is None and split.panes[0].claude is None
    assert split.panes[1].process == ProcessSnapshot(argv=("sleep", "4242"), cwd=str(two))

    assert second.windows[0].panes[0].claude == ClaudeSnapshot(
        session_id=SESSION, cwd=str(two), profile=None, role="tester", config_dir=None, argv=("sleep", "4343")
    )
    assert taken.claude_sessions == 1


def test_store_without_a_server_says_so(server: str, tmp_path: Path) -> None:
    result = CliRunner().invoke(command.app, ["store", "-L", server, "--to", str(tmp_path / "x.json")])
    assert result.exit_code == 1
    assert "no tmux server is running" in result.output
    assert not (tmp_path / "x.json").exists()


def test_the_fixture_never_points_at_the_server_of_the_terminal(server: str) -> None:
    assert "TMUX" not in os.environ
    assert os.environ["TMUX_TMPDIR"] != "/tmp"
