"""Client-side discovery, verification, and registration planning.

This module implements the client half of the A2A extension "UPnP
Discovery for A2A Agents on a Local Network"
(draft-ukawa-a2a-upnp-discovery, extension version 1), on top of
the identifiers and identity defined in :mod:`uagent.a2a.discovery`:

- Section 7 (Discovery): M-SEARCH on each interface in scope,
  responses deduplicated by agent UUID; a server on the same
  machine is also found through the shared agent identity file
  when multicast does not loop back.
- Section 8 (Verification and Registration): the bounded,
  unauthenticated Agent Card fetch; the extension and UUID
  checks; the SHA-256 fingerprint over the exact fetched bytes
  and the six-digit confirmation code derived from it; and the
  registry planning rules (conflicts and display-name collisions
  are surfaced, never silently merged).

Discovery proves nothing about a responder: the card fetch is a
hint-gathering step, the fingerprint is trust on first use, and
access control stays with the A2A Bearer token, which never
travels the discovery path.
"""

from __future__ import annotations

import hashlib
import json
import select
import socket
import time
from dataclasses import dataclass, field
from typing import Optional, Sequence
from urllib.parse import urlparse
from uuid import UUID

from ..env_utils import env_get
from .advertise import CARD_PATH, Endpoint, enumerate_endpoints
from .discovery import (
    EXTENSION_URI,
    SSDP_SERVICE_TYPE,
    identity_path,
    _read_identity,
)

SSDP_PORT = 1900
MULTICAST_V4 = "239.255.255.250"
MULTICAST_V6 = "FF02::C"

_DEFAULT_SEARCH_SECONDS = 3.0
_DEFAULT_FETCH_TIMEOUT = 5.0
_MAX_CARD_BYTES = 256 * 1024


# ---------------------------------------------------------------------------
# SSDP message parsing (pure)
# ---------------------------------------------------------------------------


