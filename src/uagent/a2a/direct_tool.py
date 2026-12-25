"""One tool call without a model: the server side of an SDK's tool call.

``POST /agui/run`` with ``toolCall`` runs exactly one tool as an AG-UI
run.  It goes through the same dispatcher, under the same execution
profile, as a call the agent makes, so the configured policy, the
confirmations (answered by the client), the client's PreToolUse hooks,
the sandbox and cancellation all apply.  A direct call can do nothing
that the agent could not do on this server.

The call belongs to no conversation: it is not a session, and later runs
do not see it.  Its arguments and its result are not stored with the task.
"""

from __future__ import annotations

import json
import os
from typing import Any

from .engine import (
    _SESSION_ATTACH_LOCK,
    _a2a_task_authorization_is_current,
    _a2a_task_cancelled_while_waiting,
    _bound_sandbox_mode,
    _mark_current_lifecycle_failed_if_error,
    _trusted_a2a_task_scope,
)
from .run_identity import (
    A2ARunIdentityError,
    a2a_run_turn_context,
    call_with_a2a_run_turn,
)

# These act on a conversation or on the model's tool list, and a direct
# call has neither.
CONVERSATION_ONLY_TOOLS = frozenset(
    {
        "finish_skill",
        "human_ask",
        "session_resume",
        "skills_load",
        "tool_catalog",
        "tool_load",
        "unload_tool",
        # Jobs of the agent that is having the conversation.
        "cancel_sub_agent_job",
        "get_sub_agent_job",
        "send_sub_agent_message",
        "spawn_sub_agent",
        "wait_sub_agent_job",
    }
)

_CANCELLED = {
    "code": "CANCELLED",
    "message": "The tool call was cancelled before it started.",
}


def _function_of(spec: Any) -> dict[str, Any]:
    function = spec.get("function") if isinstance(spec, dict) else None
    return function if isinstance(function, dict) else {}


def _unloaded_specs() -> list[dict[str, Any]]:
    """Tools the model would first have to look up with ``tool_catalog``."""
    from ..tools import is_computer_use_conflict
    from ..tools._tool_load_util import _find_tool_modules, is_tool_loadable

    specs = []
    for _name, module in _find_tool_modules(skip_lazy=True):
        spec = getattr(module, "TOOL_SPEC", None)
        if (
            isinstance(spec, dict)
            and not is_computer_use_conflict(spec)
            and is_tool_loadable(spec, module)
        ):
            specs.append(spec)
    return specs


def list_direct_tools(sandbox_mode: str) -> list[dict[str, Any]]:
    """Name, description and input schema of every tool a client may call."""
    from .. import tools
    from ..runtime.execution_broker import (
        SecurityProfile,
        execution_profile,
        is_computer_use_tool_name,
    )

    sandboxed = sandbox_mode != "off"
    with execution_profile(
        SecurityProfile.REMOTE,
        sandbox_enabled=sandboxed,
        remote_host_execution=not sandboxed,
    ):
        specs = list(tools.get_tool_specs())
        if not sandboxed:
            specs += _unloaded_specs()

    found: dict[str, dict[str, Any]] = {}
    for function in map(_function_of, specs):
        name = str(function.get("name") or "")
        if (
            not name
            or name in found
            or name in CONVERSATION_ONLY_TOOLS
            or is_computer_use_tool_name(name)
        ):
            continue
        schema = function.get("parameters")
        found[name] = {
            "name": name,
            "description": str(function.get("description") or ""),
            "inputSchema": (
                schema
                if isinstance(schema, dict)
                else {"type": "object", "properties": {}}
            ),
        }
    return [found[name] for name in sorted(found)]


