from __future__ import annotations

import json
from datetime import date
from typing import Any

from ..runtime.session_command_service import SessionCommandService
from ..runtime.session_resume import (
    SessionResumeCandidate,
    SessionResumeRequest,
    list_session_resume_candidates,
    local_timestamp,
)
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = False
_ERROR_INVALID_DATE_RANGE = "invalid_date_range"

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "session_resume",
        "description": _(
            "tool.description",
            default=(
                "Resume a stored UAG CLI session from natural language. Interpret time "
                "expressions in the user's language and map them to the language-neutral "
                "fields below. If several sessions match, ask the user to choose one and "
                "call again with its session_id."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "session resume",
                "resume previous session",
                "continue previous work",
                "yesterday work",
                "day before yesterday work",
                "last week work",
                "recent work",
                "previous conversation",
            ],
        ),
        "x_search_terms_en": [
            "session resume",
            "resume previous session",
            "continue previous work",
            "yesterday work",
            "day before yesterday work",
            "last week work",
            "recent work",
            "previous conversation",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "when": {
                    "type": "string",
                    "enum": ["latest", "recent", "yesterday"],
                    "description": _(
                        "param.when.description",
                        default=(
                            "Compatibility selector: latest = newest previous session; recent = "
                            "about six hours; yesterday = previous local calendar day. Use this "
                            "only when no day_offset, week_offset, or date range is supplied. "
                            "If latest is included with a specific date selector, that selector "
                            "takes precedence; do not combine recent or yesterday with one."
                        ),
                    ),
                },
                "day_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": _(
                        "param.day_offset.description",
                        default=(
                            "Local calendar day offset: 0=today, 1=yesterday, 2=day before "
                            "yesterday, 3=three days ago, and so on. Use only one of day_offset, "
                            "week_offset, or an explicit date range. If when=latest is also "
                            "present, this specific selector takes precedence."
                        ),
                    ),
                },
                "week_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": _(
                        "param.week_offset.description",
                        default=(
                            "Local ISO-style week offset: 0=this Monday-Sunday week, "
                            "1=last week, 2=two weeks ago, and so on. Use only one of "
                            "day_offset, week_offset, or an explicit date range. If when=latest "
                            "is also present, this specific selector takes precedence."
                        ),
                    ),
                },
                "date_start": {
                    "type": "string",
                    "description": _(
                        "param.date_start.description",
                        default="Inclusive local start date in YYYY-MM-DD format.",
                    ),
                },
                "date_end": {
                    "type": "string",
                    "description": _(
                        "param.date_end.description",
                        default="Inclusive local end date in YYYY-MM-DD format.",
                    ),
                },
                "topic": {
                    "type": "string",
                    "description": _(
                        "param.topic.description",
                        default=(
                            "Optional meaningful topic keywords. Exclude words that only "
                            "express resuming or the selected time period."
                        ),
                    ),
                },
                "project": {
                    "type": "string",
                    "description": _(
                        "param.project.description",
                        default=(
                            "Optional exact stored project name. Leave empty to prefer the "
                            "current project's sessions."
                        ),
                    ),
                },
                "session_id": {
                    "type": "string",
                    "description": _(
                        "param.session_id.description",
                        default=(
                            "Exact candidate session_id to resume after the user chooses from "
                            "an ambiguous result. Other time fields are then unnecessary."
                        ),
                    ),
                },
            },
            "required": [],
        },
    },
}


