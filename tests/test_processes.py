"""Reading the foreground program of a pane from a /proc tree."""

from __future__ import annotations

import os
from pathlib import Path

from tmux_tools.processes import Process, foreground_process


def fake_process(
    proc: Path,
    pid: int,
    *,
    pgrp: int,
    tpgid: int,
    argv: tuple[str, ...] = ("sh",),
    cwd: str = "/home/you",
    environ: dict[str, str] | None = None,
    comm: str = "sh",
) -> None:
    base = proc / str(pid)
    base.mkdir(parents=True)
    (base / "stat").write_text(f"{pid} ({comm}) S 1 {pgrp} {pgrp} 34816 {tpgid} 4194304 0 0 0\n")
    (base / "cmdline").write_bytes(b"".join(os.fsencode(arg) + b"\0" for arg in argv))
    os.symlink(cwd, base / "cwd")
    env = environ or {}
    (base / "environ").write_bytes(b"".join(os.fsencode(f"{key}={value}") + b"\0" for key, value in env.items()))


def test_a_shell_at_its_prompt_is_idle(tmp_path: Path) -> None:
    fake_process(tmp_path, 100, pgrp=100, tpgid=100)
    assert foreground_process(100, proc=tmp_path) is None


def test_a_foreground_job_is_its_process_group_leader(tmp_path: Path) -> None:
    fake_process(tmp_path, 100, pgrp=100, tpgid=200)
    fake_process(
        tmp_path,
        200,
        pgrp=200,
        tpgid=200,
        argv=("claude", "--name", "two words"),
        cwd="/home/you/project",
        environ={"FP_CC_AUTH_SWITCH_PROFILE": "work", "HOME": "/home/you", "CLAUDE_CONFIG_DIR": "/home/you/.cw"},
        comm="claude",
    )
    assert foreground_process(100, proc=tmp_path) == Process(
        pid=200,
        argv=("claude", "--name", "two words"),
        cwd="/home/you/project",
        environ={"FP_CC_AUTH_SWITCH_PROFILE": "work", "CLAUDE_CONFIG_DIR": "/home/you/.cw"},
    )


def test_a_command_name_with_parentheses_and_spaces_does_not_shift_the_fields(tmp_path: Path) -> None:
    fake_process(tmp_path, 100, pgrp=100, tpgid=100, comm="odd) (name")
    assert foreground_process(100, proc=tmp_path) is None


def test_a_pane_without_a_shell_reports_its_program_even_when_it_leads_the_group(tmp_path: Path) -> None:
    fake_process(tmp_path, 100, pgrp=100, tpgid=100, argv=("htop",))
    found = foreground_process(100, has_shell=False, proc=tmp_path)
    assert found is not None
    assert found.argv == ("htop",)


def test_a_foreground_process_that_is_gone_means_an_idle_pane(tmp_path: Path) -> None:
    fake_process(tmp_path, 100, pgrp=100, tpgid=200)
    assert foreground_process(100, proc=tmp_path) is None


def test_a_pane_process_that_is_gone_means_an_idle_pane(tmp_path: Path) -> None:
    assert foreground_process(100, proc=tmp_path) is None
    assert foreground_process(100, has_shell=False, proc=tmp_path) is None


def test_a_process_gone_between_its_command_line_and_the_rest_is_still_read(tmp_path: Path) -> None:
    fake_process(tmp_path, 100, pgrp=100, tpgid=200)
    fake_process(tmp_path, 200, pgrp=200, tpgid=200, argv=("vim",))
    (tmp_path / "200" / "cwd").unlink()
    (tmp_path / "200" / "environ").unlink()
    assert foreground_process(100, proc=tmp_path) == Process(pid=200, argv=("vim",), cwd=None, environ={})


def test_a_zombie_with_an_empty_command_line_is_no_program(tmp_path: Path) -> None:
    fake_process(tmp_path, 100, pgrp=100, tpgid=200)
    fake_process(tmp_path, 200, pgrp=200, tpgid=200, argv=())
    assert foreground_process(100, proc=tmp_path) is None


def test_a_garbled_stat_means_an_idle_pane(tmp_path: Path) -> None:
    (tmp_path / "100").mkdir()
    (tmp_path / "100" / "stat").write_text("100 (sh S 1\n")
    assert foreground_process(100, proc=tmp_path) is None
