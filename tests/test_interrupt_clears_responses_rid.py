from __future__ import annotations

from types import SimpleNamespace

from uagent import core as core_mod
from uagent.uagent_llm import _apply_interrupt_cleanup


def test_clear_responses_continuation_drops_rid_and_stale_flag(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        core_mod,
        "responses_state",
        {
            "previous_response_id": "resp_test_123",
            "provider": "openai",
            "model": "gpt-5.4-nano",
            "_stale_rid_occurred": True,
        },
    )
    monkeypatch.setenv("UAGENT_RESPONSES_STATE_DIR", str(tmp_path))

    core_mod.clear_responses_continuation()

    assert "previous_response_id" not in core_mod.responses_state
    assert "_stale_rid_occurred" not in core_mod.responses_state


def test_interrupt_cleanup_clears_responses_continuation(monkeypatch) -> None:
    state = {
        "previous_response_id": "resp_test_456",
        "provider": "openai",
        "model": "gpt-5.4-nano",
        "_stale_rid_occurred": True,
    }
    monkeypatch.setattr(core_mod, "responses_state", state)
    monkeypatch.setattr(core_mod, "_save_responses_state", lambda: None)

    dummy_core = SimpleNamespace(responses_state=state)

    _apply_interrupt_cleanup(dummy_core)

    assert "previous_response_id" not in state
    assert "_stale_rid_occurred" not in state