def parse_ssdp_headers(data: bytes) -> Optional[dict[str, str]]:
    """Parse an SSDP message's headers, or ``None`` if malformed."""
    try:
        text = data.decode("utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        return None
    lines = text.split("\r\n")
    if not lines:
        return None
    headers: dict[str, str] = {"_start_line": lines[0].strip()}
    for line in lines[1:]:
        if not line:
            break
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()
    return headers


def _uuid_from_usn(usn: str) -> Optional[str]:
    """Extract and normalize the agent UUID from a USN header."""
    text = (usn or "").strip()
    if text.lower().startswith("uuid:"):
        text = text[5:]
    text = text.split("::", 1)[0].strip()
    try:
        return str(UUID(text))
    except (ValueError, AttributeError):
        return None


@dataclass(frozen=True)
class SsdpResponse:
    """One SSDP response or alive announcement for our service type."""

    agent_uuid: str
    location: str
    boot_id: int = 0
    sender: str = ""


def _response_from_headers(
    headers: dict[str, str], sender: str
) -> Optional[SsdpResponse]:
    service = headers.get("st") or headers.get("nt") or ""
    if service != SSDP_SERVICE_TYPE:
        return None
    agent_uuid = _uuid_from_usn(headers.get("usn", ""))
    location = (headers.get("location") or "").strip()
    if agent_uuid is None or not location:
        return None
    try:
        boot_id = int(headers.get("bootid.upnp.org", "0") or 0)
    except ValueError:
        boot_id = 0
    return SsdpResponse(
        agent_uuid=agent_uuid, location=location, boot_id=boot_id, sender=sender
    )


def parse_search_response(data: bytes, sender: str = "") -> Optional[SsdpResponse]:
    """Parse one M-SEARCH response; ``None`` if not for this extension."""
    headers = parse_ssdp_headers(data)
    if headers is None or not headers.get("_start_line", "").startswith("HTTP/"):
        return None
    return _response_from_headers(headers, sender)


def parse_alive(data: bytes, sender: str = "") -> Optional[SsdpResponse]:
    """Parse one NOTIFY ssdp:alive; ``None`` if not for this extension."""
    headers = parse_ssdp_headers(data)
    if headers is None or not headers.get("_start_line", "").startswith("NOTIFY"):
        return None
    if (headers.get("nts") or "") != "ssdp:alive":
        return None
    return _response_from_headers(headers, sender)


def build_search_request(mx: float = 2.0, host: str = "239.255.255.250:1900") -> bytes:
    """The M-SEARCH request for the extension service type."""
    lines = [
        "M-SEARCH * HTTP/1.1",
        f"HOST: {host}",
        'MAN: "ssdp:discover"',
        f"MX: {max(1, int(mx))}",
        f"ST: {SSDP_SERVICE_TYPE}",
        "USER-AGENT: uagent/a2a-discovery",
        "",
        "",
    ]
    return "\r\n".join(lines).encode("utf-8")


# ---------------------------------------------------------------------------
# Discovery (Section 7)
# ---------------------------------------------------------------------------


@dataclass
class DiscoveredAgent:
    """One candidate agent: a UUID plus every location it answered from."""

    agent_uuid: str
    locations: list[str] = field(default_factory=list)
    boot_id: int = 0
    source: str = "ssdp"


def dedupe_responses(responses: Sequence[SsdpResponse]) -> list[DiscoveredAgent]:
    """Group responses by agent UUID, preserving first-seen order."""
    agents: dict[str, DiscoveredAgent] = {}
    order: list[str] = []
    for response in responses:
        agent = agents.get(response.agent_uuid)
        if agent is None:
            agent = DiscoveredAgent(agent_uuid=response.agent_uuid)
            agents[response.agent_uuid] = agent
            order.append(response.agent_uuid)
        if response.location not in agent.locations:
            agent.locations.append(response.location)
        agent.boot_id = max(agent.boot_id, response.boot_id)
    return [agents[key] for key in order]


class SsdpSearcher:
    """Sends M-SEARCH from each interface in scope and collects replies."""

    def search(self, timeout_s: float = _DEFAULT_SEARCH_SECONDS) -> list[SsdpResponse]:
        endpoints = enumerate_endpoints()
        sockets: list[socket.socket] = []
        try:
            for endpoint in endpoints:
                sock = self._open_sender(endpoint)
                if sock is None:
                    continue
                sockets.append(sock)
                self._send_search(sock, endpoint)
            responses: list[SsdpResponse] = []
            deadline = time.monotonic() + max(0.5, float(timeout_s))
            while sockets and time.monotonic() < deadline:
                remaining = max(0.0, deadline - time.monotonic())
                try:
                    readable, _, _ = select.select(sockets, [], [], remaining)
                except (OSError, ValueError):
                    break
                if not readable:
                    break
                for sock in readable:
                    try:
                        data, addr = sock.recvfrom(65535)
                    except OSError:
                        continue
                    parsed = parse_search_response(data, sender=str(addr[0]))
                    if parsed is not None:
                        responses.append(parsed)
            return responses
        finally:
            for sock in sockets:
                try:
                    sock.close()
                except OSError:
                    pass

    @staticmethod
    def _open_sender(endpoint: Endpoint) -> Optional[socket.socket]:
        try:
            sock = socket.socket(endpoint.family, socket.SOCK_DGRAM)
        except OSError:
            return None
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if endpoint.family == socket.AF_INET6:
                sock.bind((endpoint.address, 0, 0, endpoint.scope_id))
                try:
                    sock.setsockopt(
                        socket.IPPROTO_IPV6,
                        socket.IPV6_MULTICAST_IF,
                        endpoint.scope_id,
                    )
                except OSError:
                    pass
            else:
                sock.bind((endpoint.address, 0))
                try:
                    sock.setsockopt(
                        socket.IPPROTO_IP,
                        socket.IP_MULTICAST_IF,
                        socket.inet_aton(endpoint.address),
                    )
                except OSError:
                    pass
                try:
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
                except OSError:
                    pass
            sock.setblocking(False)
            return sock
        except OSError:
            sock.close()
            return None

    @staticmethod
    def _send_search(sock: socket.socket, endpoint: Endpoint) -> None:
        try:
            if endpoint.family == socket.AF_INET6:
                host = f"[{MULTICAST_V6}]"
                sock.sendto(
                    build_search_request(host=f"{host}:{SSDP_PORT}"),
                    (MULTICAST_V6, SSDP_PORT, 0, endpoint.scope_id),
                )
            else:
                sock.sendto(build_search_request(), (MULTICAST_V4, SSDP_PORT))
        except OSError:
            pass


def _local_probe_host(recorded_host: Optional[str]) -> str:
    """The host to probe for a same-machine server.

    A wildcard bind is reached through the matching loopback
    address (an IPv6 wildcard listener may be IPv6-only, so the
    IPv4 loopback would never reach it); any other recorded host
    -- a specific interface address such as 127.0.0.2, a LAN
    address, or a hostname -- is probed as recorded, because a
    server bound only there is not listening on 127.0.0.1. IPv6
    literals are bracketed for the URL.
    """
    host = (recorded_host or "").strip()
    if host in ("", "0.0.0.0"):
        return "127.0.0.1"
    if host == "::":
        return "[::1]"
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def local_agent() -> Optional[DiscoveredAgent]:
    """The server on this machine, from the shared identity file.

    Multicast does not always loop back, so a same-machine server
    is also a candidate through the state directory it shares with
    the client.  Whether it is actually running is decided by the
    card fetch, exactly as for a discovered candidate.
    """
    identity = _read_identity(identity_path())
    if identity is None:
        return None
    # The port the server recorded at its last start wins: the
    # server may have been started with a nondefault --port or
    # moved by the port fallback, and that choice lives only in the
    # server process's environment, not this client's. The client's
    # own UAGENT_A2A_PORT is only a fallback for identity files
    # written before the port was recorded.
    if identity.port is not None:
        port = identity.port
    else:
        try:
            port = int(env_get("UAGENT_A2A_PORT", "8765") or "8765")
        except ValueError:
            port = 8765
    # The same applies to the recorded host: a server bound only to
    # a specific interface address is not listening on 127.0.0.1.
    # Identity files written before the host was recorded fall back
    # to the loopback assumption inside _local_probe_host.
    location = f"http://{_local_probe_host(identity.host)}:{port}{CARD_PATH}"
    return DiscoveredAgent(
        agent_uuid=identity.agent_uuid,
        locations=[location],
        boot_id=identity.boot_id,
        source="local",
    )


# ---------------------------------------------------------------------------
# Card fetch and verification (Section 8)
# ---------------------------------------------------------------------------


class CardError(Exception):
    """The card could not be fetched or did not verify."""


def fetch_card(
    card_url: str,
    *,
    timeout_s: float = _DEFAULT_FETCH_TIMEOUT,
    max_bytes: int = _MAX_CARD_BYTES,
) -> tuple[bytes, dict]:
    """Fetch an Agent Card unauthenticated, bounded in time and size.

    The URL comes from an unauthenticated SSDP message and can be
    crafted by anyone on the network, so the fetch carries no
    credentials, follows no redirects, and accepts only a JSON
    object within the size limit.
    """
    import httpx

    # The per-operation timeout alone does not bound the fetch: a
    # responder can trickle chunks, each within the timeout, for as
    # long as it likes. Enforce an overall deadline as well.
    deadline = time.monotonic() + max(0.1, float(timeout_s))
    try:
        with httpx.Client(
            trust_env=False, timeout=float(timeout_s), follow_redirects=False
        ) as client:
            with client.stream("GET", card_url) as response:
                if response.status_code != 200:
                    raise CardError(f"card fetch failed: HTTP {response.status_code}")
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    if time.monotonic() > deadline:
                        raise CardError("card fetch failed: timed out")
                    total += len(chunk)
                    if total > max_bytes:
                        raise CardError("card fetch failed: response too large")
                    chunks.append(chunk)
    except CardError:
        raise
    except Exception as exc:
        raise CardError(f"card fetch failed: {type(exc).__name__}") from exc
    raw = b"".join(chunks)
    try:
        card = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        # RecursionError: a hostile card can nest JSON deeply
        # enough to exhaust the parser's stack within the size
        # limit; that is a bad card, not a discovery failure.
        raise CardError("card fetch failed: not a JSON document") from exc
    if not isinstance(card, dict):
        raise CardError("card fetch failed: not a JSON object")
    return raw, card


def card_agent_uuid(card: dict) -> Optional[str]:
    """The agent UUID a card declares for this extension, if any.

    The card must declare this extension (same extension URI) with
    a ``params.agentUuid``; a card declaring only a different
    version of the extension belongs to that version's flow.
    """
    capabilities = card.get("capabilities")
    if not isinstance(capabilities, dict):
        return None
    extensions = capabilities.get("extensions")
    if not isinstance(extensions, list):
        return None
    for extension in extensions:
        if not isinstance(extension, dict):
            continue
        if extension.get("uri") != EXTENSION_URI:
            continue
        params = extension.get("params")
        if not isinstance(params, dict):
            return None
        service_type = params.get("serviceType")
        if service_type is not None and service_type != SSDP_SERVICE_TYPE:
            return None
        raw_uuid = params.get("agentUuid")
        if not isinstance(raw_uuid, str):
            return None
        try:
            return str(UUID(raw_uuid))
        except ValueError:
            return None
    return None


def verify_card(card: dict, *, expected_uuid: Optional[str] = None) -> str:
    """Verify a fetched card for registration; return its agent UUID."""
    agent_uuid = card_agent_uuid(card)
    if agent_uuid is None:
        raise CardError("card does not declare this discovery extension")
    if expected_uuid is not None and agent_uuid != str(UUID(expected_uuid)):
        raise CardError("card agent UUID does not match the discovered UUID")
    return agent_uuid


_LOOPBACK_OR_WILDCARD_HOSTS = {"", "127.0.0.1", "::1", "localhost", "0.0.0.0", "::"}


def card_base_url(card: dict, card_url: str) -> str:
    """The agent's base URL: the card's HTTP+JSON interface URL, reconciled.

    Only an interface declaring the ``HTTP+JSON`` protocol binding
    is usable by this client; a card that lists interfaces but none
    with that binding is rejected with :class:`CardError`.

    A server bound to a wildcard address declares a loopback hint
    in its card (it cannot know which interface a given client
    used). When the card was in fact fetched from a reachable
    non-loopback address, that origin wins: registering the
    declared loopback would point this client at its own machine.
    A deliberately declared public URL is kept as is.
    """
    # Both URLs are untrusted input (the card comes from an
    # unauthenticated fetch, and the fetch URL from an SSDP message):
    # urlparse raises ValueError on malformed bracketed hosts such
    # as "http://[broken". A malformed fetch URL simply yields no
    # origin to reconcile against; a malformed declared interface
    # URL is a CardError below, so one bad card is isolated to its
    # own candidate instead of failing all of discovery.
    try:
        fetched = urlparse(card_url)
        fetched_host = (fetched.hostname or "").lower()
        fetched_origin = (
            f"{fetched.scheme}://{fetched.netloc}"
            if fetched.scheme and fetched.netloc
            else ""
        )
    except ValueError:
        fetched_host = ""
        fetched_origin = ""
    declared: Optional[str] = None
    interfaces = card.get("supportedInterfaces")
    if isinstance(interfaces, list):
        saw_interface_url = False
        for interface in interfaces:
            if isinstance(interface, dict):
                url = interface.get("url")
                if isinstance(url, str) and url.strip():
                    saw_interface_url = True
                    binding = interface.get("protocolBinding")
                    if (
                        isinstance(binding, str)
                        and binding.strip().lower() == "http+json"
                    ):
                        declared = url.strip().rstrip("/")
                        break
        if declared is None and saw_interface_url:
            # The client speaks HTTP+JSON only; registering the
            # first listed interface of another binding (gRPC,
            # JSON-RPC, ...) would store an endpoint it cannot use.
            raise CardError("card does not declare an HTTP+JSON interface")
    if declared is None:
        return fetched_origin or card_url.rstrip("/")
    try:
        parsed_declared = urlparse(declared)
        declared_host = (parsed_declared.hostname or "").lower()
    except ValueError as exc:
        raise CardError("card declares a malformed HTTP+JSON interface URL") from exc
    declared_netloc = parsed_declared.netloc.rsplit("@", 1)[-1]
    if not declared_netloc.startswith("[") and declared_netloc.count(":") > 1:
        # An unbracketed IPv6 literal (a card built from a bare
        # "::" / "::1" bind host declares "http://::1:8765"):
        # strict URL parsers reject it, so a profile saved with it
        # could never connect. The card was fetched from a
        # reachable origin; fall back to that origin instead.
        if fetched_origin:
            return fetched_origin
        raise CardError("card declares a malformed HTTP+JSON interface URL")
    try:
        _ = parsed_declared.port
    except ValueError as exc:
        raise CardError("card declares a malformed HTTP+JSON interface URL") from exc
    if (
        declared_host in _LOOPBACK_OR_WILDCARD_HOSTS
        and fetched_host not in _LOOPBACK_OR_WILDCARD_HOSTS
        and fetched_origin
    ):
        return fetched_origin
    return declared


def card_fingerprint(raw: bytes) -> str:
    """SHA-256 over the exact bytes of the card as fetched."""
    return hashlib.sha256(raw).hexdigest()


def confirmation_code(fingerprint: str) -> str:
    """The six-digit code a human compares between client and agent."""
    digest = bytes.fromhex(fingerprint)
    value = int.from_bytes(digest[:4], "big") % 1_000_000
    return f"{value:06d}"


@dataclass
class Candidate:
    """A discovered agent with its card fetched and verified."""

    agent_uuid: str
    locations: list[str]
    source: str = "ssdp"
    name: Optional[str] = None
    description: Optional[str] = None
    version: Optional[str] = None
    skills: list[str] = field(default_factory=list)
    card_url: Optional[str] = None
    base_url: Optional[str] = None
    fingerprint: Optional[str] = None
    confirmation_code: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "agent_uuid": self.agent_uuid,
            "locations": list(self.locations),
            "source": self.source,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "skills": list(self.skills),
            "card_url": self.card_url,
            "base_url": self.base_url,
            "fingerprint": self.fingerprint,
            "confirmation_code": self.confirmation_code,
            "error": self.error,
        }


