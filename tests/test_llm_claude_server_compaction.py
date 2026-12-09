"""Tests for Claude on-demand server compaction in llm_claude.py.

Covers:
- model support detection (documented list, date suffixes, fail-closed)
- the idle + size trigger on a fresh user turn (and its negative cases)
- block storage, reapplication on later turns, and fingerprint checks
- fallbacks: no summary produced, compaction request error, and a
  stored block rejected by the API
- the SessionStore state round-trip
"""

from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from uagent import tools as uag_tools  # noqa: E402
from uagent.providers.llm_claude import (  # noqa: E402
    _claude_messages_fingerprint,
    _claude_supports_on_demand_compaction,
    claude_chat_with_tools,
)
from uagent.runtime.session_store import SessionStore  # noqa: E402

MODEL = "claude-sonnet-4-6"
BLOCK = {
    "type": "compaction",
    "content": "Summary of earlier turns.",
    "signature": "sig-1",
}


class Block:
    def __init__(self, type: str, **kw):
        self.type = type
        for k, v in kw.items():
            setattr(self, k, v)


class FakeResponse:
    def __init__(self, content, stop_reason="end_turn", usage=None):
        self.content = content
        self.stop_reason = stop_reason
        self.usage = usage


class FakeMessages:
    """Fake Anthropic messages endpoint with compaction behavior.

    - A request carrying ``compaction`` returns a compaction block
      (or follows ``compaction_mode``: "end_turn" / "raise").
    - A request whose first message carries a compaction block raises
      when ``reject_block`` is set.
    """

    def __init__(self, compaction_mode="ok", reject_block=False):
        self.calls: list[dict] = []
        self.compaction_mode = compaction_mode
        self.reject_block = reject_block

    def create(self, **kw):
        self.calls.append(dict(kw))
        if "compaction" in kw or "compaction" in (kw.get("extra_body") or {}):
            if self.compaction_mode == "raise":
                raise Exception("Error code: 500 - compaction unavailable")
            if self.compaction_mode == "end_turn":
                return FakeResponse([Block("text", text="no summary")])
            if self.compaction_mode == "null_content":
                return FakeResponse(
                    [Block("compaction", content=None, signature="sig-1")],
                    stop_reason="compaction",
                )
            if self.compaction_mode == "blank_content":
                return FakeResponse(
                    [Block("compaction", content="   ", signature="sig-1")],
                    stop_reason="compaction",
                )
            return FakeResponse(
                [Block("compaction", content=BLOCK["content"], signature="sig-1")],
                stop_reason="compaction",
                usage=SimpleNamespace(input_tokens=50000, output_tokens=1000),
            )
        messages = kw.get("messages") or []
        first = messages[0] if messages else {}
        blocks = first.get("content") or []
        if self.reject_block and any(
            isinstance(b, dict) and b.get("type") == "compaction" for b in blocks
        ):
            raise Exception(
                "Error code: 400 - compaction_block_misplaced: "
                "summarized messages remain in front of the block"
            )
        return FakeResponse(
            [Block("text", text="reply")],
            usage=SimpleNamespace(input_tokens=100, output_tokens=10),
        )


class FakeClient:
    def __init__(self, **kw):
        self.messages = FakeMessages(**kw)


class FakeStore:
    """In-memory stand-in for the SessionStore compaction methods."""

    def __init__(self):
        self.state: dict | None = None

    def get_claude_compaction_state(self, session_id: str):
        return self.state

    def save_claude_compaction_state(
        self, session_id: str, *, block, prefix_sha256, prefix_count, last_turn_at
    ):
        self.state = {
            "block": block,
            "prefix_sha256": prefix_sha256,
            "prefix_count": prefix_count,
            "last_turn_at": last_turn_at,
        }


def _history(pairs: int = 6, filler: str = "x" * 300):
    msgs = []
    for i in range(pairs):
        msgs.append({"role": "user", "content": f"question {i} {filler}"})
        msgs.append({"role": "assistant", "content": f"answer {i} {filler}"})
    return msgs


@pytest.fixture()
def core():
    return SimpleNamespace(session_store=FakeStore(), _session_store_active_id="sess-1")


