"""The command a restored pane runs to resume its Claude Code session."""

from __future__ import annotations

from collections.abc import Sequence

from tmux_tools.claude_sessions import claude_command

SESSION = "00000000-0000-4000-8000-000000000001"
OLD = "00000000-0000-4000-8000-000000000002"


def plain(*args: str, config_dir: str | None = None) -> list[str]:
    argv: Sequence[str] = ("claude", *args)
    return claude_command(session_id=SESSION, argv=argv, profile=None, role=None, config_dir=config_dir)


def test_a_launcher_session_resumes_through_the_launcher_with_its_role() -> None:
    argv = ("claude", "--settings", "{}", "--add-dir=/home/you/notes", "--resume", OLD)
    command = claude_command(session_id=SESSION, argv=argv, profile="work", role="reviewer", config_dir="/x")
    assert command == ["claude-work", "--agent-role", "reviewer", "--resume", SESSION]


def test_a_launcher_session_without_a_role_leaves_the_role_to_the_launcher() -> None:
    command = claude_command(session_id=SESSION, argv=("claude",), profile="work", role=None, config_dir=None)
    assert command == ["claude-work", "--resume", SESSION]


def test_a_plain_session_keeps_its_arguments_and_gets_resume() -> None:
    assert plain("--model", "opus", "--permission-mode", "plan") == [
        "claude",
        "--model",
        "opus",
        "--permission-mode",
        "plan",
        "--resume",
        SESSION,
    ]


def test_continue_is_replaced() -> None:
    assert plain("-c", "--model", "opus") == ["claude", "--model", "opus", "--resume", SESSION]
    assert plain("--continue") == ["claude", "--resume", SESSION]


def test_a_resume_with_a_value_is_replaced_by_the_current_id() -> None:
    assert plain("-r", OLD, "--model", "opus") == ["claude", "--model", "opus", "--resume", SESSION]
    assert plain("--resume", OLD) == ["claude", "--resume", SESSION]
    assert plain(f"--resume={OLD}", "--verbose") == ["claude", "--verbose", "--resume", SESSION]


def test_a_bare_resume_takes_no_flag_with_it() -> None:
    assert plain("-r", "--verbose") == ["claude", "--verbose", "--resume", SESSION]
    assert plain("--model", "opus", "-r") == ["claude", "--model", "opus", "--resume", SESSION]


def test_session_id_and_fork_session_are_dropped() -> None:
    assert plain("--session-id", OLD, "--fork-session") == ["claude", "--resume", SESSION]
    assert plain(f"--session-id={OLD}") == ["claude", "--resume", SESSION]


def test_the_session_id_comes_from_the_caller_never_from_argv() -> None:
    # After a /clear the process still carries the id it was started with
    assert plain("--resume", OLD)[-1] == SESSION


def test_resume_goes_in_front_of_a_double_dash() -> None:
    assert plain("--verbose", "--", "-r") == ["claude", "--verbose", "--resume", SESSION, "--", "-r"]


def test_a_config_dir_is_set_again_in_front_of_a_plain_session() -> None:
    assert plain("-c", config_dir="/home/you/.claude-other") == [
        "env",
        "CLAUDE_CONFIG_DIR=/home/you/.claude-other",
        "claude",
        "--resume",
        SESSION,
    ]


def test_the_program_path_of_the_process_is_not_kept() -> None:
    argv = ("/home/you/.local/share/claude/versions/9.9.9", "--verbose")
    command = claude_command(session_id=SESSION, argv=argv, profile=None, role=None, config_dir=None)
    assert command == ["claude", "--verbose", "--resume", SESSION]
