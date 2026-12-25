"""Claude on the registry: the same turn as on the older round.

Each case runs with ``UAGENT_PROVIDER_REGISTRY=off`` and with the default, and
compares the requests, the conversation and what is shown.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

import uagent.core as core_mod
from uagent import llm_errors, tools, uagent_llm
from uagent.llm_helpers import LLMWaitInterrupted
from uagent.runtime import tool_discovery
from tests.test_registry_chat_parity import SPEC, APIStatusError, _Core, _wire
from tests.test_round_integration_regressions import (
    DeterministicTestWorkspaceKeyProvider,
)

MODEL = "claude-opus-4-5"


def _block(type_, **fields):
    data = {"type": type_, **fields}
    return SimpleNamespace(**data, model_dump=lambda **_kwargs: copy.deepcopy(data))


def _text(text="done"):
    return _block("text", text=text)


def _tool_use(call_id="toolu_1", **fields):
    return _block(
        "tool_use",
        **{"id": call_id, "name": "no_such_tool", "input": {"a": "x"}, **fields},
    )


def _thinking():
    return _block("thinking", thinking="let me see", signature="signed")


def _response(*blocks, stop_reason="end_turn"):
    return SimpleNamespace(
        id="msg_1",
        model=MODEL,
        content=list(blocks),
        stop_reason=stop_reason,
        usage=SimpleNamespace(
            input_tokens=11,
            output_tokens=3,
            cache_read_input_tokens=5,
            cache_creation_input_tokens=2,
        ),
    )


def _specs(*names):
    specs = []
    for name in names:
        spec = copy.deepcopy(SPEC)
        spec["function"]["name"] = name
        specs.append(spec)
    return specs


@pytest.fixture
def turn(monkeypatch):
    monkeypatch.setenv("UAGENT_PROVIDER", "claude")
    monkeypatch.setenv("UAGENT_STREAMING", "1")
    for name in ("UAGENT_REASONING", "UAGENT_RESPONSES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(core_mod, "tools_enabled", True)
    monkeypatch.setattr(tools, "get_tool_specs", lambda: [copy.deepcopy(SPEC)])
    monkeypatch.setattr(
        tool_discovery,
        "anthropic_messages_tool_search_variant",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(llm_errors.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )
    older_adapter = uagent_llm.run_legacy_provider_outcome

    def run(*steps, registry=True, messages=None, model=MODEL, **core_attributes):
        monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY", "" if registry else "off")
        older: list[bool] = []

        def counted_adapter(**kwargs):
            older.append(True)
            return older_adapter(**kwargs)

        monkeypatch.setattr(uagent_llm, "run_legacy_provider_outcome", counted_adapter)
        calls: list[dict] = []
        pending = list(steps)

        def create(**kwargs):
            calls.append(copy.deepcopy(kwargs))
            step = pending.pop(0) if pending else _response(_text())
            if isinstance(step, BaseException):
                raise step
            return step

        client = SimpleNamespace(messages=SimpleNamespace(create=create))
        core = _Core()
        vars(core).update(core_attributes)
        monkeypatch.setattr(core_mod, "responses_state", core.responses_state)
        history = copy.deepcopy(messages or [{"role": "user", "content": "hello"}])
        uagent_llm.run_llm_rounds(
            "claude",
            client,
            model,
            history,
            core=core,
            make_client_fn=lambda _core: ("claude", client, model),
            append_result_to_outfile_fn=lambda _text: None,
            try_open_images_from_text_fn=lambda _text: None,
        )
        assert bool(older) is not registry
        return SimpleNamespace(calls=calls, history=history, core=core)

    return run


def _blocks(history):
    return [message.get("_anthropic_content_blocks") for message in history]


def _both(turn, capsys, make_steps=lambda: (), **kwargs):
    """Run both rounds and compare everything a user or Claude can see."""
    capsys.readouterr()
    older = turn(*make_steps(), registry=False, **kwargs)
    older.shown = capsys.readouterr().out
    current = turn(*make_steps(), **kwargs)
    current.shown = capsys.readouterr().out
    assert current.calls == older.calls
    assert _wire(current.history) == _wire(older.history)
    assert _blocks(current.history) == _blocks(older.history)
    assert current.shown == older.shown
    assert current.core.labels == older.core.labels
    return older, current


@pytest.mark.parametrize("model", [MODEL, "claude-3-5-haiku", "claude-fable-5-2"])
@pytest.mark.parametrize(
    "reasoning", ["", "off", "minimal", "low", "medium", "high", "xhigh", "auto"]
)
def test_the_request_is_unchanged(monkeypatch, turn, capsys, model, reasoning):
    monkeypatch.setenv("UAGENT_REASONING", reasoning)
    monkeypatch.setenv("UAGENT_CLAUDE_TEMPERATURE", "0.3")
    monkeypatch.setenv("UAGENT_MAX_TOKENS", "9000")
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply"},
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "Analyze the root cause of this bug step by step.",
                },
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,AA=="},
                },
            ],
        },
    ]

    _older, current = _both(turn, capsys, messages=messages, model=model)

    assert len(current.calls) == 1


REPLIES = {
    "text": lambda: _response(_text("answer")),
    "thinking": lambda: _response(_thinking(), _text("answer")),
    "tool": lambda: _response(_tool_use()),
    "text and tools": lambda: _response(
        _text("wait"), _tool_use("toolu_1"), _tool_use("toolu_2")
    ),
    "thinking and tool": lambda: _response(_thinking(), _tool_use()),
    "tool without input": lambda: _response(_tool_use(input={})),
    "refusal": lambda: _response(stop_reason="refusal"),
    "truncated": lambda: _response(_text("par"), stop_reason="max_tokens"),
}


@pytest.mark.parametrize("reply", REPLIES)
def test_the_reply_is_read_the_same_way(turn, capsys, reply):
    older, current = _both(turn, capsys, lambda: (REPLIES[reply](),))

    counts = [
        {
            key: value
            for key, value in result.core._last_responses_usage.items()
            if key.endswith("_tokens")
        }
        for result in (older, current)
    ]
    assert counts[1] == counts[0]
    assert counts[0]["output_tokens"] == 3


def test_signed_thinking_is_sent_back_with_a_tool_result(turn, capsys):
    _older, current = _both(
        turn, capsys, lambda: (_response(_thinking(), _tool_use()),)
    )

    assistant = current.calls[1]["messages"][1]
    assert assistant["content"][0]["signature"] == "signed"


def test_computer_actions_keep_their_place_in_the_batch(turn, capsys):
    def steps():
        return (
            _response(
                _tool_use(
                    "toolu_1", name="screenshot", input={}, toolset_name="computer"
                ),
                _tool_use(
                    "toolu_2",
                    name="left_click",
                    input={"coordinate": [1, 2]},
                    toolset_name="computer",
                ),
            ),
        )

    older, current = _both(turn, capsys, steps)

    stored = [
        [
            {key: value for key, value in call.items() if key.startswith("computer_")}
            for call in result.history[1]["tool_calls"]
        ]
        for result in (older, current)
    ]
    assert stored[1] == stored[0]
    assert [call["computer_batch_index"] for call in stored[0]] == [0, 1]


@pytest.fixture
def tool_search(monkeypatch, turn):
    """Claude's own tool search, which is the default for current models."""
    names = ("tool_catalog", "calculator", "read_file", "no_such_tool", "extra_tool")
    monkeypatch.setattr(tools, "get_tool_specs", lambda: _specs(*names))
    monkeypatch.setattr(
        tool_discovery,
        "anthropic_messages_tool_search_variant",
        lambda *_args, **_kwargs: "regex",
    )


