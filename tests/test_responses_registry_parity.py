"""What a Responses round does besides text and tool calls, on both paths.

The registry served these providers before it did all of it.
"""

from __future__ import annotations

import base64
import copy
import json
from types import SimpleNamespace

import pytest

from tests.test_deepseek_registry import (
    _events,
    _function_call,
    _item,
    _message,
    _reasoning,
)
from tests.test_registry_chat_parity import SPEC, _Core, _wire
from uagent import core as core_mod
from uagent import llm_errors, tools, uagent_llm
from uagent.runtime.round_identity import DeterministicTestWorkspaceKeyProvider

MODELS = {"openai": "gpt-5.4", "azure": "my-deployment", "meta": "muse-spark-1"}
SCREENSHOT = {
    "success": True,
    "screenshot_data": base64.b64encode(b"\x89PNG").decode(),
    "screenshot_media_type": "image/png",
}


def _text_of(part):
    return part["text"] if isinstance(part, dict) else part.text


def _response(*items, number=1):
    parts = [part for item in items if item.type == "message" for part in item.content]
    return SimpleNamespace(
        id=f"resp_{number}",
        model="some-model",
        output=list(items),
        output_text="".join(_text_of(part) for part in parts),
        status="completed",
        usage=SimpleNamespace(input_tokens=11, output_tokens=3, total_tokens=14),
    )


@pytest.fixture(params=["1", "0"], ids=["streaming", "complete"])
def streaming(monkeypatch, request):
    monkeypatch.setenv("UAGENT_STREAMING", request.param)
    return request.param == "1"


@pytest.fixture
def turn(monkeypatch):
    monkeypatch.setenv("UAGENT_RESPONSES", "1")
    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")
    monkeypatch.setenv("UAGENT_GPT54_TOOL_SEARCH", "off")
    monkeypatch.delenv("UAGENT_REASONING", raising=False)
    monkeypatch.setattr(core_mod, "tools_enabled", True)
    monkeypatch.setattr(uagent_llm, "_LOADED_SINGLE_TOOLS", set())
    monkeypatch.setattr(tools, "get_tool_specs", lambda: [copy.deepcopy(SPEC)])
    monkeypatch.setattr(llm_errors.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )

    older_round = uagent_llm.call_legacy_openai_compatible_outcome
    older_adapter = uagent_llm.run_legacy_provider_outcome

    def run(
        *steps,
        registry=True,
        provider="openai",
        model=None,
        history=None,
        **core_attributes,
    ):
        monkeypatch.setenv("UAGENT_PROVIDER", provider)
        monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY", "" if registry else "off")
        model = model or MODELS.get(provider, "some-model")
        calls: list[dict] = []
        pending = list(steps)

        def create(**kwargs):
            calls.append(copy.deepcopy(kwargs))
            step = pending.pop(0) if pending else _response(_message(), number=9)
            return _events(step) if kwargs.get("stream") else step

        older: list[bool] = []

        def counted(runner):
            def run_older(**kwargs):
                older.append(True)
                return runner(**kwargs)

            return run_older

        monkeypatch.setattr(
            uagent_llm, "call_legacy_openai_compatible_outcome", counted(older_round)
        )
        monkeypatch.setattr(
            uagent_llm, "run_legacy_provider_outcome", counted(older_adapter)
        )
        client = SimpleNamespace(responses=SimpleNamespace(create=create))
        core = _Core()
        core.records = []
        core.set_active_response = lambda *args, **kwargs: core.records.append(
            (args, kwargs)
        )
        core.print_stream_delta = lambda text: print(text, end="")
        vars(core).update(core_attributes)
        monkeypatch.setattr(core_mod, "responses_state", core.responses_state)
        history = [*(history or []), {"role": "user", "content": "hello"}]
        uagent_llm.run_llm_rounds(
            provider,
            client,
            model,
            history,
            core=core,
            make_client_fn=lambda _core: (provider, client, model),
            append_result_to_outfile_fn=lambda _text: None,
            try_open_images_from_text_fn=lambda _text: None,
        )
        # A round that falls back sends its request twice.
        assert bool(older) is not registry
        return SimpleNamespace(
            calls=calls, history=history, core=core, provider=provider
        )

    return run


