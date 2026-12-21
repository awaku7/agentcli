"""AG-UI operations endpoints: tools-enabled and session logs over A2A.

Phase 2 of the SDK Web-parity work. The endpoints mirror the Web
UI's ``/api/tools-enabled`` and ``/api/logs``; these tests pin the
A2A-side surface: the shared ``core.tools_enabled`` flag, the 409
busy rejection while a turn is in flight in this process, the logs
envelope and item shape from both sources (SQLite session store and
JSONL log files), the AG-UI gate, and the bearer-token requirement.
"""

from __future__ import annotations

import json
import os

import pytest
from fastapi.testclient import TestClient

from uagent import core
from uagent.a2a import agui as agui_module
from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore, TaskRecord
from uagent.auth.credential_store import InMemoryCredentialStore
from uagent.runtime import mxc_backend
from uagent.runtime.execution_broker import (
    IsolationLevel,
    SandboxCapabilities,
    SandboxCapability,
)
from uagent.runtime.session_store import SessionStore

TOKEN = "agui-" + "ops-test-token"


async def _allow_auth():
    return {"subject": "test"}


class _FakeSandboxManager:
    """A session manager whose capabilities satisfy the Remote minimum."""

    capabilities = SandboxCapabilities(
        isolation_level=IsolationLevel.CONTAINER,
        available=frozenset(SandboxCapability),
    )

    def close_all(self):  # pragma: no cover - never installed globally
        pass


def _serve(
    monkeypatch: pytest.MonkeyPatch,
    *,
    gate: bool = True,
    task_store: InMemoryTaskStore | None = None,
) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1" if gate else "0")
    monkeypatch.delenv("UAGENT_REMOTE_SANDBOX_MIN_ISOLATION", raising=False)
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    # Simulate a server started with tools enabled: its lifespan
    # installed a compliant sandbox backend. Tests for the
    # started-tool-less case re-patch current_session_manager.
    monkeypatch.setattr(
        mxc_backend, "current_session_manager", lambda: _FakeSandboxManager()
    )
    if task_store is not None:
        monkeypatch.setattr(server, "_build_task_store", lambda: task_store)
    else:
        monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


@pytest.fixture(autouse=True)
def _tools_enabled_baseline(monkeypatch):
    """Pin the process flag each test starts from (and restores)."""
    monkeypatch.setattr(core, "tools_enabled", True)


# --- GET/POST /agui/tools-enabled ------------------------------------------


def test_get_tools_enabled_reports_the_core_flag(monkeypatch) -> None:
    client = _serve(monkeypatch)

    assert client.get("/agui/tools-enabled").json() == {"enabled": True}

    monkeypatch.setattr(core, "tools_enabled", False)
    assert client.get("/agui/tools-enabled").json() == {"enabled": False}


def test_post_tools_enabled_round_trip(monkeypatch) -> None:
    client = _serve(monkeypatch)

    off = client.post("/agui/tools-enabled", json={"enabled": False})
    assert off.status_code == 200
    assert off.json() == {
        "ok": True,
        "enabled": False,
        "message": "Tool sending to LLM is now OFF",
    }
    assert core.tools_enabled is False
    assert client.get("/agui/tools-enabled").json() == {"enabled": False}

    on = client.post("/agui/tools-enabled", json={"enabled": True})
    assert on.status_code == 200
    assert on.json()["enabled"] is True
    assert on.json()["message"] == "Tool sending to LLM is now ON"
    assert core.tools_enabled is True


def test_post_tools_enabled_defaults_to_on_like_the_web_endpoint(
    monkeypatch,
) -> None:
    monkeypatch.setattr(core, "tools_enabled", False)
    client = _serve(monkeypatch)

    response = client.post("/agui/tools-enabled", json={})

    assert response.status_code == 200
    assert response.json()["enabled"] is True
    assert core.tools_enabled is True


