"""Scripted A2A TCK scenarios (opt-in test mode of the A2A server)."""

from __future__ import annotations

import base64

import pytest

from uagent.a2a import tck_scenarios


@pytest.mark.parametrize(
    "message_id,prefix",
    [
        ("tck-artifact-file-url-123", "tck-artifact-file-url"),
        ("tck-artifact-file-123", "tck-artifact-file"),
        ("tck-artifact-text", "tck-artifact-text"),
        ("tck-artifact-data-x", "tck-artifact-data"),
        ("tck-message-response-1", "tck-message-response"),
        ("tck-complete-task-9", "tck-complete-task"),
        ("tck-stream-artifact-chunked-1", "tck-stream-artifact-chunked"),
        ("tck-stream-artifact-file-1", "tck-stream-artifact-file"),
        ("tck-stream-002-a", "tck-stream-002"),
        ("test-resubscribe-message-id-1", "test-resubscribe-message-id"),
    ],
)
def test_longest_prefix_wins(message_id, prefix):
    assert tck_scenarios.match(message_id).prefix == prefix


@pytest.mark.parametrize(
    "message_id",
    [
        None,
        "",
        "msg-1",
        "tck-reject-task-1",
        "x-tck-artifact-text",
    ],
)
def test_unscripted_messages_do_not_match(message_id):
    # reject needs a task state this server lacks; it runs normally even
    # in TCK mode.
    assert tck_scenarios.match(message_id) is None


def test_scripted_outputs_follow_the_tck_feature_files():
    def parts(prefix):
        return tck_scenarios.output_parts(tck_scenarios.match(prefix))

    assert parts("tck-artifact-text") == [{"text": "Generated text content"}]
    assert parts("tck-artifact-data") == [{"data": {"key": "value", "count": 42}}]
    (file_part,) = parts("tck-artifact-file")
    assert base64.b64decode(file_part["raw"]) == b"tck"
    assert file_part["mediaType"] == "text/plain"
    assert file_part["filename"] == "output.txt"
    assert parts("tck-artifact-file-url") == [
        {
            "url": "https://example.com/output.txt",
            "mediaType": "text/plain",
            "filename": "output.txt",
        }
    ]
    assert parts("tck-stream-artifact-chunked") == [
        {"text": "chunk-1 "},
        {"text": "chunk-2"},
    ]
    assert parts("tck-stream-002") == []
    assert tck_scenarios.match("tck-message-response").message_only is True
    assert tck_scenarios.match("test-resubscribe-message-id").delay > 0


def test_outputs_are_copies():
    first = tck_scenarios.output_parts(tck_scenarios.match("tck-artifact-data"))
    first[0]["data"]["key"] = "changed"
    again = tck_scenarios.output_parts(tck_scenarios.match("tck-artifact-data"))
    assert again[0]["data"] == {"key": "value", "count": 42}


def test_input_required_scenario_asks_and_has_no_output():
    scenario = tck_scenarios.match("tck-input-required-1")
    assert scenario.prefix == "tck-input-required"
    assert scenario.input_required is True
    assert scenario.question
    assert tck_scenarios.output_parts(scenario) == []
