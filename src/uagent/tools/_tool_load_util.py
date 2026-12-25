from __future__ import annotations

"""Shared per-tool dynamic discovery, loading, and pinning utilities."""

import importlib
import os
import pkgutil
import sys
import threading
from collections.abc import Iterable
from typing import Any

# Track individually loaded tools and remaining uses (persists across plugin reloads)
# value: remaining uses (-1 = unlimited, 0 = expired, >0 = countdown)
_LOADED_SINGLE_TOOLS: dict[str, int] = {}
# Decreasing negative sequence so newly loaded tools sort first.
_SINGLE_LOAD_SEQ: int = 0

# Per-tool dynamic auto-unload thresholds and Fibonacci state.
# value: (current_threshold, fib_prev, fib_current)
# bump_threshold() adds fib_current and advances the Fibonacci pair.
_TOOL_DYNAMIC_THRESHOLDS: dict[str, tuple[int, int, int]] = {}

# Tools pinned against auto-unload (name -> reason).
# Used by long-lived tools such as browser_playwright while sessions are active.
_PINNED_TOOLS: dict[str, str] = {}

# Owner-scoped tool leases for object-skill instances (design 7.1):
# tool name -> {owning instance id -> reference count}. A lease
# keeps a tool loaded for one instance only; it is independent of
# the legacy process-wide pins above, so one instance finishing can
# never unpin a tool another instance (or a legacy skill) still
# holds. The count is per owner because overlapping calls on the
# SAME instance each acquire and release independently: one call
# finishing must not drop the protection another in-flight call on
# that instance still needs.
_TOOL_LEASES: dict[str, dict[str, int]] = {}
_TOOL_LEASES_LOCK = threading.Lock()


def get_enabled_tool_names() -> list[str]:
    """Return a sorted list of all currently enabled tool names."""
    from . import TOOL_SPECS

    names: list[str] = []
    for spec in TOOL_SPECS:
        func = spec.get("function", {})
        name = func.get("name") if isinstance(func, dict) else None
        if name:
            names.append(str(name))
    names.sort()
    return names


_LAZY_MODULE_NAMES: set[str] = set()


def _is_lazy_module(mname: str) -> bool:
    """Check if a tool module has LAZY_LOAD = True by scanning its source."""
    pkg_dir = os.path.dirname(__file__)
    filepath = os.path.join(pkg_dir, f"{mname}.py")
    if not os.path.isfile(filepath):
        return False
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            for line in f:
                if "LAZY_LOAD" in line and "True" in line:
                    return True
                # Stop scanning after module-level definitions
                if line.startswith(("def ", "class ", "TOOL_SPEC")):
                    break
    except Exception:
        return False
    return False


def _find_tool_modules(skip_lazy: bool = False) -> list[tuple[str, Any]]:
    """Return (module_name, module) pairs for all discoverable tool modules.

    If skip_lazy is True, modules with LAZY_LOAD = True are not imported
    (used for catalog discovery without importing heavy dependencies).

    Plugins registered from the tool manifest and not imported yet are
    returned as ``ManifestModuleView`` objects: they expose the cached
    ``TOOL_SPEC``/``TOOL_SPEC_2``/``TOOL_SPEC_3`` and import the real module
    only when another attribute is read.
    """
    from ._manifest import ManifestModuleView

    try:
        # Populated by plugin loading. Do not trigger loading from here: this
        # function may run while plugins are being imported. Before the first
        # load the dict is empty and every module is imported, as before.
        from . import _MANIFEST_VIEWS

        manifest_views = dict(_MANIFEST_VIEWS)
    except Exception:
        manifest_views = {}
    pkg_dir = os.path.dirname(__file__)
    results: list[tuple[str, Any]] = []
    for m in pkgutil.iter_modules([pkg_dir]):
        mname = m.name
        # Skip utility/private modules and non-tool files
        if mname.startswith("_") or mname in ("context",):
            continue
        if not mname.endswith("_tool"):
            continue
        if skip_lazy and _is_lazy_module(mname):
            continue
        mod_name = f"uagent.tools.{mname}"
        try:
            # Do NOT reload existing modules here.
            # Reload wipes module-level state (e.g. browser sessions).
            if mod_name in sys.modules:
                mod = sys.modules[mod_name]
            elif mname in manifest_views:
                mod = ManifestModuleView(mod_name, manifest_views[mname])
            else:
                mod = importlib.import_module(mod_name)
            results.append((mname, mod))
        except Exception:
            continue
    return results


