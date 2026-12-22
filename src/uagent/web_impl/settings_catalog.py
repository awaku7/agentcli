"""Settings catalog for the Web UI, derived from the code itself.

agentcli has no stored settings registry: every ``UAGENT_*`` setting is
an environment variable read at a call site. The sibling uag-settings
app renders a catalog it generates by scanning this source tree; the
Web UI cannot read that app's data file, so this module derives the
same class of metadata at runtime from the same sources of truth:

- names: :func:`uagent.uagent_env_keys.get_known_uagent_env_keys`
  (the source scan behind the CLI ``:env`` command), unioned with the
  keys actually present in the process environment;
- defaults and value kinds: literal defaults and the typed helpers
  (``_env_bool`` / ``_env_int`` / ``_env_float``) found at call sites;
- choices for ``UAGENT_PROVIDER``: ``providers.provider_caps``
  ``ALL_PROVIDERS``, the list startup validation checks against;
- runtime-only keys: ``runtime.runtime_env``'s set of launch flags
  that must never be newly written to ``.env.sec``;
- secret keys: the ``SECRET_RE`` convention the uag-settings UI uses,
  extended with ``AUTH_KEY`` / ``ACCESS_KEY`` so existing credentials
  in that naming shape are covered too, and with ``TOKEN_IDENTITIES``
  for the token-identity registry. A secret value is never
  returned to the browser; the catalog only reports whether one is
  set, and writes are write-only.

Writes go through the CLI ``:env set`` + ``:env save`` path: update
``os.environ`` and persist with ``save_uagent_envsec()``. Environment
settings are consumed at startup, so a saved change takes effect on
the next start; entries are marked ``restart_required`` accordingly.
"""

from __future__ import annotations

import os
import re
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from ..providers.provider_caps import ALL_PROVIDERS
from ..runtime.runtime_env import _RUNTIME_ONLY_UAGENT_KEYS
from ..uagent_env_keys import _is_placeholder_uagent_key, get_known_uagent_env_keys

# Names that carry secrets; values are masked and never shown back.
# Same convention as the uag-settings UI (its SECRET_RE), extended with
# AUTH_KEY / ACCESS_KEY: existing credentials such as
# UAGENT_DEEPL_AUTH_KEY (the DeepL credential) and
# UAGENT_AWS_ACCESS_KEY_ID match neither API_KEY nor the other original
# alternatives, and their plaintext values must never be returned.
# TOKEN_IDENTITIES covers UAGENT_TOKEN_IDENTITIES (token digests,
# subjects and names), which the _TOKEN$ alternative misses because
# the name does not end in _TOKEN; a bare TOKEN alternative would be
# too broad (it would hide the *_TOKENS budget settings).
SECRET_RE = re.compile(
    r"(API_KEY|AUTH_KEY|ACCESS_KEY|ACCESS_TOKEN|_TOKEN$|TOKEN_IDENTITIES"
    r"|SECRET|PASSWORD|PASSWD|PRIVATE_KEY|CREDENTIAL)"
)

# Serializes catalog reads against setting mutations and mutations
# against each other. The shared state is not thread-safe on its own:
# a mutation rewrites the global ``os.environ``, persists it through
# ``save_uagent_envsec`` (whose atomic write reuses one ``.tmp``
# path), and rolls the environment back on failure, while a catalog
# build iterates ``os.environ``. The Web handlers call these
# functions synchronously on the event loop, so they never overlapped
# there, but the A2A settings endpoints dispatch them to worker
# threads (``asyncio.to_thread``), where overlapping calls could
# corrupt the saved file, lose each other's changes, roll back a
# concurrent change, or fail iterating a mutating environment. The
# lock therefore lives in this shared layer, not in either server,
# so every caller is serialized the same way. It is re-entrant
# because the public functions below share helpers that may later be
# composed.
_SETTINGS_LOCK = threading.RLock()

_BOOL_WORDS = {"0", "1", "true", "false", "yes", "no", "on", "off"}
_BOOL_PREFIXES = ("ENABLE_", "DISABLE_", "ALLOW_", "USE_", "REQUIRE_")
_NUMBER_SUFFIXES = (
    "_SEC",
    "_MS",
    "_SECONDS",
    "_SECOND",
    "_MINUTES",
    "_HOURS",
    "_DAYS",
    "_TIMEOUT",
    "_TTL",
    "_COUNT",
    "_LIMIT",
    "_RETRIES",
    "_PORT",
    "_SIZE",
    "_BYTES",
    "_CHARS",
    "_ROUNDS",
    "_THRESHOLD",
    "_MAX_AGE_DAYS",
)