@pytest.fixture(autouse=True)
def _pin_tool_specs(monkeypatch):
    monkeypatch.setattr(
        uag_tools,
        "get_tool_specs",
        lambda: [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a file.",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
    )


@pytest.fixture()
def trigger_env(monkeypatch):
    monkeypatch.setenv("UAGENT_CLAUDE_COMPACTION_IDLE_MIN", "10")
    monkeypatch.setenv("UAGENT_CLAUDE_COMPACTION_MIN_TOKENS", "100")


def _seed_idle(store: FakeStore, *, block=None, prefix_sha256="", prefix_count=0):
    store.state = {
        "block": block,
        "prefix_sha256": prefix_sha256,
        "prefix_count": prefix_count,
        "last_turn_at": time.time() - 3600,
    }


def _compaction_calls(client: FakeClient) -> list[dict]:
    return [
        c
        for c in client.messages.calls
        if "compaction" in c or "compaction" in (c.get("extra_body") or {})
    ]


def _turn_calls(client: FakeClient) -> list[dict]:
    return [
        c
        for c in client.messages.calls
        if not ("compaction" in c or "compaction" in (c.get("extra_body") or {}))
    ]


@pytest.mark.parametrize(
    "model,expected",
    [
        ("claude-sonnet-4-6", True),
        ("claude-sonnet-4-5", False),
        ("claude-sonnet-5", True),
        ("claude-sonnet-5-5", True),
        ("claude-opus-4-6", True),
        ("claude-opus-4-5", False),
        ("claude-opus-4-8", True),
        ("claude-opus-5-5", True),
        ("claude-haiku-4-5", False),
        ("claude-haiku-5-5", True),
        ("claude-fable-5", True),
        ("claude-fable-5-2", True),
        ("claude-mythos-5", True),
        ("claude-mythos-preview", True),
        ("claude-3-7-sonnet", False),
        ("claude-sonnet-4-20250514", False),
        ("claude-sonnet-4-5-20250929", False),
        ("claude-haiku-4-5-20251001", False),
        ("gpt-5", False),
        ("", False),
    ],
)
def test_compaction_model_support(model, expected):
    assert _claude_supports_on_demand_compaction(model) is expected


def test_trigger_compacts_and_stores_block(core, trigger_env):
    _seed_idle(core.session_store)
    client = FakeClient()
    msgs = _history() + [{"role": "user", "content": "next question"}]
    text, _ = claude_chat_with_tools(client, MODEL, msgs, core=core)
    assert text == "reply"
    assert len(_compaction_calls(client)) == 1
    turns = _turn_calls(client)
    assert len(turns) == 1
    sent = turns[0]["messages"]
    assert sent[0]["role"] == "assistant"
    block = sent[0]["content"][0]
    assert block["type"] == "compaction"
    assert block["signature"] == "sig-1"
    assert block["cache_control"] == {"type": "ephemeral"}
    assert sent[1]["content"][0]["text"] == "next question"
    assert "compact-2026-09-04" in turns[0]["extra_headers"]["anthropic-beta"]
    state = core.session_store.state
    assert state["block"]["signature"] == "sig-1"
    assert state["prefix_count"] == len(_history())


def test_stored_block_reapplied_without_new_compaction(core, trigger_env):
    _seed_idle(core.session_store)
    client = FakeClient()
    msgs = _history() + [{"role": "user", "content": "next question"}]
    claude_chat_with_tools(client, MODEL, msgs, core=core)
    client2 = FakeClient()
    msgs2 = msgs + [
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "another question"},
    ]
    text, _ = claude_chat_with_tools(client2, MODEL, msgs2, core=core)
    assert text == "reply"
    assert _compaction_calls(client2) == []
    sent = _turn_calls(client2)[0]["messages"]
    assert sent[0]["content"][0]["type"] == "compaction"
    texts = [
        b.get("text", "") for m in sent for b in m["content"] if isinstance(b, dict)
    ]
    assert not any("question 0" in t for t in texts)
    assert any("another question" in t for t in texts)


