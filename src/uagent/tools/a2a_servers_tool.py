from __future__ import annotations

# src/uagent/tools/a2a_servers_tool.py

import errno
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from ..utils.paths import get_state_dir
from .arg_util import get_bool, get_int, get_str
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .secrets_tool import decrypt_from_b64, encrypt_to_b64
from . import secrets_tool

_ = make_tool_translator(__file__)

# The registry file is shared by every action of this tool and by
# verify_first_use, and parallel-safe tools (a2a_send declares
# x_parallel_safe) run on a thread pool: two first uses in one batch
# would otherwise interleave their read-modify-write cycles and lose
# updates or tear the file. Every load-modify-write sequence below
# holds this lock, and _write_cfg replaces the file atomically so a
# reader never observes a partial write.
_CFG_LOCK = threading.RLock()


def _try_lock_fd(fd: int) -> None:
    """Try once to take the OS file lock on *fd*; raise OSError if held."""
    if os.name == "nt":
        import msvcrt

        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


def _is_lock_contention(exc: OSError) -> bool:
    return exc.errno in {
        errno.EACCES,
        errno.EAGAIN,
        errno.EDEADLK,
    } or getattr(
        exc, "winerror", None
    ) in {32, 33}


@contextmanager
def _cfg_file_lock(*, timeout: float = 10.0) -> Iterator[None]:
    """Cross-process lock for the registry file.

    _CFG_LOCK only serializes threads inside one process; two UAG
    processes sharing a state directory (a CLI and the A2A server,
    say) could still interleave their read-modify-write cycles and
    silently lose each other's updates. This takes an OS file lock
    (flock / msvcrt.locking, the workspace-lease pattern in
    runtime/mxc_backend.py) on a dedicated lock file that is created
    once and never unlinked. The OS releases the lock when the
    holder exits — including after a crash — so no stale-lock
    takeover is needed, and there is no stat-then-unlink window in
    which a competing process could delete another process's fresh
    lock and enter the section alongside it.
    """
    p = _cfg_path()
    _ensure_parent(p)
    lock_path = p.with_name(f".{p.name}.lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    acquired = False
    try:
        deadline = time.monotonic() + timeout
        while not acquired:
            try:
                _try_lock_fd(fd)
                acquired = True
            except OSError as exc:
                if not _is_lock_contention(exc):
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "timed out waiting for a2a registry lock"
                    ) from exc
                time.sleep(0.05)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, str(os.getpid()).encode("ascii"))
        except OSError:
            pass
        yield
    finally:
        if acquired:
            try:
                _unlock_fd(fd)
            except OSError:
                pass
        os.close(fd)


@contextmanager
def _cfg_locked() -> Iterator[None]:
    """Hold both the in-process and the cross-process registry lock."""
    with _CFG_LOCK, _cfg_file_lock():
        yield


def _cfg_path() -> Path:
    return get_state_dir() / "a2a" / "a2a_servers.json"


def _ensure_parent(p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)


def _json_ok(**obj: Any) -> str:
    out: dict[str, Any] = {"ok": True}
    out.update(obj)
    return json.dumps(out, ensure_ascii=False)


def _json_err(message: str, **extra: Any) -> str:
    out: dict[str, Any] = {"ok": False, "error": message}
    out.update(extra)
    return json.dumps(out, ensure_ascii=False)


def _load_cfg(create_if_missing: bool = False) -> dict[str, Any]:
    p = _cfg_path()
    if not p.exists():
        if create_if_missing:
            return {"version": 1, "default": None, "servers": []}
        raise FileNotFoundError(str(p))
    return json.loads(p.read_text(encoding="utf-8"))


def _write_cfg(cfg: dict[str, Any]) -> None:
    p = _cfg_path()
    _ensure_parent(p)
    payload = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=str(p.parent), prefix=p.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_name, p)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _find_server(cfg: dict[str, Any], name: str) -> tuple[dict[str, Any], int]:
    for i, s in enumerate(cfg.get("servers") or []):
        if (s.get("name") or "") == name:
            return s, i
    raise KeyError(name)