def _candidate_from_card(
    agent: DiscoveredAgent, card_url: str, raw: bytes, card: dict
) -> Candidate:
    skills: list[str] = []
    raw_skills = card.get("skills")
    if isinstance(raw_skills, list):
        for skill in raw_skills:
            if isinstance(skill, dict) and isinstance(skill.get("name"), str):
                skills.append(skill["name"])
    fingerprint = card_fingerprint(raw)
    return Candidate(
        agent_uuid=agent.agent_uuid,
        locations=list(agent.locations),
        source=agent.source,
        name=card.get("name") if isinstance(card.get("name"), str) else None,
        description=(
            card.get("description")
            if isinstance(card.get("description"), str)
            else None
        ),
        version=card.get("version") if isinstance(card.get("version"), str) else None,
        skills=skills,
        card_url=card_url,
        base_url=card_base_url(card, card_url),
        fingerprint=fingerprint,
        confirmation_code=confirmation_code(fingerprint),
    )


def evaluate_candidate(agent: DiscoveredAgent) -> Candidate:
    """Fetch and verify one candidate's card from its locations."""
    last_error: Optional[str] = None
    for location in agent.locations:
        try:
            raw, card = fetch_card(location)
            verify_card(card, expected_uuid=agent.agent_uuid)
            return _candidate_from_card(agent, location, raw, card)
        except CardError as exc:
            last_error = str(exc)
            continue
    return Candidate(
        agent_uuid=agent.agent_uuid,
        locations=list(agent.locations),
        source=agent.source,
        error=last_error or "card fetch failed",
    )


