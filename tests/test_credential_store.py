from __future__ import annotations

import os
from dataclasses import FrozenInstanceError

import pytest

from uagent.auth import (
    Credential,
    CredentialKind,
    CredentialStore,
    InMemoryCredentialStore,
    resolve_credential_secret,
)


def test_credential_does_not_expose_secret_in_repr() -> None:
    credential = Credential(
        name="openai",
        kind=CredentialKind.API_KEY,
        secret="super-secret",
    )

    assert "super-secret" not in repr(credential)
    assert credential.kind is CredentialKind.API_KEY

    with pytest.raises(FrozenInstanceError):
        credential.secret = "changed"  # type: ignore[misc]


def test_in_memory_store_round_trip_and_delete() -> None:
    store: CredentialStore = InMemoryCredentialStore()
    credential = Credential(
        name="mcp/example",
        kind=CredentialKind.OAUTH_TOKEN,
        secret="token-value",
        expires_at=123,
    )

    assert store.get("mcp/example") is None
    store.set(credential)
    assert store.get("mcp/example") == credential
    assert store.delete("mcp/example") is True
    assert store.get("mcp/example") is None
    assert store.delete("mcp/example") is False


def test_store_rejects_name_mismatch() -> None:
    store = InMemoryCredentialStore()
    credential = Credential(
        name="actual",
        kind=CredentialKind.API_KEY,
        secret="value",
    )

    with pytest.raises(ValueError, match="name"):
        store.set(credential, name="other")


def test_store_rejects_empty_names_and_secrets() -> None:
    store = InMemoryCredentialStore()

    with pytest.raises(ValueError):
        store.get("")
    with pytest.raises(ValueError):
        store.set(Credential(name="", kind=CredentialKind.API_KEY, secret="v"))
    with pytest.raises(ValueError):
        store.set(Credential(name="x", kind=CredentialKind.API_KEY, secret=""))


def test_token_store_adapter_round_trip(tmp_path) -> None:
    from uagent.auth.credential_store import TokenStoreCredentialAdapter
    from uagent.auth.token_store import TokenStore

    tokens = TokenStore(
        tmp_path / "tokens.json",
        encrypt=lambda value: f"enc:{value}",
        decrypt=lambda value: value.removeprefix("enc:"),
    )
    store = TokenStoreCredentialAdapter(
        tokens,
        issuer="https://issuer.example",
        resource="https://resource.example/mcp",
        name="mcp/example",
    )
    credential = Credential(
        name="mcp/example",
        kind=CredentialKind.OAUTH_TOKEN,
        secret="access-token",
        expires_at=123,
        metadata={
            "token_type": "Bearer",
            "refresh_token": "refresh-token",
            "scope": "mcp.read",
        },
    )

    store.set(credential)
    loaded = store.get("mcp/example")

    assert loaded == credential
    assert store.delete("mcp/example") is True
    assert store.get("mcp/example") is None


def test_token_store_adapter_rejects_non_oauth_credentials(tmp_path) -> None:
    from uagent.auth.credential_store import TokenStoreCredentialAdapter
    from uagent.auth.token_store import TokenStore

    tokens = TokenStore(
        tmp_path / "tokens.json",
        encrypt=lambda value: value,
        decrypt=lambda value: value,
    )
    store = TokenStoreCredentialAdapter(
        tokens,
        issuer="issuer",
        resource="resource",
    )

    with pytest.raises(ValueError, match="OAUTH_TOKEN"):
        store.set(
            Credential(name="oauth/default", kind=CredentialKind.API_KEY, secret="key")
        )


def test_persistent_credential_store_round_trip(tmp_path) -> None:
    from uagent.auth import PersistentCredentialStore

    path = tmp_path / "credentials.json"
    first = PersistentCredentialStore(
        path,
        encrypt=lambda value: f"enc:{value}",
        decrypt=lambda value: value.removeprefix("enc:"),
    )
    first.set(
        Credential(
            name="a2a/default",
            kind=CredentialKind.A2A,
            secret="persisted",
            metadata={"source": "test"},
        )
    )

    second = PersistentCredentialStore(
        path,
        encrypt=lambda value: f"enc:{value}",
        decrypt=lambda value: value.removeprefix("enc:"),
    )
    credential = second.get("a2a/default")
    assert credential is not None
    assert credential.secret == "persisted"
    assert credential.kind is CredentialKind.A2A
    assert credential.metadata == {"source": "test"}


def test_os_credential_store_rejects_fail_backend() -> None:
    from uagent.auth import OSCredentialStore

    class NoBackend:
        @staticmethod
        def get_keyring():
            class Backend:
                priority = 0

            return Backend()

    with pytest.raises(RuntimeError, match="No usable OS keyring backend"):
        OSCredentialStore(keyring_module=NoBackend)


