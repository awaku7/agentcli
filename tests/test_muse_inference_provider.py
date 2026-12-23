from __future__ import annotations

import io
import json
import os
import sys
from types import ModuleType, SimpleNamespace

import pytest

from uagent import llmcapa_util
from uagent.env_validate import validate_startup_env
from uagent.providers.llm_muse_inference import (
    DEFAULT_BASE_URL,
    muse_inference_base_url,
    normalize_muse_inference_messages,
)
from uagent.providers.openai_projection_policy import build_openai_projection
from uagent.providers.provider_caps import (
    ALL_PROVIDERS,
    DEFAULT_PROVIDER_REGISTRY,
    RESPONSES_PROVIDERS,
    canonical_provider_name,
    supports_structured_output_wire,
    temperature_env_name,
)
from uagent.providers.runtime_registry import supports_provider_runtime
from uagent.util_image import provider_allows_chat_vision

PNG = "data:image/png;base64,aGk="
JPEG = "data:image/jpeg;base64,aGk="


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(os.environ):
        if "MUSE_INFERENCE" in name:
            monkeypatch.delenv(name)
    for name in (
        "UAGENT_REASONING",
        "UAGENT_VERBOSITY",
        "UAGENT_MAX_TOKENS",
        "UAGENT_TEMPERATURE",
        "UAGENT_TOP_P",
        "UAGENT_RESPONSES",
    ):
        monkeypatch.delenv(name, raising=False)
    llmcapa_util._get_muse_inference_context.cache_clear()
    yield
    llmcapa_util._get_muse_inference_context.cache_clear()


def _project(model="glimmer_1_5", text="hello"):
    return build_openai_projection(
        provider="muse_inference",
        model=model,
        transport="chat_completions",
        messages=[{"role": "user", "content": text}],
        send_tools=True,
        compaction_threshold=1000,
    )


def _image(url, **extra):
    return {"type": "image_url", "image_url": {"url": url, **extra}}


def test_registered_as_local_chat_completions_provider() -> None:
    assert "muse_inference" in ALL_PROVIDERS
    assert "muse_inference" not in RESPONSES_PROVIDERS
    assert canonical_provider_name("muse-inference") == "muse_inference"
    spec = DEFAULT_PROVIDER_REGISTRY.resolve("muse_inference")
    assert spec.auth_requirement == "local_endpoint"
    assert spec.supports_tools and spec.supports_streaming
    assert supports_provider_runtime("muse_inference")
    # The server rejects every response_format except plain text.
    assert not supports_structured_output_wire("muse_inference", "chat_completions")
    assert temperature_env_name("muse_inference") == "UAGENT_MUSE_INFERENCE_TEMPERATURE"


@pytest.mark.parametrize("name", ["muse_inference", "muse-inference"])
def test_starts_without_other_settings(monkeypatch, name) -> None:
    monkeypatch.setenv("UAGENT_PROVIDER", name)
    provider, missing, warnings = validate_startup_env()
    assert provider == "muse_inference"
    assert not missing
    assert not warnings


def test_setup_wizard_requires_nothing() -> None:
    from uagent.setup_cli import PROVIDER_FIELDS, PROVIDERS

    assert "muse_inference" in dict(PROVIDERS)
    assert not any(required for _n, required, _l in PROVIDER_FIELDS["muse_inference"])


def test_base_url_prefers_uag_setting_then_launcher(monkeypatch) -> None:
    assert muse_inference_base_url() == DEFAULT_BASE_URL
    monkeypatch.setenv("MUSE_INFERENCE_BASE_URL", "http://127.0.0.1:9001/v1")
    assert muse_inference_base_url() == "http://127.0.0.1:9001/v1"
    monkeypatch.setenv("UAGENT_MUSE_INFERENCE_BASE_URL", "http://127.0.0.1:9002/v1")
    assert muse_inference_base_url() == "http://127.0.0.1:9002/v1"


def test_client_uses_defaults(monkeypatch) -> None:
    from uagent.providers import util_providers

    captured = {}
    openai_module = ModuleType("openai")
    openai_module.OpenAI = lambda **kwargs: SimpleNamespace(kwargs=kwargs)
    monkeypatch.setitem(sys.modules, "openai", openai_module)
    monkeypatch.setattr(util_providers, "_ensure_provider_dependency", lambda _n: None)
    monkeypatch.setattr(util_providers, "_provider_api_key", lambda *_a: None)
    monkeypatch.setattr(
        util_providers, "make_httpx_client", lambda **kwargs: captured.update(kwargs)
    )
    monkeypatch.setenv("UAGENT_PROVIDER", "muse_inference")

    core = SimpleNamespace(
        get_env_url=lambda name, default="": os.environ.get(name) or default
    )
    provider, client, model = util_providers.make_client(core)

    assert (provider, model) == ("muse_inference", "glimmer_1_5")
    assert client.kwargs["base_url"] == DEFAULT_BASE_URL
    assert client.kwargs["api_key"] == "dummy"
    assert captured["timeout"] == 300.0


