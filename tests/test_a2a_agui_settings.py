"""AG-UI settings endpoints: the UAGENT_* catalog over the A2A server.

Phase 1 of the SDK Web-parity work. The endpoints share the Web UI's
catalog derivation and save path (``web_impl.settings_catalog``, PR
#792); these tests pin the A2A-side surface: the response shape,
secret masking, write-only secrets, validation failures in this
server's AIP-193 error form, the AG-UI gate, and the bearer-token
requirement.
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.auth.credential_store import InMemoryCredentialStore
from uagent.runtime import runtime_env

# Assembled dynamically: a credential-shaped literal in this file
# would be redacted on write and the masking assertions below would
# silently stop testing anything (same reason as test_a2a_agui.py).
SECRET_VALUE = "sk-" + "agui-settings-test-secret"
TOKEN = "agui-" + "settings-test-token"


async def _allow_auth():
    return {"subject": "test"}


@pytest.fixture(autouse=True)
def _stub_envsec_save(monkeypatch):
    """Never write a real .env.sec from tests; record the calls."""
    calls: list[bool] = []
    monkeypatch.setattr(
        runtime_env,
        "save_uagent_envsec",
        lambda: calls.append(True) or None,
    )
    return calls


def _serve(monkeypatch: pytest.MonkeyPatch, *, gate: bool = True) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1" if gate else "0")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


def _entry(payload: dict, name: str) -> dict:
    return next(e for e in payload["settings"] if e["name"] == name)


# --- GET /agui/settings ---------------------------------------------------


def test_get_settings_returns_the_catalog_with_current_values(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_MODEL", "gpt-example")
    client = _serve(monkeypatch)

    response = client.get("/agui/settings")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert len(payload["settings"]) > 600
    model = _entry(payload, "UAGENT_MODEL")
    assert model["kind"] == "string"
    assert model["value"] == "gpt-example"
    assert model["is_set"] is True
    provider = _entry(payload, "UAGENT_PROVIDER")
    assert provider["kind"] == "enum"
    assert "openai" in provider["choices"]


def test_get_settings_never_returns_secret_values(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_OPENAI_API_KEY", SECRET_VALUE)
    client = _serve(monkeypatch)

    response = client.get("/agui/settings")

    assert response.status_code == 200
    assert SECRET_VALUE not in response.text
    entry = _entry(response.json(), "UAGENT_OPENAI_API_KEY")
    assert entry["kind"] == "secret"
    assert entry["secret"] is True
    assert entry["is_set"] is True
    assert "value" not in entry


# --- POST /agui/settings --------------------------------------------------


def test_post_set_then_unset(monkeypatch, _stub_envsec_save) -> None:
    monkeypatch.delenv("UAGENT_DEPNAME", raising=False)
    client = _serve(monkeypatch)

    stored = client.post(
        "/agui/settings", json={"name": "UAGENT_DEPNAME", "value": "gpt-example"}
    )

    assert stored.status_code == 200
    assert stored.json()["ok"] is True
    assert stored.json()["setting"]["value"] == "gpt-example"
    assert os.environ["UAGENT_DEPNAME"] == "gpt-example"
    assert _stub_envsec_save == [True]
    current = _entry(client.get("/agui/settings").json(), "UAGENT_DEPNAME")
    assert current["value"] == "gpt-example"
    assert current["is_set"] is True

    cleared = client.post(
        "/agui/settings", json={"name": "UAGENT_DEPNAME", "value": None}
    )

    assert cleared.status_code == 200
    assert cleared.json()["setting"]["is_set"] is False
    assert "UAGENT_DEPNAME" not in os.environ
    assert _stub_envsec_save == [True, True]


def test_post_secret_is_write_only(monkeypatch, _stub_envsec_save) -> None:
    monkeypatch.delenv("UAGENT_OPENAI_API_KEY", raising=False)
    client = _serve(monkeypatch)

    stored = client.post(
        "/agui/settings", json={"name": "UAGENT_OPENAI_API_KEY", "value": SECRET_VALUE}
    )

    assert stored.status_code == 200
    assert SECRET_VALUE not in stored.text
    entry = stored.json()["setting"]
    assert entry["kind"] == "secret"
    assert entry["is_set"] is True
    assert "value" not in entry
    # The value was applied (and persisted through the stubbed save);
    # only the responses mask it.
    assert os.environ["UAGENT_OPENAI_API_KEY"] == SECRET_VALUE
    assert _stub_envsec_save == [True]
    reread = client.get("/agui/settings")
    assert SECRET_VALUE not in reread.text
    assert "value" not in _entry(reread.json(), "UAGENT_OPENAI_API_KEY")


def test_post_unknown_setting_is_rejected(monkeypatch) -> None:
    client = _serve(monkeypatch)

    response = client.post(
        "/agui/settings", json={"name": "UAGENT_NO_SUCH_SETTING_XYZ", "value": "x"}
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == 400
    assert error["status"] == "INVALID_ARGUMENT"
    assert "Unknown setting" in error["message"]


def test_post_invalid_value_is_rejected(monkeypatch) -> None:
    client = _serve(monkeypatch)

    response = client.post(
        "/agui/settings",
        json={"name": "UAGENT_429_MAX_RETRIES", "value": "not-a-number"},
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["status"] == "INVALID_ARGUMENT"
    assert "integer" in error["message"]


def test_post_requires_a_name_and_a_json_body(monkeypatch) -> None:
    client = _serve(monkeypatch)

    missing = client.post("/agui/settings", json={"value": "x"})
    assert missing.status_code == 400
    assert missing.json()["error"]["message"] == "A setting name is required."

    not_json = client.post(
        "/agui/settings",
        content="this is not json",
        headers={"Content-Type": "application/json"},
    )
    assert not_json.status_code == 400
    assert not_json.json()["error"]["message"] == "Invalid JSON body."


# --- gate and auth ----------------------------------------------------------


def test_settings_routes_do_not_exist_with_the_gate_off(monkeypatch) -> None:
    client = _serve(monkeypatch, gate=False)

    assert client.get("/agui/settings").status_code == 404
    assert (
        client.post("/agui/settings", json={"name": "UAGENT_MODEL", "value": "x"})
    ).status_code == 404


def test_settings_routes_require_the_bearer_token(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_A2A_TOKEN", TOKEN)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    client = TestClient(
        server.build_app(
            credential_store=InMemoryCredentialStore(), sandbox_required=False
        )
    )

    assert client.get("/agui/settings").status_code == 401
    assert (
        client.post("/agui/settings", json={"name": "UAGENT_MODEL", "value": "x"})
    ).status_code == 401
    wrong = client.get(
        "/agui/settings", headers={"Authorization": "Bearer wrong-token"}
    )
    assert wrong.status_code == 403
    authorized = client.get(
        "/agui/settings", headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert authorized.status_code == 200