def collect_candidates(
    search_timeout_s: float = _DEFAULT_SEARCH_SECONDS,
) -> list[Candidate]:
    """Discover agents and fetch their cards (Sections 7 and 8).

    A same-machine server found through the identity file is
    included alongside SSDP results when multicast did not already
    surface it.
    """
    responses = SsdpSearcher().search(search_timeout_s)
    agents = dedupe_responses(responses)
    local = local_agent()
    if local is not None and all(
        agent.agent_uuid != local.agent_uuid for agent in agents
    ):
        agents.append(local)
    return [evaluate_candidate(agent) for agent in agents]


def evaluate_url(card_url: str) -> Candidate:
    """Fetch and verify a card by URL, for manual registration.

    Manual registration bypasses discovery only; the card goes
    through the same checks, with the UUID taken from the card.
    """
    raw, card = fetch_card(card_url)
    agent_uuid = verify_card(card)
    agent = DiscoveredAgent(
        agent_uuid=agent_uuid, locations=[card_url], source="manual"
    )
    return _candidate_from_card(agent, card_url, raw, card)


# ---------------------------------------------------------------------------
# Registration planning (Section 8, pure: operates on registry entries)
# ---------------------------------------------------------------------------


class RegistrationConflict(Exception):
    """Same agent UUID at a different base URL with a different card."""


