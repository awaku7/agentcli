from __future__ import annotations

# src/uagent/tools/skill_object_tool.py
#
# The LLM-facing surface of the object-oriented skills system
# (design 5.3, 10 PR4): one on-demand tool with an ``action``
# parameter over SkillObjectRuntime. The runtime is constructed
# fresh for every invocation from the current callbacks, so a
# session switch never leaves the tool holding a stale store, and
# prompt methods run through the production executor
# (runtime/skill_object_executor.py) built on the same callbacks.

from typing import Any, Optional

from .arg_util import get_str
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "skill_object",
        "description": _(
            "tool.description",
            default="Create and use object-oriented skill instances: create an instance of a skill that declares an object definition, list its methods, call methods, read its state, and finish it.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "skill_object",
                "skill object",
                "object skill",
                "skill instance",
                "call skill method",
            ],
        ),
        "x_search_terms_en": [
            "skill_object",
            "skill object",
            "object skill",
            "skill instance",
            "call skill method",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": _(
                        "param.action.description",
                        default="Action: create/list_methods/call/get_state/finish.",
                    ),
                },
                "skill": {
                    "type": "string",
                    "description": _(
                        "param.skill.description",
                        default="Skill name (create).",
                    ),
                },
                "instance_id": {
                    "type": "string",
                    "description": _(
                        "param.instance_id.description",
                        default="Instance ID returned by create.",
                    ),
                },
                "method": {
                    "type": "string",
                    "description": _(
                        "param.method.description",
                        default="Method name (call).",
                    ),
                },
                "inputs": {
                    "type": "object",
                    "description": _(
                        "param.inputs.description",
                        default="Method inputs as a JSON object (call).",
                    ),
                },
            },
            "required": ["action"],
        },
    },
}

_ACTIONS = ("create", "list_methods", "call", "get_state", "finish")


def _instance_payload(view: Any) -> dict[str, Any]:
    return {
        "instance_id": view.instance_id,
        "session_id": view.session_id,
        "skill_name": view.skill_name,
        "skill_dir": view.skill_dir,
        "definition_hash": view.definition_hash,
        "definition_version": view.definition_version,
        "status": view.status,
        "state_revision": view.state_revision,
        "state": view.state,
        "principal_id": view.principal_id,
        "room_id": view.room_id,
        "created_at": view.created_at,
        "updated_at": view.updated_at,
        "closed_at": view.closed_at,
    }


def _method_payload(method: Any) -> dict[str, Any]:
    return {
        "name": method.name,
        "kind": method.kind,
        "visibility": method.visibility,
        "description": method.description,
        "tools": list(method.tools),
        "input_schema": method.input_schema,
        "output_schema": method.output_schema,
        "state_update_schema": method.state_update_schema,
        "target_skill": method.target_skill,
        "target_method": method.target_method,
    }


def _missing_param(name: str) -> str:
    return make_std_response(
        False,
        _("msg.missing_param", default="Missing required parameter: %(name)s.")
        % {"name": name},
        {"error_code": "INVALID_INPUT"},
        status="invalid_args",
    )


def _error_response(exc: Exception) -> str:
    """Map a runtime failure onto the standard envelope.

    ``SkillObjectError.code`` drives the outcome class where the
    design's mapping is defined (design 5.4 + the tool standard);
    the code itself is always preserved in ``d.error_code``."""
    from ..runtime.skill_object_runtime import (
        ERROR_ACCESS_DENIED,
        ERROR_CANCELLED,
        ERROR_INVALID_INPUT,
        SkillObjectError,
    )

    if isinstance(exc, SkillObjectError):
        status: Optional[str] = {
            ERROR_INVALID_INPUT: "invalid_args",
            ERROR_ACCESS_DENIED: "denied",
            ERROR_CANCELLED: "cancelled",
        }.get(exc.code)
        data: dict[str, Any] = {"error_code": exc.code}
        if exc.issues:
            data["issues"] = [
                {
                    "code": getattr(issue, "code", ""),
                    "message": getattr(issue, "message", ""),
                    "location": getattr(issue, "location", ""),
                }
                for issue in exc.issues
            ]
        return make_std_response(False, str(exc), data, status=status)
    return make_std_response(
        False, str(exc) or type(exc).__name__, {"error_code": type(exc).__name__}
    )


