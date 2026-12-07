"""Restoring one session: the order of the tmux calls, and the checks that come before any of them."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from tmux_tools import restore, tmux
from tmux_tools.restore import Restored, Typed, pane_command, preflight
from tmux_tools.snapshot import ClaudeSnapshot, PaneSnapshot, ProcessSnapshot, SessionSnapshot, WindowSnapshot

SESSION = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"


@dataclass
class FakeTmux:
    """A tmux that records what it was asked to do, and hands out pane ids the way tmux does."""

    base_index: int = 0
    calls: list[tuple[object, ...]] = field(default_factory=list)
    panes: int = 0
    failing_layouts: set[str] = field(default_factory=set)

    def pane(self) -> str:
        self.panes += 1
        return f"%{self.panes + 40}"

    def create_session(
        self, name: str, *, cwd: str, width: int, height: int, window_name: str | None
    ) -> tuple[int, str]:
        pane = self.pane()
        self.calls.append(("new-session", name, cwd, width, height, window_name, pane))
        return self.base_index, pane

    def create_window(self, session: str, index: int, *, cwd: str, window_name: str | None) -> str:
        pane = self.pane()
        self.calls.append(("new-window", session, index, cwd, window_name, pane))
        return pane

    def split_pane(self, target: str, *, cwd: str) -> str:
        pane = self.pane()
        self.calls.append(("split", target, cwd, pane))
        return pane

    def select_layout(self, target: str, layout: str) -> None:
        self.calls.append(("layout", target, layout))
        if layout in self.failing_layouts:
            raise tmux.TmuxFailed("tmux select-layout: invalid layout")


@pytest.fixture
def fake_tmux(monkeypatch: pytest.MonkeyPatch) -> FakeTmux:
    fake = FakeTmux()
    monkeypatch.setattr(tmux, "create_session", fake.create_session)
    monkeypatch.setattr(tmux, "create_window", fake.create_window)
    monkeypatch.setattr(tmux, "split_pane", fake.split_pane)
    monkeypatch.setattr(tmux, "select_layout", fake.select_layout)
    monkeypatch.setattr(tmux, "move_window", lambda s, a, b: fake.calls.append(("move", s, a, b)))
    monkeypatch.setattr(tmux, "type_keys", lambda p, text: fake.calls.append(("type", p, text)))
    monkeypatch.setattr(tmux, "press_enter", lambda p: fake.calls.append(("enter", p)))
    monkeypatch.setattr(tmux, "select_pane", lambda p: fake.calls.append(("select-pane", p)))
    monkeypatch.setattr(tmux, "zoom_pane", lambda p: fake.calls.append(("zoom", p)))
    monkeypatch.setattr(tmux, "select_window", lambda s, i: fake.calls.append(("select-window", s, i)))
    return fake


def claude_of(
    session_id: str = SESSION, *, profile: str | None = "work", cwd: str | None = "/home/you/a/sub"
) -> ClaudeSnapshot:
    return ClaudeSnapshot(
        session_id=session_id, cwd=cwd, profile=profile, role="reviewer", config_dir=None, argv=("claude",)
    )


def window(
    index: int,
    *panes: PaneSnapshot,
    name: str = "zsh",
    automatic_rename: bool = True,
    layout: str = "layout",
    zoomed: bool = False,
    active: bool = False,
    last: bool = False,
) -> WindowSnapshot:
    return WindowSnapshot(index, name, automatic_rename, layout, zoomed, active, last, 120, 40, panes)


def pane(
    index: int,
    cwd: str = "/home/you/a",
    *,
    active: bool = False,
    process: ProcessSnapshot | None = None,
    claude: ClaudeSnapshot | None = None,
) -> PaneSnapshot:
    return PaneSnapshot(index=index, cwd=cwd, active=active, process=process, claude=claude)


def test_windows_go_to_their_stored_indices_even_when_the_first_one_is_not_zero(fake_tmux: FakeTmux) -> None:
    fake_tmux.base_index = 1
    windows = (window(3, pane(0, active=True), active=True), window(7, pane(0, "/home/you/b")))
    session = SessionSnapshot("alpha", windows)
    restore.build(session)
    assert fake_tmux.calls[:3] == [
        ("new-session", "alpha", "/home/you/a", 120, 40, None, "%41"),
        ("move", "alpha", 1, 3),
        ("new-window", "alpha", 7, "/home/you/b", None, "%42"),
    ]


def test_a_window_already_at_its_index_is_not_moved(fake_tmux: FakeTmux) -> None:
    restore.build(SessionSnapshot("alpha", (window(0, pane(0)),)))
    assert not [call for call in fake_tmux.calls if call[0] == "move"]


def test_only_a_window_with_automatic_rename_off_gets_its_name(fake_tmux: FakeTmux) -> None:
    session = SessionSnapshot(
        "alpha",
        (
            window(0, pane(0), name="zsh", automatic_rename=True),
            window(1, pane(0), name="build\tlogs", automatic_rename=False),
        ),
    )
    restore.build(session)
    assert fake_tmux.calls[0][5] is None
    assert fake_tmux.calls[1] == ("new-window", "alpha", 1, "/home/you/a", "build\tlogs", "%42")


def test_panes_are_split_from_the_pane_tmux_returned_last_and_then_laid_out(fake_tmux: FakeTmux) -> None:
    session = SessionSnapshot(
        "alpha", (window(0, pane(0), pane(1, "/home/you/b"), pane(2, "/home/you/c"), layout="stored"),)
    )
    restored = restore.build(session)
    assert fake_tmux.calls[1:6] == [
        ("split", "%41", "/home/you/b", "%42"),
        ("layout", "%41", "tiled"),
        ("split", "%42", "/home/you/c", "%43"),
        ("layout", "%41", "tiled"),
        ("layout", "%41", "stored"),
    ]
    assert restored == Restored(windows=1, panes=3, claude_started=0, programs_typed=0)


def test_a_single_pane_window_gets_no_layout(fake_tmux: FakeTmux) -> None:
    restore.build(SessionSnapshot("alpha", (window(0, pane(0)),)))
    assert not [call for call in fake_tmux.calls if call[0] == "layout"]


def test_a_layout_that_does_not_fit_is_reported_and_the_rest_carries_on(fake_tmux: FakeTmux) -> None:
    fake_tmux.failing_layouts.add("broken")
    session = SessionSnapshot("alpha", (window(0, pane(0), pane(1), layout="broken", active=True),))
    restored = restore.build(session)
    assert restored.layouts_failed == ("window alpha:0: tmux select-layout: invalid layout",)
    assert ("select-window", "alpha", 0) in fake_tmux.calls


def test_claude_is_typed_and_run_and_other_programs_only_typed(fake_tmux: FakeTmux) -> None:
    session = SessionSnapshot(
        "alpha",
        (
            window(
                0,
                pane(0, claude=claude_of()),
                pane(1, process=ProcessSnapshot(argv=("tail", "-f", "a log"), cwd="/home/you/a")),
                pane(2),
            ),
        ),
    )
    restored = restore.build(session)
    typed = [call for call in fake_tmux.calls if call[0] in ("type", "enter")]
    assert typed == [
        ("type", "%41", f"claude-work --agent-role reviewer --resume {SESSION}"),
        ("enter", "%41"),
        ("type", "%42", "tail -f 'a log'"),
    ]
    assert (restored.claude_started, restored.programs_typed) == (1, 1)
    # The Claude pane starts where the session is, not where the pane was
    assert fake_tmux.calls[0][2] == "/home/you/a/sub"


def test_zoom_active_pane_and_windows_come_last_in_that_order(fake_tmux: FakeTmux) -> None:
    session = SessionSnapshot(
        "alpha",
        (
            window(1, pane(0), pane(1, active=True), zoomed=True, last=True),
            window(2, pane(0, active=True), active=True),
        ),
    )
    restore.build(session)
    # %41 and %42 are the first panes of the two windows, %43 the one split off the first window
    assert fake_tmux.calls[-5:] == [
        ("select-pane", "%43"),
        ("zoom", "%43"),
        ("select-pane", "%42"),
        ("select-window", "alpha", 1),
        ("select-window", "alpha", 2),
    ]


def test_a_plain_claude_keeps_its_arguments() -> None:
    plain = ClaudeSnapshot(SESSION, "/home/you/a", None, None, "/home/you/.cc", ("claude", "-c", "--model", "opus"))
    assert pane_command(pane(0, claude=plain)) == Typed(
        f"env CLAUDE_CONFIG_DIR=/home/you/.cc claude --model opus --resume {SESSION}", run=True
    )


def test_an_idle_pane_gets_nothing_typed() -> None:
    assert pane_command(pane(0)) is None


SAMPLE = SessionSnapshot(
    "alpha",
    (
        window(0, pane(0, claude=claude_of(SESSION)), pane(1, "/home/you/gone")),
        window(1, pane(0, claude=claude_of(OTHER, profile=None, cwd="/home/you/b"))),
    ),
)


def checks(**overrides: object) -> list[str]:
    kwargs: dict[str, object] = {
        "session_exists": lambda name: False,
        "running_session_ids": lambda: set(),
        "which": lambda program: f"/usr/bin/{program}",
        "is_dir": lambda path: True,
    }
    kwargs.update(overrides)
    return preflight(SAMPLE, **kwargs)  # type: ignore[arg-type]


def test_nothing_in_the_way_is_no_problem() -> None:
    assert checks() == []


def test_a_taken_session_name_is_a_problem() -> None:
    assert checks(session_exists=lambda name: name == "alpha") == [
        "A session named 'alpha' already exists on the tmux server."
    ]


def test_a_running_claude_session_is_a_problem() -> None:
    assert checks(running_session_ids=lambda: {OTHER}) == [
        f"Claude Code session {OTHER} of pane alpha:1.0 is running right now."
    ]


def test_running_sessions_that_cannot_be_read_are_a_problem() -> None:
    def broken() -> set[str]:
        raise OSError("no registry")

    assert checks(running_session_ids=broken) == [
        "Cannot read the running Claude Code sessions to check for duplicates: no registry"
    ]


def test_a_gone_directory_is_a_problem() -> None:
    assert checks(is_dir=lambda path: path != "/home/you/gone") == [
        "The directory of pane alpha:0.1 is gone: /home/you/gone"
    ]


def test_a_missing_launcher_is_a_problem() -> None:
    assert checks(which=lambda program: None if program == "claude-work" else "/usr/bin/claude") == [
        "claude-work is not on PATH. It starts Claude Code in pane alpha:0.0."
    ]


def test_every_problem_is_listed_at_once() -> None:
    problems = checks(
        session_exists=lambda name: True,
        running_session_ids=lambda: {SESSION, OTHER},
        which=lambda program: None,
        is_dir=lambda path: False,
    )
    assert len(problems) == 1 + 2 + 3 + 2


def test_a_session_without_claude_does_not_read_the_running_sessions() -> None:
    def unreachable() -> set[str]:
        raise AssertionError("read without a reason")

    session = SessionSnapshot("alpha", (window(0, pane(0)),))
    problems = preflight(
        session, session_exists=lambda name: False, running_session_ids=unreachable, is_dir=lambda path: True
    )
    assert problems == []


def test_shell_join_quotes_what_sh_would_split_or_expand() -> None:
    assert restore.shell_join(["tail", "-f", "a log", "it's"]) == "tail -f 'a log' 'it'\"'\"'s'"


def test_shell_join_quotes_words_zsh_or_bash_would_expand_at_their_start() -> None:
    assert restore.shell_join(["tmux", "attach", "-t", "=notes"]) == "tmux attach -t '=notes'"
    assert restore.shell_join(["ls", "~you", "%1", "a=b"]) == "ls '~you' '%1' a=b"


def test_a_typed_program_with_such_a_word_is_quoted() -> None:
    typed = pane_command(pane(0, process=ProcessSnapshot(argv=("printf", "=%s", "x"), cwd="/home/you")))
    assert typed == Typed("printf '=%s' x", run=False)


def test_preflight_uses_the_checks_as_they_are_when_it_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tmux, "session_exists", lambda name: True)
    monkeypatch.setattr("shutil.which", lambda program: "/usr/bin/claude")
    monkeypatch.setattr("os.path.isdir", lambda path: True)
    problems = preflight(SAMPLE, running_session_ids=lambda: set())
    assert problems == ["A session named 'alpha' already exists on the tmux server."]


def test_typed_text_cannot_be_read_as_an_option(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[list[str]] = []

    def change(args: list[str]) -> str:
        sent.append(args)
        return ""

    monkeypatch.setattr(tmux, "_change", change)
    tmux.type_keys("%1", "-bash")
    assert sent == [["send-keys", "-t", "%1", "-l", "--", "-bash"]]