def test_post_tools_enabled_rejects_an_unparseable_body(monkeypatch) -> None:
    client = _serve(monkeypatch)

    response = client.post(
        "/agui/tools-enabled",
        content="this is not json",
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"
    assert core.tools_enabled is True


def test_post_tools_enabled_is_rejected_while_an_agui_run_is_active(
    monkeypatch,
) -> None:
    client = _serve(monkeypatch)
    run = agui_module.AguiRun(
        run_id="ops-test-run", thread_id="ops-test-thread", task_id="ops-test-task"
    )
    agui_module.register_run(run)
    try:
        response = client.post("/agui/tools-enabled", json={"enabled": False})

        assert response.status_code == 409
        error = response.json()["error"]
        assert error["code"] == 409
        # The AIP-193 body names 409 by its canonical status, ABORTED.
        assert error["status"] == "ABORTED"
        assert "while busy" in error["message"]
        assert core.tools_enabled is True
    finally:
        run.emit_run_finished(outcome="success")

    # Once the run reaches its terminal event the toggle goes through.
    settled = client.post("/agui/tools-enabled", json={"enabled": False})
    assert settled.status_code == 200
    assert core.tools_enabled is False


def test_post_tools_enabled_is_rejected_while_an_a2a_task_is_active(
    monkeypatch,
) -> None:
    task_store = InMemoryTaskStore()
    client = _serve(monkeypatch, task_store=task_store)
    task_store.create(TaskRecord(id="ops-test-active-task"))

    response = client.post("/agui/tools-enabled", json={"enabled": False})

    assert response.status_code == 409
    assert response.json()["error"]["status"] == "ABORTED"
    assert core.tools_enabled is True


def test_post_tools_enabled_on_is_rejected_without_a_sandbox_backend(
    monkeypatch,
) -> None:
    # In an opted-in sandbox mode, a server started with
    # --no-use-tool / UAGENT_USE_TOOL=0 never initializes the MXC
    # session manager; enabling must not report a success whose
    # sandbox tools would all be denied.
    client = _serve(monkeypatch)
    monkeypatch.setattr(core, "a2a_sandbox_mode", "mxc", raising=False)
    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: None)
    monkeypatch.setattr(core, "tools_enabled", False)

    response = client.post("/agui/tools-enabled", json={"enabled": True})

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["status"] == "FAILED_PRECONDITION"
    assert "Restart the server with tools enabled" in error["message"]
    assert core.tools_enabled is False

    # Disabling never needs the backend and still goes through.
    off = client.post("/agui/tools-enabled", json={"enabled": False})
    assert off.status_code == 200
    assert core.tools_enabled is False


def test_post_tools_enabled_on_is_rejected_with_an_insufficient_backend(
    monkeypatch,
) -> None:
    class _WeakManager:
        capabilities = SandboxCapabilities()

        def close_all(self):
            pass

    client = _serve(monkeypatch)
    monkeypatch.setattr(core, "a2a_sandbox_mode", "mxc", raising=False)
    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: _WeakManager())
    monkeypatch.setattr(core, "tools_enabled", False)

    response = client.post("/agui/tools-enabled", json={"enabled": True})

    assert response.status_code == 409
    assert response.json()["error"]["status"] == "FAILED_PRECONDITION"
    assert core.tools_enabled is False


def test_post_tools_enabled_on_is_allowed_without_a_backend_in_off_mode(
    monkeypatch,
) -> None:
    # In the default off mode the tools run on the Host, so enabling
    # them needs no sandbox backend at all.
    client = _serve(monkeypatch)
    monkeypatch.setattr(core, "a2a_sandbox_mode", "off", raising=False)
    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: None)
    monkeypatch.setattr(core, "tools_enabled", False)

    response = client.post("/agui/tools-enabled", json={"enabled": True})

    assert response.status_code == 200
    assert response.json()["enabled"] is True
    assert core.tools_enabled is True


# --- GET /agui/logs ----------------------------------------------------------


