"""AG-UI profile endpoints: the user profile over A2A.

Phase 4 of the SDK Web-parity work. The endpoints mirror the Web
UI's ``/api/profile`` family (read, ``fromlog`` rebuild, ``clear``)
with the ``/api/me/profile`` identity keying: the configured
principal's profile when ``UAGENT_A2A_MEMORY_PRINCIPAL`` names one,
else the local profile. These tests pin the A2A-side surface: the
empty and populated reads, the rebuild from seeded logs (local
JSONL logs and the configured principal's store sessions), the
clear, the AG-UI gate, and the bearer-token requirement. Every
test runs against a throwaway log directory under ``tmp_path``;
the real user profile is never touched, and the rebuild's LLM
calls are faked at ``profile_manager``'s own seams.
"""

from __future__ import annotations

import json
import os

import pytest
from fastapi.testclient import TestClient

from uagent import core as _core_mod
from uagent import profile_manager
from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.auth.credential_store import InMemoryCredentialStore
from uagent.providers import util_providers
from uagent.runtime.memory_store import open_memory_store
from uagent.runtime.project_access import ProjectAccessPolicy
from uagent.runtime.session_store import SessionStore

# Assembled dynamically: a credential-shaped literal in this file
# would be redacted on write (same reason as test_a2a_agui_ops.py).
TOKEN = "agui-" + "profile-test-token"

PRINCIPAL = "alice"
PROJECT = "app"

EMPTY_PROFILE = {"environment": {}, "preferences": [], "constraints": []}
SEEDED_PROFILE = {
    "environment": {"os": "Linux", "shell": "bash", "editor": "vim"},
    "preferences": ["prefers short answers"],
    "constraints": ["must stay offline"],
}


async def _allow_auth():
    return {"subject": "test"}


@pytest.fixture(autouse=True)
def _isolated_profile_env(monkeypatch, tmp_path):
    """Point the profile layer at a throwaway log directory."""
    monkeypatch.setenv("UAGENT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("UAGENT_PROFILE_FILE", raising=False)
    monkeypatch.delenv("UAGENT_A2A_MEMORY_PRINCIPAL", raising=False)


def _serve(
    monkeypatch: pytest.MonkeyPatch, *, gate: bool = True, principal=None
) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1" if gate else "0")
    if principal is not None:
        monkeypatch.setenv("UAGENT_A2A_MEMORY_PRINCIPAL", principal)
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


def _fake_llm(monkeypatch) -> None:
    """Fake the rebuild's client factory and text completion.

    The extraction call answers with ``SEEDED_PROFILE``; the final
    dedup call (its prompt carries the current profile) answers
    with the same lists, so the merged result is exactly the seed.
    """
    monkeypatch.setattr(
        util_providers, "make_client", lambda core: ("fake", object(), "fake-model")
    )

    def fake_text(**kwargs):
        if "CURRENT PROFILE:" in kwargs["user_prompt"]:
            return json.dumps(
                {
                    "preferences": SEEDED_PROFILE["preferences"],
                    "constraints": SEEDED_PROFILE["constraints"],
                }
            )
        return json.dumps(SEEDED_PROFILE)

    monkeypatch.setattr(profile_manager, "_llm_simple_text", fake_text)


# --- read and clear, local identity -------------------------------------------


def test_get_profile_empty(monkeypatch) -> None:
    client = _serve(monkeypatch)

    response = client.get("/agui/profile")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "profile": EMPTY_PROFILE}


def test_get_profile_populated(monkeypatch) -> None:
    profile_manager.save_profile(SEEDED_PROFILE)
    client = _serve(monkeypatch)

    response = client.get("/agui/profile")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "profile": SEEDED_PROFILE}


def test_delete_profile_clears_the_local_profile(monkeypatch) -> None:
    profile_manager.save_profile(SEEDED_PROFILE)
    client = _serve(monkeypatch)

    response = client.delete("/agui/profile")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert not os.path.exists(profile_manager.get_profile_file_path())
    assert client.get("/agui/profile").json() == {"ok": True, "profile": EMPTY_PROFILE}
    # Clearing an absent profile is still a success, like the Web route.
    assert client.delete("/agui/profile").json() == {"ok": True}


# --- gate and auth --------------------------------------------------------------


