from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from ..scheduler import (
    SCHEDULE_TYPE_ONCE,
    ScheduleItem,
    SchedulerStore,
    format_iso_datetime,
    parse_iso_datetime,
    utc_now,
    scheduler_instance_id,
)
from ..runtime.turn_time_zone import as_turn_time
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .os_scheduler_helper import (
    create_os_schedule,
    delete_os_schedule,
    list_os_schedules,
)

_ = make_tool_translator(__file__)

BUSY_LABEL = False

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "tool_level": 1,
    "function": {
        "name": "set_timer",
        "description": _(
            "tool.description",
            default="Displays a message after a specified number of seconds. Optionally, an automatic message can be input into the LLM. Supports OS-level scheduling (schtasks/at) with os_persist=True.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "set_timer",
                "set timer",
                "timer",
                "reminder",
                "alarm",
                "delay",
                "os schedule",
                "schtasks",
                "cron",
            ],
        ),
        "x_search_terms_en": [
            "set_timer",
            "set timer",
            "timer",
            "reminder",
            "alarm",
            "delay",
            "os schedule",
            "schtasks",
            "cron",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["create", "delete", "list"],
                    "description": _(
                        "param.action.description",
                        default="Action to perform: create (default), delete, or list.",
                    ),
                },
                "seconds": {
                    "type": "integer",
                    "description": _(
                        "param.seconds.description",
                        default="Timer duration in seconds (required for action=create).",
                    ),
                },
                "message": {
                    "type": "string",
                    "description": _(
                        "param.message.description",
                        default="Message to display upon completion.",
                    ),
                },
                "on_timeout_prompt": {
                    "type": "string",
                    "description": _(
                        "param.on_timeout_prompt.description",
                        default="Automatic input for the LLM upon timeout.",
                    ),
                    "nullable": True,
                },
                "os_persist": {
                    "type": "boolean",
                    "description": _(
                        "param.os_persist.description",
                        default="Register with the OS scheduler (schtasks on Windows, at on Linux/macOS). Timer fires even if uag is not running.",
                    ),
                },
                "job_name": {
                    "type": "string",
                    "description": _(
                        "param.job_name.description",
                        default="Job name (required for OS action=delete, auto-generated for OS action=create).",
                    ),
                },
                "schedule_id": {
                    "type": "string",
                    "description": _(
                        "param.schedule_id.description",
                        default="Internal schedule ID (required to delete an in-process timer).",
                    ),
                },
                "required_tools": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": _(
                        "param.required_tools.description",
                        default="Tool names that must be loaded and protected while this timer's LLM run executes.",
                    ),
                },
                "execution_mode": {
                    "type": "string",
                    "enum": ["llm", "direct"],
                    "description": _(
                        "param.execution_mode.description",
                        default="Run through the LLM (llm) or execute one explicit tool directly (direct).",
                    ),
                },
                "target_tool": {
                    "type": "string",
                    "description": _(
                        "param.target_tool.description",
                        default="Tool name for execution_mode=direct, for example 'excel_ops'.",
                    ),
                },
                "target_args": {
                    "type": "object",
                    "description": _(
                        "param.target_args.description",
                        default="Arguments passed to target_tool for execution_mode=direct.",
                    ),
                },
            },
        },
    },
}


def run_tool(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "create").strip().lower()

    if action == "list":
        return _run_list()

    if action == "delete":
        return _run_delete(args)

    return _run_create(args)


