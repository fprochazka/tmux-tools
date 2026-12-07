"""``tmux-snapshot store`` against a real tmux server of its own, never the one you work in."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tmux_tools import claude_sessions, tmux
from tmux_tools.claude_sessions import ClaudeSession
from tmux_tools.commands import snapshot as command
from tmux_tools.processes import ENVIRON_KEYS
from tmux_tools.snapshot import ClaudeSnapshot, ProcessSnapshot, read, write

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


def wait_for(check: Callable[[], bool], what: str, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.05)


def structure(server: str, name: str) -> tuple[list[str], list[str]]:
    """The windows and panes of a session, in the terms a restore has to get right."""
    # A name tmux keeps renaming after the running program is not part of what a restore promises:
    # a fresh /bin/sh briefly runs locale, and the window is called that for a moment
    windows = run(
        server,
        "list-windows",
        "-t",
        f"={name}",
        "-F",
        "#{window_index} #{?automatic-rename,-,#{window_name}} #{automatic-rename} #{window_zoomed_flag} "
        "#{window_active}",
    )
    panes = run(
        server,
        "list-panes",
        "-s",
        "-t",
        f"={name}",
        "-F",
        "#{window_index}.#{pane_index} #{pane_left},#{pane_top} #{pane_width}x#{pane_height} "
        "#{pane_active} #{pane_current_path}",
    )
    return windows.splitlines(), panes.splitlines()


def test_restore_rebuilds_the_session_and_resumes_claude_through_its_launcher(
    server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()

    # A stand-in for a claude-<profile> launcher, on the PATH of the server and of the restore
    bin_dir, received = tmp_path / "bin", tmp_path / "launcher-argv"
    bin_dir.mkdir()
    launcher = bin_dir / "claude-tmuxtoolstest"
    launcher.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > '{received}.tmp' && mv '{received}.tmp' '{received}'\n")
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    typed_marker = tmp_path / "typed-but-not-run"

    run(server, "new-session", "-d", "-s", "keep", "-c", str(one))
    run(server, "new-session", "-d", "-s", "orig", "-x", "120", "-y", "40", "-c", str(one))
    run(server, "split-window", "-h", "-t", "=orig:0", "-c", str(two))
    run(server, "split-window", "-v", "-t", "=orig:0.1", "-c", str(one))
    run(server, "new-window", "-d", "-t", "=orig:4", "-n", "named", "-c", str(two))
    run(server, "split-window", "-v", "-t", "=orig:4", "-c", str(one))
    run(server, "resize-pane", "-Z", "-t", "=orig:4.1")
    run(server, "select-window", "-t", "=orig:4")
    run(server, "select-window", "-t", "=orig:0")
    run(server, "select-pane", "-t", "=orig:0.2")
    before = structure(server, "orig")

    monkeypatch.setattr(command, "active_claude_sessions", lambda: {})
    stored = tmp_path / "snapshot.json"
    result = CliRunner().invoke(command.app, ["store", "-L", server, "--to", str(stored)])
    assert result.exit_code == 0, result.output

    # Give the first window a Claude Code pane and a program, the way a real store would record them
    taken = read(stored)
    orig = next(session for session in taken.sessions if session.name == "orig")
    first = orig.windows[0]
    panes = (
        replace(first.panes[0], process=ProcessSnapshot(argv=("touch", str(typed_marker)), cwd=str(one))),
        replace(
            first.panes[1],
            claude=ClaudeSnapshot(
                session_id=SESSION,
                cwd=str(two),
                profile="tmuxtoolstest",
                role="tester",
                config_dir=None,
                argv=("claude", "--resume", "stale"),
            ),
        ),
        first.panes[2],
    )
    orig = replace(orig, windows=(replace(first, panes=panes), *orig.windows[1:]))
    write(replace(taken, sessions=(orig,)), stored)

    # tmux 3.4 crashes the whole server when it kills a session with a zoomed window in it
    run(server, "resize-pane", "-Z", "-t", "=orig:4.1")
    run(server, "kill-session", "-t", "=orig")
    monkeypatch.setattr(claude_sessions, "running_session_ids", lambda: set())
    result = CliRunner().invoke(
        command.app, ["restore", "--from", str(stored), "--session", "orig", "-L", server, "--no-attach"]
    )
    assert result.exit_code == 0, result.output
    assert "1 Claude Code session resumed, 1 command typed without Enter" in result.output

    wait_for(received.exists, "the launcher to run")
    assert received.read_text().splitlines() == ["--agent-role", "tester", "--resume", SESSION]
    wait_for(lambda: "touch" in run(server, "capture-pane", "-p", "-t", "=orig:0.0"), "the typed command")
    assert not typed_marker.exists()

    assert structure(server, "orig") == before


def test_restore_refuses_a_session_name_that_is_taken_and_changes_nothing(
    server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(server, "new-session", "-d", "-s", "orig", "-c", str(tmp_path))
    monkeypatch.setattr(command, "active_claude_sessions", lambda: {})
    stored = tmp_path / "snapshot.json"
    assert CliRunner().invoke(command.app, ["store", "-L", server, "--to", str(stored)]).exit_code == 0

    before = structure(server, "orig")
    result = CliRunner().invoke(
        command.app, ["restore", "--from", str(stored), "--session", "orig", "-L", server, "--no-attach"]
    )
    assert result.exit_code == 1
    assert "A session named 'orig' already exists on the tmux server." in result.output
    assert structure(server, "orig") == before
