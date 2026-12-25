"""Gemini and Vertex AI on the provider registry, compared with the older round.

The stand-in SDK keeps the tests independent of an installation. With
google-genai installed, the same comparisons also run with its real types.
"""

from __future__ import annotations

import copy
import importlib
import importlib.util
import json
import re
import sys
from types import ModuleType, SimpleNamespace

import pytest

from tests.test_registry_chat_parity import SPEC, _Core, _wire
from uagent import core as core_mod
from uagent import llm_errors, tools, uagent_llm
from uagent.runtime import tool_discovery
from uagent.runtime.round_identity import DeterministicTestWorkspaceKeyProvider

MODEL = "gemini-test"
PDF = "data:application/pdf;base64,JVBERi0xLjQ="
PNG = "data:image/png;base64,iVBORw0KGgo="


class _Block:
    """An SDK object: attributes in, a dictionary out."""

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def model_dump(self, **_options):
        return {key: _plain(value) for key, value in vars(self).items()}

    @classmethod
    def from_bytes(cls, *, data, mime_type):
        return cls(inline_data={"data": data, "mime_type": mime_type})


def _plain(value):
    """``value`` as something that compares by content."""
    if hasattr(value, "model_dump"):
        return _plain(value.model_dump(exclude_none=True))
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _stand_in_sdk(monkeypatch):
    google = ModuleType("google")
    google.__path__ = []
    genai = ModuleType("google.genai")
    names = (
        "Part Content Tool FunctionDeclaration GoogleSearch GenerateContentConfig "
        "ThinkingConfig FunctionCallingConfig ToolConfig SafetySetting "
        "AutomaticFunctionCallingConfig"
    ).split()
    categories = "HARASSMENT HATE_SPEECH SEXUALLY_EXPLICIT DANGEROUS_CONTENT".split()
    genai.types = SimpleNamespace(
        **{name: type(name, (_Block,), {}) for name in names},
        HarmBlockThreshold=SimpleNamespace(BLOCK_NONE="none"),
        HarmCategory=SimpleNamespace(
            **{
                f"HARM_CATEGORY_{name}": name
                for name in (*categories, "CIVIC_INTEGRITY")
            }
        ),
    )
    google.genai = genai
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.genai", genai)


def _sdk_is_installed():
    try:
        return importlib.util.find_spec("google.genai") is not None
    except (ImportError, ValueError):
        return False


@pytest.fixture(params=["stand-in", "installed"])
def sdk(request, monkeypatch):
    # Finish loading the real SDK first. If a background thread is still
    # importing it when the stand-in takes its place, that import fails and
    # removes the stand-in from sys.modules.
    try:
        importlib.import_module("google.genai")
    except ImportError:
        pass
    if request.param == "stand-in":
        _stand_in_sdk(monkeypatch)
    elif not _sdk_is_installed():
        pytest.skip("google-genai is not installed")
    return request.param


class APIError(Exception):
    """Shaped like google.genai.errors.APIError."""

    def __init__(self, code, status, message, *, http=True):
        super().__init__(f"{code} {status}. {message}")
        self.code = code
        self.status = status
        self.message = message
        self.details = {"error": {"code": code, "message": message}}
        self.response = (
            SimpleNamespace(status_code=code, text=message, headers={})
            if http
            else None
        )


MODEL_TURN = "Requests ending with a model turn are not supported."


def _text(text="done"):
    return _Block(text=text)


def _thought(text="think"):
    return _Block(text=text, thought=True)


def _call(name="no_such_tool", call_id="fc_1", **args):
    return _Block(function_call=_Block(name=name, args=args or {"a": "x"}, id=call_id))


USAGE = {
    "prompt_token_count": 100,
    "cached_content_token_count": 40,
    "candidates_token_count": 10,
    "thoughts_token_count": 5,
    "total_token_count": 115,
}


def _reply(*parts, usage=True):
    content = _Block(role="model", parts=list(parts))
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=content, finish_reason="STOP")],
        usage_metadata=SimpleNamespace(**USAGE) if usage else None,
        response_id="response_1",
        model_version=MODEL,
    )


def _interaction(*steps, status="completed", **fields):
    return SimpleNamespace(
        id="interaction_1",
        status=status,
        steps=list(steps),
        usage=SimpleNamespace(
            total_input_tokens=100, total_output_tokens=10, total_tokens=110
        ),
        **fields,
    )


