"""Send/poll failure diagnostics recorded on the registry profile.

A failed a2a_send used to be visible only in the moment. Now the
outcome (a short kind plus the raw detail) is recorded on the
profile as last_send and shown by a2a_servers list, so "why did that
send fail?" can be answered after the fact.
"""

from __future__ import annotations

import json

import httpx
import pytest

from uagent.a2a.client import classify_a2a_error
from uagent.tools import a2a_poll_tool, a2a_send_tool, a2a_servers_tool

# ---------------------------------------------------------------------------
# Classification


def _status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://peer.invalid/message:send")
    response = httpx.Response(code, request=request)
    return httpx.HTTPStatusError("err", request=request, response=response)


def test_classify_a2a_error_buckets():
    assert classify_a2a_error(_status_error(401))[0] == "auth"
    assert classify_a2a_error(_status_error(403))[0] == "auth"
    assert classify_a2a_error(_status_error(404))[0] == "not_found"
    assert classify_a2a_error(_status_error(500))[0] == "server_error"
    assert classify_a2a_error(_status_error(400))[0] == "http_400"
    request = httpx.Request("POST", "http://peer.invalid")
    assert classify_a2a_error(httpx.ConnectError("refused", request=request)) == (
        "unreachable",
        "refused",
    )
    assert (
        classify_a2a_error(httpx.ReadTimeout("slow", request=request))[0] == "timeout"
    )
    # poll_task() raises the built-in TimeoutError at its deadline,
    # not an httpx exception; it must land in the same bucket.
    assert classify_a2a_error(TimeoutError("polling timed out")) == (
        "timeout",
        "polling timed out",
    )
    assert classify_a2a_error(ValueError("odd")) == ("ValueError", "odd")


def _wrapped(exc: Exception) -> RuntimeError:
    try:
        try:
            raise exc
        except Exception as inner:
            raise RuntimeError("wrapper") from inner
    except RuntimeError as outer:
        return outer


def test_classify_a2a_error_unwraps_explicit_cause():
    # verify_first_use() wraps the httpx failure in a RuntimeError
    # ``from`` the original error; the classification must come from
    # the wrapped failure, not the wrapper.
    assert classify_a2a_error(_wrapped(_status_error(401))) == ("auth", "HTTP 401")
    assert classify_a2a_error(_wrapped(_status_error(500))) == (
        "server_error",
        "HTTP 500",
    )
    request = httpx.Request("POST", "http://peer.invalid")
    assert classify_a2a_error(
        _wrapped(httpx.ConnectError("refused", request=request))
    ) == (
        "unreachable",
        "refused",
    )
    assert (
        classify_a2a_error(_wrapped(httpx.ReadTimeout("slow", request=request)))[0]
        == "timeout"
    )
    # A wrapped generic error reports the underlying error, and a
    # plain wrapper with no cause still reports itself.
    assert classify_a2a_error(_wrapped(ValueError("odd"))) == ("ValueError", "odd")
    assert classify_a2a_error(RuntimeError("plain")) == ("RuntimeError", "plain")


# ---------------------------------------------------------------------------
# Registry recording and list visibility


