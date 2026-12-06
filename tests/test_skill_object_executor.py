"""PR4 of the object-oriented skills design: the production
prompt executor (runtime/skill_object_executor.py).

The executor is driven with a FAKE LLM client (no network): the
module's ``make_client`` is monkeypatched to return it. Coverage:
the no-tools single round, a declared-tool round trip through the
(stubbed) existing tool router, fail-closed denial of undeclared
tools, host cancellation, the tool-turn bound, and the pinned
schemas quoted into the prompt.
"""

from __future__ import annotations

import concurrent.futures
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent.runtime import skill_object_executor
from uagent.runtime.session_store import SessionStore
from uagent.runtime.skill_object_runtime import (
    MethodExecutionRequest,
    SkillObjectRuntime,
)
from uagent.tools._tool_load_util import _PINNED_TOOLS, _TOOL_LEASES
from uagent.tools.context import ToolCallbacks
from uagent.tools.skill_history import _ACTIVE_SKILL_PINNED_TOOLS

# ------------------------------
# Fake LLM client (Chat Completions shape)
# ------------------------------


class _FakeToolCall:
    def __init__(self, name: str, arguments: str, call_id: str = "call-1"):
        self.id = call_id
        self.type = "function"
        self.function = SimpleNamespace(name=name, arguments=arguments)


class _FakeMessage:
    def __init__(self, content=None, tool_calls=None, reasoning_content=None):
        self.content = content
        self.tool_calls = tool_calls
        self.reasoning_content = reasoning_content


class _FakeCompletions:
    def __init__(self, messages: list[_FakeMessage]):
        self._queue = list(messages)
        self.requests: list[dict] = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        message = self._queue.pop(0)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)


class _FakeClient:
    """No ``responses`` attribute: the executor takes the Chat
    Completions path, as for most OpenAI-compatible providers."""

    def __init__(self, messages: list[_FakeMessage]):
        self.chat = SimpleNamespace(completions=_FakeCompletions(messages))

    @property
    def requests(self) -> list[dict]:
        return self.chat.completions.requests


def _install_client(monkeypatch, client: _FakeClient) -> None:
    monkeypatch.setattr(
        skill_object_executor,
        "make_client",
        lambda cb: ("openai", client, "fake-model"),
    )


def _callbacks(cancelled: bool = False) -> ToolCallbacks:
    return ToolCallbacks(is_cancelled=lambda: cancelled)


def _request(**overrides) -> MethodExecutionRequest:
    base = dict(
        instance_id="inst-1",
        session_id="sess-1",
        skill_name="greeter",
        method_name="greet",
        body="# Greet\nGreet the named person.",
        inputs={"name": "Ada"},
        state={"greetings": 0},
        tools=(),
        principal_id=None,
        room_id=None,
    )
    base.update(overrides)
    return MethodExecutionRequest(**base)


@pytest.fixture(autouse=True)
def _clean_tool_pins():
    _PINNED_TOOLS.clear()
    _TOOL_LEASES.clear()
    _ACTIVE_SKILL_PINNED_TOOLS.clear()
    yield
    _PINNED_TOOLS.clear()
    _TOOL_LEASES.clear()
    _ACTIVE_SKILL_PINNED_TOOLS.clear()


# ------------------------------
# (a) No tools: a single round
# ------------------------------


def test_executor_no_tools_single_round(monkeypatch):
    client = _FakeClient(
        [
            _FakeMessage(
                content=(
                    '{"result": {"text": "Hello, Ada!"},'
                    ' "state_update": {"greetings": 1}}'
                )
            )
        ]
    )
    _install_client(monkeypatch, client)
    executor = skill_object_executor.make_prompt_executor(_callbacks())

    out = executor(_request())

    assert out == {
        "result": {"text": "Hello, Ada!"},
        "state_update": {"greetings": 1},
    }
    assert len(client.requests) == 1
    # No declared tools: nothing is offered to the model.
    assert "tools" not in client.requests[0]
    # The system prompt is the method body, verbatim.
    assert client.requests[0]["messages"][0] == {
        "role": "system",
        "content": "# Greet\nGreet the named person.",
    }