def _parse_a2a_uri(s: str) -> Optional[str]:
    ss = (s or "").strip()
    if ss.lower().startswith("a2a://"):
        rest = ss[6:].lstrip("/")
        return rest or None
    return None


def record_profile_outcome(
    name_or_uri: Optional[str], *, ok: bool, kind: str, detail: str = ""
) -> bool:
    """Record the latest send/poll outcome on the registry entry.

    Shown by the list action as ``last_send`` so a failure can be
    diagnosed after the fact ("the last send failed with auth")
    instead of only while it happens. Best-effort like the other
    registry bookkeeping: the send itself already happened, so a
    recording failure returns False instead of raising.
    """
    from datetime import datetime, timezone

    try:
        with _cfg_locked():
            cfg = _load_cfg(create_if_missing=False)
            target = name_or_uri or cfg.get("default")
            if not target:
                return False
            name = _parse_a2a_uri(str(target)) or str(target)
            entry, _i = _find_server(cfg, name.strip())
            entry["last_send"] = {
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "ok": bool(ok),
                "kind": str(kind),
                "detail": str(detail or "")[:200],
            }
            _write_cfg(cfg)
        return True
    except Exception:
        return False


def remember_profile_context(
    name_or_uri: Optional[str], context_id: Optional[str]
) -> bool:
    """Record the A2A context a profile's conversation is continuing.

    a2a_send stores the contextId of each completed send here so the
    next send to the same profile continues the same conversation;
    passing an empty context clears the remembered one. Returns False
    when the profile cannot be found (the send itself already
    succeeded, so callers treat this as best-effort bookkeeping).
    """
    try:
        with _cfg_locked():
            cfg = _load_cfg(create_if_missing=False)
            target = name_or_uri or cfg.get("default")
            if not target:
                return False
            name = _parse_a2a_uri(str(target)) or str(target)
            entry, _i = _find_server(cfg, name.strip())
            if context_id:
                entry["context_id"] = str(context_id)
            else:
                entry.pop("context_id", None)
            _write_cfg(cfg)
        return True
    except Exception:
        return False


def resolve_profile(name_or_uri: Optional[str]) -> dict[str, Any]:
    cfg = _load_cfg(create_if_missing=False)

    target = name_or_uri
    if not target:
        target = cfg.get("default")
    if not target:
        raise ValueError("No default profile")

    name = _parse_a2a_uri(str(target)) or str(target)
    name = name.strip()
    if not name:
        raise ValueError("Empty name")

    s, _i = _find_server(cfg, name)

    out = dict(s)
    out.setdefault("timeout_s", 300)
    out.setdefault("interval_ms", 500)

    # Decrypt token if present in enc_v1 form.
    tok = out.get("token")
    if isinstance(tok, dict) and isinstance(tok.get("enc_v1"), str):
        try:
            out["token"] = decrypt_from_b64(tok["enc_v1"])
        except (FileNotFoundError, NameError, ValueError):
            # Same lazy-backend issue as the credential-reference
            # path below: in a fresh process the crypto globals are
            # not loaded yet. Initialize and retry once.
            secrets_tool.run_tool({"action": "init", "overwrite": False})
            out["token"] = decrypt_from_b64(tok["enc_v1"])

    # Discovered profiles hold only a credential reference; resolve
    # it through the credential store (no environment fallback: the
    # reference names the exact credential for this agent).
    if not out.get("token"):
        credential_name = out.get("credential_name")
        if isinstance(credential_name, str) and credential_name:
            from ..auth.credential_store import (
                CredentialKind,
                resolve_credential_secret,
            )

            try:
                secret = resolve_credential_secret(
                    credential_name, kind=CredentialKind.A2A, env_names=()
                )
            except (FileNotFoundError, NameError, ValueError):
                # The file-backed store decrypts through
                # secrets_tool, whose crypto backend loads lazily:
                # in a fresh process the read fails until the
                # backend is initialized (the write side initializes
                # in _store_a2a_credential). Initialize (never
                # overwrites an existing key) and retry once.
                secrets_tool.run_tool({"action": "init", "overwrite": False})
                secret = resolve_credential_secret(
                    credential_name, kind=CredentialKind.A2A, env_names=()
                )
            if secret:
                out["token"] = secret
            else:
                # Fail closed: an explicit credential reference that
                # cannot be resolved (deleted, unavailable, or denied
                # by policy) must not fall through with no token --
                # downstream, A2AClient would then substitute its own
                # default credential (a2a/default or the
                # UAGENT_A2A_TOKEN environment value) and send that
                # agent's token to this profile's endpoint.
                raise ValueError(
                    f"Credential '{credential_name}' for profile "
                    f"'{name}' could not be resolved"
                )

    return out


