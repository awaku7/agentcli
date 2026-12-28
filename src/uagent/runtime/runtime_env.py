from __future__ import annotations

import io
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

from uag_envsec import decrypt_text, ensure_key_file

from ..env_validate import format_missing_env_message, validate_startup_env
from ..envsec_util import encrypt_env_document
from ..i18n import _
from .runtime_workdir import get_startup_workdir

# Runtime-only flags that the live environment must not contribute to
# .env.sec: they are never diffed and never newly written. A value already
# stored in .env.sec is still honoured at load and preserved across sync
# rewrites (see the include_runtime_only call sites below).
# UAGENT_SESSION_SECRET is minted fresh on every
# launch, so counting it in the sync comparison would re-ask forever. The
# launch-mode flags are set from command-line arguments for one run; if one
# were saved, later launches without the flag would silently adopt it from
# .env.sec.
_RUNTIME_ONLY_UAGENT_KEYS = {
    "UAGENT_A2A_HOST",
    "UAGENT_A2A_PORT",
    "UAGENT_COMPUTER_USE",
    "UAGENT_EMBEDDED",
    "UAGENT_GUI_MODE",
    "UAGENT_INJECT_MODE",
    "UAGENT_KEYRING_TIMEOUT",
    "UAGENT_NON_INTERACTIVE",
    "UAGENT_SESSION_SECRET",
    "UAGENT_SESSION_STORE",
    "UAGENT_SESSION_STORE_PATH",
}


def _format_env_value(value: str) -> str:
    if value == "":
        return '""'
    if "\n" in value or "\r" in value:
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
        )
        return f'"{escaped}"'
    if re.fullmatch(r"[A-Za-z0-9_./:@%+=,-]+", value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _unescape_env_value(value: str) -> str:
    if len(value) >= 2 and value[0] == "'" and value[-1] == "'":
        # Single-quoted values are literal under dotenv semantics (which
        # is how startup loads the file); keep the content as-is so a
        # hand-written quoted value round-trips unchanged.
        return value[1:-1]
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        inner = value[1:-1]
        out: list[str] = []
        i = 0
        while i < len(inner):
            ch = inner[i]
            if ch == "\\" and i + 1 < len(inner):
                nxt = inner[i + 1]
                if nxt == "n":
                    out.append("\n")
                elif nxt == "r":
                    out.append("\r")
                elif nxt == '"':
                    out.append('"')
                elif nxt == "\\":
                    out.append("\\")
                else:
                    out.append(nxt)
                i += 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)
    return value


def _parse_uagent_env_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not key.startswith("UAGENT_"):
            continue
        values[key] = _unescape_env_value(raw_value.strip())
    return values


def _update_env_document(
    document: str, values: Mapping[str, str], *, replace: bool = False
) -> str:
    """Put ``UAGENT_*`` values into a dotenv document, keeping its other lines.

    ``.env.sec`` may also hold other secrets and comments, which startup
    loads or the user wrote; rewriting it must not drop them. With
    ``replace``, ``UAGENT_*`` lines that are not in ``values`` are removed.
    """
    # The parser startup uses, so both agree on what is an entry: a quoted
    # name or a value over several lines must not leave an old secret behind.
    from dotenv.parser import parse_stream

    left = dict(values)
    parts: list[str] = []
    for item in parse_stream(io.StringIO(document)):
        text, name = item.original.string, item.key
        if name is None or not name.startswith("UAGENT_"):
            parts.append(text)
            continue
        # Blank lines before an entry belong to its text.
        blank = text[: len(text) - len(text.lstrip())]
        if name in left:
            parts.append(f"{blank}{name}={_format_env_value(left.pop(name))}\n")
        elif name in values or replace:
            parts.append(blank)  # repeated, or not wanted any more
        else:
            parts.append(text)
    kept = "".join(parts).rstrip()
    lines = [kept] if kept else []
    lines += [f"{name}={_format_env_value(left[name])}" for name in sorted(left)]
    return "\n".join(lines) + "\n" if lines else ""


