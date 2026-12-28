from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ..runtime.logging_setup import log_event

if TYPE_CHECKING:
    from .token_store import TokenStore


class CredentialKind(str, Enum):
    API_KEY = "api_key"
    OAUTH_TOKEN = "oauth_token"
    MCP = "mcp"
    A2A = "a2a"
    OTHER = "other"


@dataclass(frozen=True)
class Credential:
    """A named secret without exposing its value through ``repr``."""

    name: str
    kind: CredentialKind
    secret: str = field(repr=False)
    expires_at: int | None = None
    metadata: dict[str, str] = field(default_factory=dict, repr=False)


@runtime_checkable
class CredentialStore(Protocol):
    def get(self, name: str) -> Credential | None: ...

    def set(self, credential: Credential, *, name: str | None = None) -> None: ...

    def delete(self, name: str) -> bool: ...

    def list_names(self) -> list[str]: ...


class InMemoryCredentialStore:
    """Reference implementation used by tests and lightweight runtimes."""

    def __init__(self) -> None:
        self._credentials: dict[str, Credential] = {}

    def get(self, name: str) -> Credential | None:
        _validate_name(name)
        credential = self._credentials.get(name)
        log_event(
            "credential.accessed", credential_name=name, found=credential is not None
        )
        return credential

    def set(self, credential: Credential, *, name: str | None = None) -> None:
        if not isinstance(credential, Credential):
            raise TypeError("credential must be a Credential")
        _validate_name(credential.name)
        if name is not None and name != credential.name:
            raise ValueError("credential name does not match store name")
        if not credential.secret:
            raise ValueError("credential secret is required")
        self._credentials[credential.name] = credential
        log_event(
            "credential.stored",
            credential_name=credential.name,
            kind=credential.kind.value,
        )

    def delete(self, name: str) -> bool:
        _validate_name(name)
        deleted = self._credentials.pop(name, None) is not None
        log_event("credential.deleted", credential_name=name, deleted=deleted)
        return deleted

    def list_names(self) -> list[str]:
        return sorted(self._credentials)


class PersistentCredentialStore:
    """Encrypted file-backed CredentialStore using the shared TokenStore backend.

    TokenStore keys are hashes, so stored names cannot be enumerated from
    the records themselves. ``list_names`` reads a name index kept as a
    separate TokenStore record (under its own issuer) and maintained on
    every set/delete. The index holds names only, never secrets.
    Credentials written before the index existed appear once they are
    next set.
    """

    _ISSUER = "uagent/credential"
    _INDEX_ISSUER = "uagent/credential-index"
    _INDEX_RESOURCE = "names"

    def __init__(
        self, path: str | Path | None = None, *, encrypt=None, decrypt=None
    ) -> None:
        from .token_store import TokenStore

        if path is None:
            path = os.getenv("UAGENT_CREDENTIAL_STORE_PATH", "") or None
        self._tokens = TokenStore(path, encrypt=encrypt, decrypt=decrypt)

    def get(self, name: str) -> Credential | None:
        _validate_name(name)
        token = self._tokens.load(self._ISSUER, name)
        if token is None:
            log_event("credential.accessed", credential_name=name, found=False)
            return None
        try:
            metadata = json.loads(token.scope or "{}")
            if not isinstance(metadata, dict):
                metadata = {}
        except (TypeError, ValueError):
            metadata = {}
        kind = CredentialKind(token.token_type)
        credential = Credential(
            name=name,
            kind=kind,
            secret=token.access_token,
            expires_at=token.expires_at,
            metadata={str(k): str(v) for k, v in metadata.items()},
        )
        log_event("credential.accessed", credential_name=name, found=True)
        return credential

    def set(self, credential: Credential, *, name: str | None = None) -> None:
        if not isinstance(credential, Credential) or not credential.secret:
            raise ValueError("a non-empty Credential is required")
        _validate_name(credential.name)
        if name is not None and name != credential.name:
            raise ValueError("credential name does not match store name")
        from .token_store import StoredToken

        # Hold the write lock across the credential mutation and its index
        # update: with separate locks another instance's set/delete could
        # interleave in the opposite order and leave the index disagreeing
        # with the stored credentials.
        with self._tokens.write_lock():
            self._tokens.save_locked(
                self._ISSUER,
                credential.name,
                StoredToken(
                    access_token=credential.secret,
                    token_type=credential.kind.value,
                    expires_at=credential.expires_at,
                    refresh_token=credential.metadata.get("refresh_token"),
                    scope=json.dumps(
                        credential.metadata, ensure_ascii=False, sort_keys=True
                    ),
                ),
            )
            self._update_index_locked(credential.name, present=True)
        log_event(
            "credential.stored",
            credential_name=credential.name,
            kind=credential.kind.value,
        )

    def delete(self, name: str) -> bool:
        _validate_name(name)
        with self._tokens.write_lock():
            deleted = self._tokens.delete_locked(self._ISSUER, name)
            if deleted:
                self._update_index_locked(name, present=False)
        log_event("credential.deleted", credential_name=name, deleted=deleted)
        return deleted

    def list_names(self) -> list[str]:
        return self._read_index()

    def _read_index(self) -> list[str]:
        token = self._tokens.load(self._INDEX_ISSUER, self._INDEX_RESOURCE)
        if token is None:
            return []
        try:
            names = json.loads(token.access_token)
        except (TypeError, ValueError):
            return []
        if not isinstance(names, list):
            return []
        return sorted({str(name) for name in names if isinstance(name, str)})

    def _update_index(self, name: str, *, present: bool) -> None:
        with self._tokens.write_lock():
            self._update_index_locked(name, present=present)

    def _update_index_locked(self, name: str, *, present: bool) -> None:
        # The caller must hold ``self._tokens.write_lock()``.
        # Best effort: the credential write already succeeded, so an index
        # failure is logged instead of failing the caller's operation.
        try:
            from .token_store import StoredToken

            names = set(self._read_index())
            if present:
                names.add(name)
            else:
                names.discard(name)
            if names:
                self._tokens.save_locked(
                    self._INDEX_ISSUER,
                    self._INDEX_RESOURCE,
                    StoredToken(
                        access_token=json.dumps(sorted(names)),
                        token_type="index",
                    ),
                )
            else:
                self._tokens.delete_locked(self._INDEX_ISSUER, self._INDEX_RESOURCE)
        except Exception:
            log_event("credential.index_error", credential_name=name)


