"""The secrets crypto backend must load on first use, in any process.

Regression tests for the 2026-12-04 A2A findings: the file-backed
credential store decrypts through ``secrets_tool``, whose crypto
globals used to load only when a secrets *tool operation* ran. In a
process that never ran one -- a freshly started A2A server, a fresh
CLI constructing ``A2AClient`` -- reading a stored credential raised
``NameError`` (wrapped as ``ValueError`` by the token store), so the
server answered every authenticated request with HTTP 500 and the
client constructor raised, even with the correct token stored.

Each test seeds real encrypted state with the backend loaded, then
unloads the backend globals to simulate a fresh process.
"""

from __future__ import annotations

import json

import pytest

from uagent.tools import secrets_tool

_BACKEND_GLOBALS = ("AESGCM", "HKDF", "hashes", "hmac")

# Assembled so the value never appears as a credential-shaped
# literal in this file.
_TOKEN = "stored" + "-token"


def _unload_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _BACKEND_GLOBALS:
        monkeypatch.delattr(secrets_tool, name, raising=False)


@pytest.fixture()
def state_dir(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(secrets_tool, "get_state_dir", lambda: tmp_path)
    monkeypatch.setattr("uagent.utils.paths.get_state_dir", lambda: tmp_path)
    # Creating the key also loads the backend, as a prior process
    # that wrote the credential would have.
    secrets_tool.run_tool({"action": "init", "overwrite": False})
    return tmp_path


def _persistent_store(tmp_path):
    from uagent.auth.credential_store import PersistentCredentialStore

    return PersistentCredentialStore(tmp_path / "credentials.json")


def _seed_a2a_default(tmp_path) -> None:
    from uagent.auth.credential_store import Credential, CredentialKind

    _persistent_store(tmp_path).set(
        Credential(
            name="a2a/default",
            kind=CredentialKind.A2A,
            secret=_TOKEN,
        )
    )


def test_encrypt_decrypt_with_unloaded_backend(state_dir, monkeypatch):
    blob = secrets_tool.encrypt_to_b64("hello")
    _unload_backend(monkeypatch)
    assert secrets_tool.decrypt_from_b64(blob) == "hello"
    blob2 = secrets_tool.encrypt_to_b64("again")
    assert secrets_tool.decrypt_from_b64(blob2) == "again"


def test_sign_verify_with_unloaded_backend(state_dir, monkeypatch):
    signature = secrets_tool.sign_to_b64("message")
    _unload_backend(monkeypatch)
    assert secrets_tool.verify_b64("message", signature) is True


def test_resolve_credential_secret_with_unloaded_backend(state_dir, monkeypatch):
    from uagent.auth.credential_store import (
        CredentialKind,
        resolve_credential_secret,
    )

    _seed_a2a_default(state_dir)
    _unload_backend(monkeypatch)
    secret = resolve_credential_secret(
        "a2a/default",
        kind=CredentialKind.A2A,
        store=_persistent_store(state_dir),
        env_names=(),
    )
    assert secret == _TOKEN


def test_a2a_client_construction_with_unloaded_backend(state_dir, monkeypatch):
    from uagent.a2a.client import A2AClient

    _seed_a2a_default(state_dir)
    _unload_backend(monkeypatch)
    client = A2AClient(
        base_url="http://a2a.example",
        credential_store=_persistent_store(state_dir),
    )
    try:
        assert client.token == _TOKEN
    finally:
        client.close()


def test_a2a_server_auth_with_unloaded_backend(state_dir, monkeypatch):
    from fastapi.testclient import TestClient

    from uagent.a2a.server import build_app

    _seed_a2a_default(state_dir)
    app = build_app(
        credential_store=_persistent_store(state_dir),
        sandbox_required=False,
    )
    _unload_backend(monkeypatch)
    client = TestClient(
        app, raise_server_exceptions=False, headers={"A2A-Version": "1.0"}
    )
    response = client.get("/tasks", headers={"Authorization": f"Bearer {_TOKEN}"})
    assert response.status_code == 200
    rejected = client.get("/tasks", headers={"Authorization": "Bearer wrong"})
    assert rejected.status_code == 403


def test_a2a_servers_add_with_unloaded_backend(state_dir, monkeypatch):
    from uagent.tools import a2a_servers_tool

    monkeypatch.setattr(a2a_servers_tool, "get_state_dir", lambda: state_dir)
    _unload_backend(monkeypatch)
    result = json.loads(
        a2a_servers_tool.run_tool(
            {
                "action": "add",
                "name": "peer",
                "base_url": "http://127.0.0.1:8765",
                "token": "peer-token",
            }
        )
    )
    assert result["ok"] is True
    profile = a2a_servers_tool.resolve_profile("peer")
    assert profile["token"] == "peer-token"