# Python numeric literals may carry "_" digit separators (100_000)
# and an exponent; capture the complete literal, not just the prefix
# before the first separator, and normalize the separators away when
# the default is stored (see _normalize_numeric_literal).
_NUMERIC_LITERAL = r"\d(?:_?\d)*(?:\.\d(?:_?\d)*)?(?:[eE][+-]?\d(?:_?\d)*)?"
_DEFAULT_RE = re.compile(
    r"""(?:environ\.get|getenv|env_get|_get_env|_env)\(\s*["']"""
    r"""(UAGENT_[A-Z0-9_]+)["']\s*,\s*(?:["']([^"']*)["']|("""
    + _NUMERIC_LITERAL
    + r"""))"""
)
_TYPED_HELPER_RE = re.compile(
    r"""_env_(bool|int|float)\(\s*["'](UAGENT_[A-Z0-9_]+)["']"""
    r"""\s*(?:,\s*(True|False|""" + _NUMERIC_LITERAL + r"""))?"""
)
# Direct parses of an env read: int(env_get("UAGENT_X", ...)) and the
# float(...) twin. A setting with an int() consumer breaks on values
# such as "1.5" or "1e3", so the catalog must know which parse applies.
_INT_PARSE_RE = re.compile(
    r"""\bint\(\s*(?:[A-Za-z_][A-Za-z_0-9]*\.)?"""
    r"""(?:environ\.get|getenv|env_get|_get_env|_env|get)\(\s*["']"""
    r"""(UAGENT_[A-Z0-9_]+)["']"""
)
_FLOAT_PARSE_RE = re.compile(
    r"""\bfloat\(\s*(?:[A-Za-z_][A-Za-z_0-9]*\.)?"""
    r"""(?:environ\.get|getenv|env_get|_get_env|_env|get)\(\s*["']"""
    r"""(UAGENT_[A-Z0-9_]+)["']"""
)
# Helper calls whose name states the parse: _int / integer /
# positive_integer_setting / _parse_int_env and the float helpers
# _float / _env_float / seconds-style timeout readers.
_INT_HELPER_RE = re.compile(
    r"""\b(?:[A-Za-z_]*int[A-Za-z_]*|_positive_setting"""
    r"""|_positive_token_setting)\(\s*["'](UAGENT_[A-Z0-9_]+)["']"""
)
_FLOAT_HELPER_RE = re.compile(
    r"""\b(?:[A-Za-z_]*float[A-Za-z_]*|seconds|_timeout_seconds)"""
    r"""\(\s*["'](UAGENT_[A-Z0-9_]+)["']"""
)
# Suffixes whose values are counts or sizes by name; with an integer
# literal default and no float evidence, these are integer settings.
_COUNT_SUFFIXES = (
    "_COUNT",
    "_LIMIT",
    "_RETRIES",
    "_PORT",
    "_SIZE",
    "_BYTES",
    "_CHARS",
    "_ROUNDS",
    "_DAYS",
)

