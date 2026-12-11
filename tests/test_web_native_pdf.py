"""Web UI: a PDF routed natively reaches the Claude request on its turn only."""

from __future__ import annotations

import io
import threading
from types import SimpleNamespace

import pytest

from uagent import attachment_routing
from uagent.providers import llm_claude
from uagent.web_impl import agent_worker
from uagent.web_impl.rooms import WebRoom


def _pdf_bytes(pages: int = 2) -> bytes:
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _serve_turn(monkeypatch, tmp_path, provider: str):
    monkeypatch.setenv("UAGENT_PROVIDER", provider)
    monkeypatch.setattr(agent_worker, "resolve_identity_mode", lambda: "local")
    monkeypatch.setattr(
        agent_worker.web_manager, "execution_profile", "local_trusted", raising=False
    )
    monkeypatch.setattr(
        agent_worker.web_manager, "sandbox_enabled", False, raising=False
    )
    core = SimpleNamespace(
        log_message=lambda message: None,
        auto_pilot_active=False,
        interrupt_lock=threading.Lock(),
        interrupt_requested=False,
        status_busy=False,
        status_label="IDLE",
        _last_round_outcome={},
    )
    monkeypatch.setattr(agent_worker, "core", core)
    monkeypatch.setattr(
        agent_worker.providers,
        "make_client",
        lambda _core: (provider, object(), "claude-opus-5-5"),
    )
    # The model check (llmcapa) is not what this test is about.
    monkeypatch.setattr(attachment_routing, "_model_supports", lambda *a: True)

    seen: list[list[dict]] = []

    def fake_run_llm_rounds(_provider, _client, _model, history, *, core, **_kw):
        allowed = llm_claude._request_pdf_allowance(history)
        user = [m for m in history if m.get("role") == "user"][-1]
        seen.append(llm_claude._attachment_document_blocks(user, allowed))
        history.append({"role": "assistant", "content": "done"})

    monkeypatch.setattr(agent_worker.llm_util, "run_llm_rounds", fake_run_llm_rounds)

    room = WebRoom("native-pdf")
    room.base_dir = str(tmp_path)
    room.history_initialized = True
    pdf = tmp_path / "20261211_report.pdf"
    pdf.write_bytes(_pdf_bytes())
    attachments = [
        {"saved_path": str(pdf), "name": "report.pdf", "mime": "application/pdf"}
    ]
    agent_worker.run_agent_worker(room, "Summarize", attachments)
    return room, seen


def test_a_routed_pdf_reaches_the_claude_request_on_its_turn(monkeypatch, tmp_path):
    room, seen = _serve_turn(monkeypatch, tmp_path, "claude")

    ((block,),) = seen
    assert block["type"] == "document"
    assert block["source"]["media_type"] == "application/pdf"
    # Not kept in the history for later turns.
    user = [m for m in room.history if m.get("role") == "user"][-1]
    assert "attachments" not in user


def test_a_provider_without_pdf_support_gets_no_document(monkeypatch, tmp_path):
    _room, seen = _serve_turn(monkeypatch, tmp_path, "openai")

    assert seen == [[]]