# ------------------------------
# (b) A declared tool round trip
# ------------------------------


def _stub_router(monkeypatch, result: str = "true-marker"):
    calls: list[tuple[str, dict]] = []

    def fake_run_tool(name, args):
        calls.append((name, args))
        return result

    spec = {
        "type": "function",
        "function": {
            "name": "file_exists",
            "description": "Check a path exists.",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    monkeypatch.setattr("uagent.tools.run_tool", fake_run_tool)
    monkeypatch.setattr("uagent.tools.get_tool_specs", lambda: [spec])
    return calls


def test_executor_declared_tool_round_trip(monkeypatch):
    router_calls = _stub_router(monkeypatch)
    client = _FakeClient(
        [
            _FakeMessage(
                tool_calls=[_FakeToolCall("file_exists", '{"path": "/tmp/x"}')]
            ),
            _FakeMessage(content='{"result": {"text": "exists"}}'),
        ]
    )
    _install_client(monkeypatch, client)
    executor = skill_object_executor.make_prompt_executor(_callbacks())

    out = executor(_request(tools=("file_exists",)))

    assert out == {"result": {"text": "exists"}}
    # The declared tool was dispatched through the existing router.
    assert router_calls == [("file_exists", {"path": "/tmp/x"})]
    # Exactly the declared tool's spec was offered.
    offered = client.requests[0]["tools"]
    assert [s["function"]["name"] for s in offered] == ["file_exists"]
    # The tool result came back to the model as a tool message.
    second = client.requests[1]["messages"]
    tool_messages = [m for m in second if m.get("role") == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0]["content"] == "true-marker"
    assert tool_messages[0]["tool_call_id"] == "call-1"


# ------------------------------
# (c) An undeclared tool is denied, never dispatched
# ------------------------------


def test_executor_undeclared_tool_denied(monkeypatch):
    router_calls = _stub_router(monkeypatch)
    client = _FakeClient(
        [
            _FakeMessage(
                tool_calls=[_FakeToolCall("rm_rf", '{"path": "/"}', "call-9")]
            ),
            _FakeMessage(content='{"result": {"text": "done"}}'),
        ]
    )
    _install_client(monkeypatch, client)
    executor = skill_object_executor.make_prompt_executor(_callbacks())

    out = executor(_request(tools=("file_exists",)))

    assert out == {"result": {"text": "done"}}
    # The undeclared tool never reached the router.
    assert router_calls == []
    # The model was told, as a tool result, that it is not available.
    second = client.requests[1]["messages"]
    tool_messages = [m for m in second if m.get("role") == "tool"]
    assert len(tool_messages) == 1
    denial = json.loads(tool_messages[0]["content"])
    assert denial["status"] == "blocked"
    assert denial["reason"] == "tool_not_declared"


# ------------------------------
# (d) Cancellation
# ------------------------------


def test_executor_cancellation(monkeypatch):
    client = _FakeClient([_FakeMessage(content='{"result": {}}')])
    _install_client(monkeypatch, client)
    executor = skill_object_executor.make_prompt_executor(_callbacks(cancelled=True))

    with pytest.raises(concurrent.futures.CancelledError):
        executor(_request())
    # Cancellation is polled before the first round: no LLM call.
    assert client.requests == []


# ------------------------------
# (e) The tool-turn bound
# ------------------------------


def test_executor_turn_limit(monkeypatch):
    monkeypatch.setattr(skill_object_executor, "MAX_TOOL_TURNS", 3)
    _stub_router(monkeypatch, result="ok")
    client = _FakeClient(
        [
            _FakeMessage(tool_calls=[_FakeToolCall("file_exists", "{}", f"call-{i}")])
            for i in range(10)
        ]
    )
    _install_client(monkeypatch, client)
    executor = skill_object_executor.make_prompt_executor(_callbacks())

    with pytest.raises(RuntimeError, match="tool turns"):
        executor(_request(tools=("file_exists",)))
    assert len(client.requests) == 3


# ------------------------------
# (d2) Cancellation landing during the final provider round
# ------------------------------


class _CancellingCompletions(_FakeCompletions):
    """Sets the cancellation flag while the request is 'in flight',
    then returns a final (tool-call-free) response."""

    def __init__(self, messages, flag):
        super().__init__(messages)
        self._flag = flag

    def create(self, **kwargs):
        self._flag["cancelled"] = True
        return super().create(**kwargs)


def test_executor_cancellation_after_final_response(monkeypatch):
    flag = {"cancelled": False}
    client = _FakeClient([])
    client.chat.completions = _CancellingCompletions(
        [_FakeMessage(content='{"result": {"text": "done"}}')], flag
    )
    _install_client(monkeypatch, client)
    callbacks = ToolCallbacks(is_cancelled=lambda: flag["cancelled"])
    executor = skill_object_executor.make_prompt_executor(callbacks)

    # The final response is NOT accepted: the recheck after the
    # provider call raises instead of letting the runtime persist
    # any state_update as a success.
    with pytest.raises(concurrent.futures.CancelledError):
        executor(_request())
    assert len(client.requests) == 1


# ------------------------------
# (d3) Reasoning content is carried across native tool rounds
# ------------------------------


def test_executor_preserves_reasoning_content_on_tool_rounds(monkeypatch):
    _stub_router(monkeypatch)
    client = _FakeClient(
        [
            _FakeMessage(
                tool_calls=[_FakeToolCall("file_exists", '{"path": "/tmp/x"}')],
                reasoning_content="thinking about the path",
            ),
            _FakeMessage(content='{"result": {"text": "exists"}}'),
        ]
    )
    _install_client(monkeypatch, client)
    executor = skill_object_executor.make_prompt_executor(_callbacks())

    out = executor(_request(tools=("file_exists",)))

    assert out == {"result": {"text": "exists"}}
    # Reasoning models (DeepSeek) reject the next request when the
    # assistant tool-call message omits the reasoning_content the
    # model returned with that call, so it is sent back verbatim.
    second = client.requests[1]["messages"]
    assistant = [m for m in second if m.get("role") == "assistant"]
    assert len(assistant) == 1
    assert assistant[0]["reasoning_content"] == "thinking about the path"


# ------------------------------
# (d4) Responses rounds drop environment-injected hosted tools
# ------------------------------


def test_responses_round_filters_env_web_search_tool(monkeypatch):
    import uagent.providers.llm_openai_responses as responses_mod
    import uagent.providers.responses_common as responses_common

    declared_spec = {
        "type": "function",
        "function": {
            "name": "file_exists",
            "description": "Check a path exists.",
            "parameters": {"type": "object", "properties": {}},
        },
    }

    def fake_build(messages, **kwargs):
        # Mirror the shared builder: the declared function tool
        # PLUS the hosted web_search tool the environment opted
        # into (UAGENT_OPENAI_WEB_SEARCH=1).
        return (
            "sys",
            [{"role": "user", "content": "hi"}],
            [
                {"type": "web_search"},
                {
                    "type": "function",
                    "name": "file_exists",
                    "description": "Check a path exists.",
                    "parameters": {"type": "object", "properties": {}},
                },
            ],
        )

    monkeypatch.setattr(responses_mod, "build_responses_request", fake_build)
    monkeypatch.setattr(
        responses_common,
        "parse_responses_response",
        lambda response: ('{"result": {}}', None, [], None, []),
    )
    captured: dict = {}

    class _FakeResponses:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace()

    client = SimpleNamespace(responses=_FakeResponses())

    text, calls, reasoning = skill_object_executor._call_responses_round(
        client, "fake-model", "sys", [], [declared_spec], 10.0, "openai"
    )

    assert text == '{"result": {}}'
    assert calls == []
    # The hosted tool executes server-side and could never be
    # blocked by the declared-name check, so it must not be offered
    # at all: only the declared function tool remains.
    assert [t.get("name") for t in captured["tools"]] == ["file_exists"]


def test_chat_round_uses_shared_model_capability_helpers():
    # gpt-6-* is a reasoning family the shared llmcapa helpers
    # recognise (deterministic prefixes, catalog as fallback); a
    # hard-coded gpt-5/o-series check sent max_tokens + temperature
    # instead and the request failed.
    client = _FakeClient([_FakeMessage(content='{"result": {}}')])
    text, calls, reasoning = skill_object_executor._call_chat_round(
        client, "gpt-6-luna", "sys", [], [], 10.0, "openai"
    )
    assert text == '{"result": {}}'
    (request,) = client.requests
    assert request["max_completion_tokens"] == 4000
    assert "max_tokens" not in request
    assert "temperature" not in request

    # A modern non-reasoning model separates the two questions:
    # max_completion_tokens, but temperature is still accepted.
    client = _FakeClient([_FakeMessage(content='{"result": {}}')])
    skill_object_executor._call_chat_round(
        client, "gpt-4o", "sys", [], [], 10.0, "openai"
    )
    (request,) = client.requests
    assert request["max_completion_tokens"] == 4000
    assert request["temperature"] == 0.2


def test_responses_round_restores_declared_search_web(monkeypatch):
    import uagent.providers.llm_openai_responses as responses_mod
    import uagent.providers.responses_common as responses_common

    declared_spec = {
        "type": "function",
        "function": {
            "name": "search_web",
            "description": "Search the web locally.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
            },
        },
    }

    def fake_build(messages, **kwargs):
        # Mirror the shared builder with web search enabled: the
        # hosted tool is added AND the declared local search_web
        # function is suppressed in its favour.
        return (
            "sys",
            [{"role": "user", "content": "hi"}],
            [{"type": "web_search"}],
        )

    monkeypatch.setattr(responses_mod, "build_responses_request", fake_build)
    monkeypatch.setattr(
        responses_common,
        "parse_responses_response",
        lambda response: ('{"result": {}}', None, [], None, []),
    )
    captured: dict = {}

    class _FakeResponses:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace()

    client = SimpleNamespace(responses=_FakeResponses())

    text, calls, reasoning = skill_object_executor._call_responses_round(
        client, "fake-model", "sys", [], [declared_spec], 10.0, "openai"
    )

    assert text == '{"result": {}}'
    # The hosted tool is gone (undeclared, server-side), but the
    # declared local search_web the builder suppressed is restored
    # from its spec instead of leaving the method with no search.
    assert captured["tools"] == [
        {
            "type": "function",
            "name": "search_web",
            "description": "Search the web locally.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
            },
        }
    ]