# Second-token groupings for the frequent topic tokens; provider tokens
# group per provider and anything else falls back to its own token, so
# the grouping can never disagree with the setting names themselves.
_GROUP_BY_TOKEN = {
    "429": "Retry",
    "RETRY": "Retry",
    "SUB": "Subagents",
    "DECISION": "Decision",
    "MEMORY": "Memory",
    "PROFILE": "Memory",
    "IMG": "Image",
    "IMAGE": "Image",
    "OTEL": "Telemetry",
    "A2A": "A2A",
    "MCP": "Tools",
    "TOOLS": "Tools",
    "TOOL": "Tools",
    "WEB": "Web",
    "GUI": "GUI",
    "CLI": "CLI",
    "LOG": "Logs",
    "LOGS": "Logs",
    "CONTEXT": "Context",
    "SECURITY": "Security",
    "AUTH": "Security",
    "OIDC": "Security",
    "SANDBOX": "Security",
    "AUDIO": "Audio",
    "TTS": "Audio",
    "STT": "Audio",
    "REALTIME": "Audio",
    "TRANSLATE": "Translate",
    "MATTER": "Matter",
    "MESSAGING": "Messaging",
    "BITCHAT": "Messaging",
    "NOSTR": "Messaging",
    "SESSION": "Session",
    "HISTORY": "Session",
    "ARTIFACT": "Artifacts",
    "ARTIFACTS": "Artifacts",
    "ATTACHMENT": "Attachments",
    "ATTACHMENTS": "Attachments",
    "COMPUTER": "Computer use",
    "SKILLS": "Tools",
    "SKILL": "Tools",
    "BASH": "Tools",
    "EXEC": "Tools",
    "SHRINK": "Context",
    "AUTO": "Auto-pilot",
    "MANAGEMENT": "Security",
    "OAUTH": "Security",
    "LLM": "Model",
    "PROVIDER": "Model",
    "FIM": "Model",
    "STATUS": "CLI",
    "SPINNER": "CLI",
    "SHOW": "CLI",
    "BROWSER": "Web",
    "TRUSTED": "Web",
}
_GROUP_BY_NAME = {
    "UAGENT_PROVIDER": "Model",
    "UAGENT_DEPNAME": "Model",
    "UAGENT_MODEL": "Model",
}
_PROVIDER_TITLES = {
    "OPENAI": "OpenAI",
    "VLLM": "vLLM",
    "LMSTUDIO": "LM Studio",
    "XAI": "xAI",
    "AWS": "AWS",
    "VERTEXAI": "Vertex AI",
    "ZAI": "Z.AI",
    "PFN": "PFN",
    "HF": "HuggingFace",
}
_PROVIDER_TOKENS = {
    "OPENAI",
    "GEMINI",
    "AZURE",
    "OLLAMA",
    "GROK",
    "DEEPSEEK",
    "OPENROUTER",
    "ZAI",
    "LLAMA",
    "BEDROCK",
    "VLLM",
    "MINIMAX",
    "TOGETHER",
    "CEREBRAS",
    "COHERE",
    "MISTRAL",
    "XAI",
    "LMSTUDIO",
    "ANTHROPIC",
    "CLAUDE",
    "HF",
    "INCEPTION",
    "META",
    "MIMO",
    "MOONSHOT",
    "NOVITA",
    "NVIDIA",
    "PERPLEXITY",
    "PFN",
    "SAKANA",
    "SAKURA",
    "SARASHINA",
    "VERCEL",
    "VERTEXAI",
    "GOOGLE",
    "ALIBABA",
    "AWS",
}


class SettingValidationError(ValueError):
    """A setting name or value failed catalog validation."""


def is_secret_key(name: str) -> bool:
    return bool(SECRET_RE.search(name))


def _normalize_numeric_literal(value: str) -> str:
    """Strip Python digit separators from a numeric literal default.

    ``100_000`` in source is the integer 100000; reporting the raw
    literal (or, worse, only the ``100`` prefix the pattern used to
    capture) would misstate the runtime default, so catalog defaults
    are stored in plain digits.
    """
    return value.replace("_", "")


@lru_cache(maxsize=1)
def _scan_setting_hints() -> dict[str, dict[str, Any]]:
    """Mine literal defaults and typed-helper kinds from call sites."""
    hints: dict[str, dict[str, Any]] = {}
    package_dir = Path(__file__).resolve().parent.parent
    for path in package_dir.rglob("*.py"):
        if "locales" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for match in _TYPED_HELPER_RE.finditer(text):
            kind, name, default = match.group(1), match.group(2), match.group(3)
            hint = hints.setdefault(name, {})
            hint.setdefault("kind", kind)
            if default is not None:
                hint.setdefault("default", _normalize_numeric_literal(default))
        for match in _DEFAULT_RE.finditer(text):
            name = match.group(1)
            default = (
                match.group(2)
                if match.group(2) is not None
                else _normalize_numeric_literal(match.group(3))
            )
            # An empty or "(not set)" literal is a display fallback in
            # the reading code, not a usable default value.
            if default and default != "(not set)":
                hints.setdefault(name, {}).setdefault("default", default)
        for match in _INT_PARSE_RE.finditer(text):
            hints.setdefault(match.group(1), {})["parse_int"] = True
        for match in _INT_HELPER_RE.finditer(text):
            hints.setdefault(match.group(1), {})["parse_int"] = True
        for match in _FLOAT_PARSE_RE.finditer(text):
            hints.setdefault(match.group(1), {})["parse_float"] = True
        for match in _FLOAT_HELPER_RE.finditer(text):
            hints.setdefault(match.group(1), {})["parse_float"] = True
    return hints