def test_native_tool_search_is_unchanged(tool_search, turn, capsys):
    def steps():
        return (
            _response(
                _block(
                    "server_tool_use",
                    id="srv_1",
                    name="tool_search_tool_regex",
                    input={"query": "no_such"},
                ),
                _block(
                    "tool_search_tool_result",
                    tool_use_id="srv_1",
                    content={"type": "tool_search_tool_search_result"},
                ),
                _tool_use(),
            ),
        )

    _older, current = _both(turn, capsys, steps)

    offered = {tool["name"]: tool for tool in current.calls[0]["tools"]}
    assert "tool_catalog" not in offered
    assert any(tool.get("defer_loading") for tool in offered.values())
    replayed = current.calls[1]["messages"][1]["content"]
    assert [block["type"] for block in replayed] == [
        "server_tool_use",
        "tool_search_tool_result",
        "tool_use",
    ]


def test_a_pdf_is_attached_once(turn, capsys):
    messages = [
        {
            "role": "user",
            "content": "Summarize it.",
            "attachments": [
                {
                    "type": "file",
                    "name": "a.pdf",
                    "pages": 1,
                    "mime": "application/pdf",
                    "data_url": "data:application/pdf;base64,JVBERi0xLjQK",
                }
            ],
        }
    ]

    _older, current = _both(turn, capsys, messages=messages)

    content = current.calls[0]["messages"][0]["content"]
    assert [block["type"] for block in content] == ["document", "text"]


