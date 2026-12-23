"""xAI (Grok) on-demand server compaction (#639, part 2).

Design: docs/archive/XAI_SERVER_COMPACTION_DESIGN.md. The compaction item is
replaced by a marker so these tests run without xai_sdk.
"""

from __future__ import annotations

import inspect
import sqlite3
from types import SimpleNamespace

import pytest

from uagent import llmcapa_util
from uagent.providers import xai_compaction as xc

MODEL = "grok-4.7"
NOW = 1_000_000.0


def _build(messages):
    """Stand-in for build_xai_messages: one native message per input."""
    instructions = "\n".join(
        str(m.get("content")) for m in messages if m.get("role") == "system"
    )
    return (instructions or None), [
        ("msg", m.get("role"), m.get("content")) for m in messages
    ]


class _Store:
    def __init__(self):
        self.rows: dict[tuple[str, str], dict] = {}

    def get_server_compaction_state(self, session_id, provider):
        return self.rows.get((session_id, provider))

    def save_server_compaction_state(
        self, session_id, provider, *, block, prefix_sha256, prefix_count, last_turn_at
    ):
        self.rows[(session_id, provider)] = {
            "block": block,
            "prefix_sha256": prefix_sha256,
            "prefix_count": prefix_count,
            "last_turn_at": last_turn_at,
        }


class _Chat:
    def __init__(self, response=None, error=None):
        self.calls = []
        self.response = response
        self.error = error

    def compact_context(self, *, model, messages):
        self.calls.append({"model": model, "messages": list(messages)})
        if self.error is not None:
            raise self.error
        return self.response


def _client(encrypted="ENC", error=None, usage=None):
    response = SimpleNamespace(
        id="cmp_1",
        encrypted_content=encrypted,
        usage=usage or SimpleNamespace(input_tokens=900, output_tokens=40),
    )
    return SimpleNamespace(chat=_Chat(response, error))


def _core():
    return SimpleNamespace(
        session_id="s1", session_store=_Store(), log_message=lambda text: None
    )


def _history(pairs=6, filler="x" * 300):
    msgs = [{"role": "system", "content": "be brief"}]
    for i in range(pairs):
        msgs.append({"role": "user", "content": f"q{i} {filler}"})
        msgs.append({"role": "assistant", "content": f"a{i} {filler}"})
    return msgs


