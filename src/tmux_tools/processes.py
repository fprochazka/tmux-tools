"""The program a tmux pane is running, read from ``/proc``."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROC = Path("/proc")

# The variables of a process that say how a Claude Code session was started. Nothing else of
# the environment is read, because the rest is none of a snapshot's business.
ENVIRON_KEYS = ("FP_CC_AUTH_SWITCH_PROFILE", "FP_CC_AUTH_SWITCH_ROLE", "CLAUDE_CONFIG_DIR")


@dataclass(frozen=True)
class Process:
    """A running program: its pid, its argv, its working directory and the variables of ``ENVIRON_KEYS`` it has."""

    pid: int
    argv: tuple[str, ...]
    cwd: str | None
    environ: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Stat:
    pgrp: int
    tpgid: int


def foreground_process(pane_pid: int, *, has_shell: bool = True, proc: Path = PROC) -> Process | None:
    """The program in the foreground of a pane, or ``None`` when the pane is an idle shell.

    The terminal of a pane knows its foreground process group, ``tpgid`` in the ``stat`` of any
    process on it. A shell waiting at its prompt is that group itself, and a job it runs gets a
    group of its own. The group's leader is the program reported: for ``a | b`` that is ``a``.

    A pane created with a command of its own (``has_shell`` false) has no shell to be idle in,
    so it always reports its program.

    Processes come and go while this reads, and one that is gone by the time it is read is the
    same as no program at all.
    """
    stat = _read_stat(proc, pane_pid)
    if stat is None:
        return None

    if stat.tpgid <= 0:
        # No terminal to ask, so the pane's own process is the best answer there is
        return _read_process(proc, pane_pid) if not has_shell else None
    if has_shell and stat.tpgid == stat.pgrp:
        return None
    return _read_process(proc, stat.tpgid)


def _read_stat(proc: Path, pid: int) -> _Stat | None:
    try:
        raw = (proc / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    # The command name in parentheses can hold spaces and parentheses of its own, so the fields
    # are counted from the last ")": state, ppid, pgrp, session, tty_nr, tpgid.
    _, paren, rest = raw.rpartition(")")
    fields = rest.split()
    if not paren or len(fields) < 6:
        return None
    try:
        return _Stat(pgrp=int(fields[2]), tpgid=int(fields[5]))
    except ValueError:
        return None


def _read_process(proc: Path, pid: int) -> Process | None:
    base = proc / str(pid)
    try:
        cmdline = (base / "cmdline").read_bytes()
    except OSError:
        return None

    # A kernel thread or a zombie has an empty command line, and neither is a program to restore
    if not cmdline.strip(b"\0"):
        return None
    # Each argument ends with a NUL. A program that rewrote its title may have dropped the last one.
    argv = tuple(os.fsdecode(arg) for arg in cmdline.removesuffix(b"\0").split(b"\0"))

    try:
        cwd: str | None = os.readlink(base / "cwd")
    except OSError:
        cwd = None

    return Process(pid=pid, argv=argv, cwd=cwd, environ=_read_environ(base))


def _read_environ(base: Path) -> dict[str, str]:
    try:
        raw = (base / "environ").read_bytes()
    except OSError:
        return {}

    environ: dict[str, str] = {}
    for entry in raw.split(b"\0"):
        key, equals, value = entry.partition(b"=")
        name = os.fsdecode(key)
        if equals and name in ENVIRON_KEYS:
            environ[name] = os.fsdecode(value)
    return environ
