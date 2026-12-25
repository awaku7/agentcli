"""Stop and the LM Studio SDK on the registry.

Stop does not wait for a silent provider, and the SDK runs the tools itself.
"""

from __future__ import annotations

import copy
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import uagent.core as core_mod
from tests.test_registry_chat_parity import SPEC, _Core, _chunks, _reply
from uagent import llm_errors, tools, uagent_llm
from uagent.providers.llm_lmstudio_sdk import LMStudioSDKClient
from uagent.runtime.round_identity import DeterministicTestWorkspaceKeyProvider


@pytest.fixture
def turn(monkeypatch):
    monkeypatch.setenv("UAGENT_STREAMING", "1")
    monkeypatch.setenv("UAGENT_RESPONSES", "0")
    for name in ("UAGENT_PROVIDER_REGISTRY", "UAGENT_REASONING"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(core_mod, "tools_enabled", True)
    monkeypatch.setattr(core_mod, "interrupt_requested", False)
    monkeypatch.setattr(uagent_llm, "_LOADED_SINGLE_TOOLS", set())
    monkeypatch.setattr(tools, "get_tool_specs", lambda: [copy.deepcopy(SPEC)])
    monkeypatch.setattr(llm_errors.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )

    def older(**_kwargs):
        raise AssertionError("the older round was used")

    def run(provider, client, **core_attributes):
        # A turn with the registry switched off is there for comparison.
        if not core_attributes.pop("older", False):
            monkeypatch.setattr(
                uagent_llm, "call_legacy_openai_compatible_outcome", older
            )
        core = _Core()
        core.shown = []
        core.print_stream_delta = core.shown.append
        vars(core).update(core_attributes)
        client._core = core
        monkeypatch.setattr(core_mod, "responses_state", core.responses_state)
        history = [{"role": "user", "content": "hello"}]
        uagent_llm.run_llm_rounds(
            provider,
            client,
            "some-model",
            history,
            core=core,
            make_client_fn=lambda _core: (provider, client, "some-model"),
            append_result_to_outfile_fn=lambda _text: None,
            try_open_images_from_text_fn=lambda _text: None,
        )
        return SimpleNamespace(history=history, core=core)

    return run


def _press_stop():
    with core_mod.interrupt_lock:
        core_mod.interrupt_requested = True


PROVIDERS = ["openai", "azure", "nvidia", "vllm", "foundry_local", "pfn", "inception"]


@pytest.mark.parametrize("silent", ["before the reply", "within the reply"])
@pytest.mark.parametrize("provider", PROVIDERS)
def test_stop_does_not_wait_for_the_provider(monkeypatch, turn, provider, silent):
    # PFN streams only a request without tools.
    monkeypatch.setattr(core_mod, "tools_enabled", False)
    released = threading.Event()

    def wait():
        _press_stop()
        released.wait(20)

    def create(**_kwargs):
        if silent == "before the reply":
            wait()
            return _chunks(_reply("late"))

        def chunks():
            yield next(_chunks(_reply("early")))
            wait()
            yield from _chunks(_reply("late"))

        return chunks()

    completions = SimpleNamespace(create=create)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    started = time.monotonic()
    try:
        result = turn(provider, client)
        waited = time.monotonic() - started
    finally:
        released.set()

    assert waited < 10
    assert "late" not in str(result.history)
    assert "late" not in "".join(result.core.shown)


@pytest.fixture
def sdk(monkeypatch):
    """The part of the lmstudio package that the client uses."""
    monkeypatch.setenv("UAGENT_LMSTUDIO_TRANSPORT", "sdk")

    class Definition:
        def __init__(self, **fields):
            vars(self).update(fields)

    monkeypatch.setitem(
        sys.modules,
        "lmstudio",
        SimpleNamespace(
            Chat=SimpleNamespace(from_history=lambda history: history),
            ToolFunctionDef=Definition,
        ),
    )

    def client(act):
        client = LMStudioSDKClient.__new__(LMStudioSDKClient)
        client._model = SimpleNamespace(act=act)
        client.chat = SimpleNamespace(completions=SimpleNamespace(create=client.create))
        return client

    return client


def _measured(prompt, answer):
    stats = SimpleNamespace(prompt_tokens_count=prompt, predicted_tokens_count=answer)
    return SimpleNamespace(stats=stats)


@pytest.mark.parametrize("streaming", ["1", "0"])
def test_the_lmstudio_sdk_runs_its_tools(monkeypatch, turn, sdk, streaming):
    monkeypatch.setenv("UAGENT_STREAMING", streaming)
    runs = []

    def act(prompt, definitions, *, on_prediction_fragment, on_prediction_completed):
        runs.append(prompt)
        [definition] = definitions
        assert definition.parameters == {"a": str, "b": int}
        on_prediction_completed(_measured(10, 2))
        found = definition.implementation(a="x")
        assert "unknown tool" in found
        on_prediction_fragment("the answer", 1)
        on_prediction_completed(_measured(20, 4))

    results = []
    for registry in ("off", ""):
        monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY", registry)
        result = turn("lmstudio", sdk(act), older=registry == "off")
        for message in result.history:
            for call in message.get("tool_calls") or ():
                call.pop("id")
            message.pop("tool_call_id", None)
        results.append(result)
    before, now = results

    assert len(runs) == 2
    assert now.history == before.history
    roles = [message["role"] for message in now.history]
    assert roles == ["user", "assistant", "tool", "assistant"]
    assert now.history[-1]["content"] == "the answer"
    counts = {
        key: value
        for key, value in before.core._last_responses_usage.items()
        if type(value) is int
    }
    assert counts["context_tokens"] == 24
    assert now.core._last_responses_usage == counts


@pytest.mark.parametrize("ending", ["error", "nothing"])
def test_the_lmstudio_sdk_is_not_asked_twice(monkeypatch, turn, sdk, ending):
    monkeypatch.setenv("UAGENT_EMPTY_NO_TOOL_MAX", "0")
    runs = []

    def act(_prompt, definitions, **_kwargs):
        runs.append(definitions[0].implementation(a="x"))
        if ending == "error":
            raise RuntimeError("the server is gone")

    turn("lmstudio", sdk(act))

    assert len(runs) == 1


def test_the_lmstudio_sdk_runs_no_tool_after_stop(turn, sdk):
    stopped, finished = threading.Event(), threading.Event()
    found = []

    def act(_prompt, definitions, **_kwargs):
        _press_stop()
        stopped.wait(20)
        found.append(definitions[0].implementation(a="x"))
        finished.set()

    try:
        result = turn("lmstudio", sdk(act))
    finally:
        stopped.set()
    assert finished.wait(10)

    assert found == ["[stopped by the user]"]
    assert "tool_calls" not in str(result.history)