def _turn(history, text="new question"):
    return history + [{"role": "user", "content": text}]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for name in (
        "UAGENT_XAI_SERVER_COMPACTION",
        "UAGENT_XAI_COMPACTION_IDLE_MIN",
        "UAGENT_XAI_COMPACTION_MIN_TOKENS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("UAGENT_XAI_COMPACTION_MIN_TOKENS", "100")
    monkeypatch.setattr(xc, "_item_message", lambda block: ("ITEM", block["id"]))
    monkeypatch.setattr(
        llmcapa_util,
        "server_compaction_forms",
        lambda model, provider: (
            frozenset({"on_demand"}) if model.startswith("grok-4") else None
        ),
    )
    monkeypatch.setattr(
        llmcapa_util, "long_context_threshold_tokens", lambda model, provider: None
    )


def _prepare(messages, core, client, now=NOW):
    return xc.prepare_xai_messages(
        messages,
        core=core,
        client=client,
        model=MODEL,
        build=_build,
        now=lambda: now,
    )


def _seed_last_turn(core, at):
    core.session_store.rows[("s1", "grok")] = {
        "block": None,
        "prefix_sha256": "",
        "prefix_count": 0,
        "last_turn_at": at,
    }


# --- gates ---------------------------------------------------------------


def test_without_core_it_is_just_build():
    client = _client()
    messages = _turn(_history())
    result = xc.prepare_xai_messages(
        messages, core=None, client=client, model=MODEL, build=_build
    )
    assert result.messages == _build(messages)[1]
    assert not result.compaction_active
    assert client.chat.calls == []


@pytest.mark.parametrize("value", ["off", "0", "false", "no"])
def test_switch_turns_it_off(monkeypatch, value):
    monkeypatch.setenv("UAGENT_XAI_SERVER_COMPACTION", value)
    core, client = _core(), _client()
    _seed_last_turn(core, NOW - 3600)
    result = _prepare(_turn(_history()), core, client)
    assert client.chat.calls == []
    assert not result.compaction_active


def test_model_support_comes_from_llmcapa_only(monkeypatch):
    assert xc.xai_supports_on_demand_compaction("grok-4.7")
    assert not xc.xai_supports_on_demand_compaction("grok-3")  # unknown: no
    monkeypatch.setattr(
        llmcapa_util,
        "server_compaction_forms",
        lambda model, provider: frozenset({"threshold"}),
    )
    assert not xc.xai_supports_on_demand_compaction("grok-4.7")


def test_lookup_uses_the_grok_provider(monkeypatch):
    seen = []
    monkeypatch.setattr(
        llmcapa_util,
        "server_compaction_forms",
        lambda model, provider: seen.append((model, provider)) or None,
    )
    xc.xai_supports_on_demand_compaction("grok-4.7")
    assert seen == [("grok-4.7", "grok")]


# --- triggers ------------------------------------------------------------


def test_idle_resume_compacts_history_before_the_new_turn():
    core, client = _core(), _client()
    _seed_last_turn(core, NOW - 11 * 60)
    history = _history()
    messages = _turn(history)
    result = _prepare(messages, core, client)

    assert len(client.chat.calls) == 1
    call = client.chat.calls[0]
    assert call["model"] == MODEL
    # Leading system messages are not compacted.
    assert call["messages"] == _build(history[1:])[1]
    assert result.compaction_active
    assert result.messages == [
        ("msg", "system", "be brief"),
        ("ITEM", "cmp_1"),
        ("msg", "user", "new question"),
    ]
    assert result.instructions == "be brief"
    assert result.usage == {"input_tokens": 900, "output_tokens": 40}
    row = core.session_store.rows[("s1", "grok")]
    assert row["block"] == {"id": "cmp_1", "encrypted_content": "ENC", "model": MODEL}
    assert row["prefix_count"] == len(history) - 1
    assert row["last_turn_at"] == NOW


def test_active_session_below_long_context_does_not_compact():
    core, client = _core(), _client()
    _seed_last_turn(core, NOW - 60)
    result = _prepare(_turn(_history()), core, client)
    assert client.chat.calls == []
    assert not result.compaction_active
    assert core.session_store.rows[("s1", "grok")]["last_turn_at"] == NOW


def test_long_context_threshold_compacts_without_idle(monkeypatch):
    monkeypatch.setattr(
        llmcapa_util, "long_context_threshold_tokens", lambda model, provider: 500
    )
    core, client = _core(), _client()  # first turn: no last_turn_at
    result = _prepare(_turn(_history()), core, client)
    assert len(client.chat.calls) == 1
    assert result.compaction_active


def test_first_turn_never_counts_as_idle():
    core, client = _core(), _client()
    _prepare(_turn(_history()), core, client)
    assert client.chat.calls == []


def test_small_history_is_not_worth_a_call(monkeypatch):
    monkeypatch.setenv("UAGENT_XAI_COMPACTION_MIN_TOKENS", "1000000")
    core, client = _core(), _client()
    _seed_last_turn(core, NOW - 3600)
    _prepare(_turn(_history()), core, client)
    assert client.chat.calls == []


def test_idle_minutes_setting(monkeypatch):
    monkeypatch.setenv("UAGENT_XAI_COMPACTION_IDLE_MIN", "30")
    core, client = _core(), _client()
    _seed_last_turn(core, NOW - 20 * 60)
    _prepare(_turn(_history()), core, client)
    assert client.chat.calls == []


def test_mid_tool_loop_never_compacts():
    core, client = _core(), _client()
    _seed_last_turn(core, NOW - 3600)
    messages = _history() + [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "result"},
    ]
    _prepare(messages, core, client)
    assert client.chat.calls == []


# --- reuse, invalidation, failure ---------------------------------------


def _compacted(core):
    client = _client()
    _seed_last_turn(core, NOW - 3600)
    history = _history()
    _prepare(_turn(history), core, client)
    return history


def test_item_is_reapplied_while_the_prefix_matches():
    core = _core()
    history = _compacted(core)
    client = _client()
    later = _turn(history) + [
        {"role": "assistant", "content": "answer"},
        {"role": "tool", "tool_call_id": "x", "content": "r"},
    ]
    result = _prepare(later, core, client, now=NOW + 5)
    assert client.chat.calls == []
    assert result.compaction_active
    assert result.messages == [
        ("msg", "system", "be brief"),
        ("ITEM", "cmp_1"),
        ("msg", "user", "new question"),
        ("msg", "assistant", "answer"),
        ("msg", "tool", "r"),
    ]


