"""Tests for the a2a_servers tool's discover/register actions.

UPnP discovery extension Sections 7-8: registration stores the
agent UUID, the card URL and fingerprint, and only a credential
reference (the token itself goes to the credential store);
conflicts and fingerprint changes are surfaced, never merged.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from uagent.a2a.discovery import EXTENSION_URI, SSDP_SERVICE_TYPE
from uagent.auth.credential_store import InMemoryCredentialStore
from uagent.tools import a2a_servers_tool


def _payload(raw: str) -> dict:
    payload = json.loads(raw)
    if isinstance(payload, dict) and "ok" in payload and "d" in payload:
        merged = dict(payload["d"] or {})
        merged["ok"] = payload["ok"]
        if not payload["ok"] and payload.get("msg") and "error" not in merged:
            merged["error"] = payload["msg"]
        return merged
    return payload


EXAMPLE_UUID = "3f6b2c90-6f5f-4c1e-9d3a-2b7f0a1c8e55"


def _card(
    base_url: str,
    *,
    version: str = "0.9.0",
    uuid: str = EXAMPLE_UUID,
    name: str = "uagent",
) -> dict:
    return {
        "name": name,
        "description": "uagent A2A server",
        "version": version,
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
                        "agentUuid": uuid,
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
    server = HTTPServer(("127.0.0.1", 0), _CardHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    _CardHandler.body = json.dumps(_card(base_url)).encode()
    yield base_url, store, tmp_path
    server.shutdown()
    server.server_close()


def _run(args: dict) -> dict:
    return _payload(a2a_servers_tool.run_tool(args))


def _registry(tmp_path: Path) -> dict:
    return _payload((tmp_path / "a2a" / "a2a_servers.json").read_text())


def test_register_stores_a_credential_reference_only(tool_env) -> None:
    base_url, store, tmp_path = tool_env
    result = _run(
        {
            "action": "register",
            "card_url": base_url + "/.well-known/agent-card.json",
            "token": "secret-token",
        }
    )
    assert result["ok"] is True
    assert result["action"] == "created"
    assert result["name"] == "uagent"
    assert result["credential_name"] == f"a2a/agent-{EXAMPLE_UUID}"
    assert result["confirmation_code"]

    entry = _registry(tmp_path)["servers"][0]
    assert entry["agent_uuid"] == EXAMPLE_UUID
    assert entry["card_fingerprint"] == result["fingerprint"]
    assert entry["token"] is None
    assert "secret-token" not in json.dumps(entry)

    credential = store.get(f"a2a/agent-{EXAMPLE_UUID}")
    assert credential is not None
    assert credential.secret == "secret-token"

    profile = a2a_servers_tool.resolve_profile("uagent")
    assert profile["token"] == "secret-token"
    assert profile["base_url"] == base_url


def test_register_named_default_keeps_the_shared_default_credential(
    tool_env,
) -> None:
    # Regression (P1): registration keyed the credential slot by the
    # display name, so a card named "default" (or an explicit name
    # of "default") wrote its token to a2a/default -- the shared
    # default credential A2AClient and the local server's bearer
    # auth resolve -- silently replacing it even with an otherwise
    # empty registry. The slot is now keyed by the agent UUID.
    from uagent.auth.credential_store import Credential, CredentialKind

    base_url, store, _tmp_path = tool_env
    store.set(
        Credential(
            name="a2a/default",
            kind=CredentialKind.A2A,
            secret="shared-token",
        )
    )
    _CardHandler.body = json.dumps(_card(base_url, name="default")).encode()
    result = _run(
        {
            "action": "register",
            "card_url": base_url + "/.well-known/agent-card.json",
            "token": "secret-token",
        }
    )
    assert result["ok"] is True
    assert result["name"] == "default"
    assert result["credential_name"] == f"a2a/agent-{EXAMPLE_UUID}"

    shared = store.get("a2a/default")
    assert shared is not None
    assert shared.secret == "shared-token"
    own = store.get(f"a2a/agent-{EXAMPLE_UUID}")
    assert own is not None
    assert own.secret == "secret-token"
    # The registered profile still resolves to its own token.
    profile = a2a_servers_tool.resolve_profile("default")
    assert profile["token"] == "secret-token"


def test_register_accepts_a_base_url(tool_env) -> None:
    base_url, _store, _tmp = tool_env
    result = _run({"action": "register", "base_url": base_url})
    assert result["ok"] is True
    assert result["action"] == "created"


def test_reregister_updates_instead_of_duplicating(tool_env) -> None:
    base_url, _store, tmp_path = tool_env
    first = _run({"action": "register", "base_url": base_url})
    second = _run({"action": "register", "base_url": base_url})
    assert first["action"] == "created"
    assert second["action"] == "updated"
    assert len(_registry(tmp_path)["servers"]) == 1


def test_register_derives_a_name_on_collision(tool_env) -> None:
    base_url, _store, _tmp = tool_env
    added = _run(
        {
            "action": "add",
            "name": "uagent",
            "base_url": "http://192.0.2.10:8765",
        }
    )
    assert added["ok"] is True
    result = _run({"action": "register", "base_url": base_url})
    assert result["ok"] is True
    assert result["name"] == f"uagent-{EXAMPLE_UUID[:8]}"


def test_register_surfaces_a_fingerprint_change(tool_env) -> None:
    base_url, _store, _tmp = tool_env
    assert _run({"action": "register", "base_url": base_url})["ok"] is True
    _CardHandler.body = json.dumps(_card(base_url, version="0.9.1")).encode()
    refused = _run({"action": "register", "base_url": base_url})
    assert refused["ok"] is False
    assert refused["confirmation_code"]
    accepted = _run(
        {
            "action": "register",
            "base_url": base_url,
            "accept_changed_fingerprint": True,
        }
    )
    assert accepted["ok"] is True
    assert accepted["action"] == "updated"


def test_register_conflicts_for_the_same_uuid_elsewhere(tool_env) -> None:
    base_url, _store, _tmp = tool_env
    assert _run({"action": "register", "base_url": base_url})["ok"] is True
    other_base = "http://192.0.2.20:8765"
    _CardHandler.body = json.dumps(_card(other_base, version="0.9.1")).encode()
    result = _run({"action": "register", "base_url": base_url})
    assert result["ok"] is False


def test_register_rejects_an_unreachable_card(tool_env) -> None:
    _base_url, _store, _tmp = tool_env
    result = _run(
        {
            "action": "register",
            "card_url": "http://127.0.0.1:1/.well-known/agent-card.json",
        }
    )
    assert result["ok"] is False


def test_discover_cross_references_the_registry(
    tool_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _store, _tmp = tool_env
    assert _run({"action": "register", "base_url": base_url})["ok"] is True

    from uagent.a2a import discover as _discover

    candidate = _discover.evaluate_url(base_url + "/.well-known/agent-card.json")
    # The tool imports discover lazily; patch the module attribute.
    monkeypatch.setattr(_discover, "collect_candidates", lambda **kw: [candidate])
    result = _run({"action": "discover"})
    assert result["ok"] is True
    assert len(result["candidates"]) == 1
    found = result["candidates"][0]
    assert found["registered_name"] == "uagent"
    assert found["fingerprint_matches"] is True


def test_resolve_profile_initializes_the_secrets_backend_on_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Regression: the read side of a credential reference must
    # initialize the secrets backend too. In a fresh process the
    # file-backed store's decrypt fails (NameError from the
    # unloaded crypto globals, wrapped as ValueError) until the
    # backend is initialized; resolve_profile must init and retry.
    import uagent.auth.credential_store as cs_module
    from uagent.auth.credential_store import PersistentCredentialStore
    from uagent.tools import secrets_tool

    store = PersistentCredentialStore(tmp_path / "credentials.json")
    monkeypatch.setattr(
        "uagent.auth.credential_store.get_default_credential_store",
        lambda: store,
    )
    monkeypatch.setattr(secrets_tool, "get_state_dir", lambda: tmp_path)
    monkeypatch.setattr(a2a_servers_tool, "get_state_dir", lambda: tmp_path)

    a2a_servers_tool._store_a2a_credential("a2a/uagent", "secret-token")

    cfg_dir = tmp_path / "a2a"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "a2a_servers.json").write_text(
        json.dumps(
            {
                "version": 1,
                "default": "uagent",
                "servers": [
                    {
                        "name": "uagent",
                        "base_url": "http://127.0.0.1:8765",
                        "token": None,
                        "credential_name": "a2a/uagent",
                    }
                ],
            }
        )
    )

    real_resolve = cs_module.resolve_credential_secret
    calls = {"n": 0}
    init_calls: list[dict] = []
    real_run_tool = secrets_tool.run_tool

    def flaky_resolve(name, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("invalid encrypted OAuth token")
        return real_resolve(name, **kwargs)

    def recording_run_tool(args):
        init_calls.append(args)
        return real_run_tool(args)

    monkeypatch.setattr(cs_module, "resolve_credential_secret", flaky_resolve)
    monkeypatch.setattr(secrets_tool, "run_tool", recording_run_tool)

    profile = a2a_servers_tool.resolve_profile("uagent")
    assert profile["token"] == "secret-token"
    assert calls["n"] == 2
    assert init_calls and init_calls[0].get("action") == "init"


def _write_registry(tmp_path: Path, entry: dict) -> None:
    cfg_dir = tmp_path / "a2a"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "a2a_servers.json").write_text(
        json.dumps({"version": 1, "default": entry["name"], "servers": [entry]})
    )


def test_resolve_profile_fails_closed_for_an_unresolvable_credential(
    tool_env,
) -> None:
    # Regression (P1): a profile with an explicit credential
    # reference whose credential is missing must not resolve to a
    # token-less profile -- a2a_send would then let A2AClient
    # substitute its default credential (a2a/default or
    # UAGENT_A2A_TOKEN) and send another agent's token to this
    # profile's endpoint.
    _base_url, _store, tmp_path = tool_env
    _write_registry(
        tmp_path,
        {
            "name": "uagent",
            "base_url": "http://127.0.0.1:8765",
            "token": None,
            "credential_name": "a2a/uagent",
        },
    )
    with pytest.raises(ValueError, match="could not be resolved"):
        a2a_servers_tool.resolve_profile("uagent")


def test_resolve_profile_initializes_the_backend_for_enc_v1_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Regression: the enc_v1 token form (written by the `add`
    # action) decrypts directly through secrets_tool, so a fresh
    # process hit the same unloaded-crypto NameError as the
    # credential-reference path. resolve_profile must init and
    # retry there too.
    from uagent.tools import secrets_tool

    monkeypatch.setattr(a2a_servers_tool, "get_state_dir", lambda: tmp_path)
    _write_registry(
        tmp_path,
        {
            "name": "uagent",
            "base_url": "http://127.0.0.1:8765",
            "token": {"enc_v1": "ciphertext"},
        },
    )

    calls = {"n": 0}
    init_calls: list[dict] = []

    def flaky_decrypt(enc_b64: str) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise NameError("name 'HKDF' is not defined")
        assert enc_b64 == "ciphertext"
        return "legacy-token"

    monkeypatch.setattr(a2a_servers_tool, "decrypt_from_b64", flaky_decrypt)
    monkeypatch.setattr(
        secrets_tool,
        "run_tool",
        lambda args: init_calls.append(args) or "{}",
    )

    profile = a2a_servers_tool.resolve_profile("uagent")
    assert profile["token"] == "legacy-token"
    assert calls["n"] == 2
    assert init_calls and init_calls[0].get("action") == "init"


def test_discover_reports_a_hint_when_nothing_is_found(
    tool_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.a2a import discover as _discover

    monkeypatch.setattr(_discover, "collect_candidates", lambda **kw: [])
    result = _run({"action": "discover"})
    assert result["ok"] is True
    assert result["candidates"] == []
    assert "1900" in result["hint"]


def test_store_a2a_credential_initializes_the_secrets_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Regression: with the default file-backed credential store, a
    # fresh state directory has no secrets key yet, so store.set()
    # raised FileNotFoundError (and in a fresh process with an
    # existing key, NameError from the unloaded crypto globals).
    # _store_a2a_credential must initialize the backend first.
    from uagent.auth.credential_store import PersistentCredentialStore
    from uagent.tools import secrets_tool

    store = PersistentCredentialStore(tmp_path / "credentials.json")
    monkeypatch.setattr(
        "uagent.auth.credential_store.get_default_credential_store",
        lambda: store,
    )
    monkeypatch.setattr(secrets_tool, "get_state_dir", lambda: tmp_path)

    a2a_servers_tool._store_a2a_credential("a2a/uagent", "secret-token")

    assert (tmp_path / "uagent_secret_key").exists()
    credential = store.get("a2a/uagent")
    assert credential is not None
    assert credential.secret == "secret-token"


def _confirmation_fetch_url(
    monkeypatch: pytest.MonkeyPatch, host: str, port: int
) -> str:
    import time

    from uagent.a2a import discover as _discover
    from uagent.a2a import server as _server

    seen: list[str] = []

    def fake_fetch(url: str, timeout_s: float = 2.0):
        seen.append(url)
        return b"{}", {}

    monkeypatch.setattr(_discover, "fetch_card", fake_fetch)
    _server._print_confirmation_code(host, port)
    deadline = time.monotonic() + 5.0
    while not seen and time.monotonic() < deadline:
        time.sleep(0.05)
    assert seen, "confirmation code fetch never ran"
    return seen[0]


def test_confirmation_code_fetch_uses_ipv6_loopback_for_ipv6_wildcard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Regression: mapping "::" to 127.0.0.1 never reaches an
    # IPv6-only wildcard listener, so no code was printed.
    url = _confirmation_fetch_url(monkeypatch, "::", 8765)
    assert url.startswith("http://[::1]:8765/")


def test_confirmation_code_fetch_uses_ipv4_loopback_for_ipv4_wildcard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = _confirmation_fetch_url(monkeypatch, "0.0.0.0", 8765)
    assert url.startswith("http://127.0.0.1:8765/")


# ---------------------------------------------------------------------------
# Lifecycle (extension Sections 9-10): card version, liveness,
# address changes, removal, first-use verification
# ---------------------------------------------------------------------------


def _register(tool_env, **extra) -> dict:
    base_url, _store, _tmp = tool_env
    args = {
        "action": "register",
        "card_url": base_url + "/.well-known/agent-card.json",
        "token": "secret-token",
    }
    args.update(extra)
    result = _run(args)
    assert result["ok"] is True
    return result


def test_register_records_the_card_version(tool_env) -> None:
    _base_url, _store, tmp_path = tool_env
    _register(tool_env)
    entry = _registry(tmp_path)["servers"][0]
    assert entry["card_version"] == "0.9.0"


def test_remove_keeps_the_credential_by_default(tool_env) -> None:
    _base_url, store, tmp_path = tool_env
    _register(tool_env)
    result = _run({"action": "remove", "name": "uagent"})
    assert result["ok"] is True
    assert result["credential_kept"] == f"a2a/agent-{EXAMPLE_UUID}"
    assert _registry(tmp_path)["servers"] == []
    assert store.get(f"a2a/agent-{EXAMPLE_UUID}") is not None


def test_remove_deletes_the_credential_when_asked(tool_env) -> None:
    _base_url, store, tmp_path = tool_env
    _register(tool_env)
    result = _run({"action": "remove", "name": "uagent", "delete_credential": True})
    assert result["ok"] is True
    assert result["credential_deleted"] is True
    assert _registry(tmp_path)["servers"] == []
    assert store.get(f"a2a/agent-{EXAMPLE_UUID}") is None


def test_list_probes_registered_agents(tool_env) -> None:
    base_url, _store, _tmp = tool_env
    _register(tool_env)

    result = _run({"action": "list"})
    assert result["servers"][0]["status"] == "online"
    assert result["servers"][0]["card_version"] == "0.9.0"

    # A different agent answering at the same address is offline
    # for this registration: the probe checks the agent UUID.
    _CardHandler.body = json.dumps(
        _card(base_url, uuid="11111111-2222-4333-8444-555555555555")
    ).encode()
    result = _run({"action": "list"})
    assert result["servers"][0]["status"] == "offline"

    result = _run({"action": "list", "probe": False})
    assert "status" not in result["servers"][0]


def _candidate(**overrides):
    from uagent.a2a.discover import Candidate

    fields = {
        "agent_uuid": EXAMPLE_UUID,
        "locations": ["http://192.0.2.10:8765/.well-known/agent-card.json"],
        "name": "uagent",
        "version": "0.9.0",
        "card_url": "http://192.0.2.10:8765/.well-known/agent-card.json",
        "base_url": "http://192.0.2.10:8765",
        "fingerprint": None,
    }
    fields.update(overrides)
    return Candidate(**fields)


def test_discover_reports_a_moved_agent_without_moving_it(
    tool_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Discovery presents the move; it never repoints the
    # registration by itself. SSDP is unauthenticated and the card
    # is public, so a copied card advertising the same UUID from
    # another address would otherwise inherit the stored
    # credential on the next send.
    from uagent.a2a import discover as _discover

    base_url, _store, tmp_path = tool_env
    registered = _register(tool_env)
    candidate = _candidate(fingerprint=registered["fingerprint"])
    monkeypatch.setattr(_discover, "collect_candidates", lambda **kw: [candidate])
    result = _run({"action": "discover"})
    item = result["candidates"][0]
    assert item["address_changed"] is True
    assert item["registered_name"] == "uagent"
    entry = _registry(tmp_path)["servers"][0]
    assert entry["base_url"] == base_url


def test_register_follows_a_move_and_rearms_first_use(
    tool_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The explicit register flow is how a move is followed: the
    # stored URLs update, and first-use verification re-arms for
    # the new destination.
    from uagent.a2a import discover as _discover

    _base_url, _store, tmp_path = tool_env
    registered = _register(tool_env)
    registry_path = tmp_path / "a2a" / "a2a_servers.json"
    cfg = _payload(registry_path.read_text())
    cfg["servers"][0]["verified"] = True
    registry_path.write_text(json.dumps(cfg))

    candidate = _candidate(fingerprint=registered["fingerprint"])
    monkeypatch.setattr(_discover, "evaluate_url", lambda url: candidate)
    result = _run({"action": "register", "card_url": candidate.card_url})
    assert result["ok"] is True
    assert result["action"] == "updated"
    entry = _registry(tmp_path)["servers"][0]
    assert entry["base_url"] == "http://192.0.2.10:8765"
    assert entry["verified"] is False


def test_discover_never_moves_a_registration_with_a_different_card(
    tool_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.a2a import discover as _discover

    base_url, _store, tmp_path = tool_env
    _register(tool_env)
    candidate = _candidate(fingerprint="0" * 64, version="1.0.0")
    monkeypatch.setattr(_discover, "collect_candidates", lambda **kw: [candidate])
    result = _run({"action": "discover"})
    item = result["candidates"][0]
    assert item["address_changed"] is False
    assert item["fingerprint_matches"] is False
    # The fingerprint change came with a card version change;
    # both facts are presented (extension Section 8).
    assert item["version_changed"] is True
    entry = _registry(tmp_path)["servers"][0]
    assert entry["base_url"] == base_url


class _FakeA2AClient:
    instances: list["_FakeA2AClient"] = []
    extended_card: dict = {}
    extended_error: Exception | None = None

    def __init__(self, *, base_url: str, token: str, timeout_sec: float):
        self.base_url = base_url
        self.token = token
        self.extended_calls = 0
        self.sent: list[str] = []
        type(self).instances.append(self)

    def get_extended_agent_card(self) -> dict:
        self.extended_calls += 1
        if type(self).extended_error is not None:
            raise type(self).extended_error
        return type(self).extended_card

    def send_message(
        self, *, text: str, return_immediately: bool = False, context_id=None
    ) -> dict:
        self.sent.append(text)
        return {"id": "task-1", "status": "working"}

    def close(self) -> None:
        pass


def _send_env(tool_env, monkeypatch: pytest.MonkeyPatch):
    from uagent.tools import a2a_send_tool

    base_url, _store, tmp_path = tool_env
    _register(tool_env)
    _FakeA2AClient.instances = []
    _FakeA2AClient.extended_card = _card(base_url)
    _FakeA2AClient.extended_error = None
    monkeypatch.setattr("uagent.a2a.client.A2AClient", _FakeA2AClient)
    return a2a_send_tool, tmp_path


def test_first_use_verifies_once_then_sends(tool_env, monkeypatch) -> None:
    a2a_send_tool, tmp_path = _send_env(tool_env, monkeypatch)

    result = _payload(a2a_send_tool.run_tool({"profile": "uagent", "message": "hello"}))
    assert result["ok"] is True
    assert sum(i.extended_calls for i in _FakeA2AClient.instances) == 1
    entry = _registry(tmp_path)["servers"][0]
    assert entry["verified"] is True

    result = _payload(a2a_send_tool.run_tool({"profile": "uagent", "message": "again"}))
    assert result["ok"] is True
    # The second use does not verify again.
    assert sum(i.extended_calls for i in _FakeA2AClient.instances) == 1


def test_first_use_does_not_verify_a_reregistered_profile(
    tool_env, monkeypatch
) -> None:
    # A re-registration at a new address landing while the
    # extended-card request is in flight must not inherit the
    # verification: the new destination was never contacted.
    a2a_send_tool, tmp_path = _send_env(tool_env, monkeypatch)

    class _MovingClient(_FakeA2AClient):
        def get_extended_agent_card(self) -> dict:
            registry_path = tmp_path / "a2a" / "a2a_servers.json"
            cfg = _payload(registry_path.read_text())
            cfg["servers"][0]["base_url"] = "http://192.0.2.10:8765"
            cfg["servers"][0]["verified"] = False
            registry_path.write_text(json.dumps(cfg))
            return super().get_extended_agent_card()

    monkeypatch.setattr("uagent.a2a.client.A2AClient", _MovingClient)
    result = _payload(a2a_send_tool.run_tool({"profile": "uagent", "message": "hello"}))
    assert result["ok"] is True
    entry = _registry(tmp_path)["servers"][0]
    assert entry["base_url"] == "http://192.0.2.10:8765"
    assert entry["verified"] is False


def test_first_use_failure_blocks_the_send(tool_env, monkeypatch) -> None:
    a2a_send_tool, _tmp = _send_env(tool_env, monkeypatch)
    _FakeA2AClient.extended_error = RuntimeError("401 Unauthorized")

    result = _payload(a2a_send_tool.run_tool({"profile": "uagent", "message": "hello"}))
    assert result["ok"] is False
    assert "First-use verification failed" in result["detail"]
    assert all(not i.sent for i in _FakeA2AClient.instances)


class _ConcurrentFakeClient:
    """Extended-card client keyed by base_url, for parallel first use."""

    cards: dict[str, dict] = {}

    def __init__(self, *, base_url: str, token: str, timeout_sec: float):
        self.base_url = base_url

    def get_extended_agent_card(self) -> dict:
        return type(self).cards[self.base_url]

    def close(self) -> None:
        pass


def test_parallel_first_use_keeps_the_registry_intact(
    tool_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Regression: a2a_send is parallel-safe, so two discovery
    # profiles first used in the same batch verify concurrently.
    # Their read-modify-write cycles on the shared registry must be
    # serialized (and the write atomic): without that, updates are
    # lost or the file is left as invalid JSON.
    _base_url, _store, tmp_path = tool_env
    uuid_b = "11111111-2222-4333-8444-555555555555"
    profiles = [
        {
            "name": "agent-a",
            "base_url": "http://192.0.2.10:8765",
            "agent_uuid": EXAMPLE_UUID,
            "token": "token-a",
        },
        {
            "name": "agent-b",
            "base_url": "http://192.0.2.11:8765",
            "agent_uuid": uuid_b,
            "token": "token-b",
        },
    ]
    _ConcurrentFakeClient.cards = {
        p["base_url"]: _card(p["base_url"], uuid=p["agent_uuid"], name=p["name"])
        for p in profiles
    }
    monkeypatch.setattr("uagent.a2a.client.A2AClient", _ConcurrentFakeClient)
    registry_path = tmp_path / "a2a" / "a2a_servers.json"

    for _ in range(50):
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "default": "agent-a",
                    "servers": [
                        {**p, "credential_name": None, "verified": False}
                        for p in profiles
                    ],
                }
            )
        )
        threads = [
            threading.Thread(target=a2a_servers_tool.verify_first_use, args=(dict(p),))
            for p in profiles
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        registry = _registry(tmp_path)
        assert [s["verified"] for s in registry["servers"]] == [True, True]


def test_first_use_rejects_a_card_naming_another_agent(tool_env, monkeypatch) -> None:
    a2a_send_tool, _tmp = _send_env(tool_env, monkeypatch)
    base_url, _store, _t = tool_env
    _FakeA2AClient.extended_card = _card(
        base_url, uuid="11111111-2222-4333-8444-555555555555"
    )

    result = _payload(a2a_send_tool.run_tool({"profile": "uagent", "message": "hello"}))
    assert result["ok"] is False
    assert "First-use verification failed" in result["detail"]
    assert all(not i.sent for i in _FakeA2AClient.instances)


def test_registry_file_lock_times_out_while_held(tool_env) -> None:
    import pytest as _pytest

    with a2a_servers_tool._cfg_file_lock():
        with _pytest.raises(TimeoutError):
            with a2a_servers_tool._cfg_file_lock(timeout=0.3):
                pass


def test_registry_file_lock_ignores_a_leftover_lock_file(tool_env, tmp_path) -> None:
    import os
    import time as _time

    cfg_dir = tmp_path / "a2a"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    lock_path = cfg_dir / ".a2a_servers.json.lock"
    lock_path.write_text("999999")
    old = _time.time() - 3600
    os.utime(lock_path, (old, old))
    # A lock file left behind by a crashed process holds no OS lock,
    # so it must not block a new holder, however old it looks.
    with a2a_servers_tool._cfg_file_lock(timeout=2):
        pass
    # The file itself is never unlinked (only the OS lock is taken
    # and released), and a later acquisition succeeds right away.
    assert lock_path.exists()
    with a2a_servers_tool._cfg_file_lock(timeout=2):
        pass


def test_registry_file_lock_is_released_when_the_holder_dies(tmp_path) -> None:
    # The OS releases the lock when the holding process dies, so a
    # crash needs no stale-age takeover: the next process acquires
    # the lock as soon as the holder is gone.
    import os
    import subprocess
    import sys

    src_dir = str(Path(a2a_servers_tool.__file__).resolve().parents[2])
    env = {
        **os.environ,
        "UAGENT_STATE_DIR": str(tmp_path),
        "PYTHONPATH": src_dir,
    }
    holder_script = (
        "import time\n"
        "from uagent.tools import a2a_servers_tool as tool\n"
        "with tool._cfg_file_lock():\n"
        "    print('locked', flush=True)\n"
        "    time.sleep(60)\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_script],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "locked"
    finally:
        holder.kill()
        holder.wait(timeout=30)
    waiter_script = (
        "from uagent.tools import a2a_servers_tool as tool\n"
        "with tool._cfg_file_lock(timeout=5):\n"
        "    pass\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", waiter_script],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_registry_updates_from_two_processes_are_not_lost(tmp_path) -> None:
    # Two UAG processes sharing one state directory must not lose
    # each other's registry updates: the read-modify-write cycle is
    # serialized by the cross-process file lock, not just the
    # in-process RLock.
    import os
    import subprocess
    import sys

    src_dir = str(Path(a2a_servers_tool.__file__).resolve().parents[2])
    script = (
        "import json, sys\n"
        "from uagent.tools import a2a_servers_tool as tool\n"
        "prefix, count = sys.argv[1], int(sys.argv[2])\n"
        "for i in range(count):\n"
        "    out = json.loads(tool.run_tool({'action': 'add', 'name': "
        "f'{prefix}-{i}', 'base_url': 'http://127.0.0.1:8765'}))\n"
        "    assert out['ok'], out\n"
    )
    env = {
        **os.environ,
        "UAGENT_STATE_DIR": str(tmp_path),
        "PYTHONPATH": src_dir,
    }
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", script, prefix, "15"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for prefix in ("alpha", "beta")
    ]
    for proc in procs:
        _out, err = proc.communicate(timeout=300)
        assert proc.returncode == 0, err
    registry = _registry(tmp_path)
    names = {s["name"] for s in registry["servers"]}
    expected = {f"{p}-{i}" for p in ("alpha", "beta") for i in range(15)}
    assert names == expected
