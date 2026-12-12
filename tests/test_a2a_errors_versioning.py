"""A2A 1.0 error bodies and version negotiation (no web server needed)."""

from __future__ import annotations

import pytest

from uagent.a2a.errors import A2AHttpError, error_body
from uagent.a2a.versioning import negotiate_a2a_version


def test_a2a_error_uses_aip193_shape_with_a2a_error_info():
    body = error_body(
        A2AHttpError(
            status_code=404,
            code="NOT_FOUND",
            reason="TASK_NOT_FOUND",
            message="Task not found",
        )
    )

    assert body == {
        "error": {
            "code": 404,
            "status": "NOT_FOUND",
            "message": "Task not found",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "TASK_NOT_FOUND",
                    "domain": "a2a-protocol.org",
                }
            ],
        }
    }


def test_server_specific_error_keeps_its_code_as_reason():
    body = error_body(
        A2AHttpError(
            status_code=409,
            code="CONFLICT",
            message="busy",
            details={"taskId": "t", "count": 2},
        )
    )["error"]

    assert body["code"] == 409
    assert body["status"] == "ABORTED"
    (info,) = body["details"]
    assert info["reason"] == "CONFLICT"
    assert info["domain"] == "uagent"
    # ErrorInfo.metadata is map<string, string>.
    assert info["metadata"] == {"taskId": "t", "count": "2"}


@pytest.mark.parametrize(
    "code,status_code,expected",
    [
        ("INVALID_ARGUMENT", 400, "INVALID_ARGUMENT"),
        ("SESSION_STORE_DISABLED", 503, "UNAVAILABLE"),
        ("TASK_SESSION_UNRESOLVED", 500, "INTERNAL"),
        ("PERMISSION_DENIED", 403, "PERMISSION_DENIED"),
    ],
)
def test_status_is_a_canonical_code(code, status_code, expected):
    body = error_body(A2AHttpError(status_code=status_code, code=code, message="x"))
    assert body["error"]["status"] == expected


def test_version_negotiation():
    assert negotiate_a2a_version("1.0") == "1.0"
    assert negotiate_a2a_version(" 1.0 ") == "1.0"
    for value in (None, "", "  ", "0.3", "1.1", "2.0", "1.0.0", "1"):
        with pytest.raises(A2AHttpError) as caught:
            negotiate_a2a_version(value)
        assert caught.value.status_code == 400
        assert caught.value.reason == "VERSION_NOT_SUPPORTED"
    with pytest.raises(A2AHttpError) as caught:
        negotiate_a2a_version(None)
    assert caught.value.details["requestedVersion"] == "0.3"
