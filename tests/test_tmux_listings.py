"""The listings a snapshot reads, and the socket option every local tmux call carries."""

from __future__ import annotations

import os

import pytest

from tmux_tools import tmux
from tmux_tools.tmux import PaneInfo, WindowInfo, parse_pane_detail, parse_window

SEP = "\t"


def test_a_window_line_is_read_field_by_field() -> None:
    # tmux stores a tab typed into a window name as the two characters backslash and t
    raw = SEP.join(["notes", "3", "0", "b25d,80x24,0,0,1", "0", "1", "0", "80", "24", "build\\tlogs"])
    assert parse_window(raw) == WindowInfo(
        session="notes",
        index=3,
        name="build\\tlogs",
        automatic_rename=False,
        layout="b25d,80x24,0,0,1",
        zoomed=False,
        active=True,
        last=False,
        width=80,
        height=24,
    )


def test_a_window_line_of_another_shape_is_skipped() -> None:
    assert parse_window("notes\t3\tbuild") is None
    assert parse_window(SEP.join(["notes", "x", "1", "l", "0", "1", "0", "80", "24", "name"])) is None


def test_a_tab_in_the_path_stays_in_the_path() -> None:
    raw = SEP.join(["notes", "1", "2", "%7", "1", "4242", '"sleep 999"', "/home/you/my\tdir"])
    assert parse_pane_detail(raw) == PaneInfo(
        session="notes",
        window_index=1,
        index=2,
        id="%7",
        active=True,
        pid=4242,
        start_command='"sleep 999"',
        path="/home/you/my\tdir",
    )


def test_a_pane_line_of_another_shape_is_skipped() -> None:
    assert parse_pane_detail("notes\t/home/you") is None


def test_without_a_socket_name_tmux_is_called_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tmux, "_socket_name", None)
    assert tmux.command(["list-sessions"]) == ["tmux", "list-sessions"]
    assert tmux.command(["list-sessions"], ("ssh", "attic")) == ["ssh", "attic", "tmux list-sessions"]


def test_a_socket_name_goes_right_behind_tmux_on_this_machine_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tmux, "_socket_name", None)
    tmux.set_socket_name("scratch")
    assert tmux.command(["list-sessions"]) == ["tmux", "-L", "scratch", "list-sessions"]
    assert tmux.command(["list-sessions"], ("ssh", "attic")) == ["ssh", "attic", "tmux list-sessions"]


def test_the_exec_helpers_carry_the_socket_name(monkeypatch: pytest.MonkeyPatch) -> None:
    executed: list[list[str]] = []

    def record(argv: list[str]) -> None:
        executed.append(argv)
        raise SystemExit(0)

    monkeypatch.setattr(tmux, "_socket_name", "scratch")
    monkeypatch.setattr(tmux, "exec_process", record)
    with pytest.raises(SystemExit):
        tmux.exec_attach("=notes")
    assert executed == [["tmux", "-L", "scratch", "attach", "-t", "=notes"]]


def test_tmux_output_that_is_not_utf8_decodes_like_a_file_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tmux, "command", lambda args, prefix=(): ["printf", "caf\\351\\n"])
    assert tmux._run([]).stdout == os.fsdecode(b"caf\xe9\n")