def _group_for(name: str, *, fallback_count: int | None = None) -> str:
    if "DEBUG" in name:
        return "Debug"
    if name in _GROUP_BY_NAME:
        return _GROUP_BY_NAME[name]
    parts = name.split("_")
    token = parts[1] if len(parts) > 1 else ""
    if token in _PROVIDER_TOKENS:
        return f"Provider: {_PROVIDER_TITLES.get(token, token.title())}"
    if token in _GROUP_BY_TOKEN:
        return _GROUP_BY_TOKEN[token]
    if not token or token.isdigit():
        return "Other"
    if fallback_count is not None and fallback_count < 3:
        # One-off tokens do not earn their own section; they would
        # bury the real groups under dozens of single-setting headings.
        return "Other"
    return token.title()


def _is_bool_name(name: str) -> bool:
    rest = name[len("UAGENT_") :]
    return (
        rest.startswith(_BOOL_PREFIXES)
        or "_ENABLED" in name
        or "_DISABLED" in name
        or rest.startswith("ENABLED_")
        or rest.startswith("DISABLED_")
    )


def _is_number_name(name: str) -> bool:
    return name.endswith(_NUMBER_SUFFIXES)


def _is_integer_setting(name: str, hint: Mapping[str, Any]) -> bool:
    """Whether a number setting's consumers parse it as an integer.

    An int() consumer is the strictest evidence and wins over any
    float parse of the same key; a float consumer or an _env_float
    hint means fractional values are legitimate. With no parse
    evidence, count/size suffixes with an integer literal default
    are integers; duration-style suffixes stay permissive because
    several timeout readers accept fractional seconds.
    """
    if hint.get("parse_int") or hint.get("kind") == "int":
        return True
    if hint.get("parse_float") or hint.get("kind") == "float":
        return False
    default = hint.get("default")
    if default is not None and name.endswith(_COUNT_SUFFIXES):
        return re.fullmatch(r"[+-]?\d+", str(default).strip()) is not None
    return False


def _kind_for(name: str, hint: Mapping[str, Any], current: str | None) -> str:
    if is_secret_key(name):
        return "secret"
    hinted = hint.get("kind")
    if hinted == "bool":
        return "bool"
    if hinted in ("int", "float"):
        return "number"
    if hint.get("parse_int") or hint.get("parse_float"):
        return "number"
    if name == "UAGENT_PROVIDER":
        return "enum"
    default = hint.get("default")
    probe = current if current is not None else default
    if (
        probe is not None
        and probe.strip().lower() in _BOOL_WORDS
        and _is_bool_name(name)
    ):
        return "bool"
    if _is_number_name(name):
        for candidate in (default, current):
            if candidate is None:
                continue
            try:
                float(candidate)
                return "number"
            except (TypeError, ValueError):
                continue
    return "string"


def _catalog_names(env: Mapping[str, str]) -> list[str]:
    keys = set(get_known_uagent_env_keys())
    keys.update(
        k for k in env if k.startswith("UAGENT_") and not _is_placeholder_uagent_key(k)
    )
    return sorted(keys, key=str.lower)


def _entry_for(
    name: str,
    hint: Mapping[str, Any],
    env: Mapping[str, str],
    group: str,
) -> dict[str, Any]:
    current = env.get(name)
    kind = _kind_for(name, hint, current)
    entry: dict[str, Any] = {
        "name": name,
        "kind": kind,
        "group": group,
        "secret": kind == "secret",
        "runtime_only": name in _RUNTIME_ONLY_UAGENT_KEYS,
        "restart_required": True,
        "is_set": current is not None,
        "default": hint.get("default"),
    }
    if kind == "enum":
        entry["choices"] = sorted(ALL_PROVIDERS)
    if kind == "number":
        entry["integer"] = _is_integer_setting(name, hint)
    if kind != "secret":
        # Secret values never leave the server; only is_set is reported.
        entry["value"] = current
    return entry


