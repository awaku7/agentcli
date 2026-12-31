# src/uagent/tools/date_calc_tool.py
from __future__ import annotations

import datetime
import json
from typing import Any, Optional

from ..runtime.tool_execution_result import ToolExecutionText
from ..runtime.turn_time_zone import turn_now
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


def _json_err(message: str, **extra: Any) -> str:
    obj: dict[str, Any] = {"ok": False, "error": message}
    obj.update(extra)
    # Mark the outcome out-of-band so run_tool never has to infer the
    # outcome from the result text itself.
    return ToolExecutionText(json.dumps(obj, ensure_ascii=False), status="failed")


def _load_relativedelta() -> Any:
    # Imported on use: loading the tool list must not install a package.
    try:
        from dateutil.relativedelta import relativedelta
    except ImportError:
        from .._pip_auto import install_with_status

        install_with_status("python-dateutil", "dateutil")
        from dateutil.relativedelta import relativedelta
    return relativedelta


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "date_calc",
        "description": _(
            "tool.description",
            default="Performs addition or subtraction of years, months, weeks, or days for a specified date and returns the result. Includes holiday determination using...",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "date_calc",
                "date calc",
                "date math",
                "add days",
                "subtract days",
                "relative date",
                "calendar date",
                "weeks months",
                "days from date",
                "holiday check",
                "date",
                "calculate",
            ],
        ),
        "x_search_terms_en": [
            "date_calc",
            "date calc",
            "date math",
            "add days",
            "subtract days",
            "relative date",
            "calendar date",
            "weeks months",
            "days from date",
            "holiday check",
            "date",
            "calculate",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "base_date": {
                    "type": "string",
                    "description": _(
                        "param.base_date.description",
                        default="The base date (ISO 8601 format 'YYYY-MM-DD'. Defaults to today if omitted).",
                    ),
                },
                "years": {
                    "type": "integer",
                    "description": _(
                        "param.years.description",
                        default="Years to add (negative for subtraction).",
                    ),
                },
                "months": {
                    "type": "integer",
                    "description": _(
                        "param.months.description",
                        default="Months to add (negative for subtraction).",
                    ),
                },
                "weeks": {
                    "type": "integer",
                    "description": _(
                        "param.weeks.description",
                        default="Weeks to add (negative for subtraction).",
                    ),
                },
                "days": {
                    "type": "integer",
                    "description": _(
                        "param.days.description",
                        default="Days to add (negative for subtraction).",
                    ),
                },
                "country": {
                    "type": "string",
                    "description": _(
                        "param.country.description",
                        default="Country code.",
                    ),
                    "default": "JP",
                },
                "check_holiday": {
                    "type": "boolean",
                    "description": _(
                        "param.check_holiday.description",
                        default="Whether to check if the result is a holiday or weekend (default: true).",
                    ),
                    "default": True,
                },
            },
            "required": [],
        },
    },
}


def _load_holidays() -> Any:
    """Import ``holidays`` on first use (~80 ms), installing it once if missing.

    The plugin loader imports every tool module, so the library is not
    imported at module level.
    """
    try:
        import holidays
    except ImportError:
        from .._pip_auto import install_with_status as _install_hd

        _install_hd("holidays")
        import holidays
    return holidays


def get_holiday_info(dt: datetime.datetime, country_code: str) -> Optional[str]:
    """Get the holiday name for the specified country using the holidays library."""
    holidays = _load_holidays()
    try:
        if country_code.upper() == "JP":
            hols = holidays.Japan(language="ja")
        else:
            hols = holidays.country_holidays(country_code.upper())
    except Exception:
        return f"Error: Country code '{country_code}' not supported."

    # Holiday check
    holiday_name = hols.get(dt)

    # Weekend check
    weekend_name = None
    if dt.weekday() == 5:
        weekend_name = "Saturday"
    elif dt.weekday() == 6:
        weekend_name = "Sunday"

    if holiday_name and weekend_name:
        return f"Holiday ({holiday_name}) and {weekend_name}"
    if holiday_name:
        return f"Holiday ({holiday_name})"
    if weekend_name:
        return weekend_name
    return None


def _run_tool_impl(args: dict[str, Any]) -> str:
    cb = get_callbacks()
    base_date_str = args.get("base_date")
    country = args.get("country", "JP")
    check_h = args.get("check_holiday", True)

    try:
        if base_date_str:
            if len(str(base_date_str)) == 10:
                base_date = datetime.datetime.strptime(str(base_date_str), "%Y-%m-%d")
            else:
                base_date = datetime.datetime.fromisoformat(str(base_date_str))
        else:
            # Today where the user is.
            base_date = turn_now().replace(tzinfo=None)
    except Exception as e:
        msg = f"[date_calc]\nError parsing base_date: {e}"
        return _json_err(msg)

    try:
        relativedelta = _load_relativedelta()
    except ImportError as e:
        return _json_err(f"[date_calc] {e}")

    try:
        delta = relativedelta(
            years=args.get("years", 0),
            months=args.get("months", 0),
            weeks=args.get("weeks", 0),
            days=args.get("days", 0),
        )
    except Exception as e:
        return _json_err(f"[date_calc] invalid delta: {e}")

    result_date = base_date + delta

    holiday_info = get_holiday_info(result_date, str(country)) if check_h else None
    info_suffix = f" ({holiday_info})" if holiday_info else ""

    res = [
        f"Base Date:   {base_date.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Operation:   years={args.get('years', 0)}, months={args.get('months', 0)}, weeks={args.get('weeks', 0)}, days={args.get('days', 0)}",
        f"Country:     {str(country).upper()}",
        f"Result Date: {result_date.strftime('%Y-%m-%d %H:%M:%S')}{info_suffix}",
        f"ISO8601:     {result_date.isoformat()}",
        f"Weekday:     {result_date.strftime('%A')}",
    ]

    if holiday_info:
        res.append(f"Holiday Info: {holiday_info}")
    else:
        res.append("Holiday Info: Weekday")

    output = "[date_calc]\n" + "\n".join(res)

    if cb.truncate_output:
        return cb.truncate_output("date_calc", output, limit=2000)
    return output


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: implementation errors (marked out-of-band by
    _json_err) become failure envelopes and plain-text results become
    success envelopes with the text in d."""
    raw = _run_tool_impl(args)
    if getattr(raw, "_uag_execution_status", None) == "failed":
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            payload = None
        if isinstance(payload, dict):
            return make_std_response(False, str(payload.get("error") or "error"))
        return make_std_response(False, str(raw))
    text = raw if isinstance(raw, str) else str(raw)
    return make_std_response(True, text.splitlines()[0] if text else "", {"text": text})