def _isolate_log_files(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Force the JSONL branch, reading only ``tmp_path``."""
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "jsonl")
    monkeypatch.setattr(core, "BASE_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(core, "LOG_FILE", str(tmp_path / "scheck_log_current.jsonl"))


def _write_log(tmp_path, name: str, records: list[dict], mtime: float) -> str:
    path = tmp_path / name
    path.write_text(
        "".join(json.dumps(record) + "\n" for record in records),
        encoding="utf-8",
    )
    os.utime(path, (mtime, mtime))
    return str(path)


def test_get_logs_empty_listing(monkeypatch, tmp_path) -> None:
    _isolate_log_files(monkeypatch, tmp_path)
    client = _serve(monkeypatch)

    response = client.get("/agui/logs")

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "logs": [],
        "total": 0,
        "page": 1,
        "per_page": 15,
        "total_pages": 1,
    }


def test_get_logs_lists_jsonl_files_with_the_web_item_shape(
    monkeypatch, tmp_path
) -> None:
    _isolate_log_files(monkeypatch, tmp_path)
    older = _write_log(
        tmp_path,
        "scheck_log_older.jsonl",
        [
            {"role": "user", "content": "first question about apples"},
            {"role": "assistant", "content": "an answer"},
        ],
        mtime=1_700_000_000,
    )
    _write_log(
        tmp_path,
        "scheck_log_newer.jsonl",
        [
            {"role": "user", "content": "second question about oranges"},
            {"role": "assistant", "content": "another answer"},
        ],
        mtime=1_700_100_000,
    )
    client = _serve(monkeypatch)

    payload = client.get("/agui/logs").json()

    assert payload["ok"] is True
    assert payload["total"] == 2
    assert payload["total_pages"] == 1
    # Newest first, like the Web endpoint.
    assert [item["name"] for item in payload["logs"]] == [
        "scheck_log_newer.jsonl",
        "scheck_log_older.jsonl",
    ]
    older_item = payload["logs"][1]
    assert older_item["path"] == older
    assert older_item["summary"] == "first question about apples"
    assert older_item["size"] > 0
    assert older_item["mtime"] == 1_700_000_000
    assert older_item["has_responses_state"] is False
    assert older_item["response_count"] == 0
    assert older_item["response_status"] == "none"
    assert older_item["latest_response_id"] == ""


def test_get_logs_includes_the_current_log_file(monkeypatch, tmp_path) -> None:
    # The A2A server does not rotate core.LOG_FILE between tasks:
    # in JSONL mode every turn of this process appends to that one
    # file, so the listing must include it (the Web endpoint's
    # exclude-current rule would hide all of the server's activity).
    _isolate_log_files(monkeypatch, tmp_path)
    current = _write_log(
        tmp_path,
        "scheck_log_current.jsonl",
        [
            {"role": "user", "content": "current file question"},
            {"role": "assistant", "content": "current file answer"},
        ],
        mtime=1_700_200_000,
    )
    client = _serve(monkeypatch)

    payload = client.get("/agui/logs").json()

    assert payload["total"] == 1
    assert payload["logs"][0]["path"] == current
    assert payload["logs"][0]["name"] == "scheck_log_current.jsonl"
    assert payload["logs"][0]["summary"] == "current file question"


def test_get_logs_paginates_and_searches(monkeypatch, tmp_path) -> None:
    _isolate_log_files(monkeypatch, tmp_path)
    for index in range(3):
        _write_log(
            tmp_path,
            f"scheck_log_{index}.jsonl",
            [{"role": "user", "content": f"question number {index}"}],
            mtime=1_700_000_000 + index,
        )
    client = _serve(monkeypatch)

    page_two = client.get("/agui/logs", params={"page": 2, "per_page": 2}).json()
    assert page_two["total"] == 3
    assert page_two["total_pages"] == 2
    assert page_two["page"] == 2
    assert len(page_two["logs"]) == 1

    found = client.get("/agui/logs", params={"q": "number 1"}).json()
    assert found["total"] == 1
    assert found["logs"][0]["summary"] == "question number 1"


def test_get_logs_lists_sessions_from_the_session_store(monkeypatch, tmp_path) -> None:
    store_path = tmp_path / "sessions.sqlite3"
    store = SessionStore(store_path)
    session = store.create_session(project="ops-test", entry_point="a2a")
    store.append_message(session.session_id, "user", "stored first question")
    store.append_message(session.session_id, "assistant", "stored answer")
    store.append_message(session.session_id, "user", "stored follow-up")
    store.close()
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(store_path))
    monkeypatch.delenv("UAGENT_SESSION_BACKEND", raising=False)
    client = _serve(monkeypatch)

    payload = client.get("/agui/logs").json()

    assert payload["ok"] is True
    assert payload["total"] == 1
    item = payload["logs"][0]
    assert item["path"] == session.session_id
    assert item["name"] == session.session_id
    assert item["entry_point"] == "a2a"
    assert item["project"] == "ops-test"
    assert item["first_message"] == "stored first question"
    # The store's last_message is the latest *user* message, as on Web.
    assert item["last_message"] == "stored follow-up"
    assert item["has_responses_state"] is False
    assert item["response_status"] == "none"


# --- gate and auth -----------------------------------------------------------


def test_ops_routes_do_not_exist_with_the_gate_off(monkeypatch) -> None:
    client = _serve(monkeypatch, gate=False)

    assert client.get("/agui/tools-enabled").status_code == 404
    assert (
        client.post("/agui/tools-enabled", json={"enabled": False})
    ).status_code == 404
    assert client.get("/agui/logs").status_code == 404


def test_ops_routes_require_the_bearer_token(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_A2A_TOKEN", TOKEN)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    client = TestClient(
        server.build_app(
            credential_store=InMemoryCredentialStore(), sandbox_required=False
        )
    )

    assert client.get("/agui/tools-enabled").status_code == 401
    assert (
        client.post("/agui/tools-enabled", json={"enabled": False})
    ).status_code == 401
    assert client.get("/agui/logs").status_code == 401
    wrong = client.get(
        "/agui/tools-enabled", headers={"Authorization": "Bearer wrong-token"}
    )
    assert wrong.status_code == 403
    authorized = client.get(
        "/agui/tools-enabled", headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert authorized.status_code == 200