def _store_a2a_credential(name: str, secret: str) -> None:
    from ..auth.credential_store import (
        Credential,
        CredentialKind,
        PersistentCredentialStore,
        get_default_credential_store,
    )

    store = get_default_credential_store()
    if isinstance(store, PersistentCredentialStore):
        # The file-backed store encrypts through secrets_tool, whose
        # crypto backend loads lazily and whose key is created on
        # demand: in a fresh state directory store.set() raises
        # FileNotFoundError, and in a fresh process with an existing
        # key it raises NameError from the unloaded crypto globals.
        # Run the secrets init first (never overwrites an existing
        # key), as the `add` action's retry path does.
        secrets_tool.run_tool({"action": "init", "overwrite": False})
    store.set(Credential(name=name, kind=CredentialKind.A2A, secret=secret))


def _delete_a2a_credential(name: str) -> bool:
    from ..auth.credential_store import get_default_credential_store

    store = get_default_credential_store()
    try:
        return bool(store.delete(name))
    except (FileNotFoundError, NameError, ValueError):
        # Same lazy crypto backend as the read/write paths: the
        # file-backed store loads (decrypts) its file on delete, so
        # initialize and retry once in a fresh process.
        secrets_tool.run_tool({"action": "init", "overwrite": False})
        return bool(store.delete(name))


def _probe_status(entry: dict[str, Any]) -> str:
    """Liveness of one registered agent (extension Section 10).

    A bounded unauthenticated card fetch decides: reachable and
    still naming the registered agent UUID is "online"; anything
    else (unreachable, unparsable, a different agent answering at
    the address) is "offline". A probe proves nothing about
    identity -- authentication at use time does -- it only drives
    the online/offline presentation.
    """
    from ..a2a import discover as _discover

    try:
        _raw, card = _discover.fetch_card(str(entry.get("card_url")), timeout_s=2.0)
    except Exception:
        return "offline"
    registered_uuid = _discover._entry_uuid(entry)
    if registered_uuid is not None and _discover.card_agent_uuid(card) != (
        str(registered_uuid)
    ):
        return "offline"
    return "online"