@pytest.mark.parametrize(
    "model,setting,expected",
    [
        ("glimmer_1_5", "", None),
        ("glimmer_1_5", "off", "low"),
        ("glimmer_1_5", "minimal", "low"),
        ("glimmer_1_5", "medium", "medium"),
        ("glimmer_1_5", "max", "xhigh"),
        ("muse-glimmer-30B", "xhigh", "high"),
        ("glimmer_1_5", "auto", None),
    ],
)
def test_effort_is_always_a_level_the_server_accepts(
    monkeypatch, model, setting, expected
) -> None:
    monkeypatch.setenv("UAGENT_REASONING", setting)
    projection = _project(model)
    assert projection.options.get("reasoning_effort") == expected
    assert projection.effort_used == expected


def test_server_model_id_resolves_to_the_official_catalog_row() -> None:
    capability = llmcapa_util.get_capability("glimmer_1_5", "muse_inference")
    assert capability.provider == "meta"
    assert capability.model_id == "muse-glimmer-1.5-30b"
    assert "xhigh" in capability.reasoning_effort_values
    # The short name belongs to this server only.
    assert llmcapa_util.get_capability("glimmer_1_5", "vllm") is None


def test_xhigh_needs_catalog_support(monkeypatch) -> None:
    monkeypatch.setattr(
        llmcapa_util, "get_reasoning_effort_values", lambda *_a: ["low", "high"]
    )
    monkeypatch.setenv("UAGENT_REASONING", "xhigh")
    assert _project().options["reasoning_effort"] == "high"


@pytest.mark.parametrize("model", ["glimmer_1_5", "muse-glimmer-30B"])
def test_json_output_is_never_requested_natively(monkeypatch, model) -> None:
    from uagent.providers import openai_projection_policy as policy

    monkeypatch.setattr(
        policy,
        "native_structured_output_request_for_runtime",
        lambda *_a, **_k: {"type": "json_object"},
    )
    assert "response_format" not in _project(model).options


def test_auto_effort_maps_minimal_to_low(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_REASONING", "auto")
    assert _project(text="explain why").options["reasoning_effort"] == "low"


def test_temperature_is_left_to_the_server_by_default(monkeypatch) -> None:
    assert "temperature" not in _project().options
    monkeypatch.setenv("UAGENT_MUSE_INFERENCE_TEMPERATURE", "0.6")
    assert _project().options["temperature"] == 0.6


def test_images_are_opt_in(monkeypatch) -> None:
    assert not provider_allows_chat_vision("muse_inference")
    monkeypatch.setenv("UAGENT_MUSE_INFERENCE_MAX_IMAGES", "8")
    assert provider_allows_chat_vision("muse_inference")
    # The catalog row for the Meta-hosted model must not override the setting.
    assert provider_allows_chat_vision("muse-inference", model_id="muse-glimmer-30B")


def test_newest_images_are_kept_and_extra_keys_removed(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_MUSE_INFERENCE_MAX_IMAGES", "1")
    history = [
        {"role": "user", "content": [{"type": "text", "text": "a"}, _image(PNG)]},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": [_image(JPEG, detail="high")]},
    ]
    before = json.dumps(history)
    result = normalize_muse_inference_messages(history)

    assert [part["type"] for part in result[0]["content"]] == ["text", "text"]
    assert "Image omitted" in result[0]["content"][1]["text"]
    assert result[2]["content"] == [_image(JPEG)]
    assert json.dumps(history) == before


def test_text_only_server_never_receives_images() -> None:
    result = normalize_muse_inference_messages(
        [{"role": "user", "content": [_image(PNG)]}]
    )
    assert result[0]["content"][0]["type"] == "text"


def test_unsupported_parts_become_notes(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_MUSE_INFERENCE_MAX_IMAGES", "8")
    parts = [
        _image("https://example.com/a.png"),
        _image("data:image/webp;base64,aGk="),
        {"type": "input_image", "image_url": PNG},
        {"type": "input_text", "text": "hi"},
        {"type": "video_url", "video_url": {"url": "data:video/mp4;base64,aGk="}},
    ]
    content = normalize_muse_inference_messages([{"role": "user", "content": parts}])[
        0
    ]["content"]
    assert [part["type"] for part in content] == [
        "text",
        "text",
        "image_url",
        "text",
        "text",
    ]


@pytest.mark.parametrize("arguments", ['{"path": ', "[1]", "null", None, ""])
def test_malformed_tool_arguments_do_not_poison_history(arguments) -> None:
    call = {
        "id": "c1",
        "type": "function",
        "function": {"name": "read_file", "arguments": arguments},
    }
    message = {"role": "assistant", "content": None, "tool_calls": [call]}
    fixed = normalize_muse_inference_messages([message])[0]["tool_calls"][0]
    assert json.loads(fixed["function"]["arguments"] or "{}") == {}
    assert fixed["function"]["name"] == "read_file"


def test_context_window_comes_from_the_running_server(monkeypatch) -> None:
    seen = []

    def fake_urlopen(request, timeout):
        seen.append(request.full_url)
        card = {"id": "glimmer_1_5", "context_length": 1048560}
        return io.BytesIO(json.dumps({"data": [card]}).encode())

    monkeypatch.setattr(llmcapa_util, "urlopen", fake_urlopen)
    assert llmcapa_util.get_context_window_details("glimmer_1_5", "muse_inference") == (
        1048560,
        "/v1/models:context_length",
    )
    assert seen == ["http://127.0.0.1:8000/v1/models"]


def test_explicit_responses_setting_stays_on_chat_completions(monkeypatch) -> None:
    from uagent.runtime.capability_resolver import responses_api_explicit_enabled

    assert not responses_api_explicit_enabled("muse_inference", "glimmer_1_5")