def test_os_credential_store_round_trip() -> None:
    from uagent.auth import OSCredentialStore

    class Keyring:
        values: dict[tuple[str, str], str] = {}

        @classmethod
        def get_password(cls, service: str, name: str) -> str | None:
            return cls.values.get((service, name))

        @classmethod
        def set_password(cls, service: str, name: str, value: str) -> None:
            cls.values[(service, name)] = value

        @classmethod
        def delete_password(cls, service: str, name: str) -> None:
            del cls.values[(service, name)]

    store = OSCredentialStore(keyring_module=Keyring)
    store.set(
        Credential(
            name="provider/openai",
            kind=CredentialKind.API_KEY,
            secret="secret-value",
            expires_at=123,
            metadata={"source": "keychain"},
        )
    )

    credential = store.get("provider/openai")
    assert credential is not None
    assert credential.secret == "secret-value"
    assert credential.expires_at == 123
    assert credential.metadata == {"source": "keychain"}
    assert store.delete("provider/openai") is True
    assert store.get("provider/openai") is None


def test_in_memory_store_list_names() -> None:
    store: CredentialStore = InMemoryCredentialStore()
    assert store.list_names() == []

    store.set(Credential(name="b/key", kind=CredentialKind.API_KEY, secret="2"))
    store.set(Credential(name="a/key", kind=CredentialKind.API_KEY, secret="1"))
    assert store.list_names() == ["a/key", "b/key"]

    assert store.delete("a/key") is True
    assert store.list_names() == ["b/key"]


def test_persistent_store_list_names(tmp_path) -> None:
    from uagent.auth import PersistentCredentialStore

    path = tmp_path / "credentials.json"
    store = PersistentCredentialStore(
        path,
        encrypt=lambda value: f"enc:{value}",
        decrypt=lambda value: value.removeprefix("enc:"),
    )
    assert store.list_names() == []

    store.set(Credential(name="b/key", kind=CredentialKind.API_KEY, secret="2"))
    store.set(Credential(name="a/key", kind=CredentialKind.API_KEY, secret="1"))
    assert store.list_names() == ["a/key", "b/key"]

    # The index is stored with the credentials, so a fresh instance over
    # the same file sees the same names.
    second = PersistentCredentialStore(
        path,
        encrypt=lambda value: f"enc:{value}",
        decrypt=lambda value: value.removeprefix("enc:"),
    )
    assert second.list_names() == ["a/key", "b/key"]
    assert second.get("a/key") is not None

    assert second.delete("a/key") is True
    assert second.list_names() == ["b/key"]
    assert second.delete("b/key") is True
    assert second.list_names() == []


def test_os_store_list_names() -> None:
    from uagent.auth import OSCredentialStore

    class Keyring:
        values: dict[tuple[str, str], str] = {}

        @classmethod
        def get_password(cls, service: str, name: str) -> str | None:
            return cls.values.get((service, name))

        @classmethod
        def set_password(cls, service: str, name: str, value: str) -> None:
            cls.values[(service, name)] = value

        @classmethod
        def delete_password(cls, service: str, name: str) -> None:
            del cls.values[(service, name)]

    store = OSCredentialStore(keyring_module=Keyring)
    assert store.list_names() == []

    store.set(Credential(name="b/key", kind=CredentialKind.API_KEY, secret="2"))
    store.set(Credential(name="a/key", kind=CredentialKind.API_KEY, secret="1"))
    assert store.list_names() == ["a/key", "b/key"]
    # The index lives under its own service, never among the credentials.
    assert all(service == "uagent" for service, _ in Keyring.values if _ != "names")

    assert store.delete("a/key") is True
    assert store.list_names() == ["b/key"]
    assert store.delete("b/key") is True
    assert store.list_names() == []


def test_os_store_falls_back_when_lock_file_creation_denied(
    tmp_path, monkeypatch
) -> None:
    # When the state directory is not writable and no lock file exists,
    # creating the lock file is denied. The store must fall back to the
    # in-process lock alone instead of spinning: stat() on the missing
    # lock file raises FileNotFoundError, which previously retried
    # immediately without reaching the timeout check or the fallback.
    import os

    from uagent.auth import OSCredentialStore

    class Keyring:
        values: dict[tuple[str, str], str] = {}

        @classmethod
        def get_password(cls, service: str, name: str) -> str | None:
            return cls.values.get((service, name))

        @classmethod
        def set_password(cls, service: str, name: str, value: str) -> None:
            cls.values[(service, name)] = value

        @classmethod
        def delete_password(cls, service: str, name: str) -> None:
            del cls.values[(service, name)]

    monkeypatch.setattr("uagent.utils.paths.get_state_dir", lambda: tmp_path)
    real_open = os.open
    attempts = 0

    def denied_lock_open(path, flags, *args, **kwargs):
        nonlocal attempts
        if str(path).endswith(".credential-index.lock"):
            attempts += 1
            raise PermissionError("state directory is not writable")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr("os.open", denied_lock_open)

    store = OSCredentialStore(keyring_module=Keyring)
    store.set(Credential(name="a", kind=CredentialKind.API_KEY, secret="1"))
    assert store.list_names() == ["a"]
    assert store.get("a") is not None
    # Even a zero timeout must reach the fallback, not spin.
    with store._mutation_lock(timeout=0):
        pass
    assert store.delete("a") is True
    assert store.list_names() == []
    # One denied attempt per mutation, never a retry loop.
    assert attempts == 3


