from __future__ import annotations

from typing import Any

import importlib
import sys

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

TOOL_SPEC = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "system_reload",
        "description": _(
            "tool.description",
            default=(
                "Reload the system and reflect the latest code for all tools under tools/ (Python .py files) into memory. Run this after modifying code."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "reload system",
                "refresh tools",
                "reload code",
                "system reload",
                "recargar sistema",
                "recharger le système",
                "시스템 재로드",
                "перезагрузить систему",
            ],
        ),
        "x_search_terms_en": [
            "reload system",
            "refresh tools",
            "reload code",
            "system reload",
            "recargar sistema",
            "recharger le système",
            "시스템 재로드",
            "перезагрузить систему",
        ],
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}


# Background modules with thread/loop state that must be stopped BEFORE
# importlib.reload() so the old threads see their own stop event and exit
# cleanly. Reloading first would reset the module globals (e.g. _RUNNING,
# _STOP_EVENT) while the old listener threads keep running on stale closures.
# Each entry: (module_name, running_check(module)->bool, stop_callable(module))
_PRE_RELOAD_STOPPERS: list[tuple[str, Any, Any]] = [
    (
        "uagent.tools.pybitchat_shared",
        lambda m: bool(getattr(m, "_RUNNING", False)),
        lambda m: m.stop(),
    ),
    (
        "uagent.tools.echonet_shared",
        lambda m: getattr(m, "_LISTENER_THREAD", None) is not None,
        lambda m: m.stop(),
    ),
    (
        "uagent.tools.bacnet_shared",
        lambda m: getattr(m, "_BAC0_THREAD", None) is not None,
        lambda m: m.stop_bac0(),
    ),
    (
        "uagent.tools.switchbot_shared",
        lambda m: bool(getattr(m, "_POLLERS", {})),
        lambda m: m.stop(),
    ),
]


def _stop_running_backgrounds() -> list[str]:
    """Stop background services that are currently running, before reload.

    Returns the list of stopped service names (short module names).
    Modules not yet imported are skipped; they will be (re)loaded fresh.
    """
    stopped: list[str] = []
    for mod_name, running_check, stop_callable in _PRE_RELOAD_STOPPERS:
        mod = sys.modules.get(mod_name)
        if mod is None:
            continue
        try:
            if running_check(mod):
                stop_callable(mod)
                stopped.append(mod_name.rsplit(".", 1)[-1])
        except Exception:
            pass
    return stopped


def _restore_runtime_boundaries() -> None:
    """Restore best-effort host instrumentation removed by a tools reload."""

    try:
        from ..runtime.observability.boundary_instrumentation import (
            install_runtime_boundary_instrumentation,
        )

        install_runtime_boundary_instrumentation()
    except Exception:
        # System reload must remain usable when observability is unavailable.
        pass


def run_tool(args: dict[str, Any]) -> str:
    # Stop running background services (pybitchat, echonet, bacnet, switchbot)
    # BEFORE reload so old threads exit on their own stop event and module
    # globals like _RUNNING are not left inconsistent.
    stopped = _stop_running_backgrounds()
    try:
        pkg_name = __package__ or "src.uagent.tools"
        # The context module is deliberately removed below. Preserve the
        # host-injected callbacks or a reload will silently reset human_ask to
        # an empty ToolCallbacks object until the host is restarted.
        old_package = sys.modules.get(pkg_name)
        old_context = sys.modules.get(pkg_name + ".context")
        preserved_callbacks = getattr(old_context, "_CALLBACKS", None)
        preserved_confirmation_callback = None
        get_confirmation_callback = getattr(
            old_package, "get_confirmation_callback", None
        )
        if callable(get_confirmation_callback):
            try:
                preserved_confirmation_callback = get_confirmation_callback()
            except Exception:
                pass
        # importlib.reload() does not recursively reload submodules, so
        # Stale code left in sys.modules would continue to be referenced by tools.
        # Remove submodules before package reload so __init__.py imports the latest code.
        for name in list(sys.modules):
            if name.startswith(pkg_name + "."):
                sys.modules.pop(name, None)
        mod = sys.modules.get(pkg_name)
        if mod is None:
            mod = importlib.import_module(pkg_name)
        importlib.reload(mod)
        # After reload, retrieve the new module from sys.modules (mod still references the old one)
        new_mod = sys.modules.get(pkg_name)
        new_context = sys.modules.get(pkg_name + ".context")
        if preserved_callbacks is not None and new_context is not None:
            new_context.init_callbacks(preserved_callbacks)
        if preserved_confirmation_callback is not None:
            set_confirmation_callback = getattr(
                new_mod, "set_confirmation_callback", None
            )
            if callable(set_confirmation_callback):
                set_confirmation_callback(preserved_confirmation_callback)
        new_mod._INITIALIZED = False
        new_mod._DYNAMIC_COMMANDS.clear()
        new_mod._load_plugins()
        new_mod._INITIALIZED = True
        msg = "System reload successful. All tools were reloaded with the latest code."
        if stopped:
            msg += " Stopped before reload: " + ", ".join(sorted(stopped)) + "."
        return make_std_response(
            True, msg, {"stopped": sorted(stopped)} if stopped else None
        )
    except Exception as e:
        return make_std_response(False, f"Error during system reload: {str(e)}")
    finally:
        _restore_runtime_boundaries()
