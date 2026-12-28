"""Session keywords and topic relevance without an LLM, in every language."""

from __future__ import annotations

import importlib.util
import json
import queue
import time
from types import SimpleNamespace

import pytest

from uagent.runtime import text_terms
from uagent.runtime.session_store import SessionStore
from uagent.runtime.session_store_keywords import session_title


@pytest.fixture()
def store(tmp_path, monkeypatch) -> SessionStore:
    monkeypatch.setattr(SessionStore, "_kick_terms_backfill", lambda self: None)
    return SessionStore(tmp_path / "sessions.sqlite3")


def _session(store: SessionStore, *messages: str, **kwargs) -> str:
    kwargs.setdefault("entry_point", "cli")
    session = store.create_session(project="demo", **kwargs)
    for index, text in enumerate(messages):
        store.append_message(
            session.session_id, "assistant" if index % 2 else "user", text
        )
    return session.session_id


def _keywords(store: SessionStore) -> dict[str, str]:
    return {row["session_id"]: row["keywords"] for row in store.list_sessions()}


_LANGUAGES = {
    "en": ("Please fix the {} in the server and test the server", "scheduler"),
    "de": ("Bitte korrigiere die {} auf dem Server und teste den Server", "übersicht"),
    "ru": ("Пожалуйста исправь {} на сервере и проверь сервер", "расписание"),
    "ar": ("من فضلك أصلح {} على الخادم واختبر الخادم", "الجدولة"),
    "he": ("בבקשה תקן את {} בשרת ובדוק את השרת", "התזמון"),
    "hi": ("कृपया सर्वर पर {} ठीक करें और सर्वर जांचें", "हिन्दी"),
    "fa": ("لطفا {} را روی سرور درست کن و سرور را آزمایش کن", "زمان‌بندی"),
    "vi": ("Hãy sửa {} trên máy chủ và kiểm tra máy chủ", "nguyễn"),
}


@pytest.mark.parametrize("language", _LANGUAGES)
def test_words_common_to_all_sessions_are_not_keywords(store, language) -> None:
    """No stop-word list: only the word the other sessions lack remains."""
    sentence, topic = _LANGUAGES[language]
    target = _session(store, sentence.format(topic))
    for word in ("alpha", "bravo", "charlie", "delta", "echo"):
        _session(store, sentence.format(word))
    store.refresh_session_keywords()
    assert _keywords(store)[target] == topic


def test_words_keep_combining_marks_and_leave_out_code_and_paths() -> None:
    assert text_terms.spaced_words("हिन्दी भाषा") == ["हिन्दी", "भाषा"]
    text = (
        "Use sub-agent v1.2 at /tmp/secret/x or https://example.com ```let abc = 1```"
    )
    assert text_terms.spaced_words(text) == ["use", "sub-agent"]
    # A text that needs an analyzer still gives its Latin words.
    assert text_terms.spaced_words("SQLiteで終了を早くする") == ["sqlite"]


def test_verbs_and_kana_words_do_not_label_a_session() -> None:
    terms = ["終了", "決める", "する", "こと", "サーバー", "종료", "결정하다", "启动"]
    kept = list(filter(text_terms.is_topic_noun, terms))
    assert kept == ["終了", "サーバー", "종료", "启动"]


def test_few_sessions_have_no_keywords(store) -> None:
    session = _session(store, "Fix the scheduler")
    _session(store, "Fix the banner")
    store.refresh_session_keywords()
    assert _keywords(store)[session] == ""


def _others(store: SessionStore) -> None:
    for word in ("alpha", "bravo", "charlie", "delta", "echo"):
        _session(store, f"Look at {word}")


def test_new_messages_are_added_and_a_rewrite_is_counted_again(store) -> None:
    session = _session(store, "Look at sqlite")
    _others(store)
    assert store.refresh_session_keywords() == 6
    assert store.refresh_session_keywords() == 0

    store.append_message(session, "user", "Look at latency")
    assert store.refresh_session_keywords() == 1
    assert set(_keywords(store)[session].split(", ")) == {"sqlite", "latency"}

    store.replace_messages(session, [{"role": "user", "content": "Look at timers"}])
    store.refresh_session_keywords()
    assert _keywords(store)[session] == "timers"


def test_work_is_bounded_and_continues_with_the_next_pass(store) -> None:
    session = _session(store, *["Look at sqlite"] * 5)
    _others(store)
    passes = []
    while read := store.refresh_session_keywords(max_messages=3):
        passes.append(read)
    assert max(passes) == 3 and sum(passes) == 10
    assert _keywords(store)[session] == "sqlite"


def test_labels_follow_a_deleted_session(store) -> None:
    session = _session(store, "Look at sqlite")
    others = [_session(store, f"Look at {word}") for word in "abc bcd cde def".split()]
    store.refresh_session_keywords()
    assert _keywords(store)[session] == "sqlite"
    store.delete_session(others[0])
    store.refresh_session_keywords()
    # Four sessions are too few to tell what is characteristic.
    assert _keywords(store)[session] == ""