# ------------------------------
# Compat providers: final JSON, cancellation, Gemini timeout
# ------------------------------


class _FakeClaudeMessages:
    def __init__(self, texts: list[str], flag=None):
        self._queue = list(texts)
        self._flag = flag
        self.requests: list[dict] = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        if self._flag is not None:
            self._flag["cancelled"] = True
        text = self._queue.pop(0)
        return SimpleNamespace(content=[SimpleNamespace(text=text)])


def _install_claude(monkeypatch, messages: _FakeClaudeMessages):
    client = SimpleNamespace(messages=messages)
    monkeypatch.setattr(
        skill_object_executor,
        "make_client",
        lambda cb: ("claude", client, "fake-model"),
    )
    return client


def test_executor_compat_final_json_with_function_like_text(monkeypatch):
    messages = _FakeClaudeMessages(
        ['{"result": {"text": "Use print() to write output"}}']
    )
    _install_claude(monkeypatch, messages)
    executor = skill_object_executor.make_prompt_executor(_callbacks())

    out = executor(_request())

    # The function-like text inside the result is data, not a tool
    # request: the call finishes in one round.
    assert out == {"result": {"text": "Use print() to write output"}}
    assert len(messages.requests) == 1


def test_executor_compat_cancellation_after_final_response(monkeypatch):
    flag = {"cancelled": False}
    messages = _FakeClaudeMessages(['{"result": {"text": "done"}}'], flag=flag)
    _install_claude(monkeypatch, messages)
    callbacks = ToolCallbacks(is_cancelled=lambda: flag["cancelled"])
    executor = skill_object_executor.make_prompt_executor(callbacks)

    with pytest.raises(concurrent.futures.CancelledError):
        executor(_request())
    assert len(messages.requests) == 1