def test_profile_routes_do_not_exist_with_the_gate_off(monkeypatch) -> None:
    client = _serve(monkeypatch, gate=False)

    assert client.get("/agui/profile").status_code == 404
    assert client.post("/agui/profile/rebuild").status_code == 404
    assert client.delete("/agui/profile").status_code == 404


def test_profile_routes_require_the_bearer_token(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_A2A_TOKEN", TOKEN)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    client = TestClient(
        server.build_app(
            credential_store=InMemoryCredentialStore(), sandbox_required=False
        )
    )

    assert client.get("/agui/profile").status_code == 401
    assert client.post("/agui/profile/rebuild").status_code == 401
    assert client.delete("/agui/profile").status_code == 401
    authorized = client.get(
        "/agui/profile", headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert authorized.status_code == 200


# --- the configured principal's profile ------------------------------------------


def _principal_env(monkeypatch, tmp_path) -> None:
    """The V3 setup the run binding needs, as in the #798/#799 tests."""
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(tmp_path / "memory.sqlite3"))
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", PROJECT)


def _grant_membership(tmp_path, principal=PRINCIPAL, *, role="editor"):
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        policy = ProjectAccessPolicy(store, admin_principals=frozenset({"root"}))
        policy.set_membership("root", PROJECT, principal, role)
    finally:
        store.close()


def test_get_and_delete_use_the_configured_principal_profile(
    monkeypatch, tmp_path
) -> None:
    _principal_env(monkeypatch, tmp_path)
    profile_manager.save_profile(
        {
            "environment": {"os": "Windows"},
            "preferences": ["local only"],
            "constraints": [],
        }
    )
    profile_manager.save_profile(SEEDED_PROFILE, PRINCIPAL)
    client = _serve(monkeypatch, principal=PRINCIPAL)

    response = client.get("/agui/profile")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "profile": SEEDED_PROFILE}

    assert client.delete("/agui/profile").json() == {"ok": True}
    assert not os.path.exists(profile_manager.get_profile_file_path(PRINCIPAL))
    # The local profile is a different file and survives untouched.
    assert os.path.exists(profile_manager.get_profile_file_path())
    assert profile_manager.load_profile()["preferences"] == ["local only"]


# --- rebuild ---------------------------------------------------------------------


def test_rebuild_from_seeded_jsonl_logs(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "jsonl")
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        {"role": "user", "content": "keep answers short, and stay offline"},
        {"role": "assistant", "content": "understood"},
    ]
    (log_dir / "scheck_log_20260101.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )
    _fake_llm(monkeypatch)
    client = _serve(monkeypatch)

    response = client.post("/agui/profile/rebuild")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "profile": SEEDED_PROFILE}
    # The rebuild saved through profile_manager, so a plain read and
    # the on-disk snapshot agree with the response.
    assert client.get("/agui/profile").json() == {
        "ok": True,
        "profile": SEEDED_PROFILE,
    }
    assert profile_manager.load_profile() == SEEDED_PROFILE


def test_rebuild_without_any_logs_fails(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "jsonl")
    client = _serve(monkeypatch)

    response = client.post("/agui/profile/rebuild")

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["status"] == "INTERNAL"
    assert error["message"] == "Failed to build profile from logs"


class _FakeSessionStore:
    """The slice of the session store profile_from_logs reads."""

    def __init__(self, sessions: dict[str, list[dict]]) -> None:
        self._sessions = sessions
        self.requested_principal: str | None = None
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def list_sessions(self, principal_id: str = "") -> list[dict]:
        self.requested_principal = principal_id
        return [
            {"session_id": session_id, "entry_point": "a2a"}
            for session_id in self._sessions
        ]

    def list_messages(self, session_id: str) -> list[dict]:
        return self._sessions[session_id]


def test_rebuild_uses_the_configured_principal_sessions(monkeypatch, tmp_path) -> None:
    _principal_env(monkeypatch, tmp_path)
    _grant_membership(tmp_path)
    store = _FakeSessionStore(
        {
            "s1": [
                {
                    "role": "user",
                    "content": "alice: keep it short",
                    "actor_id": "alice",
                },
                {"role": "user", "content": "bob: not alice", "actor_id": "bob"},
                {"role": "assistant", "content": "ok"},
            ]
        }
    )
    # The rebuild opens its own dedicated store through
    # from_environment; it never borrows one attached to core.
    monkeypatch.setattr(SessionStore, "from_environment", lambda: store)
    monkeypatch.delattr(_core_mod, "session_store", raising=False)
    _fake_llm(monkeypatch)
    client = _serve(monkeypatch, principal=PRINCIPAL)

    response = client.post("/agui/profile/rebuild")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "profile": SEEDED_PROFILE}
    # The session listing was scoped to the configured principal,
    # and the built profile landed on the principal's keyed file --
    # the local profile was never created.
    assert store.requested_principal == PRINCIPAL
    assert profile_manager.load_profile(PRINCIPAL) == SEEDED_PROFILE
    assert not os.path.exists(profile_manager.get_profile_file_path())
    # The dedicated connection was closed afterward, and nothing was
    # attached to the shared core module in its place.
    assert store.closed
    assert getattr(_core_mod, "session_store", None) is None