def test_a_new_topic_gathers_weight_in_a_long_session(store) -> None:
    words = " ".join(f"w{chr(97 + i // 26)}{chr(97 + i % 26)}x" for i in range(676))
    session = _session(store, *[words] * 5)
    _others(store)
    store.refresh_session_keywords()
    for _index in range(10):
        store.append_message(session, "user", "scheduler")
        store.append_message(session, "assistant", "ok")
        store.refresh_session_keywords()
    assert "scheduler" in _keywords(store)[session]


def test_message_during_the_interval_is_not_left_out(store, monkeypatch) -> None:
    from uagent.runtime import session_store_keywords as module

    # conftest turns the thread off for all other tests.
    monkeypatch.setattr(
        SessionStore,
        "kick_keyword_refresh",
        module._SessionKeywordsMixin.kick_keyword_refresh,
    )
    monkeypatch.setattr(module, "_REFRESH_INTERVAL_SECONDS", 0.3)
    session = _session(store, "Look at sqlite")
    _others(store)
    store.kick_keyword_refresh()
    deadline = time.monotonic() + 5
    while not _keywords(store)[session] and time.monotonic() < deadline:
        time.sleep(0.02)
    store.append_message(session, "user", "Look at latency")
    store.kick_keyword_refresh()
    while "latency" not in _keywords(store)[session] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert "latency" in _keywords(store)[session]
    while store._keywords_active and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not store._keywords_active


def test_a_backlog_beyond_the_time_budget_stays_scheduled(store, monkeypatch) -> None:
    from uagent.runtime import session_store_keywords as module

    _others(store)
    monkeypatch.setattr(module, "_REFRESH_BUDGET_SECONDS", 0)
    store._run_keyword_refresh()
    assert store._keywords_pending
    store._keywords_pending = False
    store._run_keyword_refresh()
    assert not store._keywords_pending


def test_sub_agents_and_deleted_sessions_leave_no_keywords(store) -> None:
    child = _session(store, "Look at sqlite", entry_point="sub-agent")
    session = _session(store, "Look at timers")
    _others(store)
    store.refresh_session_keywords()
    assert _keywords(store)[child] is None
    store.delete_session(session)
    rows = store._execute("SELECT session_id FROM session_keywords").fetchall()
    assert session not in {row["session_id"] for row in rows}


@pytest.fixture()
def analyzer(monkeypatch):
    """A Japanese analyzer that is missing until ``installed`` is set."""
    state = SimpleNamespace(installed=False)
    words = ["終了", "起動", "する"]

    def index_terms(text):
        if text_terms.detect_script(text) is None:
            return []
        if not state.installed:
            return None
        return [word for word in words if word in text]

    monkeypatch.setattr(text_terms, "index_terms", index_terms)
    monkeypatch.setattr(text_terms, "query_terms", lambda text: index_terms(text) or [])
    monkeypatch.setattr(text_terms, "analyzer_ready", lambda script: state.installed)
    return state


def test_analyzer_is_installed_when_needed_and_old_messages_follow(
    store, analyzer, monkeypatch
) -> None:
    asked = []

    def install(script):
        asked.append(script)
        analyzer.installed = True
        return True

    monkeypatch.setattr(text_terms, "install_analyzer", install)
    _others(store)
    store._run_keyword_refresh()
    assert asked == []  # No conversation needs one.

    session = _session(store, "終了を早くする")
    for _index in range(3):
        _session(store, "起動する")
    store._run_keyword_refresh()
    assert asked == ["ja"]
    assert "終了" in _keywords(store)[session]


@pytest.mark.parametrize("policy", ["prompt", "off"])
def test_background_install_respects_the_policy(monkeypatch, policy) -> None:
    monkeypatch.setenv("UAGENT_AUTO_INSTALL", policy)
    monkeypatch.setattr(text_terms, "analyzer_ready", lambda script: False)
    monkeypatch.setattr(text_terms, "_install_tried", set())
    from uagent import _pip_auto

    monkeypatch.setattr(
        _pip_auto, "_run_captured", lambda *a, **k: pytest.fail("ran pip")
    )
    assert text_terms.install_analyzer("ja") is False


def test_background_install_runs_once_for_each_language(monkeypatch) -> None:
    from uagent.tools import _catalog

    monkeypatch.delenv("UAGENT_AUTO_INSTALL", raising=False)
    monkeypatch.setattr(text_terms, "analyzer_ready", lambda script: False)
    monkeypatch.setattr(text_terms, "_install_tried", set())
    calls: list[str] = []
    for name in ("janome", "jieba", "kiwi", "thai_nlp"):
        monkeypatch.setattr(
            _catalog, f"_ensure_{name}", lambda name=name: calls.append(name) or False
        )
    for script in ("ja", "zh", "ko", "th", "ja"):
        assert text_terms.install_analyzer(script) is False
    assert calls == ["janome", "jieba", "kiwi", "thai_nlp"]


