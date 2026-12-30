"""Server-side compaction capability from llmcapa (issue #639).

llmcapa decides per model when it knows the model; otherwise the
provider's existing rule stands. The fakes below stand in for llmcapa
so each rule is exercised independently of the installed catalog.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from uagent import llmcapa_util
from uagent.providers import responses_manager
from uagent.providers.responses_manager import is_server_side_compaction_enabled


def _cap(supported, forms=None):
    return SimpleNamespace(
        supports_server_compaction=supported, server_compaction_forms=forms
    )


@pytest.fixture()
def fake_catalog(monkeypatch):
    """Map (model, provider) -> fake capability; record lookups."""
    rows: dict[tuple[str, str], object] = {}
    calls: list[dict] = []

    def get_capability(model_id=None, provider=None, **kwargs):
        calls.append({"model": model_id, "provider": provider, **kwargs})
        return rows.get((model_id, provider))

    monkeypatch.setattr(llmcapa_util, "get_capability", get_capability)
    return SimpleNamespace(rows=rows, calls=calls)


# --- llmcapa_util.server_compaction_forms ------------------------------------


@pytest.mark.parametrize(
    "cap,expected",
    [
        (None, None),  # not in the catalog
        (_cap(None), None),  # no compaction data for the model
        (_cap(False), frozenset()),  # known: not supported
        (_cap(True, ["threshold", "on_demand"]), {"threshold", "on_demand"}),
        (_cap(True, ["on_demand"]), {"on_demand"}),
        (_cap(True, None), None),  # supported, forms unknown
        (_cap(True, []), None),
        (_cap(True, ["on_demand", "future_form"]), {"on_demand"}),
        (_cap(True, ["future_form"]), None),
    ],
)
def test_server_compaction_forms(fake_catalog, cap, expected) -> None:
    if cap is not None:
        fake_catalog.rows[("m", "openai")] = cap

    forms = llmcapa_util.server_compaction_forms("m", "openai")

    assert forms == (None if expected is None else frozenset(expected))


def test_server_compaction_forms_uses_a_scoped_lookup(fake_catalog) -> None:
    # No prefix search: a missing model must not borrow a similarly
    # named model's row.
    llmcapa_util.server_compaction_forms("my-deployment", "azure")

    assert fake_catalog.calls == [
        {"model": "my-deployment", "provider": "azure", "scoped_only": True}
    ]


# --- Claude on-demand compaction -------------------------------------------------


def _claude_check():
    from uagent.providers.llm_claude import _claude_supports_on_demand_compaction

    return _claude_supports_on_demand_compaction


def test_claude_follows_llmcapa_when_it_knows_the_model(fake_catalog) -> None:
    check = _claude_check()
    # A name the model-name rule would reject, which llmcapa lists.
    fake_catalog.rows[("claude-nova-9", "claude")] = _cap(True, ["on_demand"])
    # A name the rule would accept, which llmcapa lists threshold-only.
    fake_catalog.rows[("claude-opus-5", "claude")] = _cap(True, ["threshold"])

    assert check("claude-nova-9") is True
    assert check("claude-opus-5") is False


def test_claude_keeps_the_model_name_rule_for_unknown_models(fake_catalog) -> None:
    check = _claude_check()

    # Nothing in the (fake) catalog: today's rule decides.
    assert check("claude-opus-5-5") is True
    assert check("claude-sonnet-4-5") is False
    assert check("gpt-5") is False


# --- Responses threshold compaction -----------------------------------------------


def _enabled(provider, model=None, *, threshold=1000, responses=True):
    return is_server_side_compaction_enabled(
        provider,
        use_responses_api=responses,
        compact_threshold=threshold,
        model=model,
    )


@pytest.mark.parametrize("provider", ["openai", "azure"])
def test_responses_unknown_model_keeps_the_provider_default(
    fake_catalog, provider
) -> None:
    # e.g. an Azure deployment under its own name: on, as before.
    assert _enabled(provider, "my-team-deployment") is True
    assert _enabled(provider, None) is True


@pytest.mark.parametrize("provider", ["openai", "azure"])
def test_responses_llmcapa_decides_for_known_models(fake_catalog, provider) -> None:
    fake_catalog.rows[("with-threshold", provider)] = _cap(
        True, ["threshold", "on_demand"]
    )
    fake_catalog.rows[("on-demand-only", provider)] = _cap(True, ["on_demand"])
    fake_catalog.rows[("unsupported", provider)] = _cap(False)

    assert _enabled(provider, "with-threshold") is True
    # This request uses the threshold form; on-demand alone is not enough.
    assert _enabled(provider, "on-demand-only") is False
    assert _enabled(provider, "unsupported") is False


@pytest.mark.parametrize("provider", ["bedrock", "meta", "deepseek", "grok", "gemini"])
def test_responses_llmcapa_never_enables_a_provider_without_transport(
    fake_catalog, provider
) -> None:
    # llmcapa lists threshold support for Bedrock's Claude models, but
    # UAG's transport for these providers does not send compaction.
    fake_catalog.rows[("some-model", provider)] = _cap(True, ["threshold"])

    assert _enabled(provider, "some-model") is False
    assert fake_catalog.calls == []  # not even looked up


def test_responses_basic_gates_still_apply(fake_catalog) -> None:
    fake_catalog.rows[("gpt-x", "openai")] = _cap(True, ["threshold"])

    assert _enabled("openai", "gpt-x", threshold=0) is False
    assert _enabled("openai", "gpt-x", responses=False) is False


def test_responses_call_sites_pass_the_same_model() -> None:
    # Request gating and the local auto-shrink skip must decide for the
    # same model, or a request could be compacted twice or not at all.
    import inspect

    from uagent import llm_message_helpers, llm_registry_round
    from uagent.providers import openai_projection_policy

    # The request asks for the model of the round.
    assert "model=depname" in inspect.getsource(llm_registry_round)
    sent = inspect.getsource(openai_projection_policy)
    [call] = sent.split("is_server_side_compaction_enabled(\n")[1:]
    assert "model=model" in call.split("):")[0]

    for module in (llm_message_helpers,):
        source = inspect.getsource(module)
        calls = source.split("is_server_side_compaction_enabled(")[1:]
        calls = [c for c in calls if "provider" in c.split(")")[0]]
        assert calls, module.__name__
        for call in calls:
            head = call.split("):")[0]
            assert "model=depname" in head, (module.__name__, head)


def test_provider_table_is_unchanged() -> None:
    # The transport gate stays per provider: OpenAI and Azure only.
    enabled = sorted(
        name
        for name, caps in responses_manager._CAPABILITIES.items()
        if caps.server_side_compaction
    )
    assert enabled == ["azure", "openai"]