def _step_text(text="done"):
    return {"type": "model_output", "content": [{"type": "text", "text": text}]}


def _step_thought(text="think"):
    return {
        "type": "thought",
        "signature": "signed",
        "summary": [{"type": "text", "text": text}],
    }


def _step_call(name="no_such_tool", call_id="fc_1", **args):
    arguments = args or {"a": "x"}
    return {
        "type": "function_call",
        "id": call_id,
        "name": name,
        "arguments": arguments,
    }


class _HostCore(_Core):
    """The Stop button of the real core module."""

    interrupt_lock = core_mod.interrupt_lock

    @property
    def interrupt_requested(self):
        return core_mod.interrupt_requested


def _specs(*names):
    specs = []
    for name in names:
        spec = copy.deepcopy(SPEC)
        spec["function"]["name"] = name
        specs.append(spec)
    return specs


@pytest.fixture(params=["gemini", "vertexai"])
def provider(request):
    return request.param


@pytest.fixture(params=["streaming", "complete"])
def streaming(request, monkeypatch):
    monkeypatch.setenv("UAGENT_STREAMING", "1" if request.param == "streaming" else "0")
    return request.param == "streaming"


@pytest.fixture
def turn(monkeypatch, sdk):
    monkeypatch.setenv("UAGENT_STREAMING", "0")
    monkeypatch.setenv("UAGENT_GEMINI_CACHE", "0")
    monkeypatch.setenv("UAGENT_GEMINI_API_MODE", "generate_content")
    for name in (
        "UAGENT_REASONING",
        "UAGENT_RESPONSES",
        "UAGENT_GEMINI_WEB_SEARCH",
        "UAGENT_VERBOSITY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(core_mod, "tools_enabled", True)
    monkeypatch.setattr(tools, "get_tool_specs", lambda: _specs("no_such_tool"))
    # Tools that other tests loaded must not be unloaded in between.
    monkeypatch.setattr(uagent_llm, "_LOADED_SINGLE_TOOLS", set())
    monkeypatch.setattr(core_mod, "interrupt_requested", False)
    monkeypatch.setattr(llm_errors.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )
    older_adapter = uagent_llm.run_legacy_provider_outcome

    def run(
        *steps,
        registry=True,
        provider="gemini",
        messages=None,
        cache=None,
        **core_attributes,
    ):
        monkeypatch.setenv("UAGENT_PROVIDER", provider)
        monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY", "" if registry else "off")
        older: list[bool] = []

        def counted_adapter(**kwargs):
            older.append(True)
            return older_adapter(**kwargs)

        monkeypatch.setattr(uagent_llm, "run_legacy_provider_outcome", counted_adapter)
        monkeypatch.setattr(
            uagent_llm, "_init_gemini_cache", lambda **_kwargs: (None, cache)
        )
        calls: list[dict] = []
        pending = list(steps)

        def answer(default, **kwargs):
            calls.append(copy.deepcopy(_plain(kwargs)))
            step = pending.pop(0) if pending else default
            if isinstance(step, BaseException):
                raise step
            return step

        def generate(**kwargs):
            step = answer(_reply(_text()), **kwargs)
            return step[-1] if isinstance(step, list) else step

        def generate_stream(**kwargs):
            # The SDK sends the request when the first chunk is read.
            step = answer(_reply(_text()), **kwargs)
            for chunk in step if isinstance(step, list) else [step]:
                if isinstance(chunk, BaseException):
                    raise chunk
                yield chunk

        client = SimpleNamespace(
            models=SimpleNamespace(
                generate_content=generate, generate_content_stream=generate_stream
            ),
            interactions=SimpleNamespace(
                create=lambda **kwargs: answer(_interaction(_step_text()), **kwargs)
            ),
        )
        core = _HostCore()
        core.logged = []
        core.log_message = core.logged.append
        core.print_stream_delta = lambda text: print(text, end="")
        vars(core).update(core_attributes)
        monkeypatch.setattr(core_mod, "responses_state", core.responses_state)
        history = copy.deepcopy(messages or [{"role": "user", "content": "hello"}])
        files: list[str] = []
        uagent_llm.run_llm_rounds(
            provider,
            client,
            MODEL,
            history,
            core=core,
            make_client_fn=lambda _core: (provider, client, MODEL),
            append_result_to_outfile_fn=files.append,
            try_open_images_from_text_fn=lambda _text: None,
        )
        assert bool(older) is not registry
        return SimpleNamespace(
            calls=calls, history=history, core=core, files=files, provider=provider
        )

    return run


def _comparable(value):
    """``value`` without the random part of a tool-call ID."""
    text = json.dumps(value, default=repr, sort_keys=True)
    return json.loads(re.sub(r"gemini_discovery_\w+", "gemini_discovery", text))


def _state(core):
    usage = getattr(core, "_last_responses_usage", None) or {}
    return {
        "labels": core.labels,
        "catalog": getattr(core, "_gemini_tool_catalog_ready", None),
        "refresh": getattr(core, "_gemini_cache_needs_refresh", None),
        "usage": {key: usage[key] for key in usage if type(usage[key]) is int},
    }


def _both(turn, capsys, make_steps=lambda: (), **kwargs):
    """Run both rounds and compare everything a user or Gemini can see."""
    capsys.readouterr()
    older = turn(*make_steps(), registry=False, **kwargs)
    older.shown = capsys.readouterr().out
    current = turn(*make_steps(), **kwargs)
    current.shown = capsys.readouterr().out
    assert _comparable(current.calls) == _comparable(older.calls)
    assert _comparable(_wire(current.history)) == _comparable(_wire(older.history))
    dumps = [
        [message.get("_gemini_content") for message in result.history]
        for result in (older, current)
    ]
    assert _comparable(dumps[1]) == _comparable(dumps[0])
    assert _comparable(current.core.logged) == _comparable(older.core.logged)
    assert current.shown == older.shown
    assert _state(current.core) == _state(older.core)
    return older, current


REPLIES = {
    "text": lambda: [_reply(_text())],
    "thought": lambda: [_reply(_thought(), _text())],
    "chunks": lambda: [
        [_reply(_text("one "), usage=False), _reply(_text("two"), usage=True)]
    ],
    "tool": lambda: [_reply(_call())],
    "text and tools": lambda: [
        _reply(_text("wait"), _call(), _call(call_id="fc_2", a="y"))
    ],
    "the same call twice": lambda: [_reply(_call(), _call(call_id="fc_2"))],
    "image": lambda: [_reply(_call("generate_image", prompt="a cat"))],
}


@pytest.mark.parametrize("reply", REPLIES)
def test_the_reply_is_read_the_same_way(turn, streaming, provider, capsys, reply):
    _older, current = _both(turn, capsys, REPLIES[reply], provider=provider)

    asks_again = reply not in {"text", "thought", "chunks"}
    assert len(current.calls) == (2 if asks_again else 1)


@pytest.mark.parametrize("reasoning", ["", "off", "low", "high", "auto"])
@pytest.mark.parametrize("model", ["gemini-2.5-flash", "gemini-3-pro-preview"])
def test_the_request_is_unchanged(
    monkeypatch, turn, provider, capsys, reasoning, model
):
    monkeypatch.setattr(sys.modules[__name__], "MODEL", model)
    monkeypatch.setenv("UAGENT_REASONING", reasoning)
    monkeypatch.setenv("UAGENT_VERBOSITY", "low")
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply"},
        {
            "role": "user",
            "content": "Please analyze the design of this picture",
            "attachments": [
                {"name": "a.png", "mime": "image/png", "data_url": PNG},
                {
                    "type": "file",
                    "name": "a.pdf",
                    "pages": 1,
                    "native": True,
                    "mime": "application/pdf",
                    "data_url": PDF,
                },
            ],
        },
    ]

    _both(turn, capsys, provider=provider, messages=messages)


