"""``tmux-snapshot gc``: which snapshots are old enough to delete, and what happens when one cannot be."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tmux_tools import snapshot, tmux
from tmux_tools.commands import snapshot as command

NOW = datetime(2026, 1, 31, 12, 0, 0, tzinfo=UTC)
WEEK = timedelta(days=7)


def add(directory: Path, age: timedelta) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / snapshot.file_name(NOW - age)
    path.write_text("{}")
    return path


def days(directory: Path, *ages: int) -> list[Path]:
    return [add(directory, timedelta(days=age)) for age in ages]


def expired(directory: Path, min_count: int = 1, max_age: timedelta = WEEK) -> list[Path]:
    return snapshot.expired_snapshots(directory, min_count=min_count, max_age=max_age, now=NOW)


@pytest.fixture
def directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The snapshots directory of the test's own, not created yet, with a fixed clock and no tmux to talk to."""

    def no_tmux(*args: object, **kwargs: object) -> None:
        raise AssertionError("gc needs no tmux")

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(command, "_now", lambda: NOW)
    monkeypatch.setattr(tmux, "require_installed", no_tmux)
    monkeypatch.setattr(tmux, "server_running", no_tmux)
    monkeypatch.setattr(tmux, "set_socket_name", no_tmux)
    return snapshot.snapshots_dir()


def test_the_newest_ones_stay_however_old_they_are(tmp_path: Path) -> None:
    oldest, older, _, _ = days(tmp_path, 40, 30, 20, 10)
    assert expired(tmp_path, min_count=2) == [oldest, older]
    assert expired(tmp_path, min_count=4) == []
    assert expired(tmp_path, min_count=10**30) == []


def test_young_ones_stay_beyond_the_count(tmp_path: Path) -> None:
    old = days(tmp_path, 8, 3, 2, 1)[0]
    assert expired(tmp_path, min_count=1) == [old]


def test_a_snapshot_exactly_as_old_as_the_limit_stays(tmp_path: Path) -> None:
    add(tmp_path, timedelta(0))
    add(tmp_path, WEEK)
    over = add(tmp_path, WEEK + timedelta(seconds=1))
    assert expired(tmp_path) == [over]


def test_a_snapshot_from_the_future_stays_and_counts_as_the_newest(tmp_path: Path) -> None:
    _, old, older = days(tmp_path, -1, 10, 20)
    assert expired(tmp_path) == [older, old]


def test_the_modification_time_does_not_matter(tmp_path: Path) -> None:
    old, young, _ = days(tmp_path, 10, 2, 1)
    os.utime(old, (NOW.timestamp(), NOW.timestamp()))
    os.utime(young, (0, 0))
    assert expired(tmp_path) == [old]


def test_only_files_named_by_store_are_deleted_or_counted(directory: Path) -> None:
    old, kept = days(directory, 20, 10)
    others = [
        directory / name
        for name in (
            "notes.json",
            "2026011T030405Z.json",  # strptime reads this as the 1st of January
            "20260101T030405Z.json.bak",
            "20260101T030405Z.json\n",
            ".20260101T030405Z.json.x1y2z3",
            "20260101t030405z.json",
            "\uff12\uff10\uff12\uff160101T030405Z.json",
            "20269999T999999Z.json",
            "99999999T999999Z.json",
        )
    ]
    for path in others:
        path.write_text("{}")
    # One newer than every snapshot and one old enough to delete, so that counting either kind would show
    for name in ("20260123T000000Z.json", "20250101T000000Z.json"):
        others.append(directory / name)
        others[-1].symlink_to(kept)
    for name in ("20260122T000000Z.json", "20250102T000000Z.json"):
        others.append(directory / name)
        others[-1].mkdir()

    result = CliRunner().invoke(command.app, ["gc", "--min-count", "1", "--max-age", "7d"])
    assert result.exit_code == 0, result.output
    assert result.stdout == f"{old}\n"
    assert set(directory.iterdir()) == {kept, *others}


def test_deleted_paths_are_printed_one_per_line_oldest_first(directory: Path) -> None:
    older, old, kept = days(directory, 30, 20, 1)
    result = CliRunner().invoke(command.app, ["gc", "--min-count", "1", "--max-age", "12h"])
    assert result.exit_code == 0, result.output
    assert result.stdout == f"{older}\n{old}\n"
    assert result.stderr == ""
    assert list(directory.iterdir()) == [kept]


def test_a_long_path_is_not_wrapped(directory: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / ("a long name " * 15 + "end")))
    old, _ = days(snapshot.snapshots_dir(), 20, 10)
    result = CliRunner().invoke(command.app, ["gc", "--min-count", "1", "--max-age", "7d"])
    assert result.stdout == f"{old}\n"