def test_executor_gemini_timeout_goes_through_http_options():
    captured: dict = {}

    def fake_generate_content(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(text='{"result": {}}')

    client = SimpleNamespace(
        models=SimpleNamespace(generate_content=fake_generate_content)
    )

    out = skill_object_executor._call_single_round(
        "gemini", client, "fake-model", "system", "user", 2.5
    )

    assert out == '{"result": {}}'
    config = captured["config"]
    # GenerateContentConfig rejects a bare ``timeout`` field; the
    # timeout must arrive via HttpOptions, in milliseconds.
    assert config.http_options is not None
    assert config.http_options.timeout == 2500


# ------------------------------
# Compat transports: xAI SDK (grok), Messages API (openrouter),
# structured JSON arguments
# ------------------------------


class _FakeXaiChat:
    """xai_sdk shape: chat.create(...) returns an object whose
    sample() yields the reply; there is no completions surface."""

    def __init__(self, text: str):
        self._text = text
        self.requests: list[dict] = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        text = self._text
        return SimpleNamespace(sample=lambda: SimpleNamespace(content=text))


def test_executor_grok_xai_sdk_client(monkeypatch):
    chat = _FakeXaiChat('{"result": {"text": "hi"}}')
    client = SimpleNamespace(chat=chat)
    monkeypatch.setattr(
        skill_object_executor,
        "make_client",
        lambda cb: ("grok", client, "fake-model"),
    )
    executor = skill_object_executor.make_prompt_executor(_callbacks())

    out = executor(_request())

    assert out == {"result": {"text": "hi"}}
    assert len(chat.requests) == 1
    assert chat.requests[0]["model"] == "fake-model"


def test_executor_openrouter_messages_api_uses_messages_client(monkeypatch):
    monkeypatch.setenv("UAGENT_OPENROUTER_API", "messages")
    messages = _FakeClaudeMessages(['{"result": {"text": "via messages"}}'])
    # A Messages client has no chat.completions surface at all:
    # taking the native loop would fail outright.
    client = SimpleNamespace(messages=messages)
    monkeypatch.setattr(
        skill_object_executor,
        "make_client",
        lambda cb: ("openrouter", client, "fake-model"),
    )
    executor = skill_object_executor.make_prompt_executor(_callbacks())

    out = executor(_request())

    assert out == {"result": {"text": "via messages"}}
    assert len(messages.requests) == 1


def test_parse_compat_tool_calls_preserves_structured_args():
    text = (
        'git_ops({"command": "add", "args": ["README.md", "a (b).txt"], '
        '"opts": {"force": true}})'
    )
    assert skill_object_executor._parse_compat_tool_calls(text) == [
        (
            "git_ops",
            {
                "command": "add",
                "args": ["README.md", "a (b).txt"],
                "opts": {"force": True},
            },
        )
    ]


def test_parse_compat_tool_calls_string_with_parens_and_escapes():
    text = r'note({"text": "call print() then say \"hi (there)\""})'
    assert skill_object_executor._parse_compat_tool_calls(text) == [
        ("note", {"text": 'call print() then say "hi (there)"'})
    ]


def test_parse_compat_tool_calls_legacy_scalar_form():
    text = 'file_exists(path="/tmp/x", count=3, ratio=1.5, flag=True, other=None)'
    assert skill_object_executor._parse_compat_tool_calls(text) == [
        (
            "file_exists",
            {
                "path": "/tmp/x",
                "count": 3,
                "ratio": 1.5,
                "flag": True,
                "other": None,
            },
        )
    ]


def test_executor_compat_prompt_includes_declared_tool_schemas(monkeypatch):
    # Compat (text) providers have no API tools field, so the
    # declared tools' descriptions and parameter schemas must be
    # quoted in the prompt itself; with names alone the model has
    # to guess argument names / types for tools like git_ops.
    spec = {
        "type": "function",
        "function": {
            "name": "git_ops",
            "description": "Run a git operation in the repository.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "args": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["command"],
            },
        },
    }
    monkeypatch.setattr("uagent.tools.run_tool", lambda name, args: "staged")
    monkeypatch.setattr("uagent.tools.get_tool_specs", lambda: [spec])
    messages = _FakeClaudeMessages(
        [
            'git_ops({"command": "add", "args": ["README.md"]})',
            '{"result": {"text": "committed"}}',
        ]
    )
    _install_claude(monkeypatch, messages)
    executor = skill_object_executor.make_prompt_executor(_callbacks())

    out = executor(_request(tools=("git_ops",)))

    assert out == {"result": {"text": "committed"}}
    prompt = messages.requests[0]["messages"][0]["content"]
    assert "Run a git operation in the repository." in prompt
    assert '"command"' in prompt
    assert '"args"' in prompt