def test_the_cached_content_is_used(turn, streaming, provider, capsys):
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "hello"},
    ]

    _older, current = _both(
        turn, capsys, provider=provider, messages=messages, cache="cachedContents/1"
    )

    assert current.calls[0]["config"]["cached_content"] == "cachedContents/1"
    assert "tools" not in current.calls[0]["config"]


@pytest.fixture
def catalog(monkeypatch, turn):
    monkeypatch.setattr(
        tools, "get_tool_specs", lambda: _specs("tool_catalog", "no_such_tool")
    )


def test_thoughts_alone_lead_to_the_tool_catalog(
    catalog, turn, streaming, provider, capsys
):
    _older, current = _both(
        turn, capsys, lambda: [_reply(_thought())], provider=provider
    )

    call = current.history[1]["tool_calls"][0]
    assert call["function"]["name"] == "tool_catalog"
    assert json.loads(call["function"]["arguments"]) == {"query": "hello"}
    # The reply is used as it is, not asked for once more.
    assert len(current.calls) == 2


def test_the_model_can_ask_for_the_catalog_itself(catalog, turn, streaming, capsys):
    _older, current = _both(
        turn, capsys, lambda: [_reply(_call("tool_catalog", query="files"))]
    )

    assert current.core._gemini_tool_catalog_ready is True
    names = [
        [
            declaration["name"]
            for tool in call["config"]["tools"]
            for declaration in tool.get("function_declarations", ())
        ]
        for call in current.calls
    ]
    assert names[0] == ["tool_catalog"]
    assert "no_such_tool" in names[1]


