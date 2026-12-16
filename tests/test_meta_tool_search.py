"""Meta (Model API) hosted Responses tool search: gate and request shape."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from uagent.providers.llm_openai_responses import build_responses_request
from uagent.runtime.tool_discovery import meta_responses_tool_search_enabled


def _spec(name: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"{name} description",
            "parameters": {"type": "object", "properties": {}},
        },
    }


def _patch_llmcapa(monkeypatch, *, supported, detail) -> None:
    monkeypatch.setattr(
        "uagent.llmcapa_util.supports_feature",
        lambda feature, model, provider, default=None: supported,
    )
    monkeypatch.setattr(
        "uagent.llmcapa_util.get_capability",
        lambda model, provider: SimpleNamespace(tool_search=detail),
    )


_HOSTED_PROFILE = {
    "execution": ["server", "client"],
    "api_surfaces": ["responses", "messages"],
    "deferred_scope": "schema",
}


def test_meta_gate_accepts_hosted_responses_profile(monkeypatch) -> None:
    _patch_llmcapa(monkeypatch, supported=True, detail=_HOSTED_PROFILE)
    assert (
        meta_responses_tool_search_enabled(
            "meta", "muse-spark-1.3", configured_mode="native"
        )
        is True
    )


def test_meta_gate_rejects_other_providers(monkeypatch) -> None:
    _patch_llmcapa(monkeypatch, supported=True, detail=_HOSTED_PROFILE)
    assert (
        meta_responses_tool_search_enabled(
            "openai", "muse-spark-1.3", configured_mode="native"
        )
        is False
    )


def test_meta_gate_rejects_non_native_modes(monkeypatch) -> None:
    _patch_llmcapa(monkeypatch, supported=True, detail=_HOSTED_PROFILE)
    for mode in ("off", "legacy"):
        assert (
            meta_responses_tool_search_enabled(
                "meta", "muse-spark-1.3", configured_mode=mode
            )
            is False
        )


def test_meta_gate_fails_closed_without_llmcapa_evidence(monkeypatch) -> None:
    _patch_llmcapa(monkeypatch, supported=None, detail=_HOSTED_PROFILE)
    assert (
        meta_responses_tool_search_enabled(
            "meta", "muse-spark-1.3", configured_mode="native"
        )
        is False
    )
    _patch_llmcapa(monkeypatch, supported=True, detail=None)
    assert (
        meta_responses_tool_search_enabled(
            "meta", "muse-spark-1.3", configured_mode="native"
        )
        is False
    )


def test_meta_gate_requires_server_execution_on_responses(monkeypatch) -> None:
    _patch_llmcapa(
        monkeypatch,
        supported=True,
        detail={"execution": ["client"], "api_surfaces": ["responses"]},
    )
    assert (
        meta_responses_tool_search_enabled(
            "meta", "muse-spark-1.3", configured_mode="native"
        )
        is False
    )
    _patch_llmcapa(
        monkeypatch,
        supported=True,
        detail={"execution": ["server"], "api_surfaces": ["messages"]},
    )
    assert (
        meta_responses_tool_search_enabled(
            "meta", "muse-spark-1.3", configured_mode="native"
        )
        is False
    )


def test_build_request_defers_tools_and_declares_tool_search() -> None:
    _, _, tools = build_responses_request(
        [{"role": "user", "content": "hi"}],
        send_tools_this_round=True,
        provider="meta",
        tool_specs=[_spec("read_file"), _spec("human_ask"), _spec("run_cmd")],
        model_name="muse-spark-1.3",
        meta_tool_search_enabled=True,
    )
    assert tools is not None
    assert tools[0] == {"type": "tool_search"}
    functions = {t["name"]: t for t in tools if t.get("type") == "function"}
    assert functions["read_file"]["defer_loading"] is True
    assert functions["run_cmd"]["defer_loading"] is True
    # Always-loaded tools stay eager.
    assert "defer_loading" not in functions["human_ask"]


def test_build_request_without_gate_keeps_upfront_tools() -> None:
    _, _, tools = build_responses_request(
        [{"role": "user", "content": "hi"}],
        send_tools_this_round=True,
        provider="meta",
        tool_specs=[_spec("read_file")],
        model_name="muse-spark-1.3",
        meta_tool_search_enabled=False,
    )
    assert tools is not None
    assert all(t.get("type") == "function" for t in tools)
    assert all("defer_loading" not in t for t in tools)


def test_build_request_no_deferrable_tools_no_tool_search() -> None:
    _, _, tools = build_responses_request(
        [{"role": "user", "content": "hi"}],
        send_tools_this_round=True,
        provider="meta",
        tool_specs=[_spec("human_ask")],
        model_name="muse-spark-1.3",
        meta_tool_search_enabled=True,
    )
    assert tools is not None
    assert all(t.get("type") == "function" for t in tools)


def test_build_request_meta_flag_ignored_for_other_providers() -> None:
    _, _, tools = build_responses_request(
        [{"role": "user", "content": "hi"}],
        send_tools_this_round=True,
        provider="openai",
        tool_specs=[_spec("read_file")],
        model_name="gpt-5.4",
        meta_tool_search_enabled=True,
    )
    assert tools is not None
    assert all(t.get("type") == "function" for t in tools)
    assert all("defer_loading" not in t for t in tools)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
