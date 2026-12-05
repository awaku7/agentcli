"""Identity and settings for the A2A UPnP discovery extension.

This module is the foundation for UAG's implementation of the A2A
extension "UPnP Discovery for A2A Agents on a Local Network"
(draft-ukawa-a2a-upnp-discovery, extension version 1). It owns:

- the extension identifiers (extension URI, SSDP service type);
- the persistent agent UUID and boot ID (Section 5 of the draft):
  the UUID is generated once, from a cryptographically secure random
  source (a version 4 UUID), and persisted in the state directory, so
  one installation keeps one identity across restarts and address
  changes. The boot ID stays constant while the server runs and
  increases at each server start, as the UPnP Device Architecture
  defines for BOOTID.UPNP.ORG;
- the opt-in advertisement settings (Section 6 of the draft):
  advertisement is off unless the operator explicitly enables it.

SSDP advertisement itself is built on top of this module; nothing
here touches the network.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from ..env_utils import env_get
from ..utils.paths import get_state_dir

EXTENSION_URI = "https://awaku7.github.io/a2a-upnp-discovery/v1"
SSDP_SERVICE_TYPE = "urn:ukawa.biz:service:a2a-agent:1"
A2A_PROTOCOL_VERSION = "1.0"

_IDENTITY_FILENAME = "agent_identity.json"


def identity_path() -> Path:
    """Where the server-side agent identity is persisted."""
    return get_state_dir() / "a2a" / _IDENTITY_FILENAME


@dataclass(frozen=True)
class AgentIdentity:
    agent_uuid: str
    boot_id: int
    # The port the server actually listened on at its last start,
    # recorded so a same-machine client can find it again (see
    # discover.local_agent). This is local bookkeeping only: it is
    # not part of the wire identity (UUID and boot ID) and stays
    # ``None`` for identity files written before it existed.
    port: int | None = None
    # The host the server actually bound at its last start, kept
    # for the same reason as the port: a server bound to one
    # specific interface address is not listening on 127.0.0.1, so
    # discarding the host makes the same-machine fallback probe an
    # address where nothing answers. Also local bookkeeping only,
    # and ``None`` for identity files written before it existed.
    host: str | None = None


def _read_identity(path: Path) -> AgentIdentity | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    raw_uuid = data.get("agent_uuid")
    if not isinstance(raw_uuid, str):
        return None
    try:
        parsed = UUID(raw_uuid)
    except ValueError:
        return None
    boot_id = data.get("boot_id")
    if not isinstance(boot_id, int) or isinstance(boot_id, bool) or boot_id < 0:
        boot_id = 0
    port = data.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        port = None
    host = data.get("host")
    if not isinstance(host, str) or not _is_plausible_host(host):
        host = None
    else:
        host = host.strip()
    return AgentIdentity(agent_uuid=str(parsed), boot_id=boot_id, port=port, host=host)


def _is_plausible_host(host: str) -> bool:
    """Whether a recorded host can safely name a URL authority.

    The identity file is local bookkeeping, but the host is later
    interpolated into a card URL: reject anything that could break
    out of the authority (path/query/fragment delimiters, userinfo,
    whitespace) instead of probing a crafted address.
    """
    text = host.strip()
    if not text or len(text) > 255:
        return False
    return not any(ch.isspace() or ch in "/?#@" for ch in text)


def _write_identity(path: Path, identity: AgentIdentity) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload: dict[str, object] = {
        "agent_uuid": identity.agent_uuid,
        "boot_id": identity.boot_id,
    }
    if identity.port is not None:
        payload["port"] = identity.port
    if identity.host is not None:
        payload["host"] = identity.host
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def load_or_create_identity(path: Path | None = None) -> AgentIdentity:
    """Return the persisted identity, creating it on first use.

    A stored identity whose UUID no longer parses is replaced: a
    corrupt identity file must not wedge the server, and continuity
    is already lost in that case. Concurrent first starts can race;
    the last write wins and each process keeps the identity it
    loaded for its own lifetime.
    """
    target = path if path is not None else identity_path()
    existing = _read_identity(target)
    if existing is not None:
        return existing
    created = AgentIdentity(agent_uuid=str(uuid4()), boot_id=0)
    _write_identity(target, created)
    return created


def note_agent_start(
    path: Path | None = None, *, port: int | None = None, host: str | None = None
) -> AgentIdentity:
    """Record a server start: same UUID, boot ID increased by one.

    When the caller knows the port the server will actually listen
    on (after any port fallback), pass it as ``port`` so it is
    persisted with the identity: the server and a same-machine
    client are separate processes, so the client's environment
    cannot be trusted to name that port. A caller that does not
    pass a port keeps the previously recorded one; passing a port
    outside the valid range (for example 0, an OS-assigned
    ephemeral port the server cannot know in advance) clears it.

    The same applies to ``host``: pass the address the server
    actually binds so the same-machine fallback probes that
    address rather than always assuming 127.0.0.1. A caller that
    does not pass a host keeps the previously recorded one;
    passing an empty or implausible host clears it.
    """
    target = path if path is not None else identity_path()
    current = load_or_create_identity(target)
    recorded_port = current.port
    if port is not None:
        recorded_port = port if 1 <= port <= 65535 else None
    recorded_host = current.host
    if host is not None:
        recorded_host = host.strip() if _is_plausible_host(host) else None
    started = AgentIdentity(
        agent_uuid=current.agent_uuid,
        boot_id=current.boot_id + 1,
        port=recorded_port,
        host=recorded_host,
    )
    _write_identity(target, started)
    return started


def _env_bool(name: str, default: bool = False) -> bool:
    v = (env_get(name, "") or "").strip().lower()
    if not v:
        return bool(default)
    return v in ("1", "true", "yes", "on")


def _env_list(name: str) -> list[str]:
    raw = (env_get(name, "") or "").strip()
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def advertise_enabled() -> bool:
    """Opt-in: SSDP advertisement runs only when explicitly enabled."""
    return _env_bool("UAGENT_A2A_DISCOVERY_ADVERTISE", False)


def advertise_interfaces() -> list[str]:
    """Interfaces the operator restricts advertisement to (empty = all)."""
    return _env_list("UAGENT_A2A_DISCOVERY_INTERFACES")


def advertise_subnets() -> list[str]:
    """Subnets the operator restricts advertisement to (empty = all)."""
    return _env_list("UAGENT_A2A_DISCOVERY_SUBNETS")


# ---------------------------------------------------------------------------
# Token pairing (extension Section 8)
#
# Registration used to require the operator to copy the server's
# bearer token into the client by hand. Pairing replaces the copying:
# the server operator reads a one-time pairing code on the server
# console, the registering user types it into the register call, and
# the client exchanges it for the token over a direct request. The
# code is a server-side random secret -- unlike the confirmation
# code, which is derived from the public card and proves nothing
# about who is asking -- so it never travels the SSDP discovery path
# and is never derivable from the card. A code can be claimed once,
# and a handful of wrong guesses locks pairing until the server
# restarts (which issues a fresh code).

PAIRING_MAX_FAILURES = 5


class PairingGate:
    """The per-boot pairing code and its one-shot claim state."""

    def __init__(self, code: str | None = None) -> None:
        import secrets
        import threading

        self._code = code or f"{secrets.randbelow(100_000_000):08d}"
        self._claimed = False
        self._failures = 0
        self._lock = threading.Lock()

    @property
    def code(self) -> str:
        return self._code

    def claim(self, presented: str) -> str:
        """Try to claim the token with ``presented``.

        Returns "ok" (this caller may receive the token), "wrong"
        (bad code), "claimed" (the code was already used), or
        "locked" (too many wrong guesses; restart re-issues).
        """
        import hmac

        with self._lock:
            if self._claimed:
                return "claimed"
            if self._failures >= PAIRING_MAX_FAILURES:
                return "locked"
            if hmac.compare_digest(str(presented or "").strip(), self._code):
                self._claimed = True
                return "ok"
            self._failures += 1
            return "wrong"


_PAIRING_GATE: PairingGate | None = None


def pairing_gate() -> PairingGate:
    """The process-wide pairing gate (one code per server run)."""
    global _PAIRING_GATE
    if _PAIRING_GATE is None:
        _PAIRING_GATE = PairingGate()
    return _PAIRING_GATE


def pairing_supported() -> bool:
    """Pairing is part of the discovery opt-in: no advertisement, no pairing."""
    return advertise_enabled()