class FingerprintChanged(Exception):
    """A known agent's card fingerprint changed since registration."""


def _entry_uuid(entry: dict) -> Optional[str]:
    raw = entry.get("agent_uuid")
    if not isinstance(raw, str):
        return None
    try:
        return str(UUID(raw))
    except ValueError:
        return None


def plan_registration(
    servers: Sequence[dict],
    *,
    card_name: Optional[str],
    requested_name: Optional[str],
    card_url: str,
    base_url: str,
    agent_uuid: str,
    fingerprint: str,
    accept_changed_fingerprint: bool = False,
    card_version: Optional[str] = None,
) -> tuple[str, dict]:
    """Decide how a verified candidate enters the registry.

    Returns ``(action, fields)``: for ``"created"`` a complete new
    entry; for ``"updated"`` the fields to merge into the existing
    entry of the same agent (its name and credential settings are
    preserved).  Conflicts are raised, never silently merged:

    - the same UUID at a different base URL with a different
      fingerprint is a :class:`RegistrationConflict`;
    - the same UUID and base URL with a different fingerprint is
      a :class:`FingerprintChanged` unless the caller confirms
      the change (the user compared the confirmation code);
    - a display name already used by a different agent is made
      distinct with a short form of the agent UUID appended.
    """
    target_uuid = str(UUID(agent_uuid))
    for entry in servers:
        if _entry_uuid(entry) != target_uuid:
            continue
        existing_fingerprint = entry.get("card_fingerprint")
        if existing_fingerprint == fingerprint:
            return "updated", {
                "name": entry.get("name"),
                "base_url": base_url,
                "card_url": card_url,
                "card_fingerprint": fingerprint,
                "card_version": card_version,
            }
        if (entry.get("base_url") or "") != base_url:
            raise RegistrationConflict(
                "this agent UUID is already registered at a different "
                "address with a different card"
            )
        if not accept_changed_fingerprint:
            raise FingerprintChanged(
                "the registered card fingerprint differs from the "
                "fetched card; compare the confirmation code and "
                "confirm the change to re-register"
            )
        return "updated", {
            "name": entry.get("name"),
            "base_url": base_url,
            "card_url": card_url,
            "card_fingerprint": fingerprint,
            "card_version": card_version,
        }

    base_name = (requested_name or card_name or "a2a-agent").strip() or "a2a-agent"
    taken = {
        (entry.get("name") or "")
        for entry in servers
        if _entry_uuid(entry) != target_uuid
    }
    name = base_name
    if name in taken:
        name = f"{base_name}-{target_uuid[:8]}"
    suffix = 2
    while name in taken:
        name = f"{base_name}-{target_uuid[:8]}-{suffix}"
        suffix += 1
    return "created", {
        "name": name,
        "base_url": base_url,
        "token": None,
        "timeout_s": 300,
        "interval_ms": 500,
        "agent_uuid": target_uuid,
        "card_url": card_url,
        "card_fingerprint": fingerprint,
        "card_version": card_version,
    }