def verify_first_use(prof: dict[str, Any]) -> None:
    """First-use verification for a discovery-registered profile.

    Extension Section 9: on first use, verify that the agent
    responds and that authentication succeeds, by fetching the
    authenticated extended Agent Card, and that the card still
    names the registered agent UUID. Raises RuntimeError with a
    plain message on failure; the caller reports it and does not
    send. A successful check is recorded on the registry entry so
    it runs once per registration.
    """
    agent_uuid = prof.get("agent_uuid")
    if not agent_uuid or prof.get("verified"):
        return
    from ..a2a import discover as _discover
    from ..a2a.client import A2AClient

    name = str(prof.get("name") or "")
    try:
        client = A2AClient(
            base_url=str(prof.get("base_url")),
            token=str(prof.get("token") or ""),
            timeout_sec=10.0,
        )
        try:
            card = client.get_extended_agent_card()
        finally:
            client.close()
    except Exception as exc:
        raise RuntimeError(
            f"First-use verification failed for '{name}': the agent "
            f"did not answer the authenticated extended-card request "
            f"({type(exc).__name__})."
        ) from exc
    try:
        _discover.verify_card(card, expected_uuid=str(agent_uuid))
    except _discover.CardError as exc:
        raise RuntimeError(
            f"First-use verification failed for '{name}': {exc}."
        ) from exc
    try:
        with _cfg_locked():
            cfg = _load_cfg(create_if_missing=False)
            entry, _i = _find_server(cfg, name)
            # Record the verification only if the entry is still
            # the registration that was checked: a re-registration
            # at a new address landing while the request was in
            # flight must stay unverified until its own first use.
            if entry.get("agent_uuid") == agent_uuid and entry.get(
                "base_url"
            ) == prof.get("base_url"):
                entry["verified"] = True
                _write_cfg(cfg)
    except Exception:
        # The verification itself succeeded; failing to record it
        # only means it runs again on the next use.
        pass