def test_a_stored_summary_is_reused(monkeypatch, turn, capsys):
    monkeypatch.setenv("UAGENT_CLAUDE_SERVER_COMPACTION", "1")
    history = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "second"},
    ]
    from uagent.providers.llm_claude import _claude_messages_fingerprint

    prefix = [
        {"role": "user", "content": [{"type": "text", "text": "first"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "reply"}]},
    ]
    state = {
        "block": {"type": "compaction", "content": "Summary.", "signature": "s"},
        "prefix_sha256": _claude_messages_fingerprint(prefix),
        "prefix_count": 2,
        "last_turn_at": 1.0,
    }

    def run(registry):
        return turn(
            registry=registry,
            messages=history,
            model="claude-sonnet-4-6",
            session_id="session",
            _claude_compaction_memo={
                "session_id": "session",
                "state": copy.deepcopy(state),
            },
        )

    older, current = run(False), run(True)

    assert current.calls == older.calls
    assert "Summary." in str(current.calls[0]["messages"][0])
    assert current.core._claude_compaction_memo["state"]["last_turn_at"] > 1.0


def test_a_computer_tool_is_offered_the_same_way(turn, capsys):
    native = {"type": "computer_toolset_20260801", "name": "computer"}

    _older, current = _both(
        turn,
        capsys,
        computer_use_native_tool=native,
        computer_use_native_headers=["computer-use-beta"],
    )

    assert current.calls[0]["extra_headers"] == {"anthropic-beta": "computer-use-beta"}
    assert native in current.calls[0]["tools"]


def test_the_web_host_gets_the_same_messages(turn, capsys):
    def logged(registry):
        messages = []
        turn(
            _response(_thinking(), _text("wait"), _tool_use()),
            registry=registry,
            _is_web=True,
            log_message=lambda message: messages.append(copy.deepcopy(message)),
        )
        return _wire(messages), _blocks(messages), [m.get("type") for m in messages]

    assert logged(True) == logged(False)


def test_an_overflow_is_repeated_with_a_valid_shorter_history(turn, capsys):
    call = {
        "id": "toolu_1",
        "type": "function",
        "function": {"name": "no_such_tool", "arguments": "{}"},
    }
    messages = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "second"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {
            "role": "tool",
            "tool_call_id": "toolu_1",
            "name": "no_such_tool",
            "content": "x" * 5000,
        },
    ]

    current = turn(
        APIStatusError(400, "prompt is too long: 210000 tokens > 200000 maximum"),
        messages=messages,
    )

    assert len(current.calls) == 2
    sent = current.calls[1]["messages"]
    assert "x" * 5000 not in str(sent)
    assert sent[-1]["role"] == "user"
    # Claude refuses a tool call without its result, and the other way round.
    blocks = [block["type"] for message in sent for block in message["content"]]
    assert blocks.count("tool_use") == blocks.count("tool_result")
    assert "second" in str(sent[-1])
    # The stored conversation keeps the result.
    assert "x" * 5000 in str(current.history)


