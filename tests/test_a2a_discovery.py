from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import discovery
from uagent.a2a.server import build_app
from uagent.auth import Credential, CredentialKind, InMemoryCredentialStore


@pytest.fixture()
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("UAGENT_STATE_DIR", str(state))
    return state


def test_identity_created_once_and_persisted(state_dir: Path) -> None:
    first = discovery.load_or_create_identity()
    second = discovery.load_or_create_identity()
    assert first == second
    assert UUID(first.agent_uuid).version == 4
    assert first.boot_id == 0
    assert (state_dir / "a2a" / "agent_identity.json").is_file()


def test_note_agent_start_increments_boot_id_keeps_uuid(
    state_dir: Path,
) -> None:
    created = discovery.load_or_create_identity()
    started = discovery.note_agent_start()
    restarted = discovery.note_agent_start()
    assert started.agent_uuid == created.agent_uuid
    assert started.boot_id == created.boot_id + 1
    assert restarted.boot_id == started.boot_id + 1
    # A plain load after starts sees the bumped boot ID, unchanged UUID.
    loaded = discovery.load_or_create_identity()
    assert loaded == restarted


def test_identity_corrupt_file_is_replaced(state_dir: Path) -> None:
    path = discovery.identity_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"agent_uuid": "not-a-uuid"}', encoding="utf-8")
    identity = discovery.load_or_create_identity()
    assert UUID(identity.agent_uuid).version == 4
    # The replacement was persisted.
    assert discovery.load_or_create_identity() == identity


def test_advertise_settings_default_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("UAGENT_A2A_DISCOVERY_ADVERTISE", raising=False)
    monkeypatch.delenv("UAGENT_A2A_DISCOVERY_INTERFACES", raising=False)
    monkeypatch.delenv("UAGENT_A2A_DISCOVERY_SUBNETS", raising=False)
    assert discovery.advertise_enabled() is False
    assert discovery.advertise_interfaces() == []
    assert discovery.advertise_subnets() == []


def test_advertise_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UAGENT_A2A_DISCOVERY_ADVERTISE", "1")
    monkeypatch.setenv("UAGENT_A2A_DISCOVERY_INTERFACES", "eth0, wlan0 ,")
    monkeypatch.setenv("UAGENT_A2A_DISCOVERY_SUBNETS", "192.168.1.0/24")
    assert discovery.advertise_enabled() is True
    assert discovery.advertise_interfaces() == ["eth0", "wlan0"]
    assert discovery.advertise_subnets() == ["192.168.1.0/24"]


def _store() -> InMemoryCredentialStore:
    store = InMemoryCredentialStore()
    store.set(
        Credential(
            name="a2a/default",
            kind=CredentialKind.A2A,
            secret="stored-token",
        )
    )
    return store


def test_agent_card_is_standard_shape(state_dir: Path) -> None:
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app)
    response = client.get("/.well-known/agent-card.json")
    assert response.status_code == 200
    card = response.json()

    # Protocol version and implementation version are distinct fields.
    assert card["protocolVersion"] == "1.0"
    assert card["version"]
    assert card["name"] == "uagent"
    assert card["provider"]["organization"] == "UAG Project"

    # Authentication is declared the standard way.
    assert card["securitySchemes"]["bearer"] == {
        "type": "http",
        "scheme": "bearer",
    }
    assert card["securityRequirements"] == [{"schemes": {"bearer": []}}]

    # The discovery extension is declared with the persisted UUID.
    extensions = card["capabilities"]["extensions"]
    assert len(extensions) == 1
    extension = extensions[0]
    assert extension["uri"] == discovery.EXTENSION_URI
    assert extension["required"] is False
    identity = discovery.load_or_create_identity()
    assert extension["params"] == {
        "serviceType": discovery.SSDP_SERVICE_TYPE,
        "agentUuid": identity.agent_uuid,
    }

    assert card["skills"]
    # The old UAG-specific card fields are gone.
    assert "endpoints" not in card
    assert "authentication" not in card


def test_extended_agent_card_matches_public_card(state_dir: Path) -> None:
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app)

    unauthenticated = client.get("/extendedAgentCard")
    assert unauthenticated.status_code in (401, 403, 503)

    response = client.get(
        "/extendedAgentCard",
        headers={"Authorization": "Bearer stored-token"},
    )
    assert response.status_code == 200
    public = client.get("/.well-known/agent-card.json").json()
    assert response.json() == public