def is_tool_loadable(spec: dict[str, Any] | None, mod: Any = None) -> bool:
    """Return whether a tool can be dynamically loaded."""
    if not isinstance(spec, dict):
        return False
    try:
        if int(spec.get("tool_level", 0)) == -1:
            return False
    except (TypeError, ValueError):
        return False
    if mod is not None and getattr(mod, "LOAD_DISABLED_REASON", ""):
        return False
    checker = getattr(mod, "is_loadable", None) if mod is not None else None
    if callable(checker):
        try:
            return bool(checker())
        except Exception:
            return False
    return True


def with_on_demand_tool_specs(specs: Iterable[Any]) -> list[Any]:
    """Return ``specs`` plus the tools that are only loaded when they are called.

    Native tool search needs every schema. All of them are registered when the
    process starts with such a model, but not when the model was changed later.
    ``run_tool`` loads a tool on its first call.
    """
    from . import (
        _EMBEDDED_EXCLUDED_TOOLS,
        _filter_sub_agent_job_tools,
        _is_embedded_mode,
        is_computer_use_conflict,
    )
    from ..runtime.execution_broker import current_sandbox_enabled

    offered = list(specs)
    if current_sandbox_enabled():
        # Only the tools of the sandbox worker can run.
        return offered

    def name_of(spec: Any) -> str:
        function = spec.get("function") if isinstance(spec, dict) else None
        return str(function.get("name") or "") if isinstance(function, dict) else ""

    known = {name_of(spec) for spec in offered}
    if _is_embedded_mode():
        known |= set(_EMBEDDED_EXCLUDED_TOOLS)
    missing = []
    for _module_name, mod in _find_tool_modules():
        spec = getattr(mod, "TOOL_SPEC", None)
        name = name_of(spec)
        if (
            name
            and name not in known
            and is_tool_loadable(spec, mod)
            and not is_computer_use_conflict(spec)
        ):
            known.add(name)
            missing.append(spec)
    return offered + _filter_sub_agent_job_tools(missing)


# Sequence for tools loaded with ``append=True``: positive, so they sort
# after every newest-first single load (negative sequences) but still before
# the static tools.
_APPEND_LOAD_SEQ = 0


