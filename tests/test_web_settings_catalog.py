"""Tests for the Web settings catalog (all UAGENT_* settings).

The settings tab used to expose only the live mode controls and the
tools toggle. The catalog section is driven by two endpoints:

- ``GET /api/settings/catalog`` returns every known ``UAGENT_*``
  setting with metadata derived from the code (kind, group, default);
  secret values are never included, only whether a secret is set.
- ``POST /api/settings/catalog`` validates one value against the
  catalog and stores it through the CLI ``:env set`` / ``:env save``
  path (process environment + ``save_uagent_envsec``).

These checks pin the derivation rules, the validation, the secret
masking, and the auth/admin gating (mirroring /api/tools-enabled).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from uagent.providers.provider_caps import ALL_PROVIDERS
from uagent.runtime import runtime_env
from uagent.runtime.identity_context import IdentityContext
from uagent.web_impl import routes_api
from uagent.web_impl.app import app
from uagent.web_impl.settings_catalog import (
    _DEFAULT_RE,
    _TYPED_HELPER_RE,
    SettingValidationError,
    apply_setting,
    build_catalog,
)

ROOT = Path(__file__).resolve().parents[1]
SECRET_SENTINEL = "sk-test-sentinel-value"


@pytest.fixture(autouse=True)
def _stub_envsec_save(monkeypatch):
    """Never write a real .env.sec from tests; record the calls."""
    calls: list[bool] = []
    monkeypatch.setattr(
        runtime_env,
        "save_uagent_envsec",
        lambda: calls.append(True) or Path(".env.sec"),
    )
    return calls


# --- catalog derivation -------------------------------------------------


def test_catalog_covers_the_known_settings() -> None:
    catalog = build_catalog({})
    names = {entry["name"] for entry in catalog}

    assert len(catalog) > 600
    assert "UAGENT_PROVIDER" in names
    assert "UAGENT_DEPNAME" in names
    for entry in catalog:
        assert entry["restart_required"] is True
        assert entry["group"]


def test_provider_is_an_enum_with_the_canonical_choices() -> None:
    catalog = build_catalog({})
    provider = next(e for e in catalog if e["name"] == "UAGENT_PROVIDER")

    assert provider["kind"] == "enum"
    assert provider["choices"] == sorted(ALL_PROVIDERS)


def test_catalog_detects_typed_kinds() -> None:
    catalog = build_catalog({"UAGENT_429_MAX_RETRIES": "20"})
    kinds = {entry["kind"] for entry in catalog}

    assert "bool" in kinds
    assert "secret" in kinds
    retries = next(e for e in catalog if e["name"] == "UAGENT_429_MAX_RETRIES")
    assert retries["kind"] == "number"
    assert retries["value"] == "20"


def test_catalog_default_parses_underscore_numeric_literals() -> None:
    # runtime/context_policy.py reads the setting with
    # _env_int("UAGENT_CONTEXT_BUDGET_CHARS", 100_000, 1); the catalog
    # must report the complete default, not the "100" prefix before
    # the first digit separator.
    catalog = build_catalog({})
    entry = next(e for e in catalog if e["name"] == "UAGENT_CONTEXT_BUDGET_CHARS")

    assert entry["kind"] == "number"
    assert entry["integer"] is True
    assert entry["default"] == "100000"


def test_numeric_literal_patterns_capture_complete_literals() -> None:
    # Both default-deriving patterns share the numeric-literal rule:
    # digit separators in the integer and fractional parts (and an
    # exponent) are part of the literal, not terminators.
    match = _DEFAULT_RE.search('env_get("UAGENT_X_TEST", 1_000_000)')
    assert match is not None
    assert match.group(3) == "1_000_000"
    match = _DEFAULT_RE.search('env_get("UAGENT_X_TEST", 1_000.5)')
    assert match is not None
    assert match.group(3) == "1_000.5"
    match = _TYPED_HELPER_RE.search('_env_int("UAGENT_X_TEST", 100_000, 1)')
    assert match is not None
    assert match.group(3) == "100_000"
    match = _TYPED_HELPER_RE.search('_env_float("UAGENT_X_TEST", 1_000.25)')
    assert match is not None
    assert match.group(3) == "1_000.25"


def test_secret_values_are_never_in_the_catalog(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_OPENAI_API_KEY", SECRET_SENTINEL)

    catalog = build_catalog()
    entry = next(e for e in catalog if e["name"] == "UAGENT_OPENAI_API_KEY")

    assert entry["kind"] == "secret"
    assert entry["secret"] is True
    assert entry["is_set"] is True
    assert "value" not in entry
    assert SECRET_SENTINEL not in repr(catalog)


def test_auth_key_and_access_key_values_are_never_in_the_catalog(
    monkeypatch,
) -> None:
    # UAGENT_DEEPL_AUTH_KEY is the credential passed to deepl.Translator
    # and UAGENT_AWS_ACCESS_KEY_ID is the AWS credential id; neither
    # matches the original API_KEY-style pattern, so both regressed
    # through the secret classification once.
    monkeypatch.setenv("UAGENT_DEEPL_AUTH_KEY", SECRET_SENTINEL)
    monkeypatch.setenv("UAGENT_AWS_ACCESS_KEY_ID", SECRET_SENTINEL)

    catalog = build_catalog()
    for name in ("UAGENT_DEEPL_AUTH_KEY", "UAGENT_AWS_ACCESS_KEY_ID"):
        entry = next(e for e in catalog if e["name"] == name)
        assert entry["kind"] == "secret"
        assert entry["secret"] is True
        assert entry["is_set"] is True
        assert "value" not in entry
    assert SECRET_SENTINEL not in repr(catalog)


def test_token_identities_value_is_never_in_the_catalog(monkeypatch) -> None:
    # UAGENT_TOKEN_IDENTITIES holds token digests, subjects and names;
    # the _TOKEN$ alternative misses it because the name does not end
    # in _TOKEN, so it regressed through the secret classification.
    monkeypatch.setenv("UAGENT_TOKEN_IDENTITIES", SECRET_SENTINEL)

    catalog = build_catalog()
    entry = next(e for e in catalog if e["name"] == "UAGENT_TOKEN_IDENTITIES")

    assert entry["kind"] == "secret"
    assert entry["secret"] is True
    assert entry["is_set"] is True
    assert "value" not in entry
    assert SECRET_SENTINEL not in repr(catalog)

    # The neighbouring non-secret settings stay readable: the fix must
    # not hide the *_TOKENS budget settings or the token namespace.
    for name in ("UAGENT_MAX_TOKENS", "UAGENT_TOKEN_NAMESPACE"):
        other = next(e for e in catalog if e["name"] == name)
        assert other["kind"] != "secret"
        assert "value" in other


def test_runtime_only_keys_are_flagged() -> None:
    catalog = build_catalog({})

    flagged = {e["name"] for e in catalog if e["runtime_only"]}
    assert "UAGENT_SESSION_SECRET" in flagged
    assert len(flagged) == 11


# --- apply / validation ---------------------------------------------------


def test_apply_setting_stores_and_persists(monkeypatch, _stub_envsec_save) -> None:
    monkeypatch.delenv("UAGENT_DEPNAME", raising=False)

    entry = apply_setting("UAGENT_DEPNAME", "gpt-example")

    assert os.environ["UAGENT_DEPNAME"] == "gpt-example"
    assert entry["value"] == "gpt-example"
    assert entry["is_set"] is True
    assert _stub_envsec_save == [True]


def test_apply_setting_unsets_with_null(monkeypatch, _stub_envsec_save) -> None:
    monkeypatch.setenv("UAGENT_DEPNAME", "gpt-example")

    entry = apply_setting("UAGENT_DEPNAME", None)

    assert "UAGENT_DEPNAME" not in os.environ
    assert entry["is_set"] is False


def test_apply_setting_rejects_unknown_and_runtime_only(
    monkeypatch, _stub_envsec_save
) -> None:
    with pytest.raises(SettingValidationError):
        apply_setting("UAGENT_NO_SUCH_SETTING_XYZ", "x")
    with pytest.raises(SettingValidationError):
        apply_setting("UAGENT_SESSION_SECRET", "x")
    with pytest.raises(SettingValidationError):
        apply_setting("HOME", "x")
    assert _stub_envsec_save == []


def test_apply_setting_validates_number_and_enum(
    monkeypatch, _stub_envsec_save
) -> None:
    with pytest.raises(SettingValidationError):
        apply_setting("UAGENT_429_MAX_RETRIES", "not-a-number")
    with pytest.raises(SettingValidationError):
        apply_setting("UAGENT_PROVIDER", "not-a-provider")

    assert apply_setting("UAGENT_429_MAX_RETRIES", "25")["value"] == "25"
    assert apply_setting("UAGENT_PROVIDER", "openai")["value"] == "openai"


def test_integer_settings_reject_non_integer_values(
    monkeypatch, _stub_envsec_save
) -> None:
    # UAGENT_429_MAX_RETRIES is read with int(env_get(...)); spellings
    # int() cannot parse must be refused instead of persisted.
    catalog = build_catalog({})
    retries = next(e for e in catalog if e["name"] == "UAGENT_429_MAX_RETRIES")
    assert retries["kind"] == "number"
    assert retries["integer"] is True
    timeout = next(e for e in catalog if e["name"] == "UAGENT_LLM_TIMEOUT_READ_SEC")
    assert timeout["kind"] == "number"
    assert timeout["integer"] is False

    for bad in ("1.5", "1e3", "2.0"):
        with pytest.raises(SettingValidationError):
            apply_setting("UAGENT_429_MAX_RETRIES", bad)
    assert apply_setting("UAGENT_429_MAX_RETRIES", "25")["value"] == "25"
    # A float-parsed setting still accepts fractional values.
    assert apply_setting("UAGENT_LLM_TIMEOUT_READ_SEC", "1.5")["value"] == "1.5"


def test_apply_setting_restores_env_when_save_fails(monkeypatch) -> None:
    def _failing_save():
        raise RuntimeError("read-only directory")

    monkeypatch.setattr(runtime_env, "save_uagent_envsec", _failing_save)
    monkeypatch.setenv("UAGENT_DEPNAME", "before")
    monkeypatch.delenv("UAGENT_MODEL", raising=False)

    with pytest.raises(RuntimeError):
        apply_setting("UAGENT_DEPNAME", "after")
    assert os.environ["UAGENT_DEPNAME"] == "before"

    with pytest.raises(RuntimeError):
        apply_setting("UAGENT_DEPNAME", None)
    assert os.environ["UAGENT_DEPNAME"] == "before"

    with pytest.raises(RuntimeError):
        apply_setting("UAGENT_MODEL", "gpt-example")
    assert "UAGENT_MODEL" not in os.environ


def test_apply_setting_serializes_concurrent_calls(monkeypatch) -> None:
    # The A2A settings endpoints dispatch apply_setting to worker
    # threads, so overlapping mutations must not run at once: the
    # shared save reuses one .tmp path and the rollback rewrites
    # os.environ, so concurrent saves corrupt each other. The stub
    # save records how many calls were active at the same time.
    import threading
    import time

    active = 0
    max_active = 0
    counter_lock = threading.Lock()
    completed: list[bool] = []

    def _slow_save():
        nonlocal active, max_active
        with counter_lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)
        with counter_lock:
            active -= 1
        completed.append(True)
        return Path(".env.sec")

    monkeypatch.setattr(runtime_env, "save_uagent_envsec", _slow_save)
    monkeypatch.delenv("UAGENT_DEPNAME", raising=False)
    monkeypatch.delenv("UAGENT_MODEL", raising=False)

    threads = [
        threading.Thread(target=apply_setting, args=("UAGENT_DEPNAME", "a")),
        threading.Thread(target=apply_setting, args=("UAGENT_MODEL", "b")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert max_active == 1
    assert completed == [True, True]
    assert os.environ["UAGENT_DEPNAME"] == "a"
    assert os.environ["UAGENT_MODEL"] == "b"


def test_catalog_build_does_not_overlap_a_mutation(monkeypatch) -> None:
    # A catalog build iterates os.environ; running it concurrently
    # with a mutation (the A2A GET and POST both use worker threads)
    # can fail with a mutating-dict error or report a torn state, so
    # builds are serialized with mutations through the same lock.
    import threading
    import time

    save_started = threading.Event()
    release_save = threading.Event()

    def _blocking_save():
        save_started.set()
        release_save.wait(timeout=5)
        return Path(".env.sec")

    monkeypatch.setattr(runtime_env, "save_uagent_envsec", _blocking_save)
    monkeypatch.delenv("UAGENT_DEPNAME", raising=False)

    mutation = threading.Thread(
        target=apply_setting, args=("UAGENT_DEPNAME", "gpt-example")
    )
    mutation.start()
    assert save_started.wait(timeout=5)

    built: list[list] = []
    build = threading.Thread(target=lambda: built.append(build_catalog()))
    build.start()
    # The build cannot finish while the mutation holds the lock.
    time.sleep(0.1)
    assert built == []
    release_save.set()
    mutation.join(timeout=5)
    build.join(timeout=5)
    assert len(built) == 1
    entry = next(e for e in built[0] if e["name"] == "UAGENT_DEPNAME")
    assert entry["value"] == "gpt-example"


def test_apply_setting_bool_keeps_the_existing_spelling(
    monkeypatch, _stub_envsec_save
) -> None:
    monkeypatch.setenv("UAGENT_ENABLE_PROFILING", "1")

    entry = apply_setting("UAGENT_ENABLE_PROFILING", False)

    assert os.environ["UAGENT_ENABLE_PROFILING"] == "0"
    assert entry["value"] == "0"


def test_apply_secret_is_write_only(monkeypatch, _stub_envsec_save) -> None:
    entry = apply_setting("UAGENT_OPENAI_API_KEY", SECRET_SENTINEL)

    assert os.environ["UAGENT_OPENAI_API_KEY"] == SECRET_SENTINEL
    assert entry["is_set"] is True
    assert "value" not in entry
    assert SECRET_SENTINEL not in repr(entry)


# --- HTTP endpoints -------------------------------------------------------


class _Resolver:
    def __init__(self, principal: str, *, authenticated: bool = True) -> None:
        self.principal = principal
        self.authenticated = authenticated

    def resolve(self, request):
        del request
        return IdentityContext(self.principal, self.authenticated, "oidc")


@pytest.fixture()
def _client(monkeypatch):
    resolver = _Resolver("alice")
    monkeypatch.setattr(routes_api, "create_identity_resolver", lambda: resolver)
    monkeypatch.setenv("UAGENT_ADMIN_PRINCIPALS", "admin")
    return TestClient(app), resolver


def test_catalog_endpoint_requires_auth(_client) -> None:
    client, resolver = _client
    resolver.authenticated = False

    assert client.get("/api/settings/catalog").status_code == 401
    assert (
        client.post(
            "/api/settings/catalog",
            json={"name": "UAGENT_DEPNAME", "value": "x"},
        ).status_code
        == 401
    )


def test_catalog_endpoint_shape_and_secret_masking(_client, monkeypatch) -> None:
    client, _resolver = _client
    monkeypatch.setenv("UAGENT_OPENAI_API_KEY", SECRET_SENTINEL)

    response = client.get("/api/settings/catalog")

    assert response.status_code == 200
    assert SECRET_SENTINEL not in response.text
    payload = response.json()
    assert payload["ok"] is True
    assert len(payload["settings"]) > 600
    entry = next(e for e in payload["settings"] if e["name"] == "UAGENT_OPENAI_API_KEY")
    assert entry["is_set"] is True
    assert "value" not in entry


def test_set_endpoint_requires_admin_and_validates(
    _client, monkeypatch, _stub_envsec_save
) -> None:
    client, resolver = _client
    monkeypatch.delenv("UAGENT_DEPNAME", raising=False)

    # Authenticated but not an administrator: writes are refused.
    assert (
        client.post(
            "/api/settings/catalog",
            json={"name": "UAGENT_DEPNAME", "value": "gpt-example"},
        ).status_code
        == 403
    )
    assert "UAGENT_DEPNAME" not in os.environ

    resolver.principal = "admin"
    response = client.post(
        "/api/settings/catalog",
        json={"name": "UAGENT_DEPNAME", "value": "gpt-example"},
    )
    assert response.status_code == 200
    assert response.json()["setting"]["value"] == "gpt-example"
    assert os.environ["UAGENT_DEPNAME"] == "gpt-example"

    # Validation failures surface as a 400 with the server's message.
    response = client.post(
        "/api/settings/catalog",
        json={"name": "UAGENT_PROVIDER", "value": "not-a-provider"},
    )
    assert response.status_code == 400
    assert "error" in response.json()
    response = client.post(
        "/api/settings/catalog",
        json={"name": "UAGENT_SESSION_SECRET", "value": "x"},
    )
    assert response.status_code == 400


# --- frontend wiring ------------------------------------------------------


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_stores_expose_checked_catalog_helpers() -> None:
    source = _read("frontend/src/lib/stores.svelte.js")

    assert "export async function fetchSettingsCatalog()" in source
    assert "export async function setSetting(name, value)" in source
    assert "fetch('/api/settings/catalog'" in source
    assert "fetch('/api/settings/catalog')" in source


def test_settings_tab_renders_the_catalog_section() -> None:
    source = _read("frontend/src/lib/components/UnifiedPanel.svelte")

    assert "fetchSettingsCatalog" in source
    assert "setSetting" in source
    assert "t('allSettings')" in source
    assert "t('searchSettings')" in source
    assert "t('settingsRestartNote')" in source
    assert "t('runtimeOnly')" in source
    assert "t('noSettingsFound')" in source
    # A refused edit is surfaced and the catalog is reloaded (snap back).
    assert "catalogError = result.error;" in source
    assert "loadCatalog();" in source


def test_snap_back_refresh_preserves_the_write_error() -> None:
    source = _read("frontend/src/lib/components/UnifiedPanel.svelte")

    # The refresh after a refused edit keeps the error that explains
    # the refusal; a plain reload is what clears it.
    assert "loadCatalog({ preserveError: true });" in source
    assert "const preserveError = opts?.preserveError === true;" in source
    assert "if (!preserveError) catalogError = '';" in source
    # Integer settings get a step=1 editor.
    assert "step={entry.integer ? '1' : 'any'}" in source


def test_refused_edits_drop_the_draft_so_inputs_snap_back() -> None:
    source = _read("frontend/src/lib/components/UnifiedPanel.svelte")

    # Text, number and enum editors render the in-progress draft when
    # one exists, so a refused edit can be rolled back by dropping it:
    # Svelte caches the last rendered input value, and a catalog refresh
    # alone would leave the refused text on screen.
    assert "let catalogDrafts = $state({});" in source
    assert "function dropCatalogDraft(entry)" in source
    assert "value={catalogDrafts[entry.name] ?? entry.value ?? ''}" in source
    # The draft is dropped on a successful write and on a refusal alike.
    assert source.count("dropCatalogDraft(entry);") >= 2


def test_built_bundle_carries_the_catalog_endpoint() -> None:
    bundle = _read("src/uagent/static/assets/index.js")

    assert "/api/settings/catalog" in bundle