def _seed_real_session_store(monkeypatch, tmp_path, *, principal=None) -> None:
    """Persist one session in a real on-disk session store.

    No store is attached to ``core``: the rebuild has to open its
    own dedicated connection to this file, exactly as it must on
    the live server between agent runs.
    """
    store_path = tmp_path / "sessions.sqlite3"
    store = SessionStore(store_path)
    try:
        session = store.create_session(project="profile-test", entry_point="a2a")
        if principal is not None:
            store.bind_identity_context(
                session.session_id, principal_id=principal, room_id=""
            )
        user_payload = {"role": "user", "content": "keep answers short"}
        if principal is not None:
            user_payload["actor_id"] = principal
        store.append_message(
            session.session_id, "user", "keep answers short", payload=user_payload
        )
        store.append_message(session.session_id, "assistant", "understood")
    finally:
        store.close()
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(store_path))
    monkeypatch.delattr(_core_mod, "session_store", raising=False)


def test_rebuild_opens_a_dedicated_store_for_the_principal(
    monkeypatch, tmp_path
) -> None:
    _principal_env(monkeypatch, tmp_path)
    _grant_membership(tmp_path)
    _seed_real_session_store(monkeypatch, tmp_path, principal=PRINCIPAL)
    _fake_llm(monkeypatch)
    client = _serve(monkeypatch, principal=PRINCIPAL)

    response = client.post("/agui/profile/rebuild")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "profile": SEEDED_PROFILE}
    assert profile_manager.load_profile(PRINCIPAL) == SEEDED_PROFILE
    # The dedicated connection was closed and detached again: no
    # store leaks onto core for later requests or runs to trip over.
    assert getattr(_core_mod, "session_store", None) is None


def test_rebuild_opens_a_dedicated_store_for_local_sessions(
    monkeypatch, tmp_path
) -> None:
    # Under the default sqlite backend there are no JSONL logs to
    # fall back to in the throwaway log directory, so a successful
    # rebuild can only have read the persisted store sessions.
    _seed_real_session_store(monkeypatch, tmp_path)
    _fake_llm(monkeypatch)
    client = _serve(monkeypatch)

    response = client.post("/agui/profile/rebuild")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "profile": SEEDED_PROFILE}
    assert profile_manager.load_profile() == SEEDED_PROFILE
    assert getattr(_core_mod, "session_store", None) is None


def test_rebuild_never_borrows_an_attached_run_store(monkeypatch, tmp_path) -> None:
    # A store attached to core belongs to a run in flight: the
    # rebuild must read its own dedicated connection instead, and
    # must neither close the run's store nor detach/overwrite it.
    _seed_real_session_store(monkeypatch, tmp_path)
    run_store = _FakeSessionStore({})
    monkeypatch.setattr(_core_mod, "session_store", run_store, raising=False)
    _fake_llm(monkeypatch)
    client = _serve(monkeypatch)

    response = client.post("/agui/profile/rebuild")

    # The run store holds no sessions, so success can only have
    # come from the dedicated connection to the seeded store.
    assert response.status_code == 200
    assert response.json() == {"ok": True, "profile": SEEDED_PROFILE}
    assert run_store.requested_principal is None
    assert not run_store.closed
    assert getattr(_core_mod, "session_store", None) is run_store


def test_rebuild_with_a_principal_without_membership_is_refused(
    monkeypatch, tmp_path
) -> None:
    _principal_env(monkeypatch, tmp_path)
    # No membership seeded: the run binding refuses before any
    # rebuild work, with the binding's own precondition shape.
    client = _serve(monkeypatch, principal=PRINCIPAL)

    response = client.post("/agui/profile/rebuild")

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["status"] == "FAILED_PRECONDITION"
    assert error["message"] == "project access is not permitted"
