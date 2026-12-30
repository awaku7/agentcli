"""The model learns when each user message was sent, without changing it."""

from __future__ import annotations

import copy
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from uagent.core import normalize_message_from_log
from uagent.llm_turn_context import _prepare_turn_context
from uagent.runtime.nested_instructions import message_chars
from uagent.runtime.provider_context import project_messages_for_provider
from uagent.runtime.session_store import SessionStore
from uagent.runtime.time_context import (
    GUIDANCE,
    TIME_KEY,
    last_user_message_is_remote,
    note_turn_ended,
    stamp_turn_message,
    stamp_user_time,
    time_text,
    with_time_guidance,
)

_NOW = datetime(2026, 12, 30, 0, 15, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setenv("UAGENT_TIME_CONTEXT", "1")


@pytest.fixture
def tokyo(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("the time zone of this process cannot be changed")
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _core(session_id="session-a", store=None):
    return SimpleNamespace(session_id=session_id, session_store=store)


def _stamped(core=None, content="hello", now=_NOW, **kwargs):
    message = {"role": "user", "content": content}
    return stamp_user_time(message, core or _core(), now=now, **kwargs)


def _sent(messages, **kwargs):
    return project_messages_for_provider(messages, provider="openai", **kwargs)


def test_line_shows_local_time_and_break(tokyo):
    core = _core()
    note_turn_ended(core, now=(_NOW - timedelta(hours=14, minutes=32)).timestamp())
    assert time_text(_stamped(core)) == (
        "[time] 2026-12-30 09:15 +09:00 (Wed); 14h 32m since the previous turn ended"
    )


def test_remote_message_does_not_disclose_the_time_zone(tokyo):
    message = _stamped(remote=True)
    assert time_text(message) == "[time] 2026-12-30 00:15 UTC (Wed)"
    assert "9" not in str(message[TIME_KEY]["offset_min"])
    assert "+09" not in str(message)


def test_turn_of_another_identity_is_recorded_in_utc(tokyo, monkeypatch):
    monkeypatch.setattr(
        "uagent.runtime.identity_context.current_turn_is_local", lambda: False
    )
    assert time_text(_stamped()) == "[time] 2026-12-30 00:15 UTC (Wed)"


def test_auto_pilot_follow_up_of_a_remote_turn_stays_in_utc(tokyo):
    answer = {"role": "assistant", "content": "working"}
    assert last_user_message_is_remote([_stamped(remote=True), answer])
    assert not last_user_message_is_remote([_stamped(remote=True), _stamped(), answer])
    assert not last_user_message_is_remote([answer])

    messages = [_stamped(remote=True), answer, {"role": "user", "content": "go on"}]
    stamp_turn_message(messages, _core())
    assert " UTC " in time_text(messages[-1])


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [
        (299, ""),
        (300, "5m"),
        (3600, "1h 0m"),
        (3 * 86400 + 2 * 3600, "3d 2h"),
        (-60, ""),
    ],
)
def test_break_is_shown_from_five_minutes(seconds, shown):
    core = _core()
    note_turn_ended(core, now=_NOW.timestamp() - seconds)
    text = time_text(_stamped(core))
    assert text.partition("; ")[2] == (
        f"{shown} since the previous turn ended" if shown else ""
    )


def test_first_turn_has_no_break():
    assert _stamped()[TIME_KEY]["gap_sec"] is None


def test_content_stays_what_the_user_wrote():
    message = _stamped(content="hello")
    history = [{"role": "system", "content": "rules"}, message]
    before = copy.deepcopy(history)
    system, user = _sent(history)
    assert history == before
    assert user["content"] == f"{time_text(message)}\nhello"
    assert TIME_KEY not in user
    assert system["content"] == f"rules\n\n{GUIDANCE}"
    assert message_chars(message) == len("hello") + len(time_text(message))


def test_earlier_messages_are_sent_unchanged_later():
    core = _core()
    first = _stamped(core)
    history = [{"role": "system", "content": "rules"}, first]
    sent_first = _sent(history)
    note_turn_ended(core, now=_NOW.timestamp() + 60)
    later = _stamped(core, "again", now=_NOW + timedelta(hours=5))
    history += [{"role": "assistant", "content": "hi"}, later]
    assert _sent(history)[: len(sent_first)] == sent_first
    # Projecting a request copy once more adds nothing.
    assert _sent(_sent(history)) == _sent(history)


def test_cache_made_from_the_history_has_the_same_system_prompt(monkeypatch):
    history = [{"role": "system", "content": "rules"}, _stamped()]
    before = copy.deepcopy(history)
    assert with_time_guidance(history)[0] == _sent(history)[0]
    assert history == before
    monkeypatch.setenv("UAGENT_TIME_CONTEXT", "0")
    assert with_time_guidance(history) is history


@pytest.mark.parametrize("provider", ["openai", "claude", "gemini", "deepseek"])
def test_request_prefix_never_changes(provider):
    core, now, previous = _core(), _NOW, []
    history = [{"role": "system", "content": "rules"}]
    for turn in range(10):
        history.append(_stamped(core, f"question {turn}", now=now))
        sent = project_messages_for_provider(history, provider=provider)
        assert sent[: len(previous)] == previous
        previous = sent
        history.append({"role": "assistant", "content": f"answer {turn}"})
        note_turn_ended(core, now=now.timestamp() + 30)
        now += timedelta(minutes=1 + 37 * turn)


def test_message_with_an_image_gets_a_text_part():
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}
    message = _stamped(content=[image])
    sent = _sent([message])[0]["content"]
    assert sent == [{"type": "text", "text": time_text(message)}, image]


