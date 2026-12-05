"""Trusted runtime helpers shared by integrated Sub-Agent Job tools."""

from __future__ import annotations

import json
from typing import Any

from ..runtime.sub_agent_job_access import get_job_runtime_context
from .response_util import make_std_response


def get_job_runtime() -> tuple[Any, Any] | None:
    return get_job_runtime_context()


def blocked(reason: str, message: str = "") -> str:
    return json.dumps(
        {
            "status": "blocked",
            "reason": str(reason),
            "message": str(message or reason),
        },
        ensure_ascii=False,
    )


def json_result(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def namespace_shared_context(values: dict[str, str]) -> dict[str, str]:
    """Bound the initial shared-context snapshot before sending it to a worker."""
    total = 0
    bounded: dict[str, str] = {}
    for key, value in values.items():
        content = str(value)
        total += len(key.encode("utf-8", errors="replace"))
        total += len(content.encode("utf-8", errors="replace"))
        if total > 64 * 1024:
            raise ValueError
        bounded[str(key)] = content
    return bounded


__all__ = ["blocked", "get_job_runtime", "json_result", "namespace_shared_context"]


def std_envelope(raw: str) -> str:
    """Map a job tool's JSON payload to the standard envelope.

    Blocked payloads are UAG's own job-access rules refusing the call
    (policy); {"status": "error"} and {"status": "rejected"} payloads
    are failures whose reason becomes the summary; wait
    timeouts/interruptions keep the job snapshot in d under the
    tout/cx codes; anything else is a successful report with the
    payload under d.
    """
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        return make_std_response(True, "ok", {"value": payload})
    if payload.get("status") == "blocked":
        return make_std_response(
            False,
            str(payload.get("message") or payload.get("reason") or "blocked"),
            {"reason": str(payload.get("reason") or "")},
            status="policy",
        )
    if payload.get("status") == "error":
        return make_std_response(False, str(payload.get("reason") or "error"), payload)
    if payload.get("status") == "rejected":
        return make_std_response(
            False, str(payload.get("reason") or "rejected"), payload
        )
    # Interruption wins over the polling timeout: manager.wait() stamps
    # wait_timed_out whenever one short polling interval expires, and
    # the wait tool adds wait_interrupted to that same snapshot, so a
    # payload can carry both flags even though the caller's overall
    # wait was interrupted, not timed out.
    if payload.get("wait_interrupted"):
        return make_std_response(
            False, "wait interrupted; the job continues", payload, status="cancelled"
        )
    if payload.get("wait_timed_out"):
        return make_std_response(
            False, "wait timed out; the job continues", payload, status="timeout"
        )
    job_id = payload.get("job_id")
    state = payload.get("state") or payload.get("status")
    summary = f"{job_id}: {state}" if job_id and state else "ok"
    return make_std_response(True, summary, payload)


def unwrap_text(raw: str) -> str:
    """Recover the payload text from a standard envelope (internal calls)."""
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return raw
    if (
        isinstance(payload, dict)
        and "ok" in payload
        and isinstance(payload.get("d"), dict)
    ):
        text = payload["d"].get("text")
        if isinstance(text, str):
            return text
    return raw