def run_tool(args: dict[str, Any]) -> str:
    action = get_str(args, "action")
    if action not in _ACTIONS:
        return make_std_response(
            False,
            _("msg.unknown_action", default="Unknown action: %(action)s.")
            % {"action": action or "(missing)"},
            {"error_code": "INVALID_INPUT"},
            status="invalid_args",
        )

    cb = get_callbacks()
    if cb.session_store is None:
        return make_std_response(
            False,
            _(
                "msg.context_unavailable",
                default="The session store is not available in this context.",
            ),
            {"error_code": "DEPENDENCY_UNAVAILABLE"},
        )

    from ..runtime.skill_object_executor import make_prompt_executor
    from ..runtime.skill_object_runtime import (
        ERROR_ACCESS_DENIED,
        SkillObjectError,
        SkillObjectRuntime,
        _resolve_target_skill_dir,
    )

    runtime = SkillObjectRuntime(
        cb.session_store,
        prompt_executor=make_prompt_executor(cb, store=cb.session_store),
    )

    try:
        if action == "create":
            skill = get_str(args, "skill")
            if not skill:
                return _missing_param("skill")
            if not cb.session_id:
                return make_std_response(
                    False,
                    _(
                        "msg.no_session",
                        default="No active session is available in this context.",
                    ),
                    {"error_code": "DEPENDENCY_UNAVAILABLE"},
                )
            skill_dir = _resolve_target_skill_dir(skill, None)
            view = runtime.create(skill_dir, session_id=cb.session_id, roots=None)
            return make_std_response(
                True,
                _(
                    "msg.created",
                    default="Created instance %(instance_id)s of skill %(skill)s.",
                )
                % {"instance_id": view.instance_id, "skill": view.skill_name},
                _instance_payload(view),
            )

        instance_id = get_str(args, "instance_id")
        if not instance_id:
            return _missing_param("instance_id")

        # Argument validation precedes the ownership check: a call
        # missing its method is an invalid-args failure regardless
        # of which instance it named.
        if action == "call" and not get_str(args, "method"):
            return _missing_param("method")

        # Session ownership (design 5/6): an instance belongs to the
        # session that created it. The runtime itself is session-
        # agnostic after create (composition delegates inside one
        # session), so the LLM-facing surface -- the place that HAS
        # a current session -- must reject every non-create action
        # naming another session's instance before dispatching it,
        # or a session switch would expose / mutate the previous
        # session's private state. Fail closed when there is no
        # current session to check against.
        if not cb.session_id:
            return make_std_response(
                False,
                _(
                    "msg.no_session",
                    default="No active session is available in this context.",
                ),
                {"error_code": "DEPENDENCY_UNAVAILABLE"},
            )
        owner_view = runtime.get_state(instance_id)
        if owner_view.session_id != cb.session_id:
            raise SkillObjectError(
                ERROR_ACCESS_DENIED,
                f"skill object instance belongs to a different session: "
                f"{instance_id}",
            )

        if action == "list_methods":
            methods = runtime.list_methods(instance_id)
            return make_std_response(
                True,
                _(
                    "msg.methods",
                    default="%(count)s methods on instance %(instance_id)s.",
                )
                % {"count": str(len(methods)), "instance_id": instance_id},
                {
                    "instance_id": instance_id,
                    "methods": [_method_payload(m) for m in methods],
                },
            )

        if action == "call":
            method = get_str(args, "method")
            if not method:
                return _missing_param("method")
            inputs = args.get("inputs")
            outcome = runtime.call(instance_id, method, inputs)
            return make_std_response(
                True,
                _(
                    "msg.called",
                    default="Called method %(method)s on instance %(instance_id)s.",
                )
                % {"method": method, "instance_id": instance_id},
                outcome,
            )

        if action == "get_state":
            view = owner_view
            return make_std_response(
                True,
                _(
                    "msg.state",
                    default="State of instance %(instance_id)s.",
                )
                % {"instance_id": instance_id},
                _instance_payload(view),
            )

        # action == "finish"
        view = runtime.finish(instance_id)
        return make_std_response(
            True,
            _(
                "msg.finished",
                default="Finished instance %(instance_id)s.",
            )
            % {"instance_id": instance_id},
            _instance_payload(view),
        )
    except Exception as exc:
        return _error_response(exc)
