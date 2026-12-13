"""Scripted responses for the A2A TCK (opt-in test mode).

The A2A Technology Compatibility Kit (a2aproject/a2a-tck) drives its
system under test with in-band signals: the ``messageId`` prefix of a
message selects a scripted behaviour defined in the TCK's
``scenarios/*.feature`` files (for example ``tck-artifact-data`` must
complete with a fixed data artifact). A real agent answers with model
output, so those tests cannot pass against it.

``uaga --tck-scenarios`` turns this mode on. A message whose ``messageId``
starts with a scripted prefix is answered from the script without calling
the model; every other message runs normally. The mode is off by default
and must never be enabled on a server that serves real users: anyone who
can send a message could then make it return the scripted payloads.

``tck-input-required`` leaves the task waiting for input (the state a
model's ``human_ask`` puts an A2A task in); a later message on the task
continues it, by its own prefix (``tck-complete-task`` completes it).
``tck-reject-task`` is not scripted: this server has no rejected state,
so those messages run normally.
"""

from __future__ import annotations

import base64
import copy
from dataclasses import dataclass
from typing import Any, Optional

# The TCK's own generated SUT waits 4 s for the resubscription scenario
# (twice its 2 s streaming timeout).
RESUBSCRIBE_DELAY_SEC = 4.0


@dataclass(frozen=True)
class Scenario:
    """One scripted behaviour.

    ``parts`` become the agent's output (published as the task's artifact).
    ``chunks`` splits that artifact into streamed chunks. ``message_only``
    answers with a Message and creates no task. ``delay`` keeps the task
    working that long before it completes. ``input_required`` ends the
    turn with ``question`` and leaves the task waiting for input.
    """

    prefix: str
    parts: tuple[dict[str, Any], ...] = ()
    chunks: tuple[tuple[dict[str, Any], ...], ...] = ()
    message_only: bool = False
    delay: float = 0.0
    input_required: bool = False
    question: str = ""


def _text(value: str) -> dict[str, Any]:
    return {"text": value}


_FILE_PART = {
    "raw": base64.b64encode(b"tck").decode("ascii"),
    "mediaType": "text/plain",
    "filename": "output.txt",
}
_FILE_URL_PART = {
    "url": "https://example.com/output.txt",
    "mediaType": "text/plain",
    "filename": "output.txt",
}

# Longer prefixes first: "tck-artifact-file-url" must win over
# "tck-artifact-file", as in the TCK's generated SUT.
SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        "tck-stream-artifact-chunked",
        chunks=((_text("chunk-1 "),), (_text("chunk-2"),)),
    ),
    Scenario("tck-stream-artifact-text", parts=(_text("Streamed text content"),)),
    Scenario("tck-stream-artifact-file", parts=(_FILE_PART,)),
    Scenario("tck-stream-ordering-001", parts=(_text("Ordered output"),)),
    Scenario("tck-stream-001", parts=(_text("Stream hello from TCK"),)),
    Scenario("tck-stream-002"),
    Scenario("tck-stream-003", parts=(_text("Stream task lifecycle"),)),
    Scenario("test-resubscribe-message-id", delay=RESUBSCRIBE_DELAY_SEC),
    Scenario("tck-artifact-file-url", parts=(_FILE_URL_PART,)),
    Scenario("tck-artifact-file", parts=(_FILE_PART,)),
    Scenario("tck-artifact-text", parts=(_text("Generated text content"),)),
    Scenario("tck-artifact-data", parts=({"data": {"key": "value", "count": 42}},)),
    Scenario(
        "tck-message-response",
        parts=(_text("Direct message response"),),
        message_only=True,
    ),
    Scenario("tck-complete-task", parts=(_text("Hello from TCK"),)),
    Scenario(
        "tck-input-required",
        input_required=True,
        question="Input required by the TCK scenario",
    ),
)


def match(message_id: Optional[str]) -> Optional[Scenario]:
    """Return the scenario selected by ``message_id``, if any."""
    value = message_id or ""
    for scenario in SCENARIOS:
        if value.startswith(scenario.prefix):
            return scenario
    return None


def output_parts(scenario: Scenario) -> list[dict[str, Any]]:
    """The agent output parts a scenario completes with."""
    if scenario.chunks:
        return [copy.deepcopy(part) for chunk in scenario.chunks for part in chunk]
    return [copy.deepcopy(part) for part in scenario.parts]