def _run_create(args: dict[str, Any]) -> str:
    raw_seconds = args.get("seconds", 0)

    try:
        seconds = int(raw_seconds)
    except Exception:
        return make_std_response(
            False,
            _(
                "err.seconds_invalid",
                default="[set_timer error] seconds could not be interpreted as an integer: {raw}",
            ).format(raw=repr(raw_seconds)),
            status="invalid_args",
        )

    if seconds < 0:
        return make_std_response(
            False,
            _(
                "err.seconds_negative",
                default="[set_timer error] seconds must be 0 or greater: {val}",
            ).format(val=seconds),
            status="invalid_args",
        )

    raw_message = args.get("message")
    message = (
        _("msg.default_timer_done", default="Timer finished")
        if raw_message is None
        else str(raw_message)
    )
    on_timeout_prompt = args.get("on_timeout_prompt")
    llm_prompt = "" if on_timeout_prompt is None else str(on_timeout_prompt)
    raw_required_tools = args.get("required_tools") or []
    if isinstance(raw_required_tools, str):
        required_tools = (
            [raw_required_tools.strip()] if raw_required_tools.strip() else []
        )
    elif isinstance(raw_required_tools, (list, tuple, set, frozenset)):
        required_tools = [
            str(name).strip() for name in raw_required_tools if str(name).strip()
        ]
    else:
        required_tools = []

    execution_mode = str(args.get("execution_mode") or "llm").strip().lower()
    if execution_mode not in {"llm", "direct"}:
        return make_std_response(
            False,
            _(
                "err.execution_mode_invalid",
                default="[set_timer error] execution_mode must be 'llm' or 'direct'",
            ),
            status="invalid_args",
        )
    target_tool = str(args.get("target_tool") or "").strip()
    target_args = args.get("target_args") or {}
    if isinstance(target_args, str):
        try:
            target_args = json.loads(target_args)
        except (TypeError, ValueError):
            return make_std_response(
                False,
                _(
                    "err.target_args_json",
                    default="[set_timer error] target_args must be a JSON object",
                ),
                status="invalid_args",
            )
    if not isinstance(target_args, dict):
        return make_std_response(
            False,
            _(
                "err.target_args_type",
                default="[set_timer error] target_args must be an object",
            ),
            status="invalid_args",
        )
    if execution_mode == "direct" and not target_tool:
        return make_std_response(
            False,
            _(
                "err.target_tool_required",
                default="[set_timer error] target_tool is required for execution_mode=direct",
            ),
            status="invalid_args",
        )

    os_persist = bool(args.get("os_persist", False))

    if os_persist:
        if execution_mode == "direct":
            return make_std_response(
                False,
                _(
                    "err.direct_os_persist",
                    default="[set_timer error] direct execution is not supported with os_persist=True",
                ),
                status="invalid_args",
            )
        return _run_create_os(seconds, message, llm_prompt, required_tools)
    return _run_create_internal(
        seconds,
        message,
        llm_prompt,
        required_tools,
        execution_mode=execution_mode,
        target_tool=target_tool,
        target_args=target_args,
    )


def _local_time(when: datetime) -> str:
    """A time as the user reads it; times are stored in UTC."""
    return as_turn_time(when).isoformat(sep=" ", timespec="seconds")


def _current_session_id() -> str:
    """Return the active conversation session without making it ownership."""
    try:
        from .. import core

        return str(
            getattr(core, "_session_store_active_id", "")
            or getattr(core, "session_id", "")
            or ""
        ).strip()
    except Exception:
        return ""


def _run_create_internal(
    seconds: int,
    message: str,
    llm_prompt: str,
    required_tools: list[str],
    *,
    execution_mode: str = "llm",
    target_tool: str = "",
    target_args: dict[str, Any] | None = None,
) -> str:
    schedule = ScheduleItem(
        id=str(uuid4()),
        type=SCHEDULE_TYPE_ONCE,
        at=format_iso_datetime(utc_now() + timedelta(seconds=seconds)),
        message=message,
        llm_prompt=llm_prompt,
        interval_sec=0,
        required_tools=required_tools,
        execution_mode=execution_mode,
        target_tool=target_tool,
        target_args=dict(target_args or {}),
        owner_instance_id=scheduler_instance_id(),
        session_id=_current_session_id(),
        enabled=True,
    )
    SchedulerStore().add_item(schedule)

    return make_std_response(
        True,
        _(
            "out.ok_internal",
            default="[set_timer] Timer set for {seconds} seconds: {message} (schedule_id={schedule_id}, on_timeout_prompt={prompt})",
        ).format(
            seconds=seconds,
            message=message,
            schedule_id=schedule.id,
            prompt=repr(llm_prompt or None),
        ),
        {"schedule_id": schedule.id},
    )