@pytest.fixture()
def tool_env(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(a2a_servers_tool, "get_state_dir", lambda: tmp_path)
    cfg = {
        "version": 1,
        "default": "peer",
        "servers": [
            {"name": "peer", "base_url": "http://peer.invalid", "token": "tok1"}
        ],
    }
    path = tmp_path / "a2a" / "a2a_servers.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return tmp_path


def test_record_profile_outcome_roundtrip_and_list(tool_env):
    assert (
        a2a_servers_tool.record_profile_outcome(
            "peer", ok=False, kind="auth", detail="HTTP 401"
        )
        is True
    )
    entry = a2a_servers_tool.resolve_profile("peer")
    assert entry["last_send"]["ok"] is False
    assert entry["last_send"]["kind"] == "auth"
    assert entry["last_send"]["detail"] == "HTTP 401"
    assert entry["last_send"]["at"]

    out = json.loads(a2a_servers_tool.run_tool({"action": "list", "probe": False}))
    item = out["d"]["servers"][0]
    assert item["last_send"]["kind"] == "auth"

    assert (
        a2a_servers_tool.record_profile_outcome("missing", ok=True, kind="ok") is False
    )


# ---------------------------------------------------------------------------
# The tools record their outcomes


class _SendClient:
    error: Exception | None = None
    result: dict | None = None

    def __init__(self, **kwargs):
        pass

    def send_message(self, *, text, return_immediately=False, context_id=None):
        if type(self).error is not None:
            raise type(self).error
        if type(self).result is not None:
            return type(self).result
        return {"task": {"id": "t1", "contextId": "ctx-1"}}


def _patch_client(monkeypatch: pytest.MonkeyPatch, cls) -> None:
    import uagent.a2a.client as client_mod

    monkeypatch.setattr(client_mod, "A2AClient", cls)


def test_send_tool_records_failure_and_success(tool_env, monkeypatch):
    request = httpx.Request("POST", "http://peer.invalid")
    _SendClient.error = httpx.ConnectError("refused", request=request)
    _patch_client(monkeypatch, _SendClient)
    failed = json.loads(a2a_send_tool.run_tool({"message": "hello"}))
    assert failed["ok"] is False
    last = a2a_servers_tool.resolve_profile("peer")["last_send"]
    assert last["ok"] is False
    assert last["kind"] == "unreachable"

    _SendClient.error = None
    sent = json.loads(a2a_send_tool.run_tool({"message": "hello"}))
    assert sent["ok"] is True
    last = a2a_servers_tool.resolve_profile("peer")["last_send"]
    assert last == {**last, "ok": True, "kind": "ok", "detail": ""}


def test_send_tool_records_failed_and_cancelled_tasks(tool_env, monkeypatch):
    # A synchronous send returns HTTP 200 with a failed task; the
    # exchange succeeding must not record the send as ok.
    _SendClient.error = None
    _SendClient.result = {
        "task": {
            "id": "t1",
            "contextId": "ctx-1",
            "status": {"state": "TASK_STATE_FAILED"},
            "metadata": {"error": {"code": "INTERNAL", "message": "it broke"}},
        }
    }
    _patch_client(monkeypatch, _SendClient)
    try:
        sent = json.loads(a2a_send_tool.run_tool({"message": "hello"}))
        assert sent["ok"] is True
        last = a2a_servers_tool.resolve_profile("peer")["last_send"]
        assert last["ok"] is False
        assert last["kind"] == "task_failed"
        assert last["detail"] == "it broke"

        _SendClient.result = {
            "task": {
                "id": "t2",
                "contextId": "ctx-1",
                "status": {"state": "TASK_STATE_CANCELED"},
            }
        }
        assert json.loads(a2a_send_tool.run_tool({"message": "hello"}))["ok"] is True
        last = a2a_servers_tool.resolve_profile("peer")["last_send"]
        assert last["ok"] is False
        assert last["kind"] == "task_cancelled"
    finally:
        _SendClient.result = None


class _PollClient:
    result: dict | None = None
    error: Exception | None = None

    def __init__(self, **kwargs):
        pass

    def poll_task(self, *, task_id, interval_ms=500):
        if type(self).error is not None:
            raise type(self).error
        return type(self).result or {}


def test_poll_tool_records_task_failure(tool_env, monkeypatch):
    _PollClient.error = None
    _PollClient.result = {
        "task": {
            "id": "t1",
            "status": {"state": "TASK_STATE_FAILED"},
            "metadata": {"error": {"code": "INTERNAL", "message": "it broke"}},
        }
    }
    _patch_client(monkeypatch, _PollClient)
    out = json.loads(a2a_poll_tool.run_tool({"task_id": "t1"}))
    assert out["ok"] is True
    last = a2a_servers_tool.resolve_profile("peer")["last_send"]
    assert last["ok"] is False
    assert last["kind"] == "task_failed"
    assert last["detail"] == "it broke"


def test_poll_tool_records_completion_and_errors(tool_env, monkeypatch):
    _PollClient.error = None
    _PollClient.result = {
        "task": {"id": "t1", "status": {"state": "TASK_STATE_COMPLETED"}}
    }
    _patch_client(monkeypatch, _PollClient)
    assert json.loads(a2a_poll_tool.run_tool({"task_id": "t1"}))["ok"] is True
    last = a2a_servers_tool.resolve_profile("peer")["last_send"]
    assert last["ok"] is True and last["kind"] == "ok"

    _PollClient.error = _status_error(401)
    assert json.loads(a2a_poll_tool.run_tool({"task_id": "t1"}))["ok"] is False
    last = a2a_servers_tool.resolve_profile("peer")["last_send"]
    assert last["ok"] is False and last["kind"] == "auth"

    _PollClient.error = TimeoutError("A2A task polling timed out: t1")
    assert json.loads(a2a_poll_tool.run_tool({"task_id": "t1"}))["ok"] is False
    last = a2a_servers_tool.resolve_profile("peer")["last_send"]
    assert last["ok"] is False and last["kind"] == "timeout"


# ---------------------------------------------------------------------------
# Outcomes are recorded on the profile resolved before the network call


def _flip_default_to_other(tool_env) -> None:
    """Simulate another process changing the default mid-operation."""
    path = tool_env / "a2a" / "a2a_servers.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if not any(s.get("name") == "other" for s in cfg["servers"]):
        cfg["servers"].append(
            {"name": "other", "base_url": "http://other.invalid", "token": "tok2"}
        )
    cfg["default"] = "other"
    path.write_text(json.dumps(cfg), encoding="utf-8")


def test_send_records_on_resolved_profile_when_default_changes(tool_env, monkeypatch):
    class FlippingSendClient:
        def __init__(self, **kwargs):
            pass

        def send_message(self, *, text, return_immediately=False, context_id=None):
            _flip_default_to_other(tool_env)
            return {
                "task": {
                    "id": "t1",
                    "contextId": "ctx-9",
                    "status": {"state": "TASK_STATE_COMPLETED"},
                }
            }

    _patch_client(monkeypatch, FlippingSendClient)
    assert json.loads(a2a_send_tool.run_tool({"message": "hello"}))["ok"] is True
    peer = a2a_servers_tool.resolve_profile("peer")
    assert peer["last_send"]["ok"] is True and peer["last_send"]["kind"] == "ok"
    assert peer["context_id"] == "ctx-9"
    other = a2a_servers_tool.resolve_profile("other")
    assert "last_send" not in other
    assert "context_id" not in other


def test_send_error_records_on_resolved_profile_when_default_changes(
    tool_env, monkeypatch
):
    class FlippingFailingSendClient:
        def __init__(self, **kwargs):
            pass

        def send_message(self, *, text, return_immediately=False, context_id=None):
            _flip_default_to_other(tool_env)
            request = httpx.Request("POST", "http://peer.invalid")
            raise httpx.ConnectError("refused", request=request)

    _patch_client(monkeypatch, FlippingFailingSendClient)
    assert json.loads(a2a_send_tool.run_tool({"message": "hello"}))["ok"] is False
    peer = a2a_servers_tool.resolve_profile("peer")
    assert peer["last_send"]["ok"] is False
    assert peer["last_send"]["kind"] == "unreachable"
    assert "last_send" not in a2a_servers_tool.resolve_profile("other")


def test_send_records_first_use_verification_failure_kind(tool_env, monkeypatch):
    # The peer profile is discovery-registered and not yet verified,
    # so a2a_send runs verify_first_use first; its client gets a 401
    # on the extended-card request. The recorded outcome must be the
    # underlying auth failure, not the RuntimeError wrapper
    # verify_first_use raises it as.
    path = tool_env / "a2a" / "a2a_servers.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    cfg["servers"][0]["agent_uuid"] = "uuid-peer"
    path.write_text(json.dumps(cfg), encoding="utf-8")

    class VerifyClient:
        def __init__(self, **kwargs):
            pass

        def get_extended_agent_card(self):
            raise _status_error(401)

        def close(self):
            pass

    _patch_client(monkeypatch, VerifyClient)
    assert json.loads(a2a_send_tool.run_tool({"message": "hello"}))["ok"] is False
    last = a2a_servers_tool.resolve_profile("peer")["last_send"]
    assert last["ok"] is False
    assert last["kind"] == "auth"
    assert last["detail"] == "HTTP 401"


def test_poll_records_on_resolved_profile_when_default_changes(tool_env, monkeypatch):
    class FlippingPollClient:
        def __init__(self, **kwargs):
            pass

        def poll_task(self, *, task_id, interval_ms=500):
            _flip_default_to_other(tool_env)
            return {"task": {"id": "t1", "status": {"state": "TASK_STATE_COMPLETED"}}}

    _patch_client(monkeypatch, FlippingPollClient)
    assert json.loads(a2a_poll_tool.run_tool({"task_id": "t1"}))["ok"] is True
    peer = a2a_servers_tool.resolve_profile("peer")
    assert peer["last_send"]["ok"] is True and peer["last_send"]["kind"] == "ok"
    assert "last_send" not in a2a_servers_tool.resolve_profile("other")


def test_poll_error_records_on_resolved_profile_when_default_changes(
    tool_env, monkeypatch
):
    class FlippingFailingPollClient:
        def __init__(self, **kwargs):
            pass

        def poll_task(self, *, task_id, interval_ms=500):
            _flip_default_to_other(tool_env)
            raise TimeoutError("A2A task polling timed out: t1")

    _patch_client(monkeypatch, FlippingFailingPollClient)
    assert json.loads(a2a_poll_tool.run_tool({"task_id": "t1"}))["ok"] is False
    peer = a2a_servers_tool.resolve_profile("peer")
    assert peer["last_send"]["ok"] is False
    assert peer["last_send"]["kind"] == "timeout"
    assert "last_send" not in a2a_servers_tool.resolve_profile("other")