@pytest.mark.parametrize(
    ("module", "text", "word"),
    [
        ("janome", "終了処理を早くしたい", "終了"),
        ("jieba", "请优化程序的启动速度", "启动"),
        ("kiwipiepy", "프로그램 종료를 빠르게 하고 싶다", "종료"),
        ("pythainlp", "ต้องการปิดโปรแกรมให้เร็วขึ้น", "โปรแกรม"),
    ],
)
def test_real_analyzers_find_the_topic(store, module, text, word) -> None:
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} is not installed")
    session = _session(store, text)
    _others(store)
    store.refresh_session_keywords()
    assert word in _keywords(store)[session]


def test_title_prefers_the_summary_and_fits() -> None:
    row = {"summary": None, "keywords": "sqlite, peer", "first_message": "a\n b " * 90}
    title = session_title(row, limit=60)
    assert len(title) <= 60 and title.endswith("… | sqlite, peer")
    assert session_title({**row, "summary": "Done."}) == "Done."
    assert session_title({"first_message": "Hi"}) == "Hi"
    assert session_title({}) == ""


def test_rank_puts_the_session_about_the_topic_first(store) -> None:
    about = _session(store, "The exit is slow", "The exit waits for a summary")
    mention = _session(store, "Add a banner", *["Colors and text"] * 8, "exit it")
    _others(store)
    scores = store.rank_sessions("slow exit")
    assert set(scores) == {about, mention}
    assert scores[about] > scores[mention]
    assert store.rank_sessions("100%") == {}
    assert store.rank_sessions("slow exit", project="other") == {}


def test_rank_uses_base_forms(store, analyzer) -> None:
    analyzer.installed = True
    session = _session(store, "終了を早くする")
    _session(store, "起動する")
    assert list(store.rank_sessions("終了")) == [session]


def _resume(monkeypatch, store, active, **args) -> dict:
    from uagent.tools import session_resume_tool

    events: queue.Queue = queue.Queue()
    monkeypatch.setattr(
        session_resume_tool,
        "get_callbacks",
        lambda: SimpleNamespace(
            session_store=store, session_id=active, event_queue=events
        ),
    )
    return json.loads(session_resume_tool.run_tool(args))["d"]


def test_resume_offers_the_most_relevant_session_first(store, monkeypatch) -> None:
    about = _session(store, "Why is exit slow?", "The exit waits")
    other = _session(store, "Is exit fine?", *["Colors and text"] * 3)
    active = _session(store, "Continue the exit work", "exit", "exit")
    result = _resume(monkeypatch, store, active, day_offset=0, topic="exit")
    offered = [item["session_id"] for item in result["candidates"]]
    assert offered == [about, other]
    assert "keywords" in result["candidates"][0]


def test_resume_latest_takes_the_newest_session_on_the_topic(
    store, monkeypatch
) -> None:
    about = _session(store, "Why is the exit so slow?", "The slow exit waits")
    _session(store, "A slow banner")
    active = _session(store, "Hello")
    _others(store)
    result = _resume(monkeypatch, store, active, when="latest", topic="exit slow")
    assert result["session_id"] == about


def test_resume_latest_keeps_a_match_in_a_tool_result(store, monkeypatch) -> None:
    _session(store, "The slow exit")
    for table in ("messages", "sessions"):
        store._execute(f"UPDATE {table} SET created_at='2020-01-01 00:00:00'")
    store._execute("UPDATE sessions SET last_used_at=created_at")
    newer = _session(store, "Look at the log")
    store.append_message(newer, "tool", "slow exit")
    active = _session(store, "Hello")
    result = _resume(monkeypatch, store, active, when="latest", topic="slow exit")
    assert result["session_id"] == newer


def test_resume_judges_relevance_within_the_period(store, monkeypatch) -> None:
    today = _session(store, "The exit", *["Colors and text"] * 4)
    old = _session(store, "The slow exit", "slow exit", "slow exit")
    _others(store)
    store._execute(
        "UPDATE messages SET created_at='2020-01-01 00:00:00' WHERE session_id=?",
        (old,),
    )
    store._execute(
        "UPDATE sessions SET created_at='2020-01-01 00:00:00', "
        "last_used_at='2020-01-01 00:00:00' WHERE session_id=?",
        (old,),
    )
    active = _session(store, "Hello")
    result = _resume(monkeypatch, store, active, day_offset=0, topic="slow exit")
    assert result["session_id"] == today


def test_older_database_gains_the_table(tmp_path) -> None:
    path = tmp_path / "sessions.sqlite3"
    store = SessionStore(path)
    _session(store, "Look at sqlite")
    store._execute("DROP TABLE session_keywords")
    store.close()
    store = SessionStore(path)
    assert store.refresh_session_keywords() == 1


def test_attached_host_refreshes_as_messages_arrive(monkeypatch, tmp_path) -> None:
    from uagent.runtime.session_store import attach_opt_in_session_store

    kicks: list[int] = []
    monkeypatch.setattr(
        SessionStore, "kick_keyword_refresh", lambda self: kicks.append(1)
    )
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(tmp_path / "s.sqlite3"))
    core = SimpleNamespace(log_message=lambda _message: None)
    store, _session_id = attach_opt_in_session_store(
        core, project_path=tmp_path, entry_point="cli"
    )
    try:
        assert len(kicks) == 1
        core.log_message({"role": "user", "content": "Hello"})
        assert len(kicks) == 2
    finally:
        store.close()