class OSCredentialStore:
    """CredentialStore backed by the platform keyring when available.

    The keyring API cannot enumerate entries, so ``list_names`` reads a
    name index kept under a separate keyring service and maintained on
    every set/delete. The index holds names only, never secrets.
    Credentials written before the index existed appear once they are
    next set.
    """

    _SERVICE = "uagent"
    _INDEX_SERVICE = "uagent-credential-index"
    _INDEX_USERNAME = "names"
    # Serializes index read-modify-write across instances in this process;
    # ``_mutation_lock`` adds a lock file for other processes.
    _INDEX_THREAD_LOCK = threading.Lock()

    def __init__(self, *, keyring_module=None) -> None:
        if keyring_module is None:
            try:
                import keyring as keyring_module
            except ImportError as exc:
                # keyring is intentionally optional. Install it lazily only
                # when the OS-backed store is actually requested.
                try:
                    from .._pip_auto import install_with_status

                    if install_with_status(
                        "keyring", "keyring", version_spec=">=25.0.0"
                    ):
                        import keyring as keyring_module
                    else:
                        raise RuntimeError("python-keyring is not installed") from exc
                except Exception as install_exc:
                    raise RuntimeError(
                        "python-keyring is not installed and could not be auto-installed"
                    ) from install_exc

        # Importing ``keyring`` succeeds even when its fail backend is the
        # active backend (common on headless CI runners). Probe the selected
        # backend here so the automatic store selector can fall back to the
        # encrypted file store before the first get/set call raises
        # ``NoKeyringError``.
        get_keyring = getattr(keyring_module, "get_keyring", None)
        if callable(get_keyring):
            try:
                backend = get_keyring()
                priority = getattr(backend, "priority", None)
                if priority is not None and priority <= 0:
                    raise RuntimeError("No usable OS keyring backend")
            except RuntimeError:
                raise
            except Exception as exc:
                raise RuntimeError("No usable OS keyring backend") from exc
        self._keyring = keyring_module

    def get(self, name: str) -> Credential | None:
        _validate_name(name)
        raw = self._keyring.get_password(self._SERVICE, name)
        if not raw:
            log_event("credential.accessed", credential_name=name, found=False)
            return None
        try:
            payload = json.loads(raw)
            credential = Credential(
                name=name,
                kind=CredentialKind(str(payload["kind"])),
                secret=str(payload["secret"]),
                expires_at=(
                    int(payload["expires_at"])
                    if payload.get("expires_at") is not None
                    else None
                ),
                metadata={
                    str(key): str(value)
                    for key, value in (payload.get("metadata") or {}).items()
                },
            )
        except (TypeError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise ValueError("invalid OS credential payload") from exc
        log_event("credential.accessed", credential_name=name, found=True)
        return credential

    def set(self, credential: Credential, *, name: str | None = None) -> None:
        if not isinstance(credential, Credential) or not credential.secret:
            raise ValueError("a non-empty Credential is required")
        _validate_name(credential.name)
        if name is not None and name != credential.name:
            raise ValueError("credential name does not match store name")
        payload = json.dumps(
            {
                "kind": credential.kind.value,
                "secret": credential.secret,
                "expires_at": credential.expires_at,
                "metadata": credential.metadata,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        with self._mutation_lock():
            self._keyring.set_password(self._SERVICE, credential.name, payload)
            self._update_index_locked(credential.name, present=True)
        log_event(
            "credential.stored",
            credential_name=credential.name,
            kind=credential.kind.value,
        )

    def delete(self, name: str) -> bool:
        _validate_name(name)
        with self._mutation_lock():
            existing = self._keyring.get_password(self._SERVICE, name)
            if not existing:
                log_event("credential.deleted", credential_name=name, deleted=False)
                return False
            self._keyring.delete_password(self._SERVICE, name)
            self._update_index_locked(name, present=False)
        log_event("credential.deleted", credential_name=name, deleted=True)
        return True

    def list_names(self) -> list[str]:
        return self._read_index()

    def _read_index(self) -> list[str]:
        raw = self._keyring.get_password(self._INDEX_SERVICE, self._INDEX_USERNAME)
        if not raw:
            return []
        try:
            names = json.loads(raw)
        except (TypeError, ValueError):
            return []
        if not isinstance(names, list):
            return []
        return sorted({str(name) for name in names if isinstance(name, str)})

    @contextmanager
    def _mutation_lock(
        self, *, timeout: float = 10.0, stale_after: float = 60.0
    ) -> Iterator[None]:
        """Serialize a credential mutation and its index update.

        The keyring has no lock of its own, so index read-modify-write
        sequences from concurrent instances (or processes) sharing the
        keyring could overwrite each other. Hold an in-process lock plus
        a lock file in the state directory — the same exclusive-create
        spin pattern as ``TokenStore._write_lock`` — across the whole
        mutation so the credential and the index stay in step. If the
        lock file cannot be created at all, fall back to the in-process
        lock alone rather than failing the operation.
        """
        with self._INDEX_THREAD_LOCK:
            lock_path: Path | None = None
            acquired = False
            try:
                from ..utils.paths import get_state_dir

                lock_path = get_state_dir() / ".credential-index.lock"
                lock_path.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                lock_path = None
            if lock_path is not None:
                deadline = time.monotonic() + timeout
                while not acquired:
                    try:
                        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                        try:
                            os.write(fd, str(os.getpid()).encode("ascii"))
                        finally:
                            os.close(fd)
                        acquired = True
                    except PermissionError:
                        # The lock file cannot be created at all (for
                        # example, the state directory is not writable).
                        # Fall back to the in-process lock alone instead
                        # of retrying: stat() on the missing lock file
                        # would raise FileNotFoundError, and retrying
                        # from there spins without reaching the deadline
                        # check or this fallback.
                        break
                    except FileExistsError:
                        try:
                            if time.time() - lock_path.stat().st_mtime > stale_after:
                                lock_path.unlink()
                                continue
                        except FileNotFoundError:
                            # The holder released the lock between the
                            # failed create and the stat. Retry, but go
                            # through the deadline check and sleep below
                            # instead of spinning on this race.
                            pass
                        except OSError:
                            break
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                "timed out waiting for credential index lock"
                            )
                        time.sleep(0.05)
                    except OSError:
                        break
            try:
                yield
            finally:
                if acquired and lock_path is not None:
                    try:
                        lock_path.unlink()
                    except FileNotFoundError:
                        pass

    def _update_index(self, name: str, *, present: bool) -> None:
        with self._mutation_lock():
            self._update_index_locked(name, present=present)

    def _update_index_locked(self, name: str, *, present: bool) -> None:
        # The caller must hold ``self._mutation_lock()``.
        # Best effort: the credential write already succeeded, so an index
        # failure is logged instead of failing the caller's operation.
        try:
            names = set(self._read_index())
            if present:
                names.add(name)
            else:
                names.discard(name)
            if names:
                self._keyring.set_password(
                    self._INDEX_SERVICE,
                    self._INDEX_USERNAME,
                    json.dumps(sorted(names)),
                )
            else:
                try:
                    self._keyring.delete_password(
                        self._INDEX_SERVICE, self._INDEX_USERNAME
                    )
                except Exception:
                    pass
        except Exception:
            log_event("credential.index_error", credential_name=name)


_DEFAULT_CREDENTIAL_STORE: CredentialStore | None = None


def get_default_credential_store() -> CredentialStore:
    """Return the process-wide encrypted store shared by local adapters."""
    global _DEFAULT_CREDENTIAL_STORE
    if _DEFAULT_CREDENTIAL_STORE is None:
        # Secret Service usually needs an interactive desktop D-Bus agent,
        # which is not normally available on headless Linux/Raspberry Pi.
        # Keep the OS keyring opt-in on Linux; other platforms retain the
        # automatic keyring detection behavior.
        default_backend = "file" if sys.platform.startswith("linux") else "auto"
        backend = (
            os.getenv("UAGENT_CREDENTIAL_STORE_BACKEND", default_backend)
            or default_backend
        ).lower()
        if backend in {"auto", "os", "keyring"}:
            try:
                _DEFAULT_CREDENTIAL_STORE = OSCredentialStore()
            except Exception:
                if backend != "auto":
                    raise
        if _DEFAULT_CREDENTIAL_STORE is None:
            _DEFAULT_CREDENTIAL_STORE = PersistentCredentialStore()
    return _DEFAULT_CREDENTIAL_STORE


class TokenStoreCredentialAdapter:
    """Expose one existing OAuth ``TokenStore`` through ``CredentialStore``."""

    def __init__(
        self,
        token_store: TokenStore,
        *,
        issuer: str,
        resource: str,
        name: str = "oauth/default",
    ) -> None:
        if not issuer or not resource:
            raise ValueError("issuer and resource are required")
        _validate_name(name)
        self._token_store = token_store
        self._issuer = issuer
        self._resource = resource
        self._name = name

    def get(self, name: str) -> Credential | None:
        _validate_name(name)
        if name != self._name:
            return None
        token = self._token_store.load(self._issuer, self._resource)
        if token is None:
            log_event("credential.accessed", credential_name=name, found=False)
            return None
        metadata: dict[str, str] = {
            "token_type": token.token_type,
        }
        if token.refresh_token:
            metadata["refresh_token"] = token.refresh_token
        if token.scope:
            metadata["scope"] = token.scope
        credential = Credential(
            name=self._name,
            kind=CredentialKind.OAUTH_TOKEN,
            secret=token.access_token,
            expires_at=token.expires_at,
            metadata=metadata,
        )
        log_event("credential.accessed", credential_name=name, found=True)
        return credential

    def set(self, credential: Credential, *, name: str | None = None) -> None:
        if credential.kind is not CredentialKind.OAUTH_TOKEN:
            raise ValueError("TokenStore adapter accepts OAUTH_TOKEN credentials only")
        _validate_name(credential.name)
        if name is not None and name != credential.name:
            raise ValueError("credential name does not match store name")
        if credential.name != self._name:
            raise ValueError("credential name does not match adapter name")
        if not credential.secret:
            raise ValueError("credential secret is required")
        from .token_store import StoredToken

        self._token_store.save(
            self._issuer,
            self._resource,
            StoredToken(
                access_token=credential.secret,
                token_type=credential.metadata.get("token_type", "Bearer"),
                expires_at=credential.expires_at,
                refresh_token=credential.metadata.get("refresh_token"),
                scope=credential.metadata.get("scope"),
            ),
        )
        log_event(
            "credential.stored",
            credential_name=credential.name,
            kind=credential.kind.value,
        )

    def delete(self, name: str) -> bool:
        _validate_name(name)
        if name != self._name:
            return False
        deleted = self._token_store.delete(self._issuer, self._resource)
        log_event("credential.deleted", credential_name=name, deleted=deleted)
        return deleted

    def list_names(self) -> list[str]:
        if self._token_store.load(self._issuer, self._resource) is None:
            return []
        return [self._name]


def resolve_credential_secret(
    name: str,
    *,
    kind: CredentialKind,
    store: CredentialStore | None = None,
    environ: Mapping[str, str] | None = None,
    env_names: tuple[str, ...] = (),
) -> str | None:
    """Resolve a credential from the shared store, then environment fallback."""
    _validate_name(name)
    try:
        from ..tools.enterprise_policy import get_enterprise_policy

        decision = get_enterprise_policy().decide_credential(name)
    except Exception as exc:
        # The rules are unknown, so a configured denial must be assumed.
        log_event(
            "credential.policy_unavailable",
            credential_name=name,
            error=type(exc).__name__,
        )
        return None
    if decision.denied:
        return None
    active_store = store or get_default_credential_store()
    if active_store is not None:
        credential = active_store.get(name)
        if credential is not None and credential.kind is kind and credential.secret:
            return credential.secret
    env = environ if environ is not None else os.environ
    for env_name in env_names:
        value = str(env.get(env_name, "") or "").strip()
        if value:
            return value
    return None


def _validate_name(name: str) -> None:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("credential name is required")