def test_a_failure_of_our_own_code_is_not_paid_for_twice(turn, capsys):
    unknown = _response(_tool_use(name="unknown_member", toolset_name="computer"))

    current = turn(unknown)

    assert len(current.calls) == 1
    assert "unknown_member" in capsys.readouterr().out


def test_a_lost_connection_is_tried_once_more(turn, capsys):
    class APIConnectionError(Exception):
        pass

    lost = APIConnectionError("Connection error.")

    assert len(turn(lost).calls) == 2
    assert len(turn(lost, lost, lost).calls) == 2


def test_a_busy_server_is_asked_again(turn, capsys):
    current = turn(APIStatusError(429, "rate_limit_error"), _response(_text("answer")))

    assert len(current.calls) == 2
    assert current.history[-1]["content"] == "answer"


def test_a_refused_option_is_left_out(turn, capsys):
    def steps():
        return (APIStatusError(400, "cache_control: Extra inputs are not permitted"),)

    _older, current = _both(turn, capsys, steps)

    assert len(current.calls) == 2


def test_other_refusals_end_the_turn(turn, capsys):
    current = turn(APIStatusError(400, "messages: at least one message is required"))

    assert len(current.calls) == 1


def test_an_interrupted_wait_ends_the_turn(turn, capsys):
    _older, current = _both(
        turn, capsys, lambda: (LLMWaitInterrupted("stop requested"),)
    )

    assert len(current.calls) == 1


def _repeated(times, **block):
    return [_response(_tool_use(f"toolu_{i}", **block)) for i in range(times)]


def test_claude_goes_on_after_an_image(turn, capsys):
    def steps():
        return _repeated(1, name="generate_image", input={"prompt": "a cat"})

    _older, current = _both(turn, capsys, steps)

    assert len(current.calls) == 2
    assert current.history[-1]["content"] == "done"


@pytest.mark.parametrize("cycle", [("scroll",), ("left_click", "screenshot")])
def test_repeated_screen_actions_are_not_a_loop(turn, capsys, cycle):
    def steps():
        return [
            _response(
                _tool_use(
                    f"toolu_{index}",
                    name=cycle[index % len(cycle)],
                    input={
                        "coordinate": [1, 2],
                        "scroll_direction": "down",
                        "scroll_amount": 3,
                    },
                    toolset_name="computer",
                )
            )
            for index in range(8)
        ]

    _older, current = _both(turn, capsys, steps)

    assert len(current.calls) == 9


def test_the_same_call_again_and_again_ends_the_turn(turn, capsys):
    """The loop guards of the other providers did not reach Claude before."""
    steps = _repeated(8, name="no_such_tool", input={"n": 1})

    current = turn(*steps)

    assert len(current.calls) == 4
    assert current.core._last_round_reason == "loop_guard"


def test_a_weak_auto_answer_is_not_repeated(monkeypatch, turn, capsys):
    monkeypatch.setenv("UAGENT_REASONING", "auto")
    messages = [{"role": "user", "content": "Analyze the root cause of this bug."}]

    _older, current = _both(
        turn, capsys, lambda: (_response(_text("ok")),), messages=messages
    )

    assert len(current.calls) == 1


def test_structured_output_is_requested(monkeypatch, turn, capsys):
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    monkeypatch.setattr(
        "uagent.providers.claude_runtime.structured_output_request",
        lambda _messages: {
            "type": "json_schema",
            "json_schema": {"name": "reply", "schema": schema, "strict": True},
        },
    )
    monkeypatch.setattr(
        "uagent.runtime.capability_resolver.structured_output_native_enabled",
        lambda *_args, **_kwargs: True,
    )

    _older, current = _both(turn, capsys, model="claude-fable-5-2")

    assert current.calls[0]["output_config"]["format"] == {
        "type": "json_schema",
        "schema": schema,
    }
