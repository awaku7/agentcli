from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = False
_TOOL_AVAILABLE = os.name == "nt"
LOAD_DISABLED_REASON = (
    "" if _TOOL_AVAILABLE else "This tool is available on Windows only."
)
STATUS_LABEL = "tool:outlook_calendar"

TOOL_SPEC: dict[str, Any] = {
    "external_data": True,
    "load_order": -1,
    "type": "function",
    "tool_level": 1 if _TOOL_AVAILABLE else -1,
    "std": 1,
    "x_parallel_safe": False,
    "function": {
        "name": "outlook_calendar",
        "description": _(
            "tool.description",
            default=(
                "List, create, and update calendar appointments in a classic Outlook "
                "MAPI profile on Windows. Shared calendars require granted access. "
                "Create and update require confirm=true; deleting appointments is not supported."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "Outlook calendar",
                "Outlook schedule",
                "calendar appointment",
                "予定表の取得・作成・更新",
            ],
        ),
        "x_search_terms_en": [
            "Outlook calendar",
            "Outlook schedule",
            "calendar appointment",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "create", "update"],
                    "description": _(
                        "param.action.description",
                        default="Operation: list appointments, create an appointment, or update an existing appointment.",
                    ),
                },
                "calendar_owner": {
                    "type": "string",
                    "description": _(
                        "param.calendar_owner.description",
                        default="Optional mailbox name or email address for a shared calendar. Empty selects the default Outlook calendar; shared access must already be granted.",
                    ),
                },
                "start": {
                    "type": "string",
                    "description": _(
                        "param.start.description",
                        default="Local datetime in ISO 8601 format (YYYY-MM-DDTHH:MM). Required for list; required for create; optional for update.",
                    ),
                },
                "end": {
                    "type": "string",
                    "description": _(
                        "param.end.description",
                        default="Local datetime in ISO 8601 format (YYYY-MM-DDTHH:MM). Required for list; required for create; optional for update.",
                    ),
                },
                "entry_id": {
                    "type": "string",
                    "description": _(
                        "param.entry_id.description",
                        default="Appointment EntryID returned by list; required for update.",
                    ),
                },
                "subject": {
                    "type": "string",
                    "description": _(
                        "param.subject.description",
                        default="Appointment subject. Required for create; if supplied for update, replaces the existing subject.",
                    ),
                },
                "location": {
                    "type": "string",
                    "description": _(
                        "param.location.description",
                        default="Appointment location. If supplied for update, replaces the existing location.",
                    ),
                },
                "body": {
                    "type": "string",
                    "description": _(
                        "param.body.description",
                        default="Appointment body text. If supplied for update, replaces the existing body.",
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": _(
                        "param.limit.description",
                        default="Maximum appointments returned by list (default: 50, maximum: 200).",
                    ),
                    "default": 50,
                    "minimum": 1,
                    "maximum": 200,
                },
                "confirm": {
                    "type": "boolean",
                    "description": _(
                        "param.confirm.description",
                        default="Must be true to create or update an appointment. Leave false for listing or to prevent calendar changes.",
                    ),
                    "default": False,
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
}


def _error(message: str, *, status: str = "failed") -> str:
    return make_std_response(False, message, status=status)


def _parse_datetime(value: Any, field: str) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"Missing required argument: {field}.")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"Invalid {field}; use local ISO 8601 format YYYY-MM-DDTHH:MM."
        ) from exc
    if parsed.tzinfo is not None:
        raise ValueError(f"{field} must be a local datetime without a UTC offset.")
    return parsed


def _as_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    return datetime.fromisoformat(str(value)).replace(tzinfo=None)


def _safe_get(item: Any, name: str, default: Any = "") -> Any:
    try:
        value = getattr(item, name)
        return default if value is None else value
    except Exception:
        return default


def _appointment_summary(item: Any) -> dict[str, Any]:
    start = _safe_get(item, "Start")
    end = _safe_get(item, "End")
    try:
        start_text = _as_datetime(start).isoformat(timespec="minutes")
    except (TypeError, ValueError):
        start_text = str(start)
    try:
        end_text = _as_datetime(end).isoformat(timespec="minutes")
    except (TypeError, ValueError):
        end_text = str(end)
    return {
        "entry_id": str(_safe_get(item, "EntryID")),
        "subject": str(_safe_get(item, "Subject")),
        "start": start_text,
        "end": end_text,
        "location": str(_safe_get(item, "Location")),
        "all_day": bool(_safe_get(item, "AllDayEvent", False)),
    }


def _is_appointment(item: Any) -> bool:
    return str(_safe_get(item, "MessageClass")).startswith("IPM.Appointment")


def _get_calendar(namespace: Any, calendar_owner: str) -> Any:
    if not calendar_owner:
        return namespace.GetDefaultFolder(9)  # olFolderCalendar
    recipient = namespace.CreateRecipient(calendar_owner)
    if not recipient.Resolve():
        raise ValueError("Could not resolve the requested calendar owner.")
    return namespace.GetSharedDefaultFolder(recipient, 9)


