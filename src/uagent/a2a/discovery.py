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
    return AgentIdentity(agent_uuid=str(parsed), boot_id=boot_id)


def _write_identity(path: Path, identity: AgentIdentity) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(
            {"agent_uuid": identity.agent_uuid, "boot_id": identity.boot_id},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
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


def note_agent_start(path: Path | None = None) -> AgentIdentity:
    """Record a server start: same UUID, boot ID increased by one."""
    target = path if path is not None else identity_path()
    current = load_or_create_identity(target)
    started = AgentIdentity(agent_uuid=current.agent_uuid, boot_id=current.boot_id + 1)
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