def test_no_trigger_when_idle_gap_short(core, trigger_env):
    core.session_store.state = {
        "block": None,
        "prefix_sha256": "",
        "prefix_count": 0,
        "last_turn_at": time.time(),
    }
    client = FakeClient()
    msgs = _history() + [{"role": "user", "content": "next question"}]
    claude_chat_with_tools(client, MODEL, msgs, core=core)
    assert _compaction_calls(client) == []
    sent = _turn_calls(client)[0]["messages"]
    assert sent[0]["content"][0].get("type") != "compaction"


def test_no_trigger_for_small_history(core, monkeypatch):
    monkeypatch.setenv("UAGENT_CLAUDE_COMPACTION_IDLE_MIN", "10")
    monkeypatch.setenv("UAGENT_CLAUDE_COMPACTION_MIN_TOKENS", "50000")
    _seed_idle(core.session_store)
    client = FakeClient()
    msgs = _history(pairs=1, filler="hi") + [
        {"role": "user", "content": "next question"}
    ]
    claude_chat_with_tools(client, MODEL, msgs, core=core)
    assert _compaction_calls(client) == []


def test_no_trigger_for_unsupported_model(core, trigger_env):
    _seed_idle(core.session_store)
    client = FakeClient()
    msgs = _history() + [{"role": "user", "content": "next question"}]
    claude_chat_with_tools(client, "claude-sonnet-4-5", msgs, core=core)
    assert _compaction_calls(client) == []


def test_no_trigger_when_disabled_by_setting(core, trigger_env, monkeypatch):
    monkeypatch.setenv("UAGENT_CLAUDE_SERVER_COMPACTION", "off")
    _seed_idle(core.session_store)
    client = FakeClient()
    msgs = _history() + [{"role": "user", "content": "next question"}]
    claude_chat_with_tools(client, MODEL, msgs, core=core)
    assert _compaction_calls(client) == []


def test_no_trigger_mid_loop_tool_result(core, trigger_env):
    _seed_idle(core.session_store)
    client = FakeClient()
    msgs = _history() + [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "t1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "file body"},
    ]
    claude_chat_with_tools(client, MODEL, msgs, core=core)
    assert _compaction_calls(client) == []


def test_no_summary_falls_back_to_full_history(core, trigger_env):
    _seed_idle(core.session_store)
    client = FakeClient(compaction_mode="end_turn")
    msgs = _history() + [{"role": "user", "content": "next question"}]
    text, _ = claude_chat_with_tools(client, MODEL, msgs, core=core)
    assert text == "reply"
    assert len(_compaction_calls(client)) == 1
    sent = _turn_calls(client)[0]["messages"]
    assert sent[0]["content"][0].get("type") != "compaction"
    assert core.session_store.state["block"] is None


@pytest.mark.parametrize("mode", ["null_content", "blank_content"])
def test_summaryless_block_is_not_adopted(core, trigger_env, mode):
    _seed_idle(core.session_store)
    client = FakeClient(compaction_mode=mode)
    msgs = _history() + [{"role": "user", "content": "next question"}]
    text, _ = claude_chat_with_tools(client, MODEL, msgs, core=core)
    assert text == "reply"
    assert len(_compaction_calls(client)) == 1
    sent = _turn_calls(client)[0]["messages"]
    assert sent[0]["content"][0].get("type") != "compaction"
    assert any(
        "question 0" in b.get("text", "")
        for m in sent
        for b in m["content"]
        if isinstance(b, dict)
    )
    assert core.session_store.state["block"] is None


def test_stored_summaryless_block_is_dropped(core, trigger_env):
    empty_block = {"type": "compaction", "content": None, "signature": "sig-1"}
    history = _history()
    anthropic_prefix = [
        {
            "role": m["role"],
            "content": [{"type": "text", "text": m["content"]}],
        }
        for m in history[:3]
    ]
    _seed_idle(
        core.session_store,
        block=empty_block,
        prefix_sha256=_claude_messages_fingerprint(anthropic_prefix),
        prefix_count=3,
    )
    client = FakeClient()
    msgs = _history() + [{"role": "user", "content": "next question"}]
    text, _ = claude_chat_with_tools(client, MODEL, msgs, core=core)
    assert text == "reply"
    # The summaryless block must not be reapplied. The idle trigger may
    # legitimately produce a fresh block instead; what matters is that
    # any block sent or stored carries a real summary.
    sent = _turn_calls(client)[0]["messages"]
    first_block = sent[0]["content"][0]
    if first_block.get("type") == "compaction":
        assert first_block["content"] == BLOCK["content"]
    stored = core.session_store.state["block"]
    assert stored is None or stored["content"] == BLOCK["content"]


