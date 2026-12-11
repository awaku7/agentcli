"""The Web sandbox RPC carries host-brokered operations to the parent."""

from __future__ import annotations

from uagent.web_impl import sandbox_rpc


def test_a_brokered_operation_passes_request_validation():
    request_id, name, args = sandbox_rpc.validate_tool_request(
        {
            "type": sandbox_rpc.RPC_TOOL_REQUEST,
            "request_id": "r1",
            "name": "audio_transcribe",
            "args": {"path": "attachments/a.wav"},
        }
    )

    assert (request_id, name, args) == (
        "r1",
        "audio_transcribe",
        {"path": "attachments/a.wav"},
    )


def test_a_host_only_tool_is_still_refused():
    import pytest

    with pytest.raises(ValueError):
        sandbox_rpc.validate_tool_request(
            {
                "type": sandbox_rpc.RPC_TOOL_REQUEST,
                "request_id": "r1",
                "name": "cmd_exec",
                "args": {},
            }
        )


def test_brokered_operations_wait_longer_than_worker_tools():
    assert sandbox_rpc.BROKER_RPC_TIMEOUT_SECONDS > sandbox_rpc.RPC_TIMEOUT_SECONDS