def enable_single_tool(
    tool_name: str, initial_threshold: int = 5, *, append: bool = False
) -> bool:
    """Enable a single tool by name (regardless of its configured load level).

    Args:
        tool_name: Name of the tool to load.
        initial_threshold: Initial auto-unload threshold in rounds.
                           Default is 5.
        append: Place the tool after the other individually loaded tools
                instead of in front of them, so a tool the host loads on its
                own does not change the order of the tools the user chose.

    Returns True if found and loaded.
    """
    from . import _register_tool_module

    for mname, mod in _find_tool_modules():
        spec = getattr(mod, "TOOL_SPEC", None)
        if not isinstance(spec, dict):
            continue
        func_info = spec.get("function", {})
        if not isinstance(func_info, dict):
            continue
        if func_info.get("name") != tool_name:
            continue

        if not is_tool_loadable(spec, mod):
            return False

        # Reload only the matched tool module so source edits apply without
        # restarting the process, while avoiding wipe of unrelated module state.
        mod_name = f"uagent.tools.{mname}"
        try:
            # Reload shared helpers first when present (e.g. bacnet_shared).
            base = mname[: -len("_tool")] if mname.endswith("_tool") else mname
            shared_mod_name = f"uagent.tools.{base}_shared" if base else ""
            if shared_mod_name:
                try:
                    if shared_mod_name in sys.modules:
                        importlib.reload(sys.modules[shared_mod_name])
                    else:
                        importlib.import_module(shared_mod_name)
                except Exception:
                    pass
            if mod_name in sys.modules:
                mod = importlib.reload(sys.modules[mod_name])
            else:
                mod = importlib.import_module(mod_name)
            spec = getattr(mod, "TOOL_SPEC", None)
            if not isinstance(spec, dict):
                return False
            func_info = spec.get("function", {})
            if not isinstance(func_info, dict) or func_info.get("name") != tool_name:
                return False
            if not is_tool_loadable(spec, mod):
                return False
        except Exception:
            return False

        # Force tool_level to 0 and register near the front of the tool list.
        # Use x_single_load_seq (not load_order=-1) so we do not collide with
        # static core tools that already declare load_order: -1.
        global _SINGLE_LOAD_SEQ, _APPEND_LOAD_SEQ
        if append:
            _APPEND_LOAD_SEQ += 1
            load_seq = _APPEND_LOAD_SEQ
        else:
            _SINGLE_LOAD_SEQ -= 1
            load_seq = _SINGLE_LOAD_SEQ
        spec["tool_level"] = 0
        spec["disabled"] = False
        spec["x_single_load_seq"] = load_seq
        # Value = productive-round index when loaded (for auto-unload grace).
        # Empty LLM rounds must not age this counter.
        _loaded_round = 0
        try:
            from uagent.uagent_llm import _auto_unload_state

            _loaded_round = int(_auto_unload_state().productive_rounds)
        except Exception:
            try:
                from uagent.uagent_llm import _auto_unload_state

                _loaded_round = int(_auto_unload_state().total_rounds)
            except Exception:
                _loaded_round = 0
        _LOADED_SINGLE_TOOLS[tool_name] = _loaded_round
        _TOOL_DYNAMIC_THRESHOLDS[tool_name] = (initial_threshold, 0, 1)
        mod_name = f"uagent.tools.{mname}"
        try:
            registered = _register_tool_module(mod, mod_name)
        except Exception:
            registered = False
        if not registered:
            # Registration was refused (e.g. embedded mode excludes management
            # tools such as tool_catalog). Do not leave stale single-load
            # state behind: a later normal-mode reload would otherwise treat
            # the tool as individually loaded and register it.
            _LOADED_SINGLE_TOOLS.pop(tool_name, None)
            _TOOL_DYNAMIC_THRESHOLDS.pop(tool_name, None)
            return False

        # tool_load must only report success when the tool is actually visible
        # to the LLM on the next request.
        try:
            from . import get_tool_specs

            visible = False
            for _spec in get_tool_specs() or []:
                if not isinstance(_spec, dict):
                    continue
                _fn = _spec.get("function") or {}
                if isinstance(_fn, dict) and _fn.get("name") == tool_name:
                    visible = True
                    break
                if _spec.get("name") == tool_name:
                    visible = True
                    break
            return visible
        except Exception:
            return False

    return False


def get_threshold(tool_name: str) -> int:
    """Return the current auto-unload threshold for a tool (in rounds).

    Returns 0 if the tool is not tracked (no auto-unload).
    """
    data = _TOOL_DYNAMIC_THRESHOLDS.get(tool_name)
    if data is None:
        return 0
    return data[0]


def bump_threshold(tool_name: str, max_threshold: int = 30) -> None:
    """Increase the auto-unload threshold using Fibonacci increments.

    Adds fib_current to the threshold, then advances the Fibonacci pair.
    Caps at max_threshold (default 20).
    """
    data = _TOOL_DYNAMIC_THRESHOLDS.get(tool_name)
    if data is None:
        return
    current, fib_prev, fib_cur = data
    increment = fib_cur
    new_threshold = min(current + increment, max_threshold)
    _TOOL_DYNAMIC_THRESHOLDS[tool_name] = (new_threshold, fib_cur, fib_prev + fib_cur)


def pin_tool(tool_name: str, reason: str = "") -> bool:
    """Prevent *tool_name* from being auto-unloaded.

    Returns True if the pin was newly set or the reason was updated.
    """
    name = str(tool_name or "").strip()
    if not name:
        return False
    _PINNED_TOOLS[name] = str(reason or "")
    return True


def unpin_tool(tool_name: str) -> bool:
    """Allow *tool_name* to be auto-unloaded again.

    Returns True if a pin was removed.
    """
    name = str(tool_name or "").strip()
    if not name:
        return False
    return _PINNED_TOOLS.pop(name, None) is not None


