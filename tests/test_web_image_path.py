"""An image that the model sees is also named, so that a tool can edit it."""

from __future__ import annotations

import threading
from types import SimpleNamespace

from uagent import attachment_routing
from uagent.web_impl import agent_worker
from uagent.web_impl.rooms import WebRoom

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)


def test_the_path_of_a_sent_image_reaches_the_model(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    monkeypatch.setattr(agent_worker, "resolve_identity_mode", lambda: "local")
    manager = agent_worker.web_manager
    monkeypatch.setattr(manager, "execution_profile", "local_trusted", raising=False)
    monkeypatch.setattr(manager, "sandbox_enabled", False, raising=False)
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
        agent_worker.providers, "make_client", lambda _core: ("openai", object(), "m")
    )
    monkeypatch.setattr(attachment_routing, "_model_supports", lambda *a: True)
    seen: list[list[dict]] = []

    def answer(_provider, _client, _model, history, *, core, **_kw):
        seen.append([m for m in history if m.get("role") == "user"][-1]["content"])
        history.append({"role": "assistant", "content": "done"})

    monkeypatch.setattr(agent_worker.llm_util, "run_llm_rounds", answer)

    room = WebRoom("image-path")
    room.base_dir = str(tmp_path)
    room.history_initialized = True
    picture = tmp_path / "20261229_photo.png"
    picture.write_bytes(PNG)
    notes = tmp_path / "20261229_notes.txt"
    notes.write_text("x", encoding="utf-8")
    agent_worker.run_agent_worker(
        room,
        "Make it a night view",
        [
            {"saved_path": str(picture), "name": "photo.png", "mime": "image/png"},
            {"saved_path": str(notes), "name": "notes.txt", "mime": "text/plain"},
        ],
    )

    ((text, image),) = seen
    assert image["type"] == "image_url"
    assert image["image_url"]["url"].startswith("data:image/png;base64,")
    assert text["text"].startswith("Make it a night view")
    assert text["text"].count(str(picture)) == 1
    assert text["text"].count(str(notes)) == 1