@pytest.mark.parametrize("is_web", [False, True])
def test_the_hosts_get_the_same_output(turn, streaming, capsys, is_web):
    def steps():
        return [_reply(_thought(), _text("wait"), _call()), _reply(_text())]

    _both(turn, capsys, steps, _is_web=is_web)


INTERACTIONS = {
    "text": lambda: [_interaction(_step_thought(), _step_text())],
    "tool": lambda: [_interaction(_step_thought(), _step_call())],
    "continuation": lambda: [
        _interaction(
            _step_thought(), status="requires_continuation", continuation_token="next"
        ),
        _interaction(_step_text()),
    ],
}


@pytest.fixture
def interactions(monkeypatch, turn):
    monkeypatch.setenv("UAGENT_GEMINI_API_MODE", "interactions")


@pytest.mark.parametrize("search", [False, True])
@pytest.mark.parametrize("reply", INTERACTIONS)
def test_the_interactions_api_is_unchanged(
    monkeypatch, interactions, turn, streaming, provider, capsys, reply, search
):
    monkeypatch.setattr(
        tools, "get_tool_specs", lambda: _specs("tool_catalog", "no_such_tool")
    )
    monkeypatch.setattr(
        tool_discovery,
        "gemini_interactions_tool_retrieval_enabled",
        lambda *_args: search,
    )

    _both(
        turn,
        capsys,
        INTERACTIONS[reply],
        provider=provider,
        _is_web=streaming,
    )


def test_signed_thoughts_are_sent_back(interactions, turn, streaming, capsys):
    _older, current = _both(turn, capsys, INTERACTIONS["tool"])

    assert _step_thought() in current.calls[1]["input"]


# From here on the registry differs from the older round on purpose.


@pytest.mark.parametrize("http", [True, False])
@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_a_refusal_ends_the_turn(turn, streaming, provider, capsys, code, http):
    current = turn(
        APIError(code, "SOME_STATUS", "not possible", http=http), provider=provider
    )

    assert len(current.calls) == 1
    assert current.core._last_round_reason == "error"
    # The older round stored the error of a stream as the answer.
    assert len(current.history) == 1
    assert "not possible" in capsys.readouterr().out


@pytest.mark.parametrize("code", [429, 500, 503])
def test_a_busy_server_is_asked_again(turn, streaming, provider, code):
    current = turn(APIError(code, "BUSY", "try later"), provider=provider)

    assert len(current.calls) == 2
    assert current.history[-1]["content"] == "done"


def test_a_lost_connection_is_tried_once_more(turn, streaming):
    current = turn(*[ConnectionError("reset") for _ in range(3)])

    assert len(current.calls) == 2
    assert current.core._last_round_reason == "error"


def test_a_started_answer_is_kept_when_the_stream_breaks(monkeypatch, turn, capsys):
    monkeypatch.setenv("UAGENT_STREAMING", "1")

    _older, current = _both(
        turn, capsys, lambda: [[_reply(_text("one ")), ConnectionError("reset")]]
    )

    assert current.history[-1]["content"].startswith("one ")
    assert len(current.calls) == 1


def test_a_blocked_answer_is_explained(monkeypatch, turn, capsys):
    monkeypatch.setenv("UAGENT_STREAMING", "1")

    _both(turn, capsys, lambda: [[RuntimeError("blocked by safety")]])


CONVERSATION = [
    {"role": "system", "content": "rules"},
    {"role": "user", "content": "first"},
    {"role": "assistant", "content": "reply"},
    {"role": "user", "content": "second"},
]