def _run_create_os(
    seconds: int,
    message: str,
    llm_prompt: str,
    required_tools: list[str],
) -> str:
    from ..env_utils import env_get
    import os as _os

    at_dt = utc_now() + timedelta(seconds=seconds)
    workdir = env_get("UAGENT_WORKDIR") or _os.getcwd()
    result = create_os_schedule(
        at_dt=at_dt,
        enable_tools=required_tools,
        message=message,
        on_timeout_prompt=llm_prompt,
        workdir=workdir,
        session_id=_current_session_id(),
        cwd=_os.getcwd(),
    )

    if result.get("ok"):
        return make_std_response(
            True,
            _(
                "out.ok_os",
                default="[set_timer] OS schedule created: {job_name}. Fires at {at}. Command: {cmd}",
            ).format(
                job_name=result["job_name"],
                at=_local_time(at_dt),
                cmd=result.get("raw_output", ""),
            ),
            {"job_name": result["job_name"]},
        )
    else:
        return make_std_response(
            False,
            _(
                "err.os_schedule_failed",
                default="[set_timer error] Failed to create OS schedule: {msg}",
            ).format(msg=result.get("message", "Unknown error")),
            status="timeout" if result.get("st") == "tout" else None,
        )


def _run_delete(args: dict[str, Any]) -> str:
    schedule_id = str(args.get("schedule_id") or "").strip()
    if schedule_id:
        deleted = SchedulerStore().delete_item(schedule_id)
        if deleted:
            return make_std_response(
                True,
                _(
                    "out.internal_delete_ok",
                    default="[set_timer] Internal schedule deleted: {schedule_id}",
                ).format(schedule_id=schedule_id),
                {"schedule_id": schedule_id},
            )
        return make_std_response(
            False,
            _(
                "err.internal_delete_not_found",
                default="[set_timer error] Internal schedule not found: {schedule_id}",
            ).format(schedule_id=schedule_id),
        )

    job_name = str(args.get("job_name") or "").strip()
    if not job_name:
        return make_std_response(
            False,
            _(
                "err.job_name_required",
                default="[set_timer error] job_name is required for action=delete.",
            ),
            status="invalid_args",
        )

    result = delete_os_schedule(job_name)

    if result.get("ok"):
        return make_std_response(
            True,
            _(
                "out.delete_ok",
                default="[set_timer] OS schedule deleted: {job_name}",
            ).format(job_name=job_name),
            {"job_name": job_name},
        )
    else:
        return make_std_response(
            False,
            _(
                "err.delete_failed",
                default="[set_timer error] Failed to delete OS schedule: {msg}",
            ).format(msg=result.get("message", "Unknown error")),
            status="timeout" if result.get("st") == "tout" else None,
        )


def _run_list() -> str:
    internal = SchedulerStore().list_items()
    os_schedules = list_os_schedules()
    if not internal and not os_schedules:
        return make_std_response(
            True,
            _(
                "out.list_empty",
                default="[set_timer] No schedules found.",
            ),
            {"internal": [], "os": []},
        )

    lines: list[str] = [_("out.list_header", default="[set_timer] Schedules:")]
    internal_data: list[dict[str, Any]] = []
    for item in internal:
        due_at = _local_time(parse_iso_datetime(item.at))
        lines.append(
            _(
                "out.list_internal_item",
                default="  - internal: {schedule_id} at {at} ({mode})",
            ).format(schedule_id=item.id, at=due_at, mode=item.execution_mode)
        )
        internal_data.append(
            {"schedule_id": item.id, "at": due_at, "mode": item.execution_mode}
        )
    os_data: list[dict[str, Any]] = []
    for schedule in os_schedules:
        lines.append(
            _(
                "out.list_os_item",
                default="  - OS: {job_name}",
            ).format(job_name=schedule.get("job_name", "?"))
        )
        os_data.append({"job_name": schedule.get("job_name", "?")})
    return make_std_response(
        True, "\n".join(lines), {"internal": internal_data, "os": os_data}
    )