def is_tool_pinned(tool_name: str) -> bool:
    """Return True if *tool_name* is currently pinned against auto-unload.

    A tool counts as pinned when a legacy pin exists OR at least one
    object-skill instance holds an active lease on it (design 7.1)."""
    name = str(tool_name or "").strip()
    if not name:
        return False
    with _TOOL_LEASES_LOCK:
        leased = bool(_TOOL_LEASES.get(name))
    return name in _PINNED_TOOLS or leased


def list_pinned_tools() -> dict[str, str]:
    """Return a copy of pinned tools mapping (name -> reason).

    This is the legacy pin view only; instance leases are reported
    separately by :func:`list_tool_leases`."""
    return dict(_PINNED_TOOLS)


def acquire_tool_lease(tool_name: str, instance_id: str) -> bool:
    """Acquire an owner-scoped lease keeping *tool_name* loaded for
    one object-skill instance (design 7.1).

    Leases are reference-counted per owner: every acquisition must
    be balanced by one release, so overlapping calls on the same
    instance each hold their own reference and one call finishing
    cannot unpin a tool another in-flight call still needs. Returns
    True when the lease is held after the call."""
    name = str(tool_name or "").strip()
    owner = str(instance_id or "").strip()
    if not name or not owner:
        return False
    with _TOOL_LEASES_LOCK:
        owners = _TOOL_LEASES.setdefault(name, {})
        owners[owner] = owners.get(owner, 0) + 1
    return True


def release_tool_lease(tool_name: str, instance_id: str) -> bool:
    """Release one reference to an instance's lease on *tool_name*.

    Only one of the owning instance's references is dropped; the
    lease itself is removed when its count reaches zero. Legacy
    pins and other instances' leases are untouched. Returns True
    if a reference was released."""
    name = str(tool_name or "").strip()
    owner = str(instance_id or "").strip()
    if not name or not owner:
        return False
    with _TOOL_LEASES_LOCK:
        owners = _TOOL_LEASES.get(name)
        if not owners or owner not in owners:
            return False
        remaining = owners[owner] - 1
        if remaining > 0:
            owners[owner] = remaining
        else:
            del owners[owner]
            if not owners:
                del _TOOL_LEASES[name]
    return True


def release_tool_leases_for_instance(instance_id: str) -> list[str]:
    """Release every lease held by one instance, regardless of its
    reference counts; returns the tool names that were released.
    Used when an instance finishes."""
    owner = str(instance_id or "").strip()
    if not owner:
        return []
    released: list[str] = []
    with _TOOL_LEASES_LOCK:
        for name in list(_TOOL_LEASES):
            owners = _TOOL_LEASES[name]
            if owner in owners:
                del owners[owner]
                released.append(name)
                if not owners:
                    del _TOOL_LEASES[name]
    return sorted(released)


def list_tool_leases() -> dict[str, list[str]]:
    """Return a copy of active leases (tool name -> sorted owner
    instance ids). This is the lease detail view; the legacy
    :func:`list_pinned_tools` output is unchanged."""
    with _TOOL_LEASES_LOCK:
        return {name: sorted(owners) for name, owners in _TOOL_LEASES.items() if owners}


def disable_single_tool(tool_name: str, force: bool = False) -> bool:
    """Unload a single tool by name. Returns True if found and removed.

    Pinned tools are skipped unless *force* is True.
    On success, also clears management-loop load streaks for this target so
    auto-unload (which never emits unload_tool) does not leave a stale count.
    """
    if not force and is_tool_pinned(tool_name):
        return False
    _LOADED_SINGLE_TOOLS.pop(tool_name, None)
    _TOOL_DYNAMIC_THRESHOLDS.pop(tool_name, None)
    if force:
        _PINNED_TOOLS.pop(tool_name, None)
    from . import TOOL_SPECS, _RUNNERS, _sort_registered_tools

    found = False
    for i, spec in enumerate(TOOL_SPECS):
        if spec.get("function", {}).get("name") == tool_name:
            TOOL_SPECS.pop(i)
            found = True
            break
    _RUNNERS.pop(tool_name, None)
    if found:
        _sort_registered_tools()
        try:
            from ..uagent_llm import clear_mgmt_load_streak

            clear_mgmt_load_streak(tool_name)
        except Exception:
            # Avoid import/cycle failures blocking unload itself.
            pass
    return found