def test_a_dry_run_prints_the_same_and_deletes_nothing(directory: Path) -> None:
    older, old, kept = days(directory, 30, 20, 10)
    result = CliRunner().invoke(command.app, ["gc", "--min-count", "1", "--max-age", "7d", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert result.stdout == f"{older}\n{old}\n"
    assert set(directory.iterdir()) == {older, old, kept}


def test_a_snapshot_that_cannot_be_deleted_does_not_stop_the_rest(
    directory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stuck, gone, old, kept = days(directory, 40, 30, 20, 10)
    unlink = Path.unlink

    def failing(path: Path, missing_ok: bool = False) -> None:
        if path == stuck:
            raise PermissionError(13, "Permission denied")
        unlink(path, missing_ok)
        if path == gone:
            raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(Path, "unlink", failing)
    result = CliRunner().invoke(command.app, ["gc", "--min-count", "1", "--max-age", "7d"])
    assert result.exit_code == 1
    assert result.stdout == f"{old}\n"
    assert result.stderr == f"Cannot delete {stuck}: Permission denied\n"
    assert set(directory.iterdir()) == {stuck, kept}


def test_a_missing_directory_is_nothing_to_delete(directory: Path) -> None:
    result = CliRunner().invoke(command.app, ["gc", "--min-count", "1", "--max-age", "7d"])
    assert (result.exit_code, result.output) == (0, "")
    assert not directory.exists()


def test_a_directory_that_cannot_be_read_is_an_error(directory: Path) -> None:
    directory.parent.mkdir(parents=True)
    directory.write_text("a file in its place")
    result = CliRunner().invoke(command.app, ["gc", "--min-count", "1", "--max-age", "7d"])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == f"Cannot read {directory}: Not a directory\n"


@pytest.mark.parametrize(
    "age",
    [
        *(
            "",
            "7",
            "d",
            "0d",
            "00h",
            "0m",
            "-7d",
            "+7d",
            "1.5d",
            "7 d",
            " 7d",
            "7d\n",
            "7D",
            "7w",
            "7s",
            "1d12h",
            "1_0d",
        ),
        *("\u0667d", "\uff17d", "\u00b2d"),
        pytest.param("9" * 12 + "d", id="more days than a timedelta holds"),
        pytest.param("9" * 5000 + "m", id="more digits than int reads"),
    ],
)
def test_an_age_that_is_refused_deletes_nothing(directory: Path, age: str) -> None:
    kept = days(directory, 30, 20)
    result = CliRunner().invoke(command.app, ["gc", "--min-count", "1", f"--max-age={age}"])
    assert result.exit_code == 2
    assert "--max-age" in result.stderr
    assert set(directory.iterdir()) == set(kept)


@pytest.mark.parametrize(
    "count", ["0", "-1", "x", "1.5", "", pytest.param("9" * 5000, id="more digits than int reads")]
)
def test_a_count_that_is_refused_deletes_nothing(directory: Path, count: str) -> None:
    kept = days(directory, 30, 20)
    result = CliRunner().invoke(command.app, ["gc", f"--min-count={count}", "--max-age", "7d"])
    assert result.exit_code == 2
    assert "--min-count" in result.stderr
    assert set(directory.iterdir()) == set(kept)


@pytest.mark.parametrize(
    ("age", "deleted"), [("7d", True), ("12h", True), ("90m", True), ("999999999d", False), ("9999999999m", False)]
)
def test_an_age_in_days_hours_or_minutes_is_accepted(directory: Path, age: str, deleted: bool) -> None:
    old, _ = days(directory, 700, 0)
    result = CliRunner().invoke(command.app, ["gc", "--min-count", "1", "--max-age", age])
    assert result.exit_code == 0, result.output
    assert old.exists() != deleted


@pytest.mark.parametrize(
    ("age", "parsed"), [("7d", WEEK), ("12h", timedelta(hours=12)), ("90m", timedelta(minutes=90))]
)
def test_the_letter_is_the_unit(age: str, parsed: timedelta) -> None:
    assert command._age(age) == parsed


@pytest.mark.parametrize(
    ("given", "missing"), [(["--min-count", "1"], "--max-age"), (["--max-age", "7d"], "--min-count")]
)
def test_both_limits_are_required(directory: Path, given: list[str], missing: str) -> None:
    kept = days(directory, 30, 20)
    result = CliRunner().invoke(command.app, ["gc", *given])
    assert result.exit_code == 2
    assert missing in result.stderr
    assert set(directory.iterdir()) == set(kept)
