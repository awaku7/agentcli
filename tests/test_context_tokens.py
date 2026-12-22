from uagent.runtime.active_context import ActiveContextBuilder
from uagent.runtime.context_budget import ContextBudget
from uagent.runtime.context_tokens import estimate_tokens


def test_estimate_tokens_is_dependency_free_and_positive() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("日本語") >= 3


def test_context_report_contains_token_telemetry() -> None:
    context = ActiveContextBuilder(
        budget=ContextBudget.without_limit()
    ).build_active_context(
        task="database migration",
        candidates=[],
        decisions=[],
    )

    assert context.report.raw_tokens == context.report.active_tokens
    assert context.report.raw_tokens > 0
    assert context.report.saved_tokens == 0


def test_context_manager_counts_tokens_only_for_an_exporter(monkeypatch) -> None:
    from uagent.runtime import active_context, context_manager

    def fail(*_args, **_kwargs):
        raise AssertionError("tokens must not be counted without an exporter")

    monkeypatch.setattr(active_context, "estimate_tokens", fail)
    manager = context_manager.ContextManager()
    context = manager.build_message_context([{"role": "user", "content": "hello"}])
    assert context.report.raw_tokens is None
    assert context.report.active_tokens is None
    assert context.report.raw_chars == 5
