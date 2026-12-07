"""The Claude Code sessions running on this machine, and the command that resumes one of them."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

# Flags that pick which conversation Claude Code opens. Restoring always resumes the session id
# the session has now, so whatever the original command line chose is replaced.
_DROPPED_FLAGS = frozenset({"-c", "--continue", "--fork-session"})
_DROPPED_WITH_VALUE = frozenset({"--session-id"})
_DROPPED_WITH_OPTIONAL_VALUE = frozenset({"-r", "--resume"})


@dataclass(frozen=True)
class ClaudeSession:
    """An interactive Claude Code session as the registry knows it.

    ``session_id`` is the id the session has now. It changes on ``/clear`` and on a ``/resume``
    from inside the session, while the process keeps the argv it was started with.
    ``role`` is the claude-code-auth-switch role that this process logged when it started.
    """

    pid: int
    session_id: str
    cwd: str | None
    role: str | None


def active_claude_sessions() -> dict[int, ClaudeSession]:
    """Every interactive Claude Code session running on this machine, by the pid of its process.

    Sessions started with ``-p``, the background ones and the daemons do not belong to a pane, and
    a session without an id has nothing to resume, so none of them are listed.

    Raises whatever cc-blackbox raises, which the caller is expected to survive.
    """
    from cc_blackbox import list_active_sessions

    sessions: dict[int, ClaudeSession] = {}
    for active in list_active_sessions():
        if active.kind != "interactive" or active.entrypoint != "cli" or not active.session_id:
            continue
        start = active.process_start()
        sessions[active.pid] = ClaudeSession(
            pid=active.pid,
            session_id=active.session_id,
            cwd=str(active.cwd) if active.cwd is not None else None,
            role=start.role if start is not None else None,
        )
    return sessions


def running_session_ids() -> set[str]:
    """The ids of every Claude Code session running on this machine, of any kind.

    Raises whatever cc-blackbox raises.
    """
    from cc_blackbox import list_active_sessions

    return {active.session_id for active in list_active_sessions() if active.session_id}


def claude_command(
    *,
    session_id: str,
    argv: Sequence[str],
    profile: str | None,
    role: str | None,
    config_dir: str | None,
) -> list[str]:
    """The command that resumes the session ``session_id``, given how its process was started.

    A session started through a claude-code-auth-switch launcher (``profile`` is the
    ``FP_CC_AUTH_SWITCH_PROFILE`` it ran with) goes back through the same launcher. The launcher
    adds its settings and model again on its own, so nothing of ``argv`` is carried over. Without
    a ``role`` the launcher applies the role it recorded for the session id.

    Any other session runs ``claude`` with its original arguments, minus the flags that chose a
    conversation, plus ``--resume`` with the current id. A ``CLAUDE_CONFIG_DIR`` it ran with is
    set again in front of it. This takes ``argv[0]`` to be the claude binary itself and keeps
    everything after it, so an install that runs as ``node .../cli.js`` carries the script path
    along as the first argument.
    """
    if profile:
        command = [f"claude-{profile}"]
        if role:
            command += ["--agent-role", role]
        return [*command, "--resume", session_id]

    command = ["env", f"CLAUDE_CONFIG_DIR={config_dir}"] if config_dir else []
    args = without_session_flags(argv[1:])
    # After a "--" every word is a positional argument, so the flag has to go in front of it
    end = args.index("--") if "--" in args else len(args)
    return [*command, "claude", *args[:end], "--resume", session_id, *args[end:]]


def without_session_flags(args: Sequence[str]) -> list[str]:
    """``args`` without ``-c``, ``--continue``, ``--fork-session``, ``--session-id`` and ``-r``/``--resume``.

    ``--session-id`` always takes a value. ``-r`` and ``--resume`` take one only when the next word
    does not look like a flag, the way Claude Code reads them. Everything after ``--`` is left alone.
    """
    kept: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1

        if arg == "--":
            kept += args[index - 1 :]
            break
        if arg in _DROPPED_FLAGS:
            continue
        if arg in _DROPPED_WITH_VALUE:
            index += 1
            continue
        if arg in _DROPPED_WITH_OPTIONAL_VALUE:
            if index < len(args) and not args[index].startswith("-"):
                index += 1
            continue
        name, equals, _ = arg.partition("=")
        if equals and name in _DROPPED_WITH_VALUE | _DROPPED_WITH_OPTIONAL_VALUE:
            continue
        kept.append(arg)
    return kept
