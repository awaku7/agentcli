from __future__ import annotations

import io
import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ..i18n import _

from .runtime_banner import build_startup_banner
from .runtime_env import (
    describe_error,
    note_envsec_readable,
    exit_if_policy_file_missing,
    validate_or_exit_startup_env,
    warn_envsec_unreadable,
)
from .runtime_memory import append_long_memory_system_messages
from .runtime_workdir import WorkdirDecision, apply_workdir, decide_workdir

import secrets


def ensure_session_secret() -> str:
    """Ensure UAGENT_SESSION_SECRET is initialized for DRM / VFS handshake across CLI/GUI/WEB/A2A."""
    secret = os.environ.get("UAGENT_SESSION_SECRET")
    if not secret:
        secret = secrets.token_hex(32)
        os.environ["UAGENT_SESSION_SECRET"] = secret
    return secret


# Initialize session secret on runtime import
ensure_session_secret()


_STARTUP_UAGENT_ENV_SNAPSHOT: dict[str, str] | None = None
# Keep PATH from process launch before dotenv loading. MXC may use a Node
# executable found there, but must never let the selected project's dotenv
# files choose host code to execute.
_STARTUP_PATH_SNAPSHOT = os.environ.get("PATH", "")


def capture_startup_uagent_env_snapshot(*, force: bool = False) -> dict[str, str]:
    """Capture UAGENT_* values that existed before dotenv files are loaded."""

    global _STARTUP_UAGENT_ENV_SNAPSHOT
    if force or _STARTUP_UAGENT_ENV_SNAPSHOT is None:
        _STARTUP_UAGENT_ENV_SNAPSHOT = {
            key: value for key, value in os.environ.items() if key.startswith("UAGENT_")
        }
    return dict(_STARTUP_UAGENT_ENV_SNAPSHOT)


def get_startup_uagent_env_snapshot() -> dict[str, str] | None:
    if _STARTUP_UAGENT_ENV_SNAPSHOT is None:
        return None
    return dict(_STARTUP_UAGENT_ENV_SNAPSHOT)


def get_startup_path_snapshot() -> str:
    """Return PATH as it existed before any project dotenv files were loaded."""

    return _STARTUP_PATH_SNAPSHOT


# Seconds before the user is told what startup is waiting for.
_KEYRING_NOTICE_AFTER = 3.0


@contextmanager
def _say_when_waiting_for_keyring() -> Iterator[None]:
    """Explain a startup that stands still because the OS keyring is slow."""
    # Translated here: the timer's thread has no language of its own.
    text = _("[INFO] Waiting for the OS keyring to answer...")
    timer = threading.Timer(
        _KEYRING_NOTICE_AFTER, lambda: print(text, file=sys.stderr, flush=True)
    )
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def load_dotenv_custom() -> None:
    """Load .env and .env.sec from CWD using startup precedence rules.

    Effective priority for UAGENT_* keys:
    1. pre-existing process environment captured before dotenv loading
    2. .env.sec
    3. .env
    4. application defaults

    UAGENT_* keys are recomputed on each reload to avoid stale values from a
    previous .env/.env.sec load masking file changes made by setup or users.
    """

    # A cold OS keyring can take tens of seconds, and without it the settings
    # in .env.sec are missing. An explicit user override from the process
    # environment is preserved.
    if not os.environ.get("UAGENT_KEYRING_TIMEOUT", "").strip():
        os.environ["UAGENT_KEYRING_TIMEOUT"] = "60"

    try:
        from uag_envsec import migrate_key_file_to_keyring

        with _say_when_waiting_for_keyring():
            migrated = migrate_key_file_to_keyring()
        if migrated:
            print(
                _("[INFO] Migrated envsec key to OS keyring; legacy key file removed."),
                file=sys.stderr,
            )
    except Exception as e:
        # Key migration is best effort and must not block startup.
        print(
            _(
                "[WARN] Failed to migrate envsec key to OS keyring: %(err)s",
                err=describe_error(e),
            ),
            file=sys.stderr,
        )

    try:
        from dotenv import dotenv_values, load_dotenv
    except ImportError:
        # python-dotenv is not installed.
        return

    cwd = Path.cwd()
    startup_snapshot = capture_startup_uagent_env_snapshot()

    env_values: dict[str, str | None] = {}
    env_path = cwd / ".env"
    if env_path.exists():
        # Keep historical behavior for non-UAGENT keys. UAGENT_* keys are
        # normalized below according to the startup precedence rules.
        load_dotenv(env_path, override=False)
        env_values = dict(dotenv_values(env_path))

    sec_values: dict[str, str | None] = {}
    sec_path = cwd / ".env.sec"
    if sec_path.exists():
        try:
            # Local import to avoid dependency issues if not used.
            from uag_envsec import decrypt_text

            body = sec_path.read_text(encoding="utf-8").strip()
            if body:
                with _say_when_waiting_for_keyring():
                    dec = decrypt_text(body)
                sec_values = dict(dotenv_values(stream=io.StringIO(dec)))
            note_envsec_readable(sec_path)
        except Exception as e:
            # Always report decryption errors to stderr if it exists but fails.
            warn_envsec_unreadable(sec_path, e)

    def _value(value: str | None) -> str:
        return "" if value is None else str(value)

    # Remove UAGENT_* values that came from previous dotenv loads. True
    # pre-existing process values are restored at the end and remain highest
    # priority.
    for key in [k for k in os.environ if k.startswith("UAGENT_")]:
        if key not in startup_snapshot:
            os.environ.pop(key, None)

    for values in (env_values, sec_values):
        for key, value in values.items():
            if not key:
                continue
            if key.startswith("UAGENT_"):
                if key not in startup_snapshot:
                    os.environ[key] = _value(value)
            elif values is sec_values:
                # Match the previous .env.sec behavior for non-UAGENT secrets.
                os.environ[key] = _value(value)

    # Pre-existing UAGENT_* env vars are explicit per-run overrides.
    os.environ.update(startup_snapshot)


def reload_dotenv_custom() -> None:
    """Reload dotenv files, resolve settings, then initialize observability."""

    load_dotenv_custom()
    from ..decision import configure_decision_settings

    configure_decision_settings()
    from .observability.bootstrap import initialize_observability
    from .observability.settings import refresh_observability_settings

    settings = refresh_observability_settings()
    initialize_observability(settings)


__all__ = [
    "WorkdirDecision",
    "apply_workdir",
    "decide_workdir",
    "build_startup_banner",
    "exit_if_policy_file_missing",
    "validate_or_exit_startup_env",
    "append_long_memory_system_messages",
    "capture_startup_uagent_env_snapshot",
    "get_startup_path_snapshot",
    "get_startup_uagent_env_snapshot",
    "load_dotenv_custom",
    "reload_dotenv_custom",
]
