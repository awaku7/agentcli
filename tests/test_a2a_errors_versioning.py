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
    # Patch versions are not considered when negotiating (spec §3.6).
    assert negotiate_a2a_version("1.0.0") == "1.0"
    assert negotiate_a2a_version("1.0.1") == "1.0"
    for value in (None, "", "  ", "0.3", "1.1", "2.0", "1", "one"):
        with pytest.raises(A2AHttpError) as caught:
            negotiate_a2a_version(value)
        assert caught.value.status_code == 400
        assert caught.value.code == "FAILED_PRECONDITION"
        assert caught.value.reason == "VERSION_NOT_SUPPORTED"
    with pytest.raises(A2AHttpError) as caught:
        negotiate_a2a_version(None)
    assert caught.value.details["requestedVersion"] == "0.3"


@pytest.mark.parametrize(
    "reason,status_code,status",
    [
        ("TASK_NOT_FOUND", 404, "NOT_FOUND"),
        ("TASK_NOT_CANCELABLE", 400, "FAILED_PRECONDITION"),
        ("PUSH_NOTIFICATION_NOT_SUPPORTED", 400, "FAILED_PRECONDITION"),
        ("UNSUPPORTED_OPERATION", 400, "FAILED_PRECONDITION"),
        ("CONTENT_TYPE_NOT_SUPPORTED", 400, "INVALID_ARGUMENT"),
        ("INVALID_AGENT_RESPONSE", 500, "INTERNAL"),
        ("EXTENDED_AGENT_CARD_NOT_CONFIGURED", 400, "FAILED_PRECONDITION"),
        ("EXTENSION_SUPPORT_REQUIRED", 400, "FAILED_PRECONDITION"),
        ("VERSION_NOT_SUPPORTED", 400, "FAILED_PRECONDITION"),
    ],
)
def test_a2a_errors_follow_the_spec_mapping(reason, status_code, status):
    # A2A 1.0 §5.4: the reason decides the HTTP status and status name,
    # whatever the raising code passed.
    error = A2AHttpError(status_code=409, code="CONFLICT", reason=reason, message="x")
    body = error_body(error)["error"]

    assert error.status_code == status_code
    assert body["code"] == status_code
    assert body["status"] == status
    assert body["details"][0]["domain"] == "a2a-protocol.org"


def test_client_subscribe_to_a_terminal_task_yields_the_final_task(monkeypatch):
    import httpx

    from uagent.a2a.client import A2AClient

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path.endswith(":subscribe"):
            body = error_body(
                A2AHttpError(
                    status_code=400,
                    code="FAILED_PRECONDITION",
                    reason="UNSUPPORTED_OPERATION",
                    message="terminal",
                )
            )
            return httpx.Response(400, json=body)
        return httpx.Response(
            200, json={"id": "t-1", "status": {"state": "TASK_STATE_COMPLETED"}}
        )

    client = A2AClient(base_url="http://a2a.example", token="t")
    client._client = httpx.Client(
        base_url="http://a2a.example", transport=httpx.MockTransport(handler)
    )
    try:
        events = list(client.subscribe_task("t-1"))
    finally:
        client.close()

    assert seen == [("POST", "/tasks/t-1:subscribe"), ("GET", "/tasks/t-1")]
    assert events == [
        {"task": {"id": "t-1", "status": {"state": "TASK_STATE_COMPLETED"}}}
    ]


def test_client_subscribe_raises_other_errors(monkeypatch):
    import httpx

    from uagent.a2a.client import A2AClient

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)

    def handler(request: httpx.Request) -> httpx.Response:
        body = error_body(
            A2AHttpError(
                status_code=400,
                code="FAILED_PRECONDITION",
                reason="VERSION_NOT_SUPPORTED",
                message="no",
            )
        )
        return httpx.Response(400, json=body)

    client = A2AClient(base_url="http://a2a.example", token="t")
    client._client = httpx.Client(
        base_url="http://a2a.example", transport=httpx.MockTransport(handler)
    )
    try:
        with pytest.raises(httpx.HTTPStatusError):
            list(client.subscribe_task("t-1"))
    finally:
        client.close()
