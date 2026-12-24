"""A2A turns must not share the Responses API continuation.

``core.responses_state`` is process-wide, while one A2A server answers many
conversations. A turn that kept the previous turn's ``previous_response_id``
would make the provider continue whichever conversation ran last.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest


class _Responses:
    """Answers like the Responses API and records each request."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.requests.append(kwargs)
        number = len(self.requests)
        text = f"answer {number}"
        return SimpleNamespace(
            id=f"resp_{number}",
            status="completed",
            output_text=text,
            output=[
                SimpleNamespace(
                    type="message",
                    role="assistant",
                    id=f"msg_{number}",
                    status="completed",
                    content=[
                        SimpleNamespace(type="output_text", text=text, annotations=[])
                    ],
                )
            ],
            usage=None,
            error=None,
            incomplete_details=None,
        )


@pytest.fixture()
def responses(monkeypatch: pytest.MonkeyPatch) -> _Responses:
    from uagent import core
    from uagent import util_tools
    from uagent.providers import util_providers
    from uagent.runtime import session_store

    api = _Responses()
    client = SimpleNamespace(responses=api)
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    monkeypatch.setenv("UAGENT_RESPONSES", "1")
    monkeypatch.setenv("UAGENT_STREAMING", "0")
    monkeypatch.setenv("UAGENT_USE_TOOL", "0")
    monkeypatch.setattr(
        util_providers,
        "make_client",
        lambda _core, **_kwargs: ("openai", client, "gpt-5"),
    )
    monkeypatch.setattr(
        session_store,
        "attach_opt_in_session_store",
        lambda *_args, **_kwargs: (None, ""),
    )
    monkeypatch.setattr(
        session_store, "detach_opt_in_session_store", lambda *_args: None
    )
    monkeypatch.setattr(util_tools, "build_initial_messages", lambda **_kwargs: [])
    monkeypatch.setattr(core, "log_message", lambda _message: None)
    monkeypatch.setattr(core, "tools_enabled", False)
    monkeypatch.setattr(core, "responses_state", {})
    return api


def _turn(text: str, task_id: str, history: list[dict[str, Any]] | None = None) -> str:
    from uagent.a2a.engine import run_once_uag
    from uagent.runtime.execution import lifecycle_execution

    with lifecycle_execution():
        message, error = run_once_uag(user_text=text, task_id=task_id, history=history)
    assert error is None
    return str(message["content"])


def test_new_conversation_does_not_continue_the_previous_one(
    responses: _Responses,
) -> None:
    _turn("My name is Alice.", "task-1")
    _turn("What is my name?", "task-2")

    assert len(responses.requests) == 2
    assert "previous_response_id" not in responses.requests[1]
    assert "Alice" not in str(responses.requests[1]["input"])


def test_continued_conversation_sends_its_own_history(responses: _Responses) -> None:
    answer = _turn("My name is Alice.", "task-1")
    _turn("Something else.", "task-2")
    _turn(
        "What is my name?",
        "task-3",
        history=[
            {"role": "user", "content": "My name is Alice."},
            {"role": "assistant", "content": answer},
        ],
    )

    request = responses.requests[2]
    assert "previous_response_id" not in request
    assert "Alice" in str(request["input"])
    assert "What is my name?" in str(request["input"])