def _connect_and_run(args: dict[str, Any]) -> str:
    if os.name != "nt":
        return _error(
            _(
                "err.outlook_unavailable",
                default=(
                    "Could not access classic Outlook. Ensure Windows, pywin32, and a configured "
                    "classic Outlook profile are available; new Outlook is unsupported."
                ),
            )
        )

    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return _error(
            _(
                "err.outlook_unavailable",
                default=(
                    "Could not access classic Outlook. Ensure Windows, pywin32, and a configured "
                    "classic Outlook profile are available; new Outlook is unsupported."
                ),
            )
        )

    action = str(args.get("action", "")).strip().lower()
    if action not in {"list", "create", "update"}:
        return _error(
            _("err.invalid_action", default="Unsupported action: {action}.").format(
                action=action
            ),
            status="invalid_args",
        )

    calendar_owner = str(args.get("calendar_owner", "")).strip()
    try:
        if action == "list":
            start = _parse_datetime(args.get("start"), "start")
            end = _parse_datetime(args.get("end"), "end")
            if end <= start:
                raise ValueError("end must be later than start.")
            limit = max(1, min(int(args.get("limit", 50)), 200))
        elif action == "create":
            if not bool(args.get("confirm", False)):
                raise ValueError("Set confirm=true to create an appointment.")
            subject = str(args.get("subject", "")).strip()
            if not subject:
                raise ValueError("Missing required argument: subject.")
            start = _parse_datetime(args.get("start"), "start")
            end = _parse_datetime(args.get("end"), "end")
            if end <= start:
                raise ValueError("end must be later than start.")
        else:
            if not bool(args.get("confirm", False)):
                raise ValueError("Set confirm=true to update an appointment.")
            entry_id = str(args.get("entry_id", "")).strip()
            if not entry_id:
                raise ValueError("Missing required argument: entry_id.")
            changes = {
                key: args[key]
                for key in ("subject", "start", "end", "location", "body")
                if key in args
            }
            if not changes:
                raise ValueError("Provide at least one appointment field to update.")
            if "start" in changes:
                changes["start"] = _parse_datetime(changes["start"], "start")
            if "end" in changes:
                changes["end"] = _parse_datetime(changes["end"], "end")

        initialized = False
        try:
            pythoncom.CoInitialize()
            initialized = True
            try:
                outlook = win32com.client.GetActiveObject("Outlook.Application")
            except Exception:
                outlook = win32com.client.Dispatch("Outlook.Application")

            namespace = outlook.GetNamespace("MAPI")
            calendar = _get_calendar(namespace, calendar_owner)

            if action == "list":
                items = calendar.Items
                items.IncludeRecurrences = True
                items.Sort("[Start]")
                appointments: list[dict[str, Any]] = []
                for index in range(1, min(int(items.Count), 10000) + 1):
                    item = items.Item(index)
                    if not _is_appointment(item):
                        continue
                    try:
                        item_start = _as_datetime(item.Start)
                        item_end = _as_datetime(item.End)
                    except (TypeError, ValueError):
                        continue
                    if item_start >= end:
                        break
                    if item_end <= start:
                        continue
                    appointments.append(_appointment_summary(item))
                    if len(appointments) >= limit:
                        break
                return make_std_response(
                    True,
                    _("msg.success", default="Outlook calendar request completed."),
                    {
                        "action": action,
                        "calendar": str(_safe_get(calendar, "Name", "Calendar")),
                        "appointments": appointments,
                        "count": len(appointments),
                    },
                )

            if action == "create":
                item = calendar.Items.Add(1)  # olAppointmentItem
                item.Subject = subject
                item.Start = start
                item.End = end
                item.Location = str(args.get("location", ""))
                item.Body = str(args.get("body", ""))
                item.Save()
                return make_std_response(
                    True,
                    _("msg.success", default="Outlook calendar request completed."),
                    {"action": action, "appointment": _appointment_summary(item)},
                )

            try:
                item = namespace.GetItemFromID(entry_id, calendar.StoreID)
            except Exception:
                item = None
            if item is None or not _is_appointment(item):
                return _error(
                    _(
                        "err.appointment_not_found",
                        default="No appointment with that entry_id was found in the selected calendar.",
                    ),
                    status="invalid_args",
                )
            if "subject" in changes:
                item.Subject = str(changes["subject"])
            if "start" in changes:
                item.Start = changes["start"]
            if "end" in changes:
                item.End = changes["end"]
            if "location" in changes:
                item.Location = str(changes["location"])
            if "body" in changes:
                item.Body = str(changes["body"])
            if _as_datetime(item.End) <= _as_datetime(item.Start):
                raise ValueError("Appointment end must be later than start.")
            item.Save()
            return make_std_response(
                True,
                _("msg.success", default="Outlook calendar request completed."),
                {"action": action, "appointment": _appointment_summary(item)},
            )
        finally:
            if initialized:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass
    except ValueError as exc:
        return _error(str(exc), status="invalid_args")
    except Exception:
        return _error(
            _(
                "err.outlook_unavailable",
                default=(
                    "Could not access classic Outlook or the selected calendar. Check the Outlook profile "
                    "and calendar permissions; new Outlook is unsupported."
                ),
            )
        )


def run_tool(args: dict[str, Any]) -> str:
    """Read or change calendar appointments through classic Outlook COM automation."""
    try:
        return _connect_and_run(args)
    except Exception:
        return _error(
            _(
                "err.outlook_unavailable",
                default=(
                    "Could not access classic Outlook or the selected calendar. Check the Outlook profile "
                    "and calendar permissions; new Outlook is unsupported."
                ),
            )
        )
