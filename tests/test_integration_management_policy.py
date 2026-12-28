"""HTTP contract of the policy read API."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient
import pytest

from uagent.web_impl import routes_integration_write
from uagent.web_impl.app import app

TOKEN = "policy-read-service-token-with-at-least-32-characters"
READ_TOKEN = "separate-read-service-token-with-at-least-32-characters"
MANIFEST_TOKEN = "manifest-service-token-with-at-least-32-characters"
INSTANCE_ID = "12345678-1234-5678-1234-567812345678"
MANIFEST = "/api/admin/integration/v1/manifest"
POLICY = "/api/admin/integration/v1/policy"


@pytest.fixture
def client(tmp_path, monkeypatch):
    for name in (
        "UAGENT_MANAGEMENT_READ_TOKEN",
        "UAGENT_MANAGEMENT_READ_PRINCIPAL",
        "UAGENT_MANAGEMENT_READ_PROJECT_ID",
        "UAGENT_MANAGEMENT_READ_SCOPES_FILE",
        "UAGENT_MANAGEMENT_WRITE_SCOPES_FILE",
        "UAGENT_POLICY_LEVEL",
        "UAGENT_ROLE",
    ):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "policy.yaml"
    path.write_text("tools: {shell: deny}\n", encoding="utf-8")
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(path))
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("UAGENT_INSTANCE_ID", INSTANCE_ID)
    monkeypatch.setenv("UAGENT_MANAGEMENT_API_TOKEN", MANIFEST_TOKEN)
    monkeypatch.setenv("UAGENT_MANAGEMENT_POLICY_READ_TOKEN", TOKEN)
    return TestClient(app)


def _get(client, path=POLICY, token=TOKEN):
    return client.get(path, headers={"Authorization": f"Bearer {token}"})


def _advertised(client) -> bool:
    response = _get(client, MANIFEST, MANIFEST_TOKEN)
    assert response.status_code == 200
    return "policy.read" in response.json()["capabilities"]


def test_policy_is_returned_only_for_its_own_token(client):
    response = _get(client)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["instance_id"] == INSTANCE_ID and body["state"] == "ok"
    assert body["rules"]["tools"] == [{"key": "shell", "action": "deny"}]
    assert _advertised(client)

    assert client.get(POLICY).status_code == 401
    assert _get(client, token=MANIFEST_TOKEN).status_code == 401
    # The token opens nothing else, and the resource cannot be changed.
    assert _get(client, MANIFEST).status_code == 401
    assert client.post(POLICY, json={}).status_code in {403, 405}
    assert POLICY not in client.get("/openapi.json").json()["paths"]


def test_policy_api_is_off_by_default(client, monkeypatch):
    monkeypatch.delenv("UAGENT_MANAGEMENT_POLICY_READ_TOKEN")
    assert _get(client).status_code == 404
    assert not _advertised(client)
    # Broken settings of the other APIs do not matter while this one is off.
    monkeypatch.setenv("UAGENT_MANAGEMENT_READ_SCOPES_FILE", "/nonexistent/scopes")
    assert _get(client).status_code == 404


def test_pairing_file_enables_the_api_without_a_restart(client, monkeypatch, tmp_path):
    from uagent import admin_pairing

    for name in (
        "UAGENT_MANAGEMENT_API_TOKEN",
        "UAGENT_MANAGEMENT_POLICY_READ_TOKEN",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_HEADERS",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
    ):
        monkeypatch.delenv(name, raising=False)

    def export(name, **kwargs):
        output = tmp_path / name
        admin_pairing.export_pairing(
            uag_url="http://127.0.0.1:8000",
            admin_url="http://127.0.0.1:8088",
            output=output,
            **kwargs,
        )
        return json.loads(output.read_text(encoding="utf-8"))

    assert _get(client, token=export("off.json")["manifest_bearer"]).status_code == 404
    paired = export("on.json", policy=True)
    assert _get(client, token=paired["policy_bearer"]).status_code == 200
    assert _get(client, token=paired["manifest_bearer"]).status_code == 401
    manifest = _get(client, MANIFEST, paired["manifest_bearer"]).json()
    assert "policy.read" in manifest["capabilities"]


@pytest.mark.parametrize("token", [MANIFEST_TOKEN, READ_TOKEN, "too-short"])
def test_weak_or_shared_token_disables_the_api(client, monkeypatch, token):
    monkeypatch.setenv("UAGENT_MANAGEMENT_READ_TOKEN", READ_TOKEN)
    monkeypatch.setenv("UAGENT_MANAGEMENT_READ_PRINCIPAL", "owner")
    monkeypatch.setenv("UAGENT_MANAGEMENT_READ_PROJECT_ID", "project")
    assert _get(client).status_code == 200

    monkeypatch.setenv("UAGENT_MANAGEMENT_POLICY_READ_TOKEN", token)
    response = _get(client, token=token)
    assert response.status_code == 503
    assert response.json() == {"error": "read API misconfigured"}
    assert not _advertised(client)


def test_write_token_cannot_be_reused(client, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        routes_integration_write,
        "_write_scopes",
        lambda: (SimpleNamespace(token=TOKEN),),
    )
    assert _get(client).status_code == 503
    assert not _advertised(client)


def test_missing_policy_file_is_reported(client, tmp_path):
    (tmp_path / "policy.yaml").unlink()
    body = _get(client).json()
    assert body["state"] == "missing" and body["rules"] is None
    assert str(tmp_path) not in json.dumps(body)
    assert not (tmp_path / "policy.yaml").exists()