def test_compaction_error_falls_back_to_full_history(core, trigger_env):
    _seed_idle(core.session_store)
    client = FakeClient(compaction_mode="raise")
    msgs = _history() + [{"role": "user", "content": "next question"}]
    text, _ = claude_chat_with_tools(client, MODEL, msgs, core=core)
    assert text == "reply"
    assert core.session_store.state["block"] is None


def test_fingerprint_mismatch_drops_block(core, trigger_env):
    _seed_idle(core.session_store)
    client = FakeClient()
    msgs = _history() + [{"role": "user", "content": "next question"}]
    claude_chat_with_tools(client, MODEL, msgs, core=core)
    assert core.session_store.state["block"] is not None
    changed = _history()
    changed[0] = {"role": "user", "content": "rewritten history entry"}
    msgs2 = changed + [
        {"role": "user", "content": "next question"},
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "another question"},
    ]
    client2 = FakeClient()
    text, _ = claude_chat_with_tools(client2, MODEL, msgs2, core=core)
    assert text == "reply"
    sent = _turn_calls(client2)[0]["messages"]
    assert sent[0]["content"][0].get("type") != "compaction"
    assert core.session_store.state["block"] is None


def test_rejected_block_retries_with_full_history(core, trigger_env):
    _seed_idle(core.session_store)
    client = FakeClient()
    msgs = _history() + [{"role": "user", "content": "next question"}]
    claude_chat_with_tools(client, MODEL, msgs, core=core)
    msgs2 = msgs + [
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "another question"},
    ]
    client2 = FakeClient(reject_block=True)
    text, _ = claude_chat_with_tools(client2, MODEL, msgs2, core=core)
    assert text == "reply"
    turns = _turn_calls(client2)
    assert len(turns) == 2
    retried = turns[1]["messages"]
    assert retried[0]["content"][0].get("type") != "compaction"
    beta = (turns[1].get("extra_headers") or {}).get("anthropic-beta", "")
    assert "compact-2026-09-04" not in beta
    assert core.session_store.state["block"] is None


def test_compaction_usage_is_included_in_turn_usage(core, trigger_env):
    _seed_idle(core.session_store)
    client = FakeClient()
    msgs = _history() + [{"role": "user", "content": "next question"}]
    claude_chat_with_tools(client, MODEL, msgs, core=core)
    usage = core._last_responses_usage
    assert usage["input_tokens"] == 50100
    assert usage["output_tokens"] == 1010
    assert usage["total_tokens"] == 51110


def test_last_turn_time_recorded_without_compaction(core, trigger_env):
    client = FakeClient()
    before = time.time()
    claude_chat_with_tools(
        client, MODEL, [{"role": "user", "content": "hello"}], core=core
    )
    state = core.session_store.state
    assert state is not None
    assert state["last_turn_at"] >= before
    assert state["block"] is None


def test_store_round_trip(tmp_path):
    with SessionStore(tmp_path / "sessions.sqlite3") as store:
        session = store.create_session(project="demo", entry_point="test")
        session_id = session.session_id
        assert store.get_claude_compaction_state(session_id) is None
        store.save_claude_compaction_state(
            session_id,
            block=BLOCK,
            prefix_sha256="abc123",
            prefix_count=7,
            last_turn_at=123.5,
        )
        state = store.get_claude_compaction_state(session_id)
        assert state["block"] == BLOCK
        assert state["prefix_sha256"] == "abc123"
        assert state["prefix_count"] == 7
        assert state["last_turn_at"] == 123.5
        store.save_claude_compaction_state(
            session_id,
            block=None,
            prefix_sha256="",
            prefix_count=0,
            last_turn_at=200.0,
        )
        state = store.get_claude_compaction_state(session_id)
        assert state["block"] is None
        assert state["last_turn_at"] == 200.0