def build_catalog(env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Return the settings catalog entries for the Web UI."""
    # See _SETTINGS_LOCK: a build that reads the live environment
    # must not overlap a mutation of it.
    with _SETTINGS_LOCK:
        return _build_catalog_unlocked(env)


def _build_catalog_unlocked(
    env: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    source = os.environ if env is None else env
    hints = _scan_setting_hints()
    names = _catalog_names(source)
    token_counts: dict[str, int] = {}
    for name in names:
        parts = name.split("_")
        if len(parts) > 1:
            token_counts[parts[1]] = token_counts.get(parts[1], 0) + 1
    entries = []
    for name in names:
        parts = name.split("_")
        count = token_counts.get(parts[1], 0) if len(parts) > 1 else 0
        entries.append(
            _entry_for(
                name,
                hints.get(name, {}),
                source,
                _group_for(name, fallback_count=count),
            )
        )
    return entries


def _bool_family(value: str | None) -> tuple[str, str]:
    """Return the (true, false) spellings matching an existing value."""
    probe = (value or "").strip().lower()
    if probe in ("1", "0"):
        return "1", "0"
    if probe in ("yes", "no"):
        return "yes", "no"
    if probe in ("on", "off"):
        return "on", "off"
    return "true", "false"


def _validate_value(entry: Mapping[str, Any], value: Any) -> str:
    """Validate a submitted value and return the string to store."""
    kind = entry["kind"]
    if kind == "secret" or kind == "string":
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise SettingValidationError("Value must be a string.")
        return str(value)
    if kind == "bool":
        if isinstance(value, bool):
            truth = value
        elif isinstance(value, str) and value.strip().lower() in _BOOL_WORDS:
            truth = value.strip().lower() in ("1", "true", "yes", "on")
        else:
            raise SettingValidationError("Value must be true or false.")
        true_word, false_word = _bool_family(entry.get("value") or entry.get("default"))
        return true_word if truth else false_word
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise SettingValidationError("Value must be a number.")
        if entry.get("integer"):
            # The consumer parses this with int(...), which rejects
            # float spellings such as "1.5" and "1e3"; reject them
            # here instead of persisting a value that breaks it.
            if isinstance(value, float):
                if not value.is_integer():
                    raise SettingValidationError("Value must be an integer.")
                return str(int(value))
            if isinstance(value, int):
                return str(value)
            try:
                return str(int(value.strip()))
            except (TypeError, ValueError):
                raise SettingValidationError("Value must be an integer.") from None
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise SettingValidationError("Value must be a number.") from None
        if isinstance(value, str):
            return value.strip()
        return str(int(number)) if number == int(number) else str(number)
    if kind == "enum":
        if not isinstance(value, str):
            raise SettingValidationError("Value must be a string.")
        choices = entry.get("choices") or []
        if value and value not in choices:
            raise SettingValidationError(f"Value must be one of: {', '.join(choices)}.")
        return value
    raise SettingValidationError(f"Unsupported setting kind: {kind}")


def apply_setting(name: str, value: Any) -> dict[str, Any]:
    """Validate and apply one setting, persisting to ``.env.sec``.

    ``value`` of ``None`` unsets the setting. Returns the updated
    catalog entry (secret values are never included).
    """
    # See _SETTINGS_LOCK: the whole validate / mutate / save /
    # rollback sequence is one serialized operation, not just the
    # final file write.
    with _SETTINGS_LOCK:
        return _apply_setting_unlocked(name, value)


def _apply_setting_unlocked(name: str, value: Any) -> dict[str, Any]:
    if not isinstance(name, str) or name not in _catalog_names(os.environ):
        raise SettingValidationError(f"Unknown setting: {name}")
    if name in _RUNTIME_ONLY_UAGENT_KEYS:
        raise SettingValidationError(
            f"{name} is a runtime-only launch flag and cannot be changed here."
        )
    hints = _scan_setting_hints()
    entry = _entry_for(name, hints.get(name, {}), os.environ, _group_for(name))
    validated = None if value is None else _validate_value(entry, value)
    was_set = name in os.environ
    previous = os.environ.get(name)
    if validated is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = validated
    from ..runtime.runtime_env import save_uagent_envsec

    try:
        save_uagent_envsec()
    except Exception:
        # A refused save must not leave an unpersisted runtime change:
        # settings read dynamically would otherwise take effect even
        # though the edit was rejected, and the catalog would report
        # the rejected value as current.
        if was_set:
            os.environ[name] = previous  # type: ignore[assignment]
        else:
            os.environ.pop(name, None)
        raise
    return _entry_for(name, hints.get(name, {}), os.environ, _group_for(name))