def _request(call):
    return {key: call.get(key) for key in ("tools", "input", "previous_response_id")}


def _kept(result):
    """The history, without the reasoning that only the older round keeps.

    These providers never get it back in this form.
    """
    fields = {"reasoning_content"} if result.provider != "deepseek" else set()
    return [
        {key: value for key, value in message.items() if key not in fields}
        for message in _wire(result.history)
    ]


def _shown(result):
    """The output; only the registry ends the line after the reasoning."""
    return "".join(result.shown.out.lower().split())


def _both(turn, capsys, make_steps=lambda: (), **kwargs):
    results = []
    for registry in (False, True):
        capsys.readouterr()
        attributes = {
            key: value() if key.startswith("computer_use_") else value
            for key, value in kwargs.items()
        }
        result = turn(*make_steps(), registry=registry, **attributes)
        result.shown = capsys.readouterr()
        results.append(result)
    older, current = results
    assert [_request(c) for c in current.calls] == [_request(c) for c in older.calls]
    assert _kept(current) == _kept(older)
    assert _shown(current) == _shown(older)
    return older, current


def _computer(provider):
    """What the round prepares for Computer Use, as factories."""
    return {
        "computer_use_native_tool": lambda: {"type": "computer"},
        "computer_use_native_provider": lambda: provider,
        "computer_use_runtime": lambda: SimpleNamespace(
            screenshot=lambda: SimpleNamespace(data=b"\x89PNG", media_type="image/png")
        ),
        "computer_use_native_active": lambda: True,
        "computer_use_handler": lambda: lambda *_a, **_k: json.dumps(SCREENSHOT),
    }


@pytest.mark.parametrize("provider", ["openai", "azure", "meta"])
def test_the_model_can_use_the_screen(turn, streaming, capsys, provider):
    _older, current = _both(turn, capsys, provider=provider, **_computer(provider))

    assert {"type": "computer"} in current.calls[0]["tools"]


@pytest.mark.parametrize("provider", ["openai", "azure", "meta"])
def test_the_screen_is_not_offered_while_computer_use_is_off(
    monkeypatch, turn, streaming, provider
):
    from uagent.computer_use.config import computer_use_policy_from_env

    monkeypatch.delenv("UAGENT_COMPUTER_USE", raising=False)
    assert computer_use_policy_from_env().enabled is False

    # Even what an earlier turn left behind is removed.
    attributes = {key: make() for key, make in _computer(provider).items()}
    current = turn(
        provider=provider,
        get_computer_use_policy=computer_use_policy_from_env,
        **attributes,
    )

    assert "computer" not in str(current.calls[0]["tools"])


def test_a_local_screen_is_offered_as_a_function(turn, streaming, capsys):
    runtime = _computer("openai")["computer_use_runtime"]

    _older, current = _both(turn, capsys, computer_use_runtime=runtime)

    assert "computer" in [tool.get("name") for tool in current.calls[0]["tools"]]


@pytest.mark.parametrize("provider", ["openai", "azure", "meta"])
def test_a_screen_action_is_carried_out(turn, streaming, provider):
    call = _item(
        type="computer_call",
        id="cu_1",
        call_id="call_1",
        status="completed",
        actions=[{"type": "wait"}],
        pending_safety_checks=[],
    )
    attributes = {key: make() for key, make in _computer(provider).items()}

    current = turn(_response(call), provider=provider, **attributes)

    function = current.history[1]["tool_calls"][0]["function"]
    assert function["name"] == "computer"
    assert json.loads(function["arguments"])["actions"] == [{"type": "wait"}]
    assert len(current.calls) == 2
    output = current.calls[1]["input"][-1]
    assert output["type"] == "computer_call_output"
    assert output["call_id"] == "call_1"
    assert output["output"]["image_url"].startswith("data:image/png;base64,")


def _screen_call(provider, number):
    action = {"type": "click", "x": 10, "y": 20}
    if provider == "meta":
        call = _item(
            type="computer_call",
            id=f"cu_{number}",
            call_id=f"call_{number}",
            status="completed",
            actions=[action],
            pending_safety_checks=[],
        )
    else:
        # With a browser of its own the CLI offers a function instead.
        arguments = json.dumps({"action": "click", "coordinate": [10, 20]})
        call = _item(
            type="function_call",
            id=f"fc_{number}",
            call_id=f"call_{number}",
            name="computer",
            arguments=arguments,
        )
    return _response(call, number=number)