def _result(**payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _current_project(store: Any, active_session_id: str) -> str:
    if not active_session_id:
        return ""
    try:
        row = store.get_session(active_session_id)
    except Exception:
        return ""
    return str((row or {}).get("project") or "").strip()


def _matching_ids(
    service: SessionCommandService,
    topic: str,
    *,
    project: str | None,
    limit: int,
) -> set[str] | None:
    if not topic:
        return None
    try:
        results = service.search(topic, project=project, limit=limit)
    except Exception:
        return set()
    return {
        str(result.row.get("session_id") or "")
        for result in results
        if str(result.row.get("session_id") or "")
    }


def _candidates(
    store: Any,
    request: SessionResumeRequest,
    *,
    active_session_id: str,
    project: str | None,
) -> list[SessionResumeCandidate]:
    try:
        sessions = store.list_sessions(
            project=project,
            exclude_session_id=active_session_id or None,
        )
    except TypeError:
        sessions = [
            row
            for row in store.list_sessions()
            if str(row.get("session_id") or "") != active_session_id
            and (project is None or str(row.get("project") or "") == project)
        ]
    service = SessionCommandService(store)
    matching_ids = _matching_ids(
        service, request.topic, project=project, limit=max(1, len(sessions))
    )
    scores: dict[str, float] = {}
    rank = getattr(store, "rank_sessions", None)
    if matching_ids is not None and callable(rank):
        try:
            scores = rank(request.topic, project=project)
        except Exception:
            scores = {}
    candidates = list_session_resume_candidates(
        (row for row in sessions if row.get("entry_point") != "sub-agent"),
        request,
        matching_session_ids=(
            None if matching_ids is None else matching_ids | set(scores)
        ),
        relevance=scores,
    )
    if not scores:
        return candidates
    # Only the sessions on offer set the standard, not the active one (which
    # contains the topic) or one from another period.
    best = max((scores.get(c.session_id, 0.0) for c in candidates), default=0.0)
    # A match without a score is in a tool's input or output, which the ranking
    # does not read: it stays.
    relevant = [
        c
        for c in candidates
        if c.session_id not in scores or scores[c.session_id] >= best / 2
    ]
    if request.when == "latest":
        # The newest session on this topic, not one that mentions a word.
        return sorted(
            relevant, key=lambda c: (c.last_activity_at, c.session_id), reverse=True
        )
    kept = {c.session_id for c in relevant} | (matching_ids or set())
    return [c for c in candidates if c.session_id in kept]


def _clip(value: str, limit: int = 180) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _candidate_payload(candidate: SessionResumeCandidate, index: int) -> dict[str, Any]:
    return {
        "index": index,
        "session_id": candidate.session_id,
        "created_at": local_timestamp(candidate.created_at),
        "last_activity_at": local_timestamp(candidate.last_activity_at),
        "project": candidate.project,
        "summary": _clip(candidate.summary),
        "keywords": candidate.keywords,
        "first_message": _clip(candidate.first_message),
        "last_message": _clip(candidate.last_message),
    }


def _queue_session(event_queue: Any, session_id: str) -> str:
    event_queue.put(
        {
            "kind": "command",
            "text": f":sessions load {session_id}",
            "src": "session_resume",
        }
    )
    return _result(
        ok=True,
        status="queued",
        control_transfer=True,
        session_id=session_id,
    )


def _int_arg(args: dict[str, Any], name: str) -> tuple[int | None, str | None]:
    value = args.get(name)
    if value is None or value == "":
        return None, None
    if isinstance(value, bool):
        return None, f"invalid_{name}"
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None, f"invalid_{name}"
    if parsed < 0:
        return None, f"invalid_{name}"
    return parsed, None


def _validate_date_range(date_start: str, date_end: str) -> str | None:
    if not date_start and not date_end:
        return None
    if bool(date_start) != bool(date_end):
        return "incomplete_date_range"
    try:
        start = date.fromisoformat(date_start)
        end = date.fromisoformat(date_end)
    except ValueError:
        return _ERROR_INVALID_DATE_RANGE
    if start > end:
        return _ERROR_INVALID_DATE_RANGE
    return None


def _run_tool_impl(args: dict[str, Any]) -> str:
    callbacks = get_callbacks()
    store = callbacks.session_store
    active_session_id = str(callbacks.session_id or "")
    event_queue = callbacks.event_queue

    if store is None:
        return _result(ok=False, error="session_store_unavailable")
    if event_queue is None or not callable(getattr(event_queue, "put", None)):
        return _result(ok=False, error="host_session_switch_unavailable")

    explicit_session_id = str(args.get("session_id") or "").strip()
    if explicit_session_id:
        if explicit_session_id == active_session_id:
            return _result(ok=False, error="session_already_active")
        try:
            session = store.get_session(explicit_session_id)
            if session.get("entry_point") == "sub-agent":
                return _result(
                    ok=False,
                    error="unknown_session",
                    session_id=explicit_session_id,
                )
        except Exception:
            return _result(
                ok=False,
                error="unknown_session",
                session_id=explicit_session_id,
            )
        return _queue_session(event_queue, explicit_session_id)

    when = str(args.get("when") or "").strip().lower()
    if when and when not in {"latest", "recent", "yesterday"}:
        return _result(
            ok=False,
            error="invalid_when",
            allowed=["latest", "recent", "yesterday"],
        )

    day_offset, error = _int_arg(args, "day_offset")
    if error:
        return _result(ok=False, error=error)
    week_offset, error = _int_arg(args, "week_offset")
    if error:
        return _result(ok=False, error=error)

    date_start = str(args.get("date_start") or "").strip()
    date_end = str(args.get("date_end") or "").strip()
    date_error = _validate_date_range(date_start, date_end)
    if date_error:
        return _result(ok=False, error=date_error)

    specific_selectors = sum(
        (
            day_offset is not None,
            week_offset is not None,
            bool(date_start and date_end),
        )
    )
    # Some callers fill the compatibility field with "latest" even when they
    # provide a more specific calendar selector. Treat that value as a default;
    # the explicit day/week/range selector is the user's actual time constraint.
    if when == "latest" and specific_selectors:
        when = ""

    selectors = specific_selectors + bool(when)
    if selectors == 0:
        return _result(ok=False, error="missing_time_selector")
    if selectors > 1:
        return _result(ok=False, error="conflicting_time_selectors")

    topic = str(args.get("topic") or "").strip()
    explicit_project = str(args.get("project") or "").strip()
    inferred_project = explicit_project or _current_project(store, active_session_id)
    request = SessionResumeRequest(
        when=when,
        topic=topic,
        project=explicit_project,
        day_offset=day_offset,
        week_offset=week_offset,
        date_start=date_start,
        date_end=date_end,
    )

    candidates = _candidates(
        store,
        request,
        active_session_id=active_session_id,
        project=inferred_project or None,
    )

    # A meaningful topic may identify another project. If the current project
    # has no match and no explicit project was requested, retry across projects.
    if not candidates and topic and not explicit_project and inferred_project:
        candidates = _candidates(
            store,
            request,
            active_session_id=active_session_id,
            project=None,
        )

    selector_payload = {
        "when": when,
        "day_offset": day_offset,
        "week_offset": week_offset,
        "date_start": date_start,
        "date_end": date_end,
    }
    if not candidates:
        return _result(
            ok=False,
            error="no_matching_session",
            topic=topic,
            project=explicit_project or inferred_project,
            **selector_payload,
        )

    # Only "latest" is explicitly deterministic. Calendar/range selectors can
    # legitimately contain several jobs, so never silently choose among them.
    is_latest = when == "latest"
    if not is_latest and len(candidates) > 1:
        visible = candidates[:8]
        return _result(
            ok=True,
            status="ambiguous",
            requires_user_choice=True,
            topic=topic,
            candidate_count=len(candidates),
            candidates=[
                _candidate_payload(candidate, index)
                for index, candidate in enumerate(visible, start=1)
            ],
            **selector_payload,
        )

    return _queue_session(event_queue, candidates[0].session_id)


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope."""
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # Already an envelope (an early validation return).
        return raw
    message = payload.get("message")
    data = {
        key: value
        for key, value in payload.items()
        if key not in ("ok", "error")
        and not (key == "message" and isinstance(message, str))
    }
    if payload.get("ok", True):
        summary = message if isinstance(message, str) and message else "ok"
        return make_std_response(True, summary, data)
    error = payload.get("error")
    code = ""
    if isinstance(error, dict):
        summary = str(error.get("message") or "")
        code = str(error.get("code") or "")
        data["error"] = error
    elif error is not None:
        summary = message if isinstance(message, str) and message else str(error)
    else:
        summary = message if isinstance(message, str) else ""
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, summary or "error", data, status=status)