def _build_uagent_env_text(
    env: Mapping[str, str] | None = None,
    prefix: str = "UAGENT_",
    *,
    include_runtime_only: bool = False,
) -> str:
    source = os.environ if env is None else env
    keys = sorted(
        k
        for k in source
        if k.startswith(prefix)
        and (include_runtime_only or k not in _RUNTIME_ONLY_UAGENT_KEYS)
    )
    if not keys:
        return ""
    lines = [f"{key}={_format_env_value(source.get(key, ''))}" for key in keys]
    return "\n".join(lines).rstrip() + "\n"


def describe_error(exc: BaseException) -> str:
    """Format an exception for a warning line, always naming its type.

    Some exceptions (notably cryptography's InvalidTag) have an empty
    message; printing the exception alone would leave the reason blank.
    """
    message = str(exc)
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def _write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    try:
        tmp_path.write_text(content, encoding="utf-8", newline="\n")
        tmp_path.replace(path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


class EnvsecUnreadableError(RuntimeError):
    """``.env.sec`` exists but cannot be read, so it must not be rewritten."""


# Files whose settings the last load could not read, with the reason. The
# process runs without them, so writing its values back would delete them.
_unreadable_envsec: dict[str, str] = {}


def _envsec_id(sec_path: Path) -> str:
    return os.path.normcase(os.path.realpath(sec_path))


def note_envsec_readable(sec_path: Path) -> None:
    _unreadable_envsec.pop(_envsec_id(sec_path), None)


def warn_envsec_unreadable(sec_path: Path, exc: BaseException) -> None:
    """Say once what an unreadable ``.env.sec`` means and what to do."""
    _unreadable_envsec[_envsec_id(sec_path)] = describe_error(exc)
    if isinstance(exc, TimeoutError):
        advice = _(
            "[WARN] Start again. If this keeps happening, set "
            "UAGENT_KEYRING_TIMEOUT to a longer time in seconds before starting."
        )
    else:
        advice = _(
            "[WARN] It may have been encrypted with another key. Restore that "
            "key, or rename .env.sec to start a new one."
        )
    for line in (
        _("[WARN] Failed to decrypt .env.sec: %(err)s", err=describe_error(exc)),
        _("[WARN] The settings in .env.sec are not in use. The file was not changed."),
        advice,
    ):
        print(line, file=sys.stderr)


def _read_envsec_plaintext(sec_path: Path) -> str:
    raw = sec_path.read_text(encoding="utf-8")
    body = raw.strip()
    if not body:
        return ""
    local_key = Path.cwd() / ".uagent.key"
    kp = str(local_key) if local_key.exists() else None
    if body.startswith("# uag-envsec:values-only:") and raw.endswith(("\n", "\r")):
        # decrypt_env_values restores line endings from its input, so pass
        # back the final line ending that strip() removed.
        body += "\n"
    return decrypt_text(body, key_path=kp)


def _snapshot_uagent_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    source = os.environ if env is None else env
    return {
        key: value
        for key, value in source.items()
        if key.startswith("UAGENT_") and key not in _RUNTIME_ONLY_UAGENT_KEYS
    }


def _restore_uagent_env_snapshot(snapshot: Mapping[str, str] | None) -> None:
    if snapshot is None:
        return
    current_keys = [key for key in os.environ if key.startswith("UAGENT_")]
    for key in current_keys:
        if key in snapshot:
            os.environ[key] = snapshot[key]
        else:
            os.environ.pop(key, None)


def save_uagent_envsec(*, env: Mapping[str, str] | None = None) -> Path:
    sec_path = Path(get_startup_workdir()) / ".env.sec"
    snapshot = _snapshot_uagent_env(env)
    ensure_key_file()
    # The save replaces the file with the current values, but runtime-only
    # keys already stored in the file (e.g. a persisted session-store
    # choice) must survive: the live environment cannot contribute them,
    # so without this they would silently vanish on every save.
    merged = dict(snapshot)
    document = ""
    if sec_path.exists():
        reason = _unreadable_envsec.get(_envsec_id(sec_path))
        if not reason:
            try:
                document = _read_envsec_plaintext(sec_path)
            except Exception as exc:
                reason = describe_error(exc)
        if reason:
            raise EnvsecUnreadableError(
                _(
                    ".env.sec was not saved, because the current one cannot be "
                    "read: %(err)s",
                    err=reason,
                )
            )
        for key, value in _parse_uagent_env_text(document).items():
            if key in _RUNTIME_ONLY_UAGENT_KEYS and key not in merged:
                merged[key] = value
    plaintext = _update_env_document(document, merged, replace=True)
    _write_text_atomic(sec_path, encrypt_env_document(plaintext))
    return sec_path


def _maybe_offer_envsec_sync(
    *,
    env_snapshot: Mapping[str, str] | None = None,
) -> bool:
    sec_path = Path(get_startup_workdir()) / ".env.sec"
    snapshot = _snapshot_uagent_env(env_snapshot)

    if not snapshot and not sec_path.exists():
        return False

    sec_plain = ""
    if sec_path.exists():
        # A file that cannot be read is never rewritten: that would delete
        # the settings that only it has.
        if _envsec_id(sec_path) in _unreadable_envsec:
            return False  # the load has already said so
        try:
            sec_plain = _read_envsec_plaintext(sec_path)
        except Exception as e:
            warn_envsec_unreadable(sec_path, e)
            return False

    sec_values = _parse_uagent_env_text(sec_plain) if sec_plain.strip() else {}

    if sec_path.exists():
        diff_keys = [
            key
            for key, startup_value in snapshot.items()
            if sec_values.get(key) != startup_value
        ]
        if not diff_keys:
            return False

        # No prompt on any surface: the current values win, exactly as
        # answering "y" did when the CLI used to ask.
        try:
            ensure_key_file()
            # The snapshot side is already filtered; everything else the
            # file carries (runtime-only keys, other secrets) stays.
            plaintext = _update_env_document(sec_plain, snapshot)
            _write_text_atomic(sec_path, encrypt_env_document(plaintext))
            # sys.stderr, not sys.__stderr__: the CLI's startup output
            # capture wraps sys.stderr, and only what passes through it
            # is seeded into the console view — a __stderr__ write here
            # would leave the sync invisible in the view.
            print(
                _("Updated .env.sec: %(path)s", path=sec_path),
                file=sys.stderr,
            )
            return True
        except Exception as e:
            print(
                _(
                    "[WARN] Failed to update .env.sec: %(err)s",
                    err=describe_error(e),
                ),
                file=sys.stderr,
            )
            return False

    # .env.sec is missing: create it from the current values, again
    # without asking (the old CLI prompt's "y").
    try:
        ensure_key_file()
        plaintext = _build_uagent_env_text(snapshot)
        _write_text_atomic(sec_path, encrypt_env_document(plaintext))
        print(
            _("Created .env.sec: %(path)s", path=sec_path),
            file=sys.stderr,
        )
        return True
    except Exception as e:
        print(
            _("[WARN] Failed to create .env.sec: %(err)s", err=e),
            file=sys.stderr,
        )
        return False


def exit_if_policy_file_missing() -> None:
    """Stop startup when ``UAGENT_POLICY_FILE`` names a file that is absent."""
    configured = (os.environ.get("UAGENT_POLICY_FILE") or "").strip()
    if not configured or Path(configured).expanduser().exists():
        return
    sys.__stderr__.write(
        _(
            "[FATAL] The policy file set in UAGENT_POLICY_FILE does not exist: "
            "%(path)s",
            path=configured,
        )
        + "\n"
        + _(
            "Restore the file, or create it with the content {} to run without "
            "rules. Unset UAGENT_POLICY_FILE to use the default location."
        )
        + "\n"
    )
    try:
        sys.__stderr__.flush()
    except Exception:
        pass
    sys.exit(2)


def validate_or_exit_startup_env(*, context: str) -> None:
    exit_if_policy_file_missing()
    provider, missing, warnings = validate_startup_env()
    if missing:
        msg = format_missing_env_message(
            missing=missing, warnings=warnings, context=context
        )
        sys.__stderr__.write(msg)
        try:
            sys.__stderr__.flush()
        except Exception:
            pass
        sys.exit(2)
    if warnings:
        for w in warnings:
            print(f"[WARN] {w}", file=sys.stderr)

    try:
        from .runtime_init import get_startup_uagent_env_snapshot

        _maybe_offer_envsec_sync(
            env_snapshot=get_startup_uagent_env_snapshot(),
        )
    except Exception as e:
        print(
            _("[WARN] Failed to check .env.sec synchronization: %(err)s", err=e),
            file=sys.__stderr__,
        )
    return
