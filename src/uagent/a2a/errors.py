"""HTTP error bodies for the A2A server.

A2A 1.0 (HTTP+JSON binding) uses the AIP-193 error shape::

    {"error": {"code": 404, "status": "NOT_FOUND", "message": "...",
               "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                            "reason": "TASK_NOT_FOUND",
                            "domain": "a2a-protocol.org"}]}}

``code`` is the HTTP status, ``status`` the canonical ``google.rpc.Code``
name, and every error carries a ``google.rpc.ErrorInfo``. A2A-defined
errors (task not found, task not cancelable, version not supported, ...)
use the ``a2a-protocol.org`` domain with the reason from the
specification; errors specific to this server use the ``uagent`` domain
and keep their own reason (for example ``SESSION_STORE_DISABLED``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

A2A_ERROR_DOMAIN = "a2a-protocol.org"
# (Not named UAGENT_*: that prefix marks environment settings, and
# uag-settings builds its settings catalog from names with it.)
UAG_ERROR_DOMAIN = "uagent"
ERROR_INFO_TYPE = "type.googleapis.com/google.rpc.ErrorInfo"

# Reasons defined by the A2A specification (UPPER_SNAKE_CASE, no "Error").
TASK_NOT_FOUND = "TASK_NOT_FOUND"
TASK_NOT_CANCELABLE = "TASK_NOT_CANCELABLE"
PUSH_NOTIFICATION_NOT_SUPPORTED = "PUSH_NOTIFICATION_NOT_SUPPORTED"
UNSUPPORTED_OPERATION = "UNSUPPORTED_OPERATION"
VERSION_NOT_SUPPORTED = "VERSION_NOT_SUPPORTED"
CONTENT_TYPE_NOT_SUPPORTED = "CONTENT_TYPE_NOT_SUPPORTED"
# A2A 1.0 specification §5.4 (Error Code Mappings): the HTTP status and
# google.rpc.Code each A2A error is represented with.
A2A_ERROR_MAPPINGS: dict[str, tuple[int, str]] = {
    TASK_NOT_FOUND: (404, "NOT_FOUND"),
    TASK_NOT_CANCELABLE: (400, "FAILED_PRECONDITION"),
    PUSH_NOTIFICATION_NOT_SUPPORTED: (400, "FAILED_PRECONDITION"),
    UNSUPPORTED_OPERATION: (400, "FAILED_PRECONDITION"),
    CONTENT_TYPE_NOT_SUPPORTED: (400, "INVALID_ARGUMENT"),
    "INVALID_AGENT_RESPONSE": (500, "INTERNAL"),
    "EXTENDED_AGENT_CARD_NOT_CONFIGURED": (400, "FAILED_PRECONDITION"),
    "EXTENSION_SUPPORT_REQUIRED": (400, "FAILED_PRECONDITION"),
    VERSION_NOT_SUPPORTED: (400, "FAILED_PRECONDITION"),
}
A2A_REASONS = frozenset(A2A_ERROR_MAPPINGS)

_CANONICAL_STATUSES = frozenset(
    {
        "CANCELLED",
        "UNKNOWN",
        "INVALID_ARGUMENT",
        "DEADLINE_EXCEEDED",
        "NOT_FOUND",
        "ALREADY_EXISTS",
        "PERMISSION_DENIED",
        "RESOURCE_EXHAUSTED",
        "FAILED_PRECONDITION",
        "ABORTED",
        "OUT_OF_RANGE",
        "UNIMPLEMENTED",
        "INTERNAL",
        "UNAVAILABLE",
        "DATA_LOSS",
        "UNAUTHENTICATED",
    }
)

_STATUS_BY_HTTP = {
    400: "INVALID_ARGUMENT",
    401: "UNAUTHENTICATED",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    409: "ABORTED",
    412: "FAILED_PRECONDITION",
    415: "INVALID_ARGUMENT",
    429: "RESOURCE_EXHAUSTED",
    499: "CANCELLED",
    500: "INTERNAL",
    501: "UNIMPLEMENTED",
    502: "UNAVAILABLE",
    503: "UNAVAILABLE",
    504: "DEADLINE_EXCEEDED",
}


@dataclass
class A2AHttpError(Exception):
    """An HTTP error response.

    ``code`` is this server's own short code. It becomes the response
    ``status`` when it is a canonical ``google.rpc.Code`` name and the
    ErrorInfo ``reason`` otherwise. ``reason`` names an A2A-defined error
    (see ``A2A_REASONS``); when set, the ErrorInfo uses the A2A domain and
    the HTTP status and ``status`` follow the specification's mapping,
    whatever ``status_code`` and ``code`` say.
    """

    def __post_init__(self) -> None:
        mapping = A2A_ERROR_MAPPINGS.get(self.reason or "")
        if mapping is not None:
            self.status_code, self.code = mapping

    status_code: int
    code: str
    message: str
    details: Optional[dict[str, Any]] = None
    reason: Optional[str] = None


def _status_name(status_code: int, code: str) -> str:
    if code in _CANONICAL_STATUSES:
        return code
    if status_code in _STATUS_BY_HTTP:
        return _STATUS_BY_HTTP[status_code]
    return "INTERNAL" if status_code >= 500 else "UNKNOWN"


def _metadata(details: Optional[dict[str, Any]]) -> dict[str, str]:
    # ErrorInfo.metadata is map<string, string>.
    import json

    out: dict[str, str] = {}
    for key, value in (details or {}).items():
        out[str(key)] = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, sort_keys=True)
        )
    return out


def aip193_error(
    *,
    code: str,
    message: str,
    details: Optional[dict[str, Any]] = None,
    status_code: int = 500,
    reason: Optional[str] = None,
) -> dict[str, Any]:
    """Build an AIP-193 error body with a ``google.rpc.ErrorInfo`` detail."""
    status = _status_name(status_code, code)
    info: dict[str, Any] = {"@type": ERROR_INFO_TYPE}
    if reason:
        info["reason"] = reason
        info["domain"] = A2A_ERROR_DOMAIN if reason in A2A_REASONS else UAG_ERROR_DOMAIN
    else:
        info["reason"] = code
        info["domain"] = UAG_ERROR_DOMAIN
    metadata = _metadata(details)
    if metadata:
        info["metadata"] = metadata
    return {
        "error": {
            "code": int(status_code),
            "status": status,
            "message": message,
            "details": [info],
        }
    }


def error_body(exc: A2AHttpError) -> dict[str, Any]:
    return aip193_error(
        code=exc.code,
        message=exc.message,
        details=exc.details,
        status_code=exc.status_code,
        reason=exc.reason,
    )