def test_a_refused_model_turn_is_repaired_in_two_steps(turn, streaming, provider):
    messages = copy.deepcopy(CONVERSATION)
    # The SDK keeps signatures as bytes, which a round plan cannot contain.
    messages[2]["_gemini_content"] = {
        "role": "model",
        "parts": [{"text": "reply", "thought_signature": b"signed"}],
    }
    current = turn(
        APIError(400, "INVALID_ARGUMENT", MODEL_TURN),
        APIError(400, "INVALID_ARGUMENT", MODEL_TURN),
        provider=provider,
        messages=messages,
        cache="cachedContents/1",
    )

    assert len(current.calls) == 3
    assert "cached_content" in current.calls[0]["config"]
    for call in current.calls[1:]:
        assert "cached_content" not in call["config"]
        assert "rules" in call["config"]["system_instruction"]
        assert "Continue." in str(call["contents"][-1])
    assert "reply" in str(current.calls[1]["contents"])
    assert "reply" not in str(current.calls[2]["contents"])
    assert "second" in str(current.calls[2]["contents"])
    assert current.core._gemini_cache_needs_refresh is True
    assert current.history[-1]["content"] == "done"
    assert "Continue." not in str(current.history)


def test_an_unsupported_thinking_level_is_raised(monkeypatch, turn, streaming):
    monkeypatch.setenv("UAGENT_REASONING", "minimal")
    refusal = "Thinking level MINIMAL is not supported for this model"

    current = turn(APIError(400, "INVALID_ARGUMENT", refusal))

    assert len(current.calls) == 2
    assert "medium" in str(current.calls[1]["config"]["thinking_config"]).lower()


def test_an_overflow_is_repeated_with_less_history(turn, streaming, capsys):
    call = {
        "id": "fc_1",
        "type": "function",
        "function": {"name": "no_such_tool", "arguments": "{}"},
    }
    messages = [
        *CONVERSATION,
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {
            "role": "tool",
            "tool_call_id": "fc_1",
            "name": "no_such_tool",
            "content": "x" * 5000,
        },
    ]
    refusal = "The input token count exceeds the maximum number of tokens allowed"

    current = turn(
        APIError(400, "INVALID_ARGUMENT", refusal),
        messages=messages,
        cache="cachedContents/1",
    )

    assert len(current.calls) == 2
    sent = current.calls[1]
    assert "x" * 5000 not in str(sent)
    assert "function_call'" not in str(sent["contents"])
    assert "second" in str(sent["contents"][-1])
    # The cached content had the system prompt; now the request has it.
    assert "cached_content" not in sent["config"]
    assert "rules" in sent["config"]["system_instruction"]
    assert "x" * 5000 in str(current.history)


def test_an_incomplete_interaction_is_not_paid_for_twice(interactions, turn, capsys):
    current = turn(_interaction(status="budget_exceeded"))

    assert len(current.calls) == 1
    assert "budget_exceeded" in capsys.readouterr().out


def test_an_answer_of_a_stream_reaches_the_output_file(turn, streaming):
    assert turn().files == ["done"]


def test_stop_ends_the_turn(turn, streaming):
    def steps():
        def chunks():
            yield _reply(_text("one "))
            core_mod.interrupt_requested = True
            yield _reply(_text("two"))

        class _Stopping(list):
            def __iter__(self):
                return chunks()

        return [_Stopping([_reply(_text())])] if streaming else [_Stopped()]

    class _Stopped:
        """A complete reply that arrives after Stop."""

        usage_metadata = None

        @property
        def candidates(self):
            core_mod.interrupt_requested = True
            return []

    results = [turn(*steps(), registry=registry) for registry in (False, True)]

    assert [len(result.calls) for result in results] == [1, 1]
    assert [_wire(result.history) for result in results] == [
        [{"role": "user", "content": "hello"}]
    ] * 2
    assert core_mod.interrupt_requested is False


def test_an_empty_answer_is_asked_for_once_more(turn, streaming):
    current = turn(_reply())

    assert len(current.calls) == 2
    assert [message["role"] for message in current.history] == ["user", "assistant"]


def test_the_same_call_again_and_again_ends_the_turn(turn, streaming):
    current = turn(*[_reply(_call(call_id=f"fc_{i}")) for i in range(8)])

    assert len(current.calls) == 4
    assert current.core._last_round_reason == "loop_guard"


def test_repeated_screen_actions_are_not_a_loop(turn, streaming, capsys):
    def steps():
        return [_reply(_call("computer", f"fc_{i}", action="wait")) for i in range(8)]

    _older, current = _both(turn, capsys, steps)

    assert len(current.calls) == 9