def _dispatch(name: str, args: dict[str, Any], call_id: str) -> dict[str, str]:
    """Run the tool, report it to the bound event sink, return its result."""
    from .. import tools
    from ..llm_flow_helpers import (
        _fire_tool_hooks,
        _notify_tool_event,
        _strip_inline_binary_payloads,
        _tool_result_attachments,
        _tool_result_status,
    )

    _notify_tool_event(
        {"phase": "start", "name": name, "call_id": call_id, "args": args}
    )
    _fire_tool_hooks("PreToolUse", name)
    try:
        raw = tools.run_tool(name, dict(args), display_call_id=call_id)
        _fire_tool_hooks("PostToolUse", name)
    except (Exception, SystemExit) as exc:
        _fire_tool_hooks("PostToolUseFailure", name)
        raw = f"[tool runtime error] {type(exc).__name__}: {exc}"

    content = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    try:
        parsed = json.loads(content)
    except ValueError:
        parsed = None
    attachments = None
    if isinstance(parsed, dict):
        # Files travel as attachments of the result event, not as text.
        attachments = _tool_result_attachments(parsed)
        stripped = _strip_inline_binary_payloads(parsed)
        if stripped != parsed:
            content = json.dumps(stripped, ensure_ascii=False)
    status = _tool_result_status(parsed if isinstance(parsed, dict) else content)
    _notify_tool_event(
        {
            "phase": "result",
            "name": name,
            "call_id": call_id,
            "status": status,
            "summary": content,
            "attachments": attachments,
        }
    )
    return {"status": status, "content": content}


def _run_in_turn(
    task_id: str, name: str, args: dict[str, Any]
) -> tuple[dict[str, str] | None, dict[str, Any] | None]:
    from .. import core, util_tools
    from ..runtime.session_store import (
        attach_opt_in_session_store,
        detach_opt_in_session_store,
    )

    # The session store is process-wide state; as for an agent turn, one
    # attached task runs at a time, so that the policy audit of this call
    # cannot land in another task's session.
    with _SESSION_ATTACH_LOCK:
        if _a2a_task_cancelled_while_waiting():
            return None, dict(_CANCELLED)
        store, session_id = attach_opt_in_session_store(
            core, project_path=os.getcwd(), entry_point="a2a"
        )
        if store is not None:
            try:
                return _run_attached(
                    task_id, name, args, str(session_id or ""), core, util_tools
                )
            finally:
                detach_opt_in_session_store(core)
    return _run_attached(task_id, name, args, "", core, util_tools)


def _run_attached(
    task_id: str,
    name: str,
    args: dict[str, Any],
    session_id: str,
    core: Any,
    util_tools: Any,
) -> tuple[dict[str, str] | None, dict[str, Any] | None]:
    from ..runtime.execution_broker import SecurityProfile, execution_profile
    from ..runtime.mxc_backend import current_session_manager
    from ..tools import _ensure_loaded

    util_tools.init_tools_callbacks(core, frontend="a2a")
    scope = _trusted_a2a_task_scope(task_id, os.getcwd())
    sandboxed = _bound_sandbox_mode() != "off"
    manager = current_session_manager() if sandboxed else None
    if not sandboxed:
        # The dispatcher refuses tools that are not registered yet. An agent
        # turn registers them when it lists its tools for the model.
        _ensure_loaded()
    if manager is not None:
        manager.activate_scope(scope)
    try:
        with execution_profile(
            SecurityProfile.REMOTE,
            sandbox_enabled=sandboxed,
            scope=scope,
            authorization_check=lambda: _a2a_task_authorization_is_current(scope),
            remote_host_execution=not sandboxed,
        ):
            if _a2a_task_cancelled_while_waiting():
                return None, dict(_CANCELLED)
            result = call_with_a2a_run_turn(
                _dispatch, name, args, f"direct-{task_id}", session_id=session_id
            )
            return result, None
    finally:
        if manager is not None:
            manager.close_scope(scope)


def run_direct_tool(
    *, task_id: str, name: str, args: dict[str, Any]
) -> tuple[dict[str, str] | None, dict[str, Any] | None]:
    """Run one tool call as the task ``task_id``: (result, error).

    ``result`` is ``{"status", "content"}``, also when the tool itself
    failed or was refused. ``error`` means that the call could not be made.
    """
    try:
        with a2a_run_turn_context():
            result, error = _run_in_turn(task_id, name, args)
    except A2ARunIdentityError as exc:
        result, error = None, {"code": "FAILED_PRECONDITION", "message": str(exc)}
    _mark_current_lifecycle_failed_if_error(error)
    return result, error


def finished_message(status: str) -> dict[str, Any]:
    """What the task keeps: that the call ended, not what it returned."""
    return {
        "role": "assistant",
        "content": f"Tool call finished: {status}",
    }
