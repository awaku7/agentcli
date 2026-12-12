"""Token pairing (UPnP discovery extension Section 8).

The pairing gate is a per-boot random code shown on the server
console; a registering client exchanges it once for the server's
bearer token instead of copying the token by hand. Covered here: the
gate's one-shot / lockout behavior, the claim endpoint's status
codes, the card's tokenPairing declaration, the client's claim call,
and the register action's provisioning step.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from uagent.a2a import discovery, server
from uagent.a2a.client import A2AClient
from uagent.a2a.discovery import EXTENSION_URI, SSDP_SERVICE_TYPE, PairingGate
from uagent.auth.credential_store import InMemoryCredentialStore
from uagent.tools import a2a_servers_tool

_SERVER_TOKEN = "pairing" + "-server-token"
_CLAIMED_TOKEN = "claimed" + "-token"

EXAMPLE_UUID = "3f6b2c90-6f5f-4c1e-9d3a-2b7f0a1c8e55"


# ---------------------------------------------------------------------------
# The gate


def test_pairing_gate_claims_once():
    gate = PairingGate("12345678")
    assert gate.claim("00000000") == "wrong"
    assert gate.claim("12345678") == "ok"
    assert gate.claim("12345678") == "claimed"


def test_pairing_gate_locks_after_five_wrong_codes():
    gate = PairingGate("12345678")
    for _ in range(5):
        assert gate.claim("00000000") == "wrong"
    # Even the right code no longer works until the server restarts.
    assert gate.claim("12345678") == "locked"


def test_pairing_gate_codes_are_eight_digits_and_random():
    first, second = PairingGate(), PairingGate()
    assert len(first.code) == 8 and first.code.isdigit()
    assert first.code != second.code


# ---------------------------------------------------------------------------
# The claim endpoint and the card declaration


def _app(monkeypatch: pytest.MonkeyPatch, *, supported: bool, gate: PairingGate):
    monkeypatch.setattr(server, "pairing_supported", lambda: supported)
    monkeypatch.setattr(server, "pairing_gate", lambda: gate)
    monkeypatch.setenv("UAGENT_A2A_TOKEN", _SERVER_TOKEN)
    return server.build_app(
        credential_store=InMemoryCredentialStore(), sandbox_required=False
    )


def test_claim_endpoint_exchanges_code_for_token(monkeypatch):
    gate = PairingGate("12345678")
    app = _app(monkeypatch, supported=True, gate=gate)
    with TestClient(app) as client:
        wrong = client.post("/pairing/claim", json={"code": "00000000"})
        assert wrong.status_code == 403
        ok = client.post("/pairing/claim", json={"code": "12345678"})
        assert ok.status_code == 200
        assert ok.json()["token"] == _SERVER_TOKEN
        again = client.post("/pairing/claim", json={"code": "12345678"})
        assert again.status_code == 409


def test_claim_endpoint_absent_when_pairing_not_supported(monkeypatch):
    app = _app(monkeypatch, supported=False, gate=PairingGate("12345678"))
    with TestClient(app) as client:
        response = client.post("/pairing/claim", json={"code": "12345678"})
        assert response.status_code == 404


def test_card_declares_token_pairing_only_when_supported(monkeypatch):
    for supported, expected in ((True, True), (False, None)):
        app = _app(monkeypatch, supported=supported, gate=PairingGate("1"))
        with TestClient(app) as client:
            card = client.get("/.well-known/agent-card.json").json()
        extensions = card["capabilities"]["extensions"]
        params = extensions[0]["params"]
        assert params.get("tokenPairing") is expected


# ---------------------------------------------------------------------------
# The client claim call


def test_client_claim_pairing_token():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["json"] = json.loads(request.content)
        captured["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json={"token": _CLAIMED_TOKEN})

    client = A2AClient(
        base_url="http://peer.invalid",
        token="",
        credential_store=InMemoryCredentialStore(),
    )
    client._client = httpx.Client(
        base_url="http://peer.invalid",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    assert client.claim_pairing_token("12345678") == _CLAIMED_TOKEN
    assert captured["json"] == {"code": "12345678"}
    assert captured["auth"] is None


# ---------------------------------------------------------------------------
# The register action's provisioning step


def _card(base_url: str) -> dict:
    return {
        "name": "uagent",
        "description": "uagent A2A server",
        "version": "0.9.0",
        "supportedInterfaces": [
            {
                "url": base_url,
                "protocolBinding": "HTTP+JSON",
                "protocolVersion": "1.0",
            }
        ],
        "capabilities": {
            "streaming": True,
            "extensions": [
                {
                    "uri": EXTENSION_URI,
                    "required": False,
                    "params": {
                        "serviceType": SSDP_SERVICE_TYPE,
                        "agentUuid": EXAMPLE_UUID,
                    },
                }
            ],
        },
        "skills": [{"id": "general", "name": "General assistance"}],
    }


class _CardHandler(BaseHTTPRequestHandler):
    body = b""

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(type(self).body)))
        self.end_headers()
        self.wfile.write(type(self).body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture()
def tool_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = InMemoryCredentialStore()
    monkeypatch.setattr(a2a_servers_tool, "get_state_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "uagent.auth.credential_store.get_default_credential_store",
        lambda: store,
    )
    httpd = HTTPServer(("127.0.0.1", 0), _CardHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{httpd.server_address[1]}"
    _CardHandler.body = json.dumps(_card(base_url)).encode()
    yield base_url, store, tmp_path
    httpd.shutdown()


def _payload(raw: str) -> dict:
    payload = json.loads(raw)
    if isinstance(payload, dict) and "ok" in payload and "d" in payload:
        merged = dict(payload["d"] or {})
        merged["ok"] = payload["ok"]
        return merged
    return payload


class _ClaimingClient:
    error: Exception | None = None
    on_claim = None

    def __init__(self, *, base_url: str, token: str, timeout_sec: float):
        self.base_url = base_url

    def claim_pairing_token(self, code: str) -> str:
        if type(self).error is not None:
            raise type(self).error
        assert code == "12345678"
        if type(self).on_claim is not None:
            type(self).on_claim()
        return _CLAIMED_TOKEN


def test_register_with_pairing_code_provisions_the_token(
    tool_env, monkeypatch: pytest.MonkeyPatch
):
    base_url, store, _tmp = tool_env
    _ClaimingClient.error = None
    _ClaimingClient.on_claim = None
    monkeypatch.setattr("uagent.a2a.client.A2AClient", _ClaimingClient)
    result = _payload(
        a2a_servers_tool.run_tool(
            {
                "action": "register",
                "card_url": base_url + "/.well-known/agent-card.json",
                "pairing_code": "12345678",
            }
        )
    )
    assert result["ok"] is True
    assert result["token_provisioned"] is True
    assert result["credential_name"] == f"a2a/agent-{EXAMPLE_UUID}"
    credential = store.get(f"a2a/agent-{EXAMPLE_UUID}")
    assert credential is not None
    assert credential.secret == _CLAIMED_TOKEN
    profile = a2a_servers_tool.resolve_profile(result["name"])
    assert profile["token"] == _CLAIMED_TOKEN


def test_register_pairing_does_not_attach_token_to_a_replaced_entry(
    tool_env, monkeypatch: pytest.MonkeyPatch
):
    base_url, store, _tmp = tool_env
    _ClaimingClient.error = None

    def _replace_entry() -> None:
        # Another process re-registers the same name at a different
        # destination while the pairing claim is in flight.
        a2a_servers_tool.run_tool(
            {
                "action": "add",
                "name": "uagent",
                "base_url": "http://127.0.0.1:9/replacement",
            }
        )

    _ClaimingClient.on_claim = _replace_entry
    monkeypatch.setattr("uagent.a2a.client.A2AClient", _ClaimingClient)
    try:
        result = _payload(
            a2a_servers_tool.run_tool(
                {
                    "action": "register",
                    "card_url": base_url + "/.well-known/agent-card.json",
                    "pairing_code": "12345678",
                }
            )
        )
    finally:
        _ClaimingClient.on_claim = None
    assert result["ok"] is True
    assert result["token_provisioned"] is False
    assert "registration changed" in result["pairing_error"]
    # The claimed token was not stored, and the replacement entry
    # does not resolve with the original server's token.
    assert store.get(f"a2a/agent-{EXAMPLE_UUID}") is None
    profile = a2a_servers_tool.resolve_profile(result["name"])
    assert profile["base_url"] == "http://127.0.0.1:9/replacement"
    assert not profile.get("token")
    assert not profile.get("credential_name")


def test_register_with_failed_claim_keeps_the_registration(
    tool_env, monkeypatch: pytest.MonkeyPatch
):
    base_url, store, _tmp = tool_env
    _ClaimingClient.error = RuntimeError("403 Forbidden")
    monkeypatch.setattr("uagent.a2a.client.A2AClient", _ClaimingClient)
    result = _payload(
        a2a_servers_tool.run_tool(
            {
                "action": "register",
                "card_url": base_url + "/.well-known/agent-card.json",
                "pairing_code": "12345678",
            }
        )
    )
    assert result["ok"] is True
    assert result["token_provisioned"] is False
    assert "403" in result["pairing_error"]
    assert result["credential_name"] is None
    assert store.get(f"a2a/agent-{EXAMPLE_UUID}") is None


def test_pairing_supported_follows_advertise_opt_in(monkeypatch):
    monkeypatch.delenv("UAGENT_A2A_DISCOVERY_ADVERTISE", raising=False)
    assert discovery.pairing_supported() is False
    monkeypatch.setenv("UAGENT_A2A_DISCOVERY_ADVERTISE", "1")
    assert discovery.pairing_supported() is True


# ---------------------------------------------------------------------------
# The startup pairing-code print


def _run_server_main(monkeypatch, capsys, *, port: str) -> tuple[str, list]:
    """Drive server.main() with the network-facing pieces stubbed out.

    Returns the captured stderr text and the confirmation-code calls.
    The pairing gate is fixed, so the printed code is known.
    """
    import os
    import sys
    import types

    import uagent
    from uagent.runtime.observability.settings import (
        _reset_observability_settings_for_tests,
        refresh_observability_settings,
    )

    class _Stdout:
        def reconfigure(self, **_kwargs) -> None:
            return None

    _reset_observability_settings_for_tests()
    monkeypatch.setattr(sys, "stdout", _Stdout())
    monkeypatch.setattr(
        server,
        "reload_dotenv_custom",
        lambda: refresh_observability_settings(environ={}),
    )
    monkeypatch.setattr(
        server,
        "validate_or_exit_startup_env",
        lambda *, context: None,
    )
    fake_tools = types.ModuleType("uagent.tools")
    fake_tools.configure_default_confirmation = lambda: None
    monkeypatch.setitem(sys.modules, "uagent.tools", fake_tools)
    fake_core = types.SimpleNamespace(tools_enabled=True)
    monkeypatch.setattr(uagent, "core", fake_core, raising=False)
    monkeypatch.setattr(
        server,
        "build_app",
        lambda *, recover_tasks, sandbox_required, tck_scenarios_enabled: object(),
    )
    monkeypatch.setattr(server.uvicorn, "run", lambda *a, **k: None)
    monkeypatch.setattr(server, "pairing_gate", lambda: PairingGate("12345678"))
    confirmation_calls: list = []
    monkeypatch.setattr(
        server,
        "_print_confirmation_code",
        lambda host, port: confirmation_calls.append((host, port)),
    )
    monkeypatch.setenv("UAGENT_A2A_DISCOVERY_ADVERTISE", "1")
    monkeypatch.delenv("UAGENT_A2A_PUBLIC_BASE_URL", raising=False)
    saved_port = os.environ.get("UAGENT_A2A_PORT")
    saved_host = os.environ.get("UAGENT_A2A_HOST")
    try:
        server.main(["--host", "127.0.0.1", "--port", port])
    finally:
        _reset_observability_settings_for_tests()
        for key, saved in (
            ("UAGENT_A2A_PORT", saved_port),
            ("UAGENT_A2A_HOST", saved_host),
        ):
            if saved is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = saved
    return capsys.readouterr().err, confirmation_calls


def test_main_prints_pairing_code_with_port_zero(monkeypatch, capsys):
    # With --port 0 the OS assigns the listen port, so the
    # confirmation code (fetched from the server's own card) cannot
    # be printed -- but the pairing code needs no port, and the card
    # still declares tokenPairing with /pairing/claim enabled, so
    # the operator must still receive the code.
    err, confirmation_calls = _run_server_main(monkeypatch, capsys, port="0")
    assert "pairing_code=12345678" in err
    assert confirmation_calls == []


def test_main_prints_pairing_and_confirmation_codes_with_fixed_port(
    monkeypatch, capsys
):
    err, confirmation_calls = _run_server_main(monkeypatch, capsys, port="9876")
    assert "pairing_code=12345678" in err
    assert len(confirmation_calls) == 1
    assert confirmation_calls[0][0] == "127.0.0.1"
