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
- secret keys: the ``SECRET_RE`` convention the uag-settings UI uses.
  A secret value is never returned to the browser; the catalog only
  reports whether one is set, and writes are write-only.

Writes go through the CLI ``:env set`` + ``:env save`` path: update
``os.environ`` and persist with ``save_uagent_envsec()``. Environment
settings are consumed at startup, so a saved change takes effect on
the next start; entries are marked ``restart_required`` accordingly.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from ..providers.provider_caps import ALL_PROVIDERS
from ..runtime.runtime_env import _RUNTIME_ONLY_UAGENT_KEYS
from ..uagent_env_keys import _is_placeholder_uagent_key, get_known_uagent_env_keys

# Names that carry secrets; values are masked and never shown back.
# Same convention as the uag-settings UI (its SECRET_RE).
SECRET_RE = re.compile(
    r"(API_KEY|ACCESS_TOKEN|_TOKEN$|SECRET|PASSWORD|PASSWD|PRIVATE_KEY|CREDENTIAL)"
)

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

_DEFAULT_RE = re.compile(
    r"""(?:environ\.get|getenv|env_get|_get_env|_env)\(\s*["']"""
    r"""(UAGENT_[A-Z0-9_]+)["']\s*,\s*(?:["']([^"']*)["']|(\d+(?:\.\d+)?))"""
)
_TYPED_HELPER_RE = re.compile(
    r"""_env_(bool|int|float)\(\s*["'](UAGENT_[A-Z0-9_]+)["']"""
    r"""\s*(?:,\s*(True|False|\d+(?:\.\d+)?))?"""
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
                hint.setdefault("default", default)
        for match in _DEFAULT_RE.finditer(text):
            name = match.group(1)
            default = match.group(2) if match.group(2) is not None else match.group(3)
            # An empty or "(not set)" literal is a display fallback in
            # the reading code, not a usable default value.
            if default and default != "(not set)":
                hints.setdefault(name, {}).setdefault("default", default)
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


def _kind_for(name: str, hint: Mapping[str, Any], current: str | None) -> str:
    if is_secret_key(name):
        return "secret"
    hinted = hint.get("kind")
    if hinted == "bool":
        return "bool"
    if hinted in ("int", "float"):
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
    if kind != "secret":
        # Secret values never leave the server; only is_set is reported.
        entry["value"] = current
    return entry


def build_catalog(env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Return the settings catalog entries for the Web UI."""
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
    if not isinstance(name, str) or name not in _catalog_names(os.environ):
        raise SettingValidationError(f"Unknown setting: {name}")
    if name in _RUNTIME_ONLY_UAGENT_KEYS:
        raise SettingValidationError(
            f"{name} is a runtime-only launch flag and cannot be changed here."
        )
    hints = _scan_setting_hints()
    entry = _entry_for(name, hints.get(name, {}), os.environ, _group_for(name))
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = _validate_value(entry, value)
    from ..runtime.runtime_env import save_uagent_envsec

    save_uagent_envsec()
    return _entry_for(name, hints.get(name, {}), os.environ, _group_for(name))
