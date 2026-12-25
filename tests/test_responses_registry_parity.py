"""What a Responses round does besides text and tool calls, on both paths.

The registry served these providers before it did all of it.
"""

from __future__ import annotations

import base64
import copy
import json
from types import SimpleNamespace

import pytest

from tests.test_deepseek_registry import _events, _function_call, _item, _message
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

    def run(*steps, registry=True, provider="openai", model=None, **core_attributes):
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

        def counted(**kwargs):
            older.append(True)
            return older_round(**kwargs)

        monkeypatch.setattr(
            uagent_llm, "call_legacy_openai_compatible_outcome", counted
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
        history = [{"role": "user", "content": "hello"}]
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
        return SimpleNamespace(calls=calls, history=history, core=core)

    return run


def _request(call):
    return {key: call.get(key) for key in ("tools", "input", "previous_response_id")}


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
    assert _wire(current.history) == _wire(older.history)
    assert current.shown.out == older.shown.out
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