TOOL_SPEC: dict[str, Any] = {
    "load_order": 9000,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "a2a_servers",
        "description": _(
            "tool.description",
            default="Manage A2A server profiles. Use only when no local tool can substitute.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "a2a_servers",
                "a2a servers",
                "server profile",
                "server profiles",
                "profile manager",
                "manage profiles",
                "profile list",
                "server list",
                "profile settings",
                "a2a profile",
            ],
        ),
        "x_search_terms_en": [
            "a2a_servers",
            "a2a servers",
            "server profile",
            "server profiles",
            "profile manager",
            "manage profiles",
            "profile list",
            "server list",
            "profile settings",
            "a2a profile",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": _(
                        "param.action.description",
                        default="Action: init/list/add/remove/set_default/get/resolve/discover/register.",
                    ),
                },
                "name": {
                    "type": "string",
                    "description": _(
                        "param.name.description",
                        default="Profile name (or a2a://name for get/resolve).",
                    ),
                },
                "base_url": {
                    "type": "string",
                    "description": _(
                        "param.base_url.description",
                        default="Server base URL (e.g. http://127.0.0.1:8765).",
                    ),
                },
                "token": {
                    "type": "string",
                    "description": _(
                        "param.token.description",
                        default="Bearer token.",
                    ),
                },
                "pairing_code": {
                    "type": "string",
                    "description": _(
                        "param.pairing_code.description",
                        default="One-time pairing code shown on the server console (register). Exchanged for the server token so the token does not have to be copied by hand. Ignored when token is given.",
                    ),
                },
                "timeout_s": {
                    "type": "integer",
                    "description": _(
                        "param.timeout_s.description",
                        default="Profile timeout in seconds.",
                    ),
                },
                "interval_ms": {
                    "type": "integer",
                    "description": _(
                        "param.interval_ms.description",
                        default="Polling interval in milliseconds.",
                    ),
                },
                "card_url": {
                    "type": "string",
                    "description": _(
                        "param.card_url.description",
                        default="Agent Card URL (register; or give base_url instead).",
                    ),
                },
                "search_timeout_s": {
                    "type": "integer",
                    "description": _(
                        "param.search_timeout_s.description",
                        default="(discover) Seconds to listen for responses.",
                    ),
                    "default": 3,
                },
                "accept_changed_fingerprint": {
                    "type": "boolean",
                    "description": _(
                        "param.accept_changed_fingerprint.description",
                        default="(register) Accept a changed card fingerprint for an already registered agent.",
                    ),
                    "default": False,
                },
                "delete_credential": {
                    "type": "boolean",
                    "description": _(
                        "param.delete_credential.description",
                        default="(remove) Also delete the credential stored for this profile.",
                    ),
                    "default": False,
                },
                "probe": {
                    "type": "boolean",
                    "description": _(
                        "param.probe.description",
                        default="(list) Probe each registered agent's card to report online or offline status.",
                    ),
                    "default": True,
                },
                "set_default": {
                    "type": "boolean",
                    "description": _(
                        "param.set_default.description",
                        default="(add) Set as default profile.",
                    ),
                    "default": False,
                },
                "force": {
                    "type": "boolean",
                    "description": _(
                        "param.force.description",
                        default="(init) Overwrite existing config.",
                    ),
                    "default": False,
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    cb = get_callbacks()
    if cb.set_status:
        cb.set_status(True, "tool:a2a_servers")
    try:
        action = get_str(args, "action", "").lower()

        if action == "init":
            force = get_bool(args, "force", False)
            p = _cfg_path()
            with _cfg_locked():
                if p.exists() and not force:
                    return _json_ok(path=str(p), existed=True)

                cfg: dict[str, Any] = {"version": 1, "default": "local", "servers": []}
                cfg["servers"].append(
                    {
                        "name": "local",
                        "base_url": "http://127.0.0.1:8765",
                        "token": None,
                        "timeout_s": 300,
                        "interval_ms": 500,
                    }
                )
                _write_cfg(cfg)
            return _json_ok(path=str(p), created=True)

        if action == "list":
            cfg = _load_cfg(create_if_missing=False)
            probe = get_bool(args, "probe", True)
            servers = []
            for s in cfg.get("servers") or []:
                item = {
                    "name": s.get("name"),
                    "base_url": s.get("base_url"),
                    "has_token": bool(s.get("token")) or bool(s.get("credential_name")),
                    "timeout_s": s.get("timeout_s"),
                    "interval_ms": s.get("interval_ms"),
                    "agent_uuid": s.get("agent_uuid"),
                    "card_fingerprint": s.get("card_fingerprint"),
                    "card_version": s.get("card_version"),
                    "verified": bool(s.get("verified")),
                    "last_send": s.get("last_send"),
                }
                if probe and s.get("card_url"):
                    item["status"] = _probe_status(s)
                servers.append(item)
            return _json_ok(
                path=str(_cfg_path()), default=cfg.get("default"), servers=servers
            )

        if action == "add":
            with _cfg_locked():
                cfg = _load_cfg(create_if_missing=True)
                name = get_str(args, "name", "")
                base_url = get_str(args, "base_url", "")
                if not name or not base_url:
                    return _json_err(
                        _(
                            "err.missing_name_or_base_url",
                            default="Missing 'name' or 'base_url'.",
                        )
                    )

                token_plain = get_str(args, "token", "")
                token_obj = None
                if token_plain:
                    try:
                        token_obj = {"enc_v1": encrypt_to_b64(token_plain)}
                    except FileNotFoundError:
                        # Secret key missing; initialize and retry.
                        # Do not overwrite if it already exists.
                        secrets_tool.run_tool({"action": "init", "overwrite": False})
                        token_obj = {"enc_v1": encrypt_to_b64(token_plain)}

                timeout_s = get_int(args, "timeout_s", 300)
                interval_ms = get_int(args, "interval_ms", 500)
                set_default = get_bool(args, "set_default", False)

                new_obj: dict[str, Any] = {
                    "name": name,
                    "base_url": base_url,
                    "token": token_obj,
                    "timeout_s": int(timeout_s),
                    "interval_ms": int(interval_ms),
                }

                servers = cfg.get("servers") or []
                replaced = False
                for i, s in enumerate(servers):
                    if (s.get("name") or "") == name:
                        servers[i] = new_obj
                        replaced = True
                        break
                if not replaced:
                    servers.append(new_obj)
                cfg["servers"] = servers

                if set_default or not cfg.get("default"):
                    cfg["default"] = name

                _write_cfg(cfg)
                return _json_ok(
                    path=str(_cfg_path()), replaced=replaced, default=cfg.get("default")
                )

        if action == "remove":
            with _cfg_locked():
                cfg = _load_cfg(create_if_missing=False)
                name = get_str(args, "name", "")
                if not name:
                    return _json_err(_("err.missing_name", default="Missing 'name'."))
                removed = None
                servers = []
                for s in cfg.get("servers") or []:
                    if (s.get("name") or "") == name:
                        removed = s
                    else:
                        servers.append(s)
                if removed is None:
                    return _json_err(
                        _("err.not_found", default="Not found."), name=name
                    )
                cfg["servers"] = servers
                if cfg.get("default") == name:
                    cfg["default"] = servers[0]["name"] if servers else None
                _write_cfg(cfg)
            result: dict[str, Any] = {"default": cfg.get("default")}
            # Extension Section 10: when a credential was stored
            # for the agent, deleting it too is the user's choice
            # (delete_credential); the default is to keep it, and
            # the result says so plainly either way.
            credential_name = removed.get("credential_name")
            if isinstance(credential_name, str) and credential_name:
                if get_bool(args, "delete_credential", False):
                    result["credential_deleted"] = _delete_a2a_credential(
                        credential_name
                    )
                else:
                    result["credential_kept"] = credential_name
            return _json_ok(**result)

        if action == "set_default":
            with _cfg_locked():
                cfg = _load_cfg(create_if_missing=False)
                name = get_str(args, "name", "")
                if not name:
                    return _json_err(_("err.missing_name", default="Missing 'name'."))
                _find_server(cfg, name)
                cfg["default"] = name
                _write_cfg(cfg)
            return _json_ok(default=cfg.get("default"))

        if action in ("get", "resolve"):
            name_or_uri = get_str(args, "name", "")
            prof = resolve_profile(name_or_uri or None)
            # return decrypted token too (caller may need it)
            return _json_ok(profile=prof)

        if action == "discover":
            # UPnP discovery extension, Sections 7-8: find candidate
            # agents on the local network (and on this machine),
            # fetch and verify their cards, and cross-reference the
            # registry. Discovery alone registers nothing.
            from ..a2a import discover as _discover

            search_timeout_s = get_int(args, "search_timeout_s", 3)
            candidates = _discover.collect_candidates(
                search_timeout_s=float(search_timeout_s)
            )
            try:
                known = _load_cfg(create_if_missing=False).get("servers") or []
            except FileNotFoundError:
                known = []
            by_uuid: dict[str, dict[str, Any]] = {}
            for entry in known:
                entry_uuid = _discover._entry_uuid(entry)
                if entry_uuid is not None:
                    by_uuid[entry_uuid] = entry
            out_candidates = []
            for candidate in candidates:
                item = candidate.to_dict()
                entry = by_uuid.get(candidate.agent_uuid)
                item["registered_name"] = entry.get("name") if entry else None
                item["fingerprint_matches"] = (
                    entry.get("card_fingerprint") == candidate.fingerprint
                    if entry is not None and candidate.fingerprint
                    else None
                )
                item["address_changed"] = False
                item["version_changed"] = None
                if entry is not None and candidate.fingerprint:
                    if entry.get("card_fingerprint") == candidate.fingerprint:
                        # Section 10 presents a registered UUID at
                        # a new address so the user can follow it --
                        # but discovery never moves a registration
                        # by itself. SSDP is unauthenticated and the
                        # card is public: anyone on the LAN can copy
                        # the card byte-for-byte and advertise the
                        # same UUID from another address, and
                        # silently repointing the entry would send
                        # its stored credential to that address on
                        # the next use. Following a move is an
                        # explicit register (the Section 8 flow)
                        # with the new card URL.
                        item["address_changed"] = bool(
                            candidate.base_url
                            and entry.get("base_url") != candidate.base_url
                        )
                    else:
                        # Section 8: a fingerprint change that
                        # comes with a card version change is
                        # presented as both facts.
                        item["version_changed"] = bool(
                            entry.get("card_version")
                            and candidate.version
                            and entry.get("card_version") != candidate.version
                        )
                out_candidates.append(item)
            if not out_candidates:
                return _json_ok(
                    candidates=[],
                    hint=_(
                        "hint.no_candidates",
                        default="No agents found. Usual causes: the agent is not running, advertisement is disabled, a firewall is blocking UDP port 1900, or the agent is on a different subnet.",
                    ),
                )
            return _json_ok(candidates=out_candidates)

        if action == "register":
            # UPnP discovery extension, Section 8: fetch and verify
            # the card (for a discovered candidate or a manually
            # supplied URL), then store the registration. The token,
            # when given, goes to the credential store; the registry
            # entry holds only its reference.
            from ..a2a import discover as _discover
            from ..a2a.advertise import CARD_PATH

            card_url = get_str(args, "card_url", "")
            base_url_arg = get_str(args, "base_url", "")
            if not card_url and base_url_arg:
                card_url = base_url_arg.rstrip("/") + CARD_PATH
            if not card_url:
                return _json_err(
                    _(
                        "err.missing_card_url",
                        default="Missing 'card_url' (or 'base_url').",
                    )
                )
            try:
                candidate = _discover.evaluate_url(card_url)
            except _discover.CardError as exc:
                return _json_err(
                    _(
                        "err.card_verify_failed",
                        default="The Agent Card could not be fetched or verified.",
                    ),
                    detail=str(exc),
                )
            with _cfg_locked():
                cfg = _load_cfg(create_if_missing=True)
                servers = cfg.get("servers") or []
                try:
                    plan_action, fields = _discover.plan_registration(
                        servers,
                        card_name=candidate.name,
                        requested_name=get_str(args, "name", "") or None,
                        card_url=candidate.card_url or card_url,
                        base_url=candidate.base_url or "",
                        agent_uuid=candidate.agent_uuid,
                        fingerprint=candidate.fingerprint or "",
                        accept_changed_fingerprint=get_bool(
                            args, "accept_changed_fingerprint", False
                        ),
                        card_version=candidate.version,
                    )
                except _discover.RegistrationConflict as exc:
                    return _json_err(
                        _(
                            "err.registration_conflict",
                            default="This agent is already registered at a different address with a different card.",
                        ),
                        detail=str(exc),
                    )
                except _discover.FingerprintChanged as exc:
                    return _json_err(
                        _(
                            "err.fingerprint_changed",
                            default="The card fingerprint changed since registration. Compare the confirmation code, then register again with accept_changed_fingerprint.",
                        ),
                        detail=str(exc),
                        confirmation_code=candidate.confirmation_code,
                    )
                entry_name = fields["name"]
                if plan_action == "created":
                    entry: dict[str, Any] = dict(fields)
                    entry["credential_name"] = None
                    servers.append(entry)
                else:
                    entry = next(
                        s
                        for s in servers
                        if _discover._entry_uuid(s) == candidate.agent_uuid
                    )
                    if entry.get("base_url") != fields["base_url"]:
                        # The registration moved to a new address:
                        # re-arm first-use verification so the next
                        # send checks the agent at its new destination
                        # before the first real message.
                        entry["verified"] = False
                    for key in (
                        "base_url",
                        "card_url",
                        "card_fingerprint",
                        "card_version",
                    ):
                        entry[key] = fields[key]
                token_plain = get_str(args, "token", "")
                if token_plain:
                    # The credential slot is keyed by the agent UUID,
                    # never by the display name: a card (or a requested
                    # name) called "default" would otherwise write to
                    # a2a/default, silently replacing the shared default
                    # credential that A2AClient and the local server's
                    # bearer auth resolve. The UUID namespace also keeps
                    # one stable slot per agent across renames and
                    # re-registrations.
                    credential_name = f"a2a/agent-{candidate.agent_uuid}"
                    _store_a2a_credential(credential_name, token_plain)
                    entry["credential_name"] = credential_name
                    entry["token"] = None
                cfg["servers"] = servers
                if get_bool(args, "set_default", False) or not cfg.get("default"):
                    cfg["default"] = entry_name
                _write_cfg(cfg)
                result_fields: dict[str, Any] = {
                    "action": plan_action,
                    "name": entry_name,
                    "agent_uuid": candidate.agent_uuid,
                    "fingerprint": candidate.fingerprint,
                    "confirmation_code": candidate.confirmation_code,
                    "credential_name": entry.get("credential_name"),
                    "default": cfg.get("default"),
                }
                pairing_base_url = str(entry.get("base_url") or "")
            # Token pairing (extension Section 8): with a pairing
            # code and no explicit token, exchange the code for the
            # server's bearer token now that the registration is
            # stored. The claim is a network call, so it runs outside
            # the registry lock; a failed claim leaves the
            # registration in place and reports why, and the token can
            # still be set by hand afterwards.
            pairing_code = get_str(args, "pairing_code", "")
            if pairing_code and not token_plain:
                credential_name = f"a2a/agent-{candidate.agent_uuid}"
                try:
                    from ..a2a.client import A2AClient

                    claim_client = A2AClient(
                        base_url=pairing_base_url, token="", timeout_sec=15
                    )
                    claimed_token = claim_client.claim_pairing_token(pairing_code)
                    with _cfg_locked():
                        cfg = _load_cfg(create_if_missing=True)
                        # Attach the claimed token only if the
                        # entry is still the registration the claim
                        # was made for: another process may have
                        # replaced the entry under the same name
                        # while the claim was in flight, and attaching
                        # by name alone would send this server's
                        # token to the replacement destination (the
                        # same revalidation verify_first_use does
                        # for its post-request update).
                        target = None
                        for s in cfg.get("servers") or []:
                            if (
                                s.get("name") == entry_name
                                and _discover._entry_uuid(s) == candidate.agent_uuid
                                and s.get("base_url") == pairing_base_url
                            ):
                                target = s
                                break
                        if target is None:
                            raise RuntimeError(
                                "the registration changed while the "
                                "pairing token was being claimed; "
                                "register again to provision the token"
                            )
                        _store_a2a_credential(credential_name, claimed_token)
                        target["credential_name"] = credential_name
                        target["token"] = None
                        _write_cfg(cfg)
                    result_fields["credential_name"] = credential_name
                    result_fields["token_provisioned"] = True
                except Exception as exc:
                    result_fields["token_provisioned"] = False
                    result_fields["pairing_error"] = f"{type(exc).__name__}: {exc}"
            return _json_ok(**result_fields)

        return _json_err(
            _("err.unknown_action", default="Unknown action."), action=action
        )

    except FileNotFoundError:
        return _json_err(
            _(
                "err.config_not_found",
                default="Config not found. Run action=init first.",
            ),
            path=str(_cfg_path()),
        )
    except Exception as e:
        return _json_err(
            _("err.exception", default="Exception"),
            exception=type(e).__name__,
            detail=str(e),
        )
    finally:
        if cb.set_status:
            cb.set_status(False, "tool:a2a_servers")


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope."""
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # Already an envelope (an early validation return).
        return raw
    message = payload.get("message")
    data = {
        key: value
        for key, value in payload.items()
        if key not in ("ok", "error")
        and not (key == "message" and isinstance(message, str))
    }
    if payload.get("ok", True):
        summary = message if isinstance(message, str) and message else "ok"
        return make_std_response(True, summary, data)
    error = payload.get("error")
    code = ""
    if isinstance(error, dict):
        summary = str(error.get("message") or "")
        code = str(error.get("code") or "")
        data["error"] = error
    elif error is not None:
        summary = message if isinstance(message, str) and message else str(error)
    else:
        summary = message if isinstance(message, str) else ""
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, summary or "error", data, status=status)