def test_rewritten_prefix_drops_the_item():
    core = _core()
    history = _compacted(core)
    rewritten = [history[0], {"role": "system", "content": "summary"}] + history[5:]
    client = _client()
    messages = _turn(rewritten, "again")
    result = _prepare(messages, core, client, now=NOW + 5)
    assert not result.compaction_active
    assert result.messages == _build(messages)[1]
    assert core.session_store.rows[("s1", "grok")]["block"] is None


def test_model_switch_drops_the_item():
    core = _core()
    history = _compacted(core)
    client = _client()
    messages = _turn(history)
    result = xc.prepare_xai_messages(
        messages,
        core=core,
        client=client,
        model="grok-4.6",
        build=_build,
        now=lambda: NOW + 5,
    )
    assert not result.compaction_active
    assert result.messages == _build(messages)[1]
    assert core.session_store.rows[("s1", "grok")]["block"] is None


def test_recompaction_sends_the_item_first():
    core = _core()
    history = _compacted(core)
    longer = _turn(history) + [
        {"role": "assistant", "content": "a " + "y" * 600},
    ]
    client = _client()
    client.chat.response.id = "cmp_2"
    result = _prepare(_turn(longer, "third"), core, client, now=NOW + 7200)
    call = client.chat.calls[0]
    assert call["messages"][0] == ("ITEM", "cmp_1")
    assert call["messages"][1:] == _build(longer[len(history) :])[1]
    assert result.messages == [
        ("msg", "system", "be brief"),
        ("ITEM", "cmp_2"),
        ("msg", "user", "third"),
    ]
    assert core.session_store.rows[("s1", "grok")]["prefix_count"] == len(longer) - 1


@pytest.mark.parametrize(
    "client",
    [
        _client(error=RuntimeError("PERMISSION_DENIED")),
        _client(encrypted=""),
        _client(encrypted=None),
    ],
)
def test_failed_compaction_sends_the_full_history(client):
    core = _core()
    _seed_last_turn(core, NOW - 3600)
    messages = _turn(_history())
    result = _prepare(messages, core, client)
    assert not result.compaction_active
    assert result.messages == _build(messages)[1]
    assert result.usage == {}
    assert core.session_store.rows[("s1", "grok")]["block"] is None


def test_discard_item_clears_the_block_and_keeps_the_turn_time():
    core = _core()
    _compacted(core)
    xc.discard_item(core)
    row = core.session_store.rows[("s1", "grok")]
    assert row["block"] is None
    assert row["last_turn_at"] == NOW


def test_side_request_usage_adds_the_compaction_call():
    from uagent.runtime.provider_usage import add_side_request_usage

    # Billed input grows; the turn's own context size stays available.
    assert add_side_request_usage(
        {"input_tokens": 10, "x": "y"}, {"input_tokens": 5}
    ) == {"input_tokens": 15, "context_tokens": 10, "x": "y"}
    assert add_side_request_usage({"a": 1}, {}) == {"a": 1}


# --- llmcapa ---------------------------------------------------------------


def test_long_context_threshold_from_llmcapa(monkeypatch):
    monkeypatch.undo()
    caps = {
        "grok-4.7": SimpleNamespace(extra={"long_context_threshold_tokens": 200000}),
        "grok-x": SimpleNamespace(extra={"long_context_threshold_tokens": "bad"}),
        "grok-y": SimpleNamespace(extra={}),
        "grok-z": SimpleNamespace(extra={"long_context_threshold_tokens": True}),
    }
    calls = []

    def fake(model, provider, scoped_only=False):
        calls.append(scoped_only)
        return caps.get(model)

    monkeypatch.setattr(llmcapa_util, "get_capability", fake)
    assert llmcapa_util.long_context_threshold_tokens("grok-4.7", "grok") == 200000
    for model in ("grok-x", "grok-y", "grok-z", "unknown"):
        assert llmcapa_util.long_context_threshold_tokens(model, "grok") is None
    assert all(calls)


# --- wiring ----------------------------------------------------------------


def test_both_grok_paths_use_prepare():
    from uagent import llm_grok_round
    from uagent.providers import grok_runtime

    for module in (llm_grok_round, grok_runtime):
        source = inspect.getsource(module)
        assert "prepare_xai_messages(" in source
        assert "discard_item(" in source


def test_registry_rounds_pass_the_session_core():
    from uagent import llm_registry_round

    source = inspect.getsource(llm_registry_round)
    assert source.count("core=core,") >= 2


# --- session store ---------------------------------------------------------