@pytest.mark.parametrize("provider", ["openai", "azure", "meta"])
def test_switching_computer_use_on_is_enough(monkeypatch, turn, streaming, provider):
    """Only the browser and the model are stand-ins here."""
    from uagent.computer_use import entrypoint_runtime
    from uagent.computer_use.config import computer_use_policy_from_env
    from uagent.computer_use.runtimes.mock import MockComputerRuntime

    monkeypatch.setenv("UAGENT_COMPUTER_USE", "1")
    monkeypatch.setenv("UAGENT_COMPUTER_REQUIRE_CONFIRMATION", "0")

    def session(registry):
        browser = MockComputerRuntime()
        browser.screenshot = lambda: SimpleNamespace(
            data=b"\x89PNG", media_type="image/png"
        )
        for name in ("_create_browser_runtime", "_create_desktop_runtime"):
            monkeypatch.setattr(
                entrypoint_runtime,
                name,
                lambda: entrypoint_runtime.EntrypointRuntimeManager(browser),
            )
        calls, histories, kept = [], [], {}
        for number in (1, 2):
            result = turn(
                _screen_call(provider, number),
                registry=registry,
                provider=provider,
                model="muse-spark-1.1" if provider == "meta" else "gpt-5.4",
                get_computer_use_policy=computer_use_policy_from_env,
                **kept,
            )
            calls += [_request(call) for call in result.calls]
            histories.append(_wire(result.history))
            kept = {
                key: value
                for key, value in vars(result.core).items()
                if key.startswith("computer_use_")
            }
        return calls, histories, [action.action for action in browser.executed]

    older, current = session(False), session(True)

    assert current == older
    calls, _histories, executed = current
    assert "computer" in str(calls[0]["tools"])
    assert len(calls) == 4
    assert executed == ["click", "click"]


def _search():
    action = {"type": "search", "query": "weather"}
    return _item(type="web_search_call", id="ws_1", status="completed", action=action)


@pytest.mark.parametrize("is_web", [False, True])
def test_a_web_search_is_reported(turn, streaming, capsys, is_web):
    logs = []

    def steps():
        logs.append([])
        return (_response(_search(), _message()),)

    older, current = _both(
        turn,
        capsys,
        steps,
        _is_web=is_web,
        log_message=lambda message: logs[-1].append(message),
    )

    if is_web:
        texts = [
            [m["text"] for m in log if m.get("type") == "assistant_status"]
            for log in logs
        ]
        assert texts[1] == texts[0]
        assert texts[0]
    else:
        lines = [
            [line for line in result.shown.err.splitlines() if "weather" in line]
            for result in (older, current)
        ]
        assert lines[1] == lines[0]
        assert lines[0]


def test_a_compaction_is_reported(turn, streaming, capsys):
    compaction = _item(type="compaction", id="cmp_1", encrypted_content="x")

    _older, current = _both(turn, capsys, lambda: (_response(compaction, _message()),))

    assert "Server-side compaction" in current.shown.out


@pytest.mark.parametrize(
    "provider,compacts",
    [
        ("openai", True),
        ("azure", True),
        ("meta", False),
        ("ollama", False),
        ("sakana", False),
        ("vllm", False),
        ("bedrock", False),
    ],
)
def test_only_known_servers_are_asked_to_compact(turn, provider, compacts):
    older = turn(registry=False, provider=provider)
    current = turn(provider=provider)

    asked = ["context_management" in result.calls[0] for result in (older, current)]
    assert asked == [compacts, compacts]


def test_a_tool_call_written_as_text_is_carried_out(turn, streaming):
    text = '<invoke name="no_such_tool"><parameter name="a">x</parameter></invoke>'

    results = [
        turn(_response(_message(text)), registry=registry, provider="ollama")
        for registry in (False, True)
    ]

    calls = [
        [call["function"] for call in result.history[1]["tool_calls"]]
        for result in results
    ]
    assert calls[1] == calls[0]
    assert calls[1][0]["name"] == "no_such_tool"
    assert "<invoke" not in results[1].history[1]["content"]