def test_off_means_the_same_request_as_before(monkeypatch):
    message = _stamped()
    plain = {"role": "user", "content": "hello"}
    system = {"role": "system", "content": "rules"}
    monkeypatch.setenv("UAGENT_TIME_CONTEXT", "0")
    assert _sent([system, message]) == [system, plain]
    assert message_chars(message) == len("hello")
    core = _core()
    note_turn_ended(core)
    assert not hasattr(core, "_turn_ends")
    assert stamp_user_time(dict(plain), core) == plain
    monkeypatch.delenv("UAGENT_TIME_CONTEXT")
    assert stamp_user_time(dict(plain), core) == plain


def test_time_and_break_survive_a_restart_and_a_rewrite(tmp_path):
    with SessionStore(tmp_path / "s.sqlite3") as store:
        first, other = (
            store.create_session(project="p", entry_point="cli").session_id
            for _ in range(2)
        )
        message = _stamped(_core(first, store))
        store.append_message(first, "user", "hello", payload=message)
        note_turn_ended(_core(first, store), now=_NOW.timestamp())
        store.replace_messages(first, store.list_messages(first))

    with SessionStore(tmp_path / "s.sqlite3") as store:
        assert store.list_messages(first)[0][TIME_KEY] == message[TIME_KEY]
        later = _NOW + timedelta(hours=2)
        assert _stamped(_core(first, store), now=later)[TIME_KEY]["gap_sec"] == 7200
        # Another conversation, such as another Web room, has its own clock.
        assert _stamped(_core(other, store), now=later)[TIME_KEY]["gap_sec"] is None
        store.delete_session(first)
        assert store.turn_ended_at(first) is None


def test_jsonl_history_keeps_the_time():
    message = _stamped()
    assert normalize_message_from_log(message)[TIME_KEY] == message[TIME_KEY]


def test_missing_stamp_is_added_when_the_turn_starts():
    core = _core()
    messages = [{"role": "user", "content": "hello"}]
    stamp_turn_message(messages, core)
    first = dict(messages[0][TIME_KEY])
    stamp_turn_message(messages, core)
    assert messages[0][TIME_KEY] == first

    for tail in (
        {"role": "assistant", "content": "hi"},
        {"role": "user", "content": "note", "_uagent_internal": True},
    ):
        messages = [{"role": "user", "content": "hello"}, tail]
        stamp_turn_message(messages, core)
        assert not any(TIME_KEY in message for message in messages)


def test_turn_preparation_stamps_the_message():
    messages = [{"role": "user", "content": "hello"}]
    _prepare_turn_context(messages, _core())
    assert TIME_KEY in messages[0]


def test_broken_record_is_ignored():
    for record in ({}, {"at": "nonsense"}, "text", {"at": 5}):
        assert time_text({"role": "user", TIME_KEY: record}) == ""