def test_token_store_adapter_list_names(tmp_path) -> None:
    from uagent.auth.credential_store import TokenStoreCredentialAdapter
    from uagent.auth.token_store import TokenStore

    tokens = TokenStore(
        tmp_path / "tokens.json",
        encrypt=lambda value: value,
        decrypt=lambda value: value,
    )
    store = TokenStoreCredentialAdapter(tokens, issuer="issuer", resource="resource")
    assert store.list_names() == []

    store.set(
        Credential(
            name="oauth/default", kind=CredentialKind.OAUTH_TOKEN, secret="token"
        )
    )
    assert store.list_names() == ["oauth/default"]

    assert store.delete("oauth/default") is True
    assert store.list_names() == []


def test_persistent_store_list_names_concurrent_set_delete(tmp_path) -> None:
    # The credential mutation and its index update must be atomic across
    # instances: after concurrent set/delete of the same name, the index
    # must agree with whether the credential is actually stored.
    import threading

    from uagent.auth import PersistentCredentialStore

    path = tmp_path / "credentials.json"
    kwargs = {
        "encrypt": lambda value: f"enc:{value}",
        "decrypt": lambda value: value.removeprefix("enc:"),
    }
    first = PersistentCredentialStore(path, **kwargs)
    second = PersistentCredentialStore(path, **kwargs)
    credential = Credential(name="key", kind=CredentialKind.API_KEY, secret="s")

    def churn(store: PersistentCredentialStore) -> None:
        for _ in range(25):
            store.set(credential)
            store.delete("key")

    threads = [
        threading.Thread(target=churn, args=(first,)),
        threading.Thread(target=churn, args=(second,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert ("key" in first.list_names()) == (first.get("key") is not None)


def test_os_store_list_names_concurrent_sets() -> None:
    # Index read-modify-write must be serialized across instances: two
    # stores setting different names at the same time must both end up
    # in the index.
    import threading
    import time

    from uagent.auth import OSCredentialStore

    class Keyring:
        values: dict[tuple[str, str], str] = {}

        @classmethod
        def get_password(cls, service: str, name: str) -> str | None:
            value = cls.values.get((service, name))
            if service == "uagent-credential-index":
                # Widen the read-modify-write window so an unserialized
                # index update reliably loses the other instance's name.
                time.sleep(0.05)
            return value

        @classmethod
        def set_password(cls, service: str, name: str, value: str) -> None:
            cls.values[(service, name)] = value

        @classmethod
        def delete_password(cls, service: str, name: str) -> None:
            del cls.values[(service, name)]

    first = OSCredentialStore(keyring_module=Keyring)
    second = OSCredentialStore(keyring_module=Keyring)
    threads = [
        threading.Thread(
            target=first.set,
            args=(Credential(name="a", kind=CredentialKind.API_KEY, secret="1"),),
        ),
        threading.Thread(
            target=second.set,
            args=(Credential(name="b", kind=CredentialKind.API_KEY, secret="2"),),
        ),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert first.list_names() == ["a", "b"]
    assert first.get("a") is not None
    assert first.get("b") is not None


@pytest.mark.parametrize(
    "broken",
    ["tools: [\n", "credentials: {a2a/default: {action: blocked}}\n"],
    ids=["invalid-yaml", "unknown-action"],
)
def test_unreadable_policy_denies_credentials(tmp_path, monkeypatch, broken) -> None:
    from uagent.tools import enterprise_policy

    path = tmp_path / "policy.yaml"
    path.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(enterprise_policy, "_POLICY_PATH", str(path))
    monkeypatch.setattr(enterprise_policy, "_POLICY_MTIME", None)
    monkeypatch.setattr(
        enterprise_policy, "_DEFAULT_POLICY", enterprise_policy.EnterprisePolicy()
    )

    def resolve() -> str | None:
        return resolve_credential_secret(
            "a2a/default",
            kind=CredentialKind.A2A,
            store=InMemoryCredentialStore(),
            environ={"UAGENT_A2A_TOKEN": "from-env"},
            env_names=("UAGENT_A2A_TOKEN",),
        )

    def replace(text: str, mtime: int) -> None:
        path.write_text(text, encoding="utf-8")
        os.utime(path, (mtime, mtime))

    assert resolve() == "from-env"
    replace(broken, 1_000)
    assert resolve() is None
    # Restoring the file is enough; no restart is needed.
    replace("{}\n", 2_000)
    assert resolve() == "from-env"
