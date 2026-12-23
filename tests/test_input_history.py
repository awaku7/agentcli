from __future__ import annotations

import pytest

from uagent.scheckgui_impl.output_scroll import ScrollFollower
from uagent.utils.input_history import (
    append_input_history,
    load_input_history,
    parse_input_history,
)
from uagent.web_impl import helpers


def test_multiline_entries_survive_a_round_trip(tmp_path) -> None:
    path = tmp_path / "state" / "history"
    entries = ["first", "line 1\n\n  indented\n# not a header\n+plus", "last"]
    for entry in entries:
        append_input_history(entry, path)
    append_input_history("last", path)  # repeating the last entry adds nothing
    append_input_history("  \n ", path)

    assert load_input_history(path) == entries


def test_format_matches_prompt_toolkit(tmp_path) -> None:
    history = pytest.importorskip("prompt_toolkit.history")
    path = tmp_path / "history"
    cli = history.FileHistory(str(path))
    cli.store_string("from\ncli")
    append_input_history("from\ngui", path)

    assert load_input_history(path) == ["from\ncli", "from\ngui"]
    assert list(cli.load_history_strings()) == ["from\ngui", "from\ncli"]


def test_entries_of_older_versions_stay_separate() -> None:
    text = "+old one\n+old two\n\n# 2026-12-23\n+new\n+entry\n"
    assert parse_input_history(text) == ["old one", "old two", "new\nentry"]
    assert parse_input_history(text.replace("\n", "\r\n"))[-1] == "new\nentry"


def test_missing_file_is_empty(tmp_path) -> None:
    assert load_input_history(tmp_path / "none") == []


def test_web_history_uses_the_shared_format(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("UAGENT_HISTORY_FILE", str(tmp_path / "history"))
    for text in ("a\nb", "c", "a\nb"):
        helpers._save_input_history(text)
    assert helpers._load_input_history() == ["a\nb", "c"]


def test_scrolling_up_stops_following_and_the_bottom_resumes_it() -> None:
    follower = ScrollFollower(margin=10)
    follower.on_value_changed(100, 100)
    assert follower.following
    follower.on_value_changed(60, 100)
    assert not follower.following
    follower.on_value_changed(70, 500)
    assert not follower.following
    follower.on_value_changed(495, 500)
    assert follower.following


def test_a_receding_bottom_is_not_a_reader_scrolling_up() -> None:
    follower = ScrollFollower(margin=10)
    follower.on_value_changed(100, 100)
    follower.on_value_changed(110, 900)  # text grew before the view caught up
    assert follower.following
