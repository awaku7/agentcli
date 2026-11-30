from __future__ import annotations

import threading
from types import SimpleNamespace

from uagent.runtime import llm_error_log
from uagent.runtime.identity_context import IdentityContext, TurnContext
from uagent.runtime.session_store import SessionStore, project_id_from_path
from uagent.tools.context import ToolCallbacks, get_callbacks, init_callbacks
from uagent.web_impl import agent_worker
from uagent.web_impl.rooms import WebRoom


def test_private_room_worker_binds_tool_callbacks_then_restores(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_PROVIDER", "offline-test")
    monkeypatch.setattr(agent_worker, "resolve_identity_mode", lambda: "local")
    monkeypatch.setattr(
        agent_worker.web_manager, "execution_profile", "local_trusted", raising=False
    )
    monkeypatch.setattr(
        agent_worker.web_manager, "sandbox_enabled", False, raising=False
    )

    with SessionStore(tmp_path / "sessions.sqlite3") as store:
        startup = store.create_session(project="startup", entry_point="cli")
        private = store.create_session(project="private", entry_point="web")
        core = SimpleNamespace(
            log_message=lambda _message: None,
            auto_pilot_active=False,
            interrupt_lock=threading.Lock(),
            interrupt_requested=False,
            status_busy=False,
            status_label="IDLE",
            _last_round_outcome={},
            session_store=store,
            session_id=startup.session_id,
            _session_store_active_id=startup.session_id,
        )
        monkeypatch.setattr(agent_worker, "core", core)
        monkeypatch.setattr(
            agent_worker.providers,
            "make_client",
            lambda _core: ("offline-test", object(), "test-model"),
        )

        def fake_run_llm_rounds(
            _provider, _client, _model, _history, *, core, **_kwargs
        ):
            # A media tool failing mid-turn records via the callbacks.
            llm_error_log.record_tool_error(
                provider="grok",
                model="grok-tts",
                error=RuntimeError("tts exploded"),
            )

        monkeypatch.setattr(
            agent_worker.llm_util, "run_llm_rounds", fake_run_llm_rounds
        )

        previous = get_callbacks()
        init_callbacks(
            ToolCallbacks(session_store=store, session_id=startup.session_id)
        )
        try:
            room = WebRoom("private-room")
            room.base_dir = str(tmp_path)
            room.history_initialized = True
            room.private_session = True
            identity = IdentityContext(
                principal_id="local", authenticated=True, authn_kind="local"
            )
            turn = TurnContext(
                principal_id="local",
                room_id="private-room",
                project_id=project_id_from_path(str(tmp_path)),
                session_id=private.session_id,
                entry_point="web",
                authenticated=True,
                authn_kind="local",
                private_session=True,
            )
            agent_worker.run_agent_worker(
                room,
                "hello",
                turn_context=turn,
                identity_context=identity,
                project_path=str(tmp_path),
            )
            # Callbacks and core are restored to the startup session.
            assert get_callbacks().session_id == startup.session_id
            assert core._session_store_active_id == startup.session_id
        finally:
            init_callbacks(previous)

        assert store.list_llm_error_events(startup.session_id) == []
        events = store.list_llm_error_events(private.session_id)
        assert len(events) == 1
        assert events[0]["provider"] == "grok"