def test_the_latest_response_is_recorded(turn, streaming):
    current = turn(_response(_function_call(), number=1))

    assert current.core.records == [
        (("resp_1",), {"status": "completed"}),
        (("resp_9",), {"status": "completed"}),
    ]


# --- tool search ---------------------------------------------------------

SEARCH_MODELS = {
    "deepseek": "deepseek-flash",
    "bedrock": "openai.gpt-5.6-sol",
    "openrouter": "openai/gpt-5.4",
    "openai": "gpt-5.4",
}
REPLAYED = ["deepseek", "bedrock", "openrouter"]


def _spec(name):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"{name} for the weather.",
            "parameters": {"type": "object", "properties": {}},
        },
    }


SPECS = [SPEC, _spec("weather_now"), _spec("human_ask"), _spec("tool_catalog")]


@pytest.fixture
def tool_search(monkeypatch, turn):
    """All tools are known; the registered ones can be fewer."""
    registered = copy.deepcopy(SPECS)
    monkeypatch.setenv("UAGENT_GPT54_TOOL_SEARCH", "native")
    for provider in REPLAYED:
        monkeypatch.delenv(f"UAGENT_{provider.upper()}_TOOL_SEARCH", raising=False)
    monkeypatch.setenv(
        "UAGENT_BEDROCK_BASE_URL",
        "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
    )
    monkeypatch.setattr(tools, "get_tool_specs", lambda: copy.deepcopy(registered))
    monkeypatch.setattr(
        "uagent.tools._tool_load_util._find_tool_modules",
        lambda skip_lazy=False: [
            (spec["function"]["name"], SimpleNamespace(TOOL_SPEC=copy.deepcopy(spec)))
            for spec in SPECS
        ],
    )
    return registered


def _client_search(number=1):
    return _item(
        type="tool_search_call",
        id=f"ts_{number}",
        call_id=f"search_{number}",
        execution="client",
        arguments={"query": "weather"},
    )


def _server_search():
    return _item(type="openrouter:tool_search", id="ts_1", signature="sig")


def _searching_turn(provider):
    if provider == "openrouter":
        return (_response(_reasoning(), _server_search(), _function_call()),)
    return (
        _response(_reasoning(), _client_search()),
        _response(_reasoning(), _client_search(2), _function_call(), number=2),
    )


@pytest.mark.parametrize("provider", REPLAYED)
def test_a_tool_is_searched_and_called(turn, streaming, tool_search, capsys, provider):
    _older, current = _both(
        turn,
        capsys,
        lambda: _searching_turn(provider),
        provider=provider,
        model=SEARCH_MODELS[provider],
    )

    assert "tool_catalog" not in str(current.calls[0]["tools"])
    assert "tool_search" in str(current.calls[0]["tools"])
    assert "no_such_tool" in str(current.calls[-1]["input"])

    # A later turn, also in a session that was opened again.
    _older, later = _both(
        turn,
        capsys,
        provider=provider,
        model=SEARCH_MODELS[provider],
        history=current.history,
    )
    sent = [item.get("type") for item in later.calls[0]["input"]]
    assert "reasoning" in sent
    assert "function_call_output" in sent
    assert ("tool_search_output" in sent) is (provider != "openrouter")


@pytest.mark.parametrize("provider", sorted(SEARCH_MODELS))
def test_tools_are_found_after_a_change_of_the_model(
    turn, streaming, tool_search, capsys, provider
):
    """Only the catalog tools are registered for a model without tool search."""
    tool_search[:] = [_spec("tool_catalog")]

    _older, current = _both(
        turn,
        capsys,
        lambda: () if provider == "openai" else _searching_turn(provider),
        provider=provider,
        model=SEARCH_MODELS[provider],
    )

    assert "weather_now" in str(current.calls)
    assert "tool_catalog" not in str(current.calls[0]["tools"])


