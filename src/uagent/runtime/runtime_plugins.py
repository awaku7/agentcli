"""Runtime plugin loader for uagent.

Scans plugin directories at startup and loads enabled plugins.
Integrates with the existing skills, MCP, and command systems.
"""

from __future__ import annotations

import os
from typing import Any

from ..plugin_shared import (
    discover_plugin_components,
    get_plugin_roots,
    is_plugin_enabled,
    scan_plugins,
)
from ..utils.paths import get_state_dir


def load_plugins_at_startup(
    *,
    cwd: str | None = None,
    plugin_dirs: list[str] | None = None,
    extra_plugin_dirs: list[str] | None = None,
    state_dir: str | None = None,
    activate: bool = True,
    mcp_config_path: str | None = None,
    roles_dir: str | None = None,
    hooks_registry_path: str | None = None,
) -> list[dict[str, Any]]:
    """Scan and load plugins at startup.

    Args:
        cwd: Current working directory (for resolving project roots).
        plugin_dirs: Override plugin scan directories (if None, uses get_plugin_roots()).
        extra_plugin_dirs: Additional plugin directories (from --plugin-dir).
        state_dir: State directory for enablement checks.
        activate: When True (default), install MCP/agents/hooks for enabled
            plugins and clean up components for disabled plugins.
        mcp_config_path: Optional override for MCP config path (tests).
        roles_dir: Optional override for subagent roles dir (tests).
        hooks_registry_path: Optional override for hooks registry (tests).

    Returns:
        List of loaded plugin info dicts.
    """
    from uagent.plugin_shared import activate_plugin, deactivate_plugin

    _cwd = cwd or os.getcwd()
    _state_dir = state_dir or str(get_state_dir())

    # Determine scan roots
    if plugin_dirs is not None:
        scan_roots = plugin_dirs
    else:
        scan_roots = get_plugin_roots(cwd=_cwd)

    # Add extra dirs (--plugin-dir) at the front (highest priority)
    if extra_plugin_dirs:
        scan_roots = list(extra_plugin_dirs) + scan_roots

    # Discover all plugins
    all_plugins = scan_plugins(scan_roots)

    # Load each plugin
    loaded: list[dict[str, Any]] = []
    for manifest in all_plugins:
        name = manifest.get("name", "?")
        plugin_path = manifest.get("_path", "")

        # Check enterprise policy before activation or component exposure.
        try:
            from ..tools.enterprise_policy import get_enterprise_policy

            enterprise_policy = get_enterprise_policy()
        except Exception as exc:  # noqa: BLE001 - startup must continue
            # The rules are unknown, so no plugin may be activated.
            loaded.append(
                {
                    "name": name,
                    "version": manifest.get("version", "0.0.0"),
                    "path": plugin_path,
                    "enabled": False,
                    "policy_denied": f"policy unavailable: {type(exc).__name__}",
                    "components": {},
                }
            )
            continue
        plugin_decision = enterprise_policy.decide_plugin(str(name))
        if plugin_decision.denied:
            loaded.append(
                {
                    "name": name,
                    "version": manifest.get("version", "0.0.0"),
                    "path": plugin_path,
                    "enabled": False,
                    "policy_denied": plugin_decision.reason,
                    "components": {},
                }
            )
            continue

        # Check if enabled
        de = manifest.get("defaultEnabled", True)
        if not isinstance(de, bool):
            de = True
        enabled = is_plugin_enabled(name, state_dir=_state_dir, default_enabled=de)

        # Discover components
        components = discover_plugin_components(plugin_path, manifest)
        skills = components.get("skills", [])
        denied_skills = [
            skill
            for skill in skills
            if enterprise_policy.decide_skill(str(skill)).denied
        ]
        if denied_skills:
            components = dict(components)
            components["skills"] = [
                skill for skill in skills if skill not in denied_skills
            ]

        plugin_info: dict[str, Any] = {
            "name": name,
            "version": manifest.get("version", "0.0.0"),
            "path": plugin_path,
            "enabled": enabled,
            "components": components,
        }

        if activate:
            try:
                if enabled and plugin_path:
                    plugin_info["activation"] = activate_plugin(
                        plugin_path,
                        name,
                        mcp_config_path=mcp_config_path,
                        roles_dir=roles_dir,
                        hooks_registry_path=hooks_registry_path,
                    )
                elif name and name != "?":
                    plugin_info["deactivation"] = deactivate_plugin(
                        name,
                        mcp_config_path=mcp_config_path,
                        roles_dir=roles_dir,
                        hooks_registry_path=hooks_registry_path,
                    )
            except Exception as exc:  # noqa: BLE001 - startup must continue
                plugin_info["activation_error"] = str(exc)

        loaded.append(plugin_info)

    return loaded


def format_enabled_plugins_status(plugins: list[dict[str, Any]]) -> str | None:
    """Build a one-line startup status for enabled plugins.

    Returns None when no enabled plugins (callers should stay silent).
    Uses gettext; keep placeholders %(n)d / %(names)s intact for i18n.
    """
    from ..i18n import _

    enabled = [p for p in plugins if p.get("enabled")]
    if not enabled:
        return None
    names = ", ".join(str(p.get("name") or "?") for p in enabled[:8])
    if len(enabled) > 8:
        names += ", " + _("+%(n)d more") % {"n": len(enabled) - 8}
    return "[plugins] " + _("%(n)d enabled: %(names)s") % {
        "n": len(enabled),
        "names": names,
    }


def load_plugins_status_at_startup(
    **kwargs: Any,
) -> tuple[list[dict[str, Any]], str | None]:
    """load_plugins_at_startup + format_enabled_plugins_status."""
    plugins = load_plugins_at_startup(**kwargs)
    return plugins, format_enabled_plugins_status(plugins)
