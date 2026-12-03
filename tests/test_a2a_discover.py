"""Tests for client-side A2A UPnP discovery (a2a/discover.py).

Covers draft-ukawa-a2a-upnp-discovery Sections 7 and 8: SSDP
response parsing and deduplication, the bounded card fetch, the
extension/UUID verification, the fingerprint and confirmation
code (Appendix A.3 numbers), and the registration planning
rules.  Socket-level search is a smoke test only: this sandbox
blocks UDP entirely, so it probes and skips there; CI runs it.
"""

from __future__ import annotations

import hashlib
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from uagent.a2a import discover
from uagent.a2a.advertise import build_search_response
from uagent.a2a.discovery import (
    EXTENSION_URI,
    SSDP_SERVICE_TYPE,
    AgentIdentity,
    note_agent_start,
)

EXAMPLE_UUID = "3f6b2c90-6f5f-4c1e-9d3a-2b7f0a1c8e55"
EXAMPLE_FINGERPRINT = (
    "9f2c41aa7b3e08d51c6a94f0b2d738e5a14c609d8f27b3e6a0951d4c8f02b67a93"
)


def _card(uuid: str = EXAMPLE_UUID, **overrides: object) -> dict:
    card: dict = {
        "name": "uagent",
        "description": "uagent A2A server",
        "version": "0.9.0",
        "supportedInterfaces": [
            {
                "url": "http://192.168.1.20:8765",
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
    card.update(overrides)
    return card


# ---------------------------------------------------------------------------
# SSDP parsing and deduplication
# ---------------------------------------------------------------------------


def test_parse_search_response_round_trips_the_advertiser() -> None:
    from uagent.a2a.advertise import Endpoint

    identity = AgentIdentity(agent_uuid=EXAMPLE_UUID, boot_id=7)
    endpoint = Endpoint(name="eth0", address="192.168.1.20")
    data = build_search_response(
        identity, endpoint, agent_port=8765, server="Linux/6 UPnP/2.0 uagent/1"
    )
    parsed = discover.parse_search_response(data, sender="192.168.1.20")
    assert parsed is not None
    assert parsed.agent_uuid == EXAMPLE_UUID
    assert parsed.location == "http://192.168.1.20:8765/.well-known/agent-card.json"
    assert parsed.boot_id == 7


def test_parse_search_response_rejects_other_services() -> None:
    data = (
        "HTTP/1.1 200 OK\r\n"
        "ST: urn:other:service:1\r\n"
        f"USN: uuid:{EXAMPLE_UUID}::urn:other:service:1\r\n"
        "LOCATION: http://192.168.1.20:8765/.well-known/agent-card.json\r\n"
        "\r\n"
    ).encode()
    assert discover.parse_search_response(data) is None


def test_parse_alive() -> None:
    data = (
        "NOTIFY * HTTP/1.1\r\n"
        "HOST: 239.255.255.250:1900\r\n"
        f"NT: {SSDP_SERVICE_TYPE}\r\n"
        "NTS: ssdp:alive\r\n"
        f"USN: uuid:{EXAMPLE_UUID}::{SSDP_SERVICE_TYPE}\r\n"
        "LOCATION: http://192.168.1.20:8765/.well-known/agent-card.json\r\n"
        "BOOTID.UPNP.ORG: 3\r\n"
        "\r\n"
    ).encode()
    parsed = discover.parse_alive(data, sender="192.168.1.20")
    assert parsed is not None
    assert parsed.agent_uuid == EXAMPLE_UUID
    assert parsed.boot_id == 3
    byebye = data.replace(b"ssdp:alive", b"ssdp:byebye")
    assert discover.parse_alive(byebye) is None


def test_dedupe_responses_groups_locations_by_uuid() -> None:
    responses = [
        discover.SsdpResponse(EXAMPLE_UUID, "http://a:8765/card", boot_id=1),
        discover.SsdpResponse(EXAMPLE_UUID, "http://b:8765/card", boot_id=2),
        discover.SsdpResponse(EXAMPLE_UUID, "http://a:8765/card", boot_id=2),
    ]
    agents = discover.dedupe_responses(responses)
    assert len(agents) == 1
    assert agents[0].locations == ["http://a:8765/card", "http://b:8765/card"]
    assert agents[0].boot_id == 2


# ---------------------------------------------------------------------------
# Fingerprint and confirmation code (Appendix A.3)
# ---------------------------------------------------------------------------


def test_confirmation_code_matches_spec_example() -> None:
    assert discover.confirmation_code(EXAMPLE_FINGERPRINT) == "477738"


def test_card_fingerprint_is_sha256_of_exact_bytes() -> None:
    raw = b'{"name": "uagent"}'
    assert discover.card_fingerprint(raw) == hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# Card verification
# ---------------------------------------------------------------------------


def test_verify_card_accepts_the_extension_declaration() -> None:
    assert discover.verify_card(_card(), expected_uuid=EXAMPLE_UUID) == EXAMPLE_UUID


def test_verify_card_rejects_uuid_mismatch() -> None:
    with pytest.raises(discover.CardError):
        discover.verify_card(
            _card(), expected_uuid="11111111-2222-4333-8444-555555555555"
        )


def test_verify_card_rejects_a_card_without_the_extension() -> None:
    card = _card()
    card["capabilities"] = {"streaming": True, "extensions": []}
    with pytest.raises(discover.CardError):
        discover.verify_card(card)


def test_verify_card_rejects_a_different_service_type() -> None:
    card = _card()
    card["capabilities"]["extensions"][0]["params"][
        "serviceType"
    ] = "urn:ukawa.biz:service:a2a-agent:2"
    assert discover.card_agent_uuid(card) is None


def test_card_base_url_prefers_the_interface_url() -> None:
    url = "http://192.168.1.20:8765/.well-known/agent-card.json"
    assert discover.card_base_url(_card(), url) == "http://192.168.1.20:8765"
    bare = _card()
    del bare["supportedInterfaces"]
    assert discover.card_base_url(bare, url) == "http://192.168.1.20:8765"


def test_card_base_url_reconciles_a_loopback_declaration() -> None:
    # A wildcard-bound server declares a loopback hint; fetched over
    # the LAN, the registration must keep the reachable LAN origin.
    card = _card()
    card["supportedInterfaces"][0]["url"] = "http://127.0.0.1:8765"
    url = "http://192.168.1.20:8765/.well-known/agent-card.json"
    assert discover.card_base_url(card, url) == "http://192.168.1.20:8765"


def test_card_base_url_keeps_loopback_for_a_local_fetch() -> None:
    card = _card()
    card["supportedInterfaces"][0]["url"] = "http://127.0.0.1:8765"
    url = "http://127.0.0.1:8765/.well-known/agent-card.json"
    assert discover.card_base_url(card, url) == "http://127.0.0.1:8765"


def test_card_base_url_keeps_a_public_declaration() -> None:
    card = _card()
    card["supportedInterfaces"][0]["url"] = "https://agents.example.com"
    url = "http://192.168.1.20:8765/.well-known/agent-card.json"
    assert discover.card_base_url(card, url) == "https://agents.example.com"


def test_card_base_url_selects_the_http_json_interface() -> None:
    # Regression: the first listed interface may use another
    # binding (gRPC, JSON-RPC); the HTTP+JSON client must register
    # the HTTP+JSON interface, not the first URL in the list.
    card = _card()
    card["supportedInterfaces"] = [
        {
            "url": "http://192.168.1.20:50051",
            "protocolBinding": "gRPC",
            "protocolVersion": "1.0",
        },
        {
            "url": "http://192.168.1.20:8765",
            "protocolBinding": "HTTP+JSON",
            "protocolVersion": "1.0",
        },
    ]
    url = "http://192.168.1.20:8765/.well-known/agent-card.json"
    assert discover.card_base_url(card, url) == "http://192.168.1.20:8765"


def test_card_base_url_rejects_a_malformed_interface_url() -> None:
    # urlparse raises ValueError on a malformed bracketed host; that
    # must surface as CardError so the candidate is rejected, not as
    # an exception escaping discovery.
    card = _card()
    card["supportedInterfaces"][0]["url"] = "http://[broken"
    url = "http://192.168.1.20:8765/.well-known/agent-card.json"
    with pytest.raises(discover.CardError):
        discover.card_base_url(card, url)


def test_card_base_url_normalizes_an_unbracketed_ipv6_declaration() -> None:
    # A same-machine server bound to "::" or "::1" declares an
    # unbracketed IPv6 interface URL, which strict URL parsers
    # reject; the profile must fall back to the fetched origin
    # (bracketed) so a2a_send can actually connect.
    for declared_url in ("http://::1:8765", "http://:::8765"):
        card = _card()
        card["supportedInterfaces"][0]["url"] = declared_url
        url = "http://[::1]:8765/.well-known/agent-card.json"
        assert discover.card_base_url(card, url) == "http://[::1]:8765"


def test_evaluate_candidate_isolates_a_malformed_interface_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # One responder's malformed card must not fail the whole
    # discovery run: the candidate carries the error instead.
    card = _card()
    card["supportedInterfaces"][0]["url"] = "http://[broken"
    raw = json.dumps(card).encode()
    monkeypatch.setattr(discover, "fetch_card", lambda url: (raw, card))
    agent = discover.DiscoveredAgent(
        agent_uuid=EXAMPLE_UUID, locations=["http://192.168.1.20:8765/card"]
    )
    candidate = discover.evaluate_candidate(agent)
    assert candidate.error is not None
    assert candidate.fingerprint is None


def test_card_base_url_rejects_a_card_without_http_json() -> None:
    # A card whose interfaces are all other bindings offers no
    # endpoint this client can use; reject it instead of
    # registering an unusable base URL.
    card = _card()
    card["supportedInterfaces"] = [
        {
            "url": "http://192.168.1.20:50051",
            "protocolBinding": "gRPC",
            "protocolVersion": "1.0",
        }
    ]
    url = "http://192.168.1.20:8765/.well-known/agent-card.json"
    with pytest.raises(discover.CardError):
        discover.card_base_url(card, url)


# ---------------------------------------------------------------------------
# Bounded card fetch against a local HTTP server
# ---------------------------------------------------------------------------


class _CardHandler(BaseHTTPRequestHandler):
    body = b""

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture()
def card_server():
    servers: list[HTTPServer] = []

    def serve(body: bytes) -> str:
        handler = type("H", (_CardHandler,), {"body": body})
        server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}/card"

    yield serve
    for server in servers:
        server.shutdown()
        server.server_close()


def test_fetch_card_returns_exact_bytes(card_server) -> None:
    raw_expected = json.dumps(_card(), indent=2).encode()
    url = card_server(raw_expected)
    raw, card = discover.fetch_card(url)
    assert raw == raw_expected
    assert discover.card_fingerprint(raw) == hashlib.sha256(raw_expected).hexdigest()
    assert card["name"] == "uagent"


def test_fetch_card_bounds_the_size(card_server) -> None:
    url = card_server(b"x" * 4096)
    with pytest.raises(discover.CardError):
        discover.fetch_card(url, max_bytes=1024)


def test_fetch_card_rejects_non_json(card_server) -> None:
    url = card_server(b"<html>not a card</html>")
    with pytest.raises(discover.CardError):
        discover.fetch_card(url)


def test_fetch_card_rejects_deeply_nested_json(card_server) -> None:
    # A hostile responder can nest JSON deeply enough to exhaust
    # the parser's stack within the size limit; that must surface
    # as CardError so the candidate is isolated, not as a
    # RecursionError escaping the whole discovery run.
    url = card_server(b"[" * 60000 + b"]" * 60000)
    with pytest.raises(discover.CardError):
        discover.fetch_card(url)


class _DripHandler(BaseHTTPRequestHandler):
    """Serves its body a few bytes at a time, each within any
    per-operation timeout, so only an overall deadline can stop it."""

    body = b""

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        import time as _time

        body = type(self).body
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        for offset in range(0, len(body), 16):
            try:
                self.wfile.write(body[offset : offset + 16])
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
            _time.sleep(0.25)

    def log_message(self, format: str, *args: object) -> None:
        pass


def test_fetch_card_enforces_an_overall_deadline() -> None:
    import time as _time

    handler = type("H", (_DripHandler,), {"body": b"x" * 480})
    server = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/card"
        started = _time.monotonic()
        with pytest.raises(discover.CardError):
            discover.fetch_card(url, timeout_s=1.0)
        # The drip would take ~7.5s; the deadline must cut it near 1s.
        assert _time.monotonic() - started < 5.0
    finally:
        server.shutdown()
        server.server_close()


def test_evaluate_url_runs_the_full_check(card_server) -> None:
    url = card_server(json.dumps(_card()).encode())
    candidate = discover.evaluate_url(url)
    assert candidate.agent_uuid == EXAMPLE_UUID
    assert candidate.name == "uagent"
    assert candidate.skills == ["General assistance"]
    assert candidate.confirmation_code == discover.confirmation_code(
        candidate.fingerprint or ""
    )
    assert candidate.error is None


# ---------------------------------------------------------------------------
# Same-machine candidate and collection
# ---------------------------------------------------------------------------


def test_local_agent_comes_from_the_identity_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity_file = tmp_path / "agent_identity.json"
    started = note_agent_start(identity_file)
    monkeypatch.setattr(discover, "identity_path", lambda: identity_file)
    monkeypatch.setenv("UAGENT_A2A_PORT", "9999")
    agent = discover.local_agent()
    assert agent is not None
    assert agent.agent_uuid == started.agent_uuid
    assert agent.locations == ["http://127.0.0.1:9999/.well-known/agent-card.json"]
    assert agent.source == "local"


def test_local_agent_uses_the_recorded_port_over_the_client_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The server and the client are separate processes: when the
    # server was started on a nondefault port (or moved by the port
    # fallback), the port it recorded in the identity file wins over
    # this process's own UAGENT_A2A_PORT.
    identity_file = tmp_path / "agent_identity.json"
    started = note_agent_start(identity_file, port=9999)
    monkeypatch.setattr(discover, "identity_path", lambda: identity_file)
    monkeypatch.setenv("UAGENT_A2A_PORT", "1111")
    agent = discover.local_agent()
    assert agent is not None
    assert agent.agent_uuid == started.agent_uuid
    assert agent.locations == ["http://127.0.0.1:9999/.well-known/agent-card.json"]


def test_local_agent_uses_the_recorded_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Regression (P2): the identity file recorded only the port, so
    # the same-machine fallback always probed 127.0.0.1 -- where a
    # server bound only to a specific interface address (here
    # 127.0.0.2) is not listening. The recorded host now wins.
    identity_file = tmp_path / "agent_identity.json"
    started = note_agent_start(identity_file, port=9999, host="127.0.0.2")
    monkeypatch.setattr(discover, "identity_path", lambda: identity_file)
    agent = discover.local_agent()
    assert agent is not None
    assert agent.agent_uuid == started.agent_uuid
    assert agent.locations == ["http://127.0.0.2:9999/.well-known/agent-card.json"]


def test_local_agent_maps_wildcard_hosts_to_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity_file = tmp_path / "agent_identity.json"
    monkeypatch.setattr(discover, "identity_path", lambda: identity_file)

    note_agent_start(identity_file, port=9999, host="0.0.0.0")
    agent = discover.local_agent()
    assert agent is not None
    assert agent.locations == ["http://127.0.0.1:9999/.well-known/agent-card.json"]

    # An IPv6 wildcard listener may be IPv6-only: probe [::1], and
    # bracket a recorded IPv6 literal for the URL.
    note_agent_start(identity_file, port=9999, host="::")
    agent = discover.local_agent()
    assert agent is not None
    assert agent.locations == ["http://[::1]:9999/.well-known/agent-card.json"]

    note_agent_start(identity_file, port=9999, host="::1")
    agent = discover.local_agent()
    assert agent is not None
    assert agent.locations == ["http://[::1]:9999/.well-known/agent-card.json"]


def test_collect_candidates_falls_back_to_the_local_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, card_server
) -> None:
    identity_file = tmp_path / "agent_identity.json"
    started = note_agent_start(identity_file)
    monkeypatch.setattr(discover, "identity_path", lambda: identity_file)
    monkeypatch.setattr(discover.SsdpSearcher, "search", lambda self, timeout_s=3.0: [])
    url = card_server(json.dumps(_card(uuid=started.agent_uuid)).encode())
    port = url.split(":")[2].split("/")[0]
    monkeypatch.setenv("UAGENT_A2A_PORT", port)
    candidates = discover.collect_candidates()
    assert len(candidates) == 1
    assert candidates[0].source == "local"
    assert candidates[0].agent_uuid == started.agent_uuid
    assert candidates[0].error is None


def test_evaluate_candidate_reports_a_failed_fetch() -> None:
    agent = discover.DiscoveredAgent(
        agent_uuid=EXAMPLE_UUID, locations=["http://127.0.0.1:1/card"]
    )
    candidate = discover.evaluate_candidate(agent)
    assert candidate.error is not None
    assert candidate.fingerprint is None


# ---------------------------------------------------------------------------
# Registration planning
# ---------------------------------------------------------------------------


def _plan(servers: list[dict], **kwargs: object) -> tuple[str, dict]:
    defaults: dict = {
        "card_name": "uagent",
        "requested_name": None,
        "card_url": "http://192.168.1.20:8765/.well-known/agent-card.json",
        "base_url": "http://192.168.1.20:8765",
        "agent_uuid": EXAMPLE_UUID,
        "fingerprint": EXAMPLE_FINGERPRINT,
    }
    defaults.update(kwargs)
    return discover.plan_registration(servers, **defaults)


def test_plan_registration_creates_a_new_entry() -> None:
    action, fields = _plan([])
    assert action == "created"
    assert fields["name"] == "uagent"
    assert fields["agent_uuid"] == EXAMPLE_UUID
    assert fields["card_fingerprint"] == EXAMPLE_FINGERPRINT
    assert fields["token"] is None


def test_plan_registration_records_the_card_version() -> None:
    action, fields = _plan([], card_version="0.9.0")
    assert action == "created"
    assert fields["card_version"] == "0.9.0"


def test_plan_registration_derives_a_distinct_name_on_collision() -> None:
    servers = [{"name": "uagent", "base_url": "http://other:8765"}]
    action, fields = _plan(servers)
    assert action == "created"
    assert fields["name"] == f"uagent-{EXAMPLE_UUID[:8]}"


def test_plan_registration_updates_the_same_agent() -> None:
    servers = [
        {
            "name": "laptop",
            "base_url": "http://192.168.1.30:8765",
            "agent_uuid": EXAMPLE_UUID,
            "card_fingerprint": EXAMPLE_FINGERPRINT,
            "token": {"enc_v1": "kept"},
        }
    ]
    action, fields = _plan(servers)
    assert action == "updated"
    assert fields["name"] == "laptop"
    assert fields["base_url"] == "http://192.168.1.20:8765"
    assert "token" not in fields


def test_plan_registration_surfaces_a_fingerprint_change() -> None:
    servers = [
        {
            "name": "laptop",
            "base_url": "http://192.168.1.20:8765",
            "agent_uuid": EXAMPLE_UUID,
            "card_fingerprint": "0" * 64,
        }
    ]
    with pytest.raises(discover.FingerprintChanged):
        _plan(servers)
    action, fields = _plan(servers, accept_changed_fingerprint=True)
    assert action == "updated"
    assert fields["card_fingerprint"] == EXAMPLE_FINGERPRINT


def test_plan_registration_conflicts_on_same_uuid_elsewhere() -> None:
    servers = [
        {
            "name": "laptop",
            "base_url": "http://192.168.1.30:8765",
            "agent_uuid": EXAMPLE_UUID,
            "card_fingerprint": "0" * 64,
        }
    ]
    with pytest.raises(discover.RegistrationConflict):
        _plan(servers)


# ---------------------------------------------------------------------------
# Search smoke test (UDP is blocked in some sandboxes; CI runs it)
# ---------------------------------------------------------------------------


def _udp_loopback_available() -> bool:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.sendto(b"x", ("127.0.0.1", sock.getsockname()[1]))
        sock.close()
        return True
    except OSError:
        return False


@pytest.mark.skipif(not _udp_loopback_available(), reason="UDP blocked here")
def test_search_returns_a_list_without_raising() -> None:
    responses = discover.SsdpSearcher().search(timeout_s=0.5)
    assert isinstance(responses, list)
