"""Read-only description of the enterprise policy this process would apply.

Administration tools use it to show and compare policies. It never creates,
rewrites, or activates a policy file, and reports a missing or broken file
as a state instead of an error. It describes the file as it is now; rules
already loaded elsewhere in the process are not consulted.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from ..tools.enterprise_policy import (
    EnterprisePolicy,
    _split_endpoint,
    configured_policy_path,
    had_rules,
    parse_policy_text,
)
from .policy_engine import Permission, permission_from_environment

_ACTIONS = {"allow", "deny", "confirm"}
_AUTO_ACTIONS = {"absconfirm", "allow", "deny", "skip"}
_ACTION_SECTIONS = (
    "tools",
    "providers",
    "mcp_servers",
    "mcp_tools",
    "credentials",
    "skills",
    "plugins",
)
_AUTO_SECTIONS = ("auto_pilot", "inject_message")
_KNOWN_SECTIONS = {*_ACTION_SECTIONS, *_AUTO_SECTIONS, "network", "roles"}
_NETWORK_KEYS = {"default", "allowlist", "allow"}


def redact_endpoint(value: Any) -> str:
    """Hide the parts of an endpoint pattern that can carry a secret."""
    text = str(value)
    if "@" in text:
        # Everything before the last "@" may belong to user information.
        scheme, separator, _rest = text.partition("://")
        prefix = scheme + separator if separator and "@" not in scheme else ""
        text = f"{prefix}***@{text.rsplit('@', 1)[1]}"
    for marker in ("?", "#"):
        head, separator, _tail = text.partition(marker)
        if separator:
            text = f"{head}{marker}***"
    return text


def build_policy_view() -> dict[str, Any]:
    """Describe the configured policy without side effects.

    ``state`` is ``ok``, ``missing``, or ``invalid``; ``rules`` is ``None``
    unless it is ``ok``. The file path is never included.
    """
    path, explicit = configured_policy_path()
    warnings: list[dict[str, Any]] = []
    view: dict[str, Any] = {
        "state": "ok",
        "source": "environment" if explicit else "default",
        "permission_level": _permission_level(warnings),
        "role": (os.environ.get("UAGENT_ROLE") or "").strip() or None,
        "rules": None,
        "warnings": warnings,
    }
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if explicit or had_rules(path):
            view["state"] = "missing"
            return view
        # No file at the default location is the normal state without rules.
        text = "{}"
    except (OSError, UnicodeError):
        return _invalid(view, {"code": "unreadable"})
    try:
        raw = parse_policy_text(text)
    except Exception as exc:
        return _invalid(view, _syntax_problem(exc))
    try:
        policy = EnterprisePolicy.from_mapping(raw)
    except Exception:
        problems = _unsupported_actions(raw)
        return _invalid(view, *(problems or [{"code": "invalid_structure"}]))

    view["rules"] = _rules(policy)
    warnings.extend(_warnings(raw, policy, view["role"]))
    return view


def _invalid(view: dict[str, Any], *problems: dict[str, Any]) -> dict[str, Any]:
    view["state"] = "invalid"
    view["warnings"].extend(problems)
    return view


def _permission_level(warnings: list[dict[str, Any]]) -> str | None:
    configured = (os.environ.get("UAGENT_POLICY_LEVEL") or "").strip().upper()
    if configured and configured not in Permission.__members__:
        # The engine falls back to read-only, which is what is reported.
        warnings.append({"code": "unsupported_permission_level"})
    permission = permission_from_environment()
    return permission.name.lower() if permission is not None else None


def _syntax_problem(exc: Exception) -> dict[str, Any]:
    """Locate a syntax error; its text can quote the file, so it is dropped."""
    line = getattr(getattr(exc, "problem_mark", None), "line", None)
    problem: dict[str, Any] = {"code": "syntax_error"}
    if isinstance(line, int):
        problem["line"] = line + 1
    return problem


def _entries(actions: Mapping[str, str], *, ordered: bool = False) -> list[Any]:
    items = list(actions.items()) if ordered else sorted(actions.items())
    return [{"key": key, "action": action} for key, action in items]


def _allowlist(policy: EnterprisePolicy) -> list[str]:
    allowed = policy.network.get("allowlist") or policy.network.get("allow") or []
    if isinstance(allowed, (str, bytes)) or not hasattr(allowed, "__iter__"):
        return []
    return [str(item) for item in allowed]


def _network_default(policy: EnterprisePolicy) -> str | None:
    default = str(policy.network.get("default") or "allow").strip().lower()
    return default if default in _ACTIONS else None


def _rules(policy: EnterprisePolicy) -> dict[str, Any]:
    return {
        "tools": _entries(policy.tools),
        "providers": _entries(policy.providers),
        # The first matching server rule wins, so the order is kept.
        "mcp_servers": [
            {"key": redact_endpoint(key), "action": action}
            for key, action in policy.mcp_servers.items()
        ],
        "mcp_tools": _entries(policy.mcp_tools),
        "network": {
            "default": _network_default(policy),
            "allowlist": sorted(redact_endpoint(item) for item in _allowlist(policy)),
        },
        "credentials": _entries(policy.credentials),
        "skills": _entries(policy.skills),
        "plugins": _entries(policy.plugins),
        "roles": [
            {"role": role, "tools": _entries(actions)}
            for role, actions in sorted(policy.roles.items())
        ],
        "auto_pilot": {
            "tools": _entries(policy.auto_pilot_tools),
            "mcp_tools": _entries(policy.auto_pilot_mcp_tools),
        },
        "inject_message": {
            "tools": _entries(policy.inject_tools),
            "mcp_tools": _entries(policy.inject_mcp_tools),
        },
    }


def _action_text(item: Any, default: str) -> str:
    if isinstance(item, Mapping):
        item = item.get("action", default)
    return str(item or default).strip().lower()


def _unsupported_actions(raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    sections = [(name, raw.get(name)) for name in _ACTION_SECTIONS]
    roles = raw.get("roles")
    if isinstance(roles, Mapping):
        sections.extend(
            (f"roles.{role}", value.get("tools"))
            for role, value in roles.items()
            if isinstance(value, Mapping)
        )
    return [
        {
            "code": "unsupported_action",
            "section": section,
            "key": redact_endpoint(key) if section == "mcp_servers" else str(key),
        }
        for section, value in sections
        if isinstance(value, Mapping)
        for key, item in value.items()
        if _action_text(item, "allow") not in _ACTIONS
    ]


def _warnings(
    raw: Mapping[str, Any], policy: EnterprisePolicy, role: str | None
) -> list[dict[str, Any]]:
    """List settings that load without an error but do not do what they say."""
    found: list[dict[str, Any]] = []

    def add(code: str, section: str, key: Any = None) -> None:
        item = {"code": code, "section": section}
        if key is not None:
            item["key"] = str(key)
        found.append(item)

    for name, value in raw.items():
        if name not in _KNOWN_SECTIONS:
            add("unknown_section", redact_endpoint(name)[:100])
        elif value is not None and not isinstance(value, Mapping):
            add("ignored_section", str(name))

    for section in _AUTO_SECTIONS:
        value = raw.get(section)
        if not isinstance(value, Mapping):
            continue
        # Without sub-sections the mapping itself lists the tools.
        if "tools" in value or "mcp_tools" in value:
            groups = {name: value.get(name) for name in ("tools", "mcp_tools")}
            for name in value:
                if name not in groups:
                    add("ignored_entry", section, name)
        else:
            groups = {"tools": value}
        for name, items in groups.items():
            if items is not None and not isinstance(items, Mapping):
                add("ignored_section", f"{section}.{name}")
            elif items:
                for key, item in items.items():
                    if _action_text(item, "") not in _AUTO_ACTIONS:
                        add("ignored_entry", f"{section}.{name}", key)

    roles = raw.get("roles")
    if isinstance(roles, Mapping):
        for name, value in roles.items():
            if not isinstance(value, Mapping) or not isinstance(
                value.get("tools"), Mapping
            ):
                add("ignored_entry", "roles", name)
    if role is not None and role not in policy.roles:
        add("role_without_rules", "roles", role)

    for key in policy.mcp_servers:
        if _split_endpoint(key) is None:
            add("rule_never_matches", "mcp_servers", redact_endpoint(key))
    # Provider names are lower-cased before they are looked up.
    for key in policy.providers:
        if key != key.strip().lower():
            add("rule_never_matches", "providers", key)
    for key in policy.credentials:
        if key.lower().startswith("provider/") and key != key.lower():
            add("rule_never_matches", "credentials", key)

    network = raw.get("network")
    if isinstance(network, Mapping):
        for name in network:
            if name not in _NETWORK_KEYS:
                add("ignored_entry", "network", name)
        allowed = network.get("allowlist") or network.get("allow")
        if allowed and (
            isinstance(allowed, (str, bytes)) or not hasattr(allowed, "__iter__")
        ):
            add("ignored_section", "network.allowlist")
        for item in _allowlist(policy):
            if _split_endpoint(item) is None:
                add("rule_never_matches", "network", redact_endpoint(item))
        default = _network_default(policy)
        if default is None:
            add("unsupported_action", "network", "default")
        elif allowed and default != "deny":
            # An allowlist only restricts anything when the default is deny.
            add("allowlist_without_deny", "network")

    if policy == EnterprisePolicy():
        found.append({"code": "no_rules"})
    return found


__all__ = ["build_policy_view", "redact_endpoint"]