def test_executor_compat_structured_args_reach_the_router(monkeypatch):
    router_calls = _stub_router(monkeypatch, result="staged")
    messages = _FakeClaudeMessages(
        [
            'git_ops({"command": "add", "args": ["README.md"]})',
            '{"result": {"text": "committed"}}',
        ]
    )
    _install_claude(monkeypatch, messages)
    executor = skill_object_executor.make_prompt_executor(_callbacks())

    out = executor(_request(tools=("git_ops",)))

    assert out == {"result": {"text": "committed"}}
    # The array argument survived parsing and reached the router.
    assert router_calls == [("git_ops", {"command": "add", "args": ["README.md"]})]


# ------------------------------
# Pinned schemas are quoted into the prompt
# ------------------------------


def _write_greeter(root: Path) -> Path:
    skill_dir = root / "greeter"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: greeter\ndescription: test greeter\n"
        'metadata:\n  uag-object-spec: "uag-object.json"\n'
        "---\n# Greeter\n",
        encoding="utf-8",
    )
    manifest = {
        "schema": "uag-object-skill/v1",
        "state": {
            "schema": "references/state.schema.json",
            "initial": {"greetings": 0},
        },
        "methods": {
            "greet": {
                "kind": "prompt",
                "source": "references/greet.md",
                "input_schema": "references/in.schema.json",
                "output_schema": "references/out.schema.json",
                "state_update_schema": "references/update.schema.json",
                "tools": [],
            }
        },
    }
    (skill_dir / "uag-object.json").write_text(json.dumps(manifest), encoding="utf-8")
    docs = {
        "references/state.schema.json": {
            "type": "object",
            "properties": {"greetings": {"type": "integer"}},
            "required": ["greetings"],
            "additionalProperties": False,
        },
        "references/in.schema.json": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
            "additionalProperties": False,
        },
        "references/out.schema.json": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        "references/update.schema.json": {
            "type": "object",
            "properties": {"greetings": {"type": "integer"}},
            "additionalProperties": False,
        },
    }
    for rel, doc in docs.items():
        (skill_dir / rel).write_text(json.dumps(doc), encoding="utf-8")
    (skill_dir / "references" / "greet.md").write_text(
        "# Greet\nGreet the named person.\n", encoding="utf-8"
    )
    return skill_dir