def test_store_keeps_providers_apart(tmp_path):
    from uagent.runtime.session_store import SessionStore

    with SessionStore(tmp_path / "sessions.sqlite3") as store:
        session_id = store.create_session(project="p", entry_point="test").session_id
        item = {"id": "cmp_1", "encrypted_content": "ENC", "model": MODEL}
        store.save_server_compaction_state(
            session_id,
            "grok",
            block=item,
            prefix_sha256="h",
            prefix_count=3,
            last_turn_at=1.5,
        )
        assert store.get_claude_compaction_state(session_id) is None
        store.save_claude_compaction_state(
            session_id,
            block={"type": "compaction"},
            prefix_sha256="c",
            prefix_count=2,
            last_turn_at=2.5,
        )
        grok = store.get_server_compaction_state(session_id, "grok")
        claude = store.get_server_compaction_state(session_id, "claude")
        assert grok["block"] == item and grok["prefix_count"] == 3
        assert claude["block"] == {"type": "compaction"}
        assert claude["prefix_count"] == 2


def test_store_moves_old_claude_rows(tmp_path):
    from uagent.runtime.session_store import SessionStore

    path = tmp_path / "sessions.sqlite3"
    with SessionStore(path) as store:
        session_id = store.create_session(project="p", entry_point="test").session_id
    connection = sqlite3.connect(path)
    connection.executescript("""
        DELETE FROM server_compaction_states;
        CREATE TABLE claude_compaction_states (
            session_id TEXT PRIMARY KEY
                REFERENCES sessions(session_id) ON DELETE CASCADE,
            block_json TEXT,
            prefix_sha256 TEXT NOT NULL DEFAULT '',
            prefix_count INTEGER NOT NULL DEFAULT 0,
            last_turn_at REAL NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """)
    connection.execute(
        "INSERT INTO claude_compaction_states VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, '{"type": "compaction"}', "abc", 7, 9.5, "2026-01-01"),
    )
    connection.commit()
    connection.close()

    for _ in range(2):  # idempotent
        with SessionStore(path) as store:
            state = store.get_claude_compaction_state(session_id)
            assert state["block"] == {"type": "compaction"}
            assert state["prefix_sha256"] == "abc"
            assert state["prefix_count"] == 7
            assert state["last_turn_at"] == 9.5
            tables = {
                row[0]
                for row in store._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            assert "claude_compaction_states" not in tables


# --- review fixes: retry bypass, local shrink sees the compacted request ---


def test_retry_after_a_rejected_item_sends_the_full_history(monkeypatch):
    monkeypatch.setattr(
        llmcapa_util, "long_context_threshold_tokens", lambda model, provider: 500
    )
    core, client = _core(), _client()
    messages = _turn(_history())
    first = _prepare(messages, core, client)
    assert first.compaction_active and len(client.chat.calls) == 1

    xc.discard_item(core)  # the request using the item failed
    retry = _prepare(messages, core, client, now=NOW + 1)
    assert len(client.chat.calls) == 1  # no second compaction this turn
    assert not retry.compaction_active
    assert retry.messages == _build(messages)[1]

    later = _turn(messages + [{"role": "assistant", "content": "ok"}], "next")
    again = _prepare(later, core, client, now=NOW + 2)
    assert len(client.chat.calls) == 2  # a new user turn may compact again
    assert again.compaction_active


def test_effective_messages_for_shrink():
    core = _core()
    history = _compacted(core)
    tail = [
        {"role": "user", "content": "new question"},
        {"role": "assistant", "content": "answer"},
    ]
    messages = history + tail
    assert (
        xc.effective_messages_for_shrink(core, "grok", MODEL, messages)
        == [history[0]] + tail
    )
    assert xc.effective_messages_for_shrink(core, "openai", MODEL, messages) is None
    assert xc.effective_messages_for_shrink(core, "grok", "grok-4.6", messages) is None
    assert xc.effective_messages_for_shrink(None, "grok", MODEL, messages) is None
    rewritten = [history[0], {"role": "system", "content": "s"}] + tail
    assert xc.effective_messages_for_shrink(core, "grok", MODEL, rewritten) is None


def test_effective_messages_respect_the_switch(monkeypatch):
    core = _core()
    messages = _compacted(core) + [{"role": "user", "content": "new question"}]
    monkeypatch.setenv("UAGENT_XAI_SERVER_COMPACTION", "off")
    assert xc.effective_messages_for_shrink(core, "grok", MODEL, messages) is None


@pytest.mark.parametrize("item_active", [True, False])
def test_local_auto_shrink_judges_the_compacted_request(monkeypatch, item_active):
    from unittest import mock

    from uagent import llm_message_helpers as lmh

    monkeypatch.setenv("UAGENT_SHRINK_KEEP_LAST", "2")
    monkeypatch.setenv("UAGENT_SHRINK_CNT", "8")
    monkeypatch.setenv("UAGENT_SHRINK_MAX_TOKENS", "0")
    core = _core()
    history = _compacted(core) if item_active else _history()
    messages = history + [{"role": "user", "content": "new question"}]
    called = {"n": 0}

    def _fake_compress(**kwargs):
        called["n"] += 1
        return list(kwargs["messages"])

    core.compress_history_with_llm = _fake_compress
    core.rewrite_current_log_from_messages = lambda m: None
    with mock.patch.object(lmh, "get_callbacks", return_value=SimpleNamespace()):
        lmh._maybe_auto_shrink_messages(
            provider="grok",
            client=object(),
            depname=MODEL,
            messages=messages,
            core=core,
            cache_mgr=SimpleNamespace(clear_cache=lambda c: None),
            gemini_cache_name=None,
            call_maybe_thread_fn=lambda fn: fn(),
            use_responses_api=False,
            persist=False,
        )
    # 12 history messages + 1: the count trigger (8) fires on the full
    # history, but the compacted request carries only the new turn.
    assert called["n"] == (0 if item_active else 1)


class _GrpcError(Exception):
    def __init__(self, code):
        super().__init__("INVALID_ARGUMENT: bad compaction item")
        self._code = code

    def code(self):
        return self._code


def _legacy_round(monkeypatch, outcomes):
    """Run llm_grok_round._call_grok_round with fakes; returns (result, sent)."""
    import sys
    import types

    from uagent import llm_grok_round
    from uagent.providers import llm_grok

    fake_grpc = types.ModuleType("grpc")
    fake_grpc.RpcError = _GrpcError
    fake_grpc.StatusCode = SimpleNamespace(
        INVALID_ARGUMENT="INVALID_ARGUMENT",
        RESOURCE_EXHAUSTED="RESOURCE_EXHAUSTED",
        UNAVAILABLE="UNAVAILABLE",
        DEADLINE_EXCEEDED="DEADLINE_EXCEEDED",
        UNAUTHENTICATED="UNAUTHENTICATED",
        PERMISSION_DENIED="PERMISSION_DENIED",
    )
    monkeypatch.setitem(sys.modules, "grpc", fake_grpc)
    monkeypatch.setattr(llm_grok, "build_xai_messages", _build)
    monkeypatch.setattr(llm_grok, "build_xai_tools", lambda *a, **k: [])
    monkeypatch.setattr(
        llm_grok, "parse_xai_response", lambda resp, core=None: ("done", [])
    )
    monkeypatch.setattr(xc, "_item_message", lambda block: ("ITEM", block["id"]))

    core = _core()
    history = _compacted(core)  # a usable item covers the history
    messages = _turn(history, "follow-up")
    sent = []
    pending = list(outcomes)

    def create(**kwargs):
        sent.append(kwargs["messages"])
        outcome = pending.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(sample=lambda: SimpleNamespace(usage=None))

    client = SimpleNamespace(chat=SimpleNamespace(create=create, compact_context=None))
    result = llm_grok_round._call_grok_round(
        provider="grok",
        client=client,
        depname=MODEL,
        call_messages=messages,
        core=core,
        make_client_fn=lambda *a, **k: client,
        call_maybe_thread_fn=lambda fn: fn(),
        use_responses_api=False,
        stream_responses=False,
        send_tools_this_round=False,
        max_retries_429=0,
        retry_base=0.0,
        retry_cap=0.0,
    )
    return result, sent, messages, core


def test_legacy_path_retries_a_rejected_item_with_the_full_history(monkeypatch):
    error = _GrpcError("INVALID_ARGUMENT")
    result, sent, messages, core = _legacy_round(monkeypatch, [error, "ok"])
    assert result[0] is True and result[2].strip() == "done"
    assert len(sent) == 2
    assert ("ITEM", "cmp_1") in sent[0]
    assert sent[1] == _build(messages)[1]  # full history, no item
    assert core.session_store.rows[("s1", "grok")]["block"] is None


def test_legacy_path_full_history_failure_uses_normal_handling(monkeypatch):
    errors = [_GrpcError("INVALID_ARGUMENT"), _GrpcError("INVALID_ARGUMENT")]
    result, sent, _, _ = _legacy_round(monkeypatch, errors)
    assert result[0] is False
    assert len(sent) == 2  # one fallback attempt only