@pytest.mark.parametrize("provider", sorted(SEARCH_MODELS))
@pytest.mark.parametrize("query", ["weather", "xyzzy", ""])
def test_the_local_catalog_chooses_the_tools(
    monkeypatch, turn, streaming, tool_search, capsys, provider, query
):
    monkeypatch.setenv("UAGENT_GPT54_TOOL_SEARCH", "legacy")
    for name in REPLAYED:
        monkeypatch.setenv(f"UAGENT_{name.upper()}_TOOL_SEARCH", "legacy")
    hits = [{"name": "weather_now"}] if query == "weather" else []
    monkeypatch.setattr(tools, "get_tool_catalog", lambda **_kwargs: hits)

    _older, current = _both(
        turn,
        capsys,
        lambda: (_response(_function_call()),),
        provider=provider,
        model=SEARCH_MODELS[provider],
        history=[{"role": "user", "content": f"{query} please find this"}],
    )

    assert "weather_now" in str(current.calls[0]["tools"])
    assert len(current.calls) == 2


@pytest.mark.parametrize("provider", ["openai", "bedrock"])
def test_a_round_without_own_tools(monkeypatch, turn, streaming, capsys, provider):
    monkeypatch.setattr(tools, "get_tool_specs", lambda: [])

    _older, current = _both(turn, capsys, provider=provider)

    assert "no_such_tool" not in str(current.calls)


def test_tools_run_in_the_order_of_the_model(turn, streaming, capsys):
    calls = [
        _item(
            type="function_call",
            id=f"fc_{call_id}",
            call_id=call_id,
            name=name,
            arguments="{}",
        )
        for call_id, name in (("call_z", "first_tool"), ("call_a", "second_tool"))
    ]

    _older, current = _both(turn, capsys, lambda: (_response(*calls),))

    names = [m["name"] for m in current.history if m["role"] == "tool"]
    assert names == ["first_tool", "second_tool"]


def test_bedrock_gets_no_reasoning_without_its_call(turn, streaming, tool_search):
    """A turn without a search goes back as text."""
    current = turn(
        _response(_reasoning(), _function_call()),
        provider="bedrock",
        model=SEARCH_MODELS["bedrock"],
    )

    assert len(current.calls) == 2
    assert {item.get("type") for item in current.calls[1]["input"]} == {None}
    assert "unknown tool: no_such_tool" in str(current.calls[1]["input"])


def test_only_usable_tools_are_added_to_a_tool_search(monkeypatch):
    from uagent.runtime import execution_broker
    from uagent.tools import _tool_load_util as util

    def module(name, **attributes):
        return name, SimpleNamespace(TOOL_SPEC=_spec(name), **attributes)

    hidden = module("a_dummy")
    hidden[1].TOOL_SPEC["tool_level"] = -1
    modules = [
        module("weather_now"),
        module("windows_only", is_loadable=lambda: False),
        module("spawn_sub_agent"),
        hidden,
        module("on_demand"),
    ]
    monkeypatch.setattr(util, "_find_tool_modules", lambda: modules)
    monkeypatch.setattr(tools, "_sub_agent_job_tools_visible", lambda: False)

    def names():
        specs = util.with_on_demand_tool_specs([_spec("weather_now")])
        return [spec["function"]["name"] for spec in specs]

    assert names() == ["weather_now", "on_demand"]

    monkeypatch.setattr(execution_broker, "current_sandbox_enabled", lambda: True)
    assert names() == ["weather_now"]


@pytest.mark.parametrize("registry", [True, False])
def test_the_sent_tools_can_be_recorded(
    monkeypatch, tmp_path, turn, streaming, tool_search, registry
):
    path = tmp_path / "tool_discovery.jsonl"
    monkeypatch.setenv("UAGENT_DEBUG_TOOL_DISCOVERY", "1")
    monkeypatch.setattr(
        "uagent.runtime.tool_discovery._tool_discovery_debug_path", lambda: path
    )

    turn(registry=registry)

    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["where"] == "responses"
    assert record["mode"] == "native_search"
    assert record["tool_count"] > 1
    assert record["catalog_sent"] is False


def test_a_repeated_screen_action_is_no_loop(turn, streaming):
    calls = [_response(_screen_call("meta", n).output[0], number=n) for n in range(8)]
    attributes = {key: make() for key, make in _computer("openai").items()}

    current = turn(*calls, **attributes)

    assert len(current.calls) == 9
    assert current.history[-1]["content"] == "done"