def test_executor_prompt_quotes_pinned_schemas(tmp_path, monkeypatch):
    greeter = _write_greeter(tmp_path)
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    runtime = SkillObjectRuntime(store)
    instance = runtime.create(
        str(greeter), session_id=session.session_id, roots=[str(tmp_path)]
    )

    client = _FakeClient(
        [
            _FakeMessage(
                content=(
                    '{"result": {"text": "Hello, Ada!"},'
                    ' "state_update": {"greetings": 1}}'
                )
            )
        ]
    )
    _install_client(monkeypatch, client)
    executor = skill_object_executor.make_prompt_executor(_callbacks(), store=store)

    out = executor(
        _request(
            instance_id=instance.instance_id,
            session_id=session.session_id,
        )
    )

    assert out["result"] == {"text": "Hello, Ada!"}
    user_prompt = client.requests[0]["messages"][1]["content"]
    # Both pinned schemas are quoted: the output schema (with its
    # "text" property) and the state-update schema ("greetings").
    assert '"text"' in user_prompt
    assert '"greetings"' in user_prompt
    store.close()


def test_executor_prompt_quotes_referenced_schema_documents(tmp_path, monkeypatch):
    greeter = _write_greeter(tmp_path)
    # The output schema delegates its "detail" property to a second
    # schema file. The referenced document carries a distinctive
    # constraint that exists ONLY there; runtime validation enforces
    # it transitively, so the prompt must quote the referenced
    # document too, not just the top-level schema.
    (greeter / "references" / "out.schema.json").write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {"detail": {"$ref": "detail.schema.json"}},
                "required": ["detail"],
                "additionalProperties": False,
            }
        ),
        encoding="utf-8",
    )
    (greeter / "references" / "detail.schema.json").write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {
                    "detail_code": {
                        "type": "string",
                        "pattern": "^REFONLY-DETAIL-CODE$",
                    }
                },
                "required": ["detail_code"],
                "additionalProperties": False,
            }
        ),
        encoding="utf-8",
    )
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    runtime = SkillObjectRuntime(store)
    instance = runtime.create(
        str(greeter), session_id=session.session_id, roots=[str(tmp_path)]
    )

    client = _FakeClient(
        [
            _FakeMessage(
                content=(
                    '{"result": {"detail":' ' {"detail_code": "REFONLY-DETAIL-CODE"}}}'
                )
            )
        ]
    )
    _install_client(monkeypatch, client)
    executor = skill_object_executor.make_prompt_executor(_callbacks(), store=store)

    out = executor(
        _request(
            instance_id=instance.instance_id,
            session_id=session.session_id,
        )
    )

    assert out["result"] == {"detail": {"detail_code": "REFONLY-DETAIL-CODE"}}
    user_prompt = client.requests[0]["messages"][1]["content"]
    # The top-level schema alone only names the $ref target; the
    # constraint string from the referenced document must be in the
    # prompt as well.
    assert "REFONLY-DETAIL-CODE" in user_prompt
    assert '"detail_code"' in user_prompt
    store.close()


# ------------------------------
# (i) Declared on-demand tools are loaded before specs are read
# ------------------------------


def test_declared_tool_specs_loads_missing_declared_tool(monkeypatch):
    spec = {
        "type": "function",
        "function": {
            "name": "file_exists",
            "description": "Check a path exists.",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    loaded: set[str] = set()
    enable_calls: list[str] = []

    def fake_get_tool_specs():
        return [spec] if "file_exists" in loaded else []

    def fake_enable_single_tool(name):
        enable_calls.append(name)
        loaded.add(name)
        return True

    monkeypatch.setattr("uagent.tools.get_tool_specs", fake_get_tool_specs)
    monkeypatch.setattr(
        "uagent.tools._tool_load_util.enable_single_tool",
        fake_enable_single_tool,
    )
    monkeypatch.setattr(skill_object_executor, "_sandbox_specs_active", lambda: False)

    specs = skill_object_executor._declared_tool_specs(("file_exists",))

    assert [s["function"]["name"] for s in specs] == ["file_exists"]
    assert enable_calls == ["file_exists"]
    # Already visible on the next call: no redundant load attempt.
    skill_object_executor._declared_tool_specs(("file_exists",))
    assert enable_calls == ["file_exists"]


def test_declared_tool_specs_skips_loading_in_sandbox_mode(monkeypatch):
    enable_calls: list[str] = []
    monkeypatch.setattr("uagent.tools.get_tool_specs", lambda: [])
    monkeypatch.setattr(
        "uagent.tools._tool_load_util.enable_single_tool",
        lambda name: enable_calls.append(name) or True,
    )
    monkeypatch.setattr(skill_object_executor, "_sandbox_specs_active", lambda: True)

    assert skill_object_executor._declared_tool_specs(("file_exists",)) == []
    assert enable_calls == []


def test_declared_tool_specs_real_registry_loads_file_exists():
    # Regression (Codex round 3): with the real registry, a declared
    # on-demand tool is absent from get_tool_specs() until loaded --
    # acquiring a lease alone does not surface its schema.
    from uagent.tools._tool_load_util import (
        _LOADED_SINGLE_TOOLS,
        acquire_tool_lease,
        disable_single_tool,
    )

    was_loaded = "file_exists" in _LOADED_SINGLE_TOOLS
    try:
        assert acquire_tool_lease("file_exists", "inst-regression")
        specs = skill_object_executor._declared_tool_specs(("file_exists",))
        assert [s["function"]["name"] for s in specs] == ["file_exists"]
    finally:
        if not was_loaded:
            disable_single_tool("file_exists")
