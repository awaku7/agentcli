from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any, Optional

try:
    from pydantic import BaseModel, Field
except ImportError:
    from .._pip_auto import install_with_status as _install_pd

    _install_pd("pydantic")
    from pydantic import BaseModel, Field


_A2A_INPUT_CONTENT_IS_EXACT_TEXT: ContextVar[bool] = ContextVar(
    "uagent_a2a_input_content_is_exact_text",
    default=False,
)


def current_a2a_input_content_is_exact_text() -> bool:
    """Whether the current A2A request arrived as one exact text part."""

    return bool(_A2A_INPUT_CONTENT_IS_EXACT_TEXT.get())


ROLE_USER = "ROLE_USER"
ROLE_AGENT = "ROLE_AGENT"

_ROLE_ALIASES = {
    "user": ROLE_USER,
    "ROLE_USER": ROLE_USER,
    "agent": ROLE_AGENT,
    "assistant": ROLE_AGENT,
    "ROLE_AGENT": ROLE_AGENT,
}


def _normalize_role(value: Any) -> str:
    return _ROLE_ALIASES.get(str(value or ""), ROLE_USER)


class Part(BaseModel):
    """One content part of a Message (A2A 1.0 Part).

    Exactly one of text / raw / url / data carries the content.
    """

    text: Optional[str] = None
    raw: Optional[str] = None
    url: Optional[str] = None
    data: Any = None
    filename: Optional[str] = None
    mediaType: Optional[str] = None
    metadata: Optional[dict[str, Any]] = None

    model_config = {"extra": "allow"}


def _parts_from_legacy_content(content: Any) -> list[Part]:
    if isinstance(content, str):
        return [Part(text=content)]
    if content is None:
        return []
    return [Part(data=content)]


class A2AMessage(BaseModel):
    """An A2A 1.0 Message."""

    messageId: str = ""
    contextId: Optional[str] = None
    taskId: Optional[str] = None
    role: str = ROLE_USER
    parts: list[Part] = Field(default_factory=list)
    metadata: Optional[dict[str, Any]] = None
    extensions: list[str] = Field(default_factory=list)
    referenceTaskIds: list[str] = Field(default_factory=list)

    model_config = {"extra": "allow"}

    def model_post_init(self, __context: Any) -> None:
        self.role = _normalize_role(self.role)
        # Pre-standard UAG clients sent the message body in a flat
        # ``content`` field instead of ``parts``. Convert it here, in
        # one place, so every consumer (message:send, message:stream)
        # sees the standard shape; without this the extra field is
        # silently ignored and the request executes with empty input.
        # Standard messages that already carry parts are untouched.
        if not self.parts:
            extra = self.model_extra or {}
            if "content" in extra:
                self.parts = _parts_from_legacy_content(extra.get("content"))
        # Preserve request provenance before server.py flattens the
        # parts for the existing engine contract. Only a message made
        # of exactly one text part arrived as exact plain text;
        # anything structured must never be promoted into the trusted
        # plain-text capture path merely because it can be rendered.
        _A2A_INPUT_CONTENT_IS_EXACT_TEXT.set(
            len(self.parts) == 1
            and self.parts[0].text is not None
            and self.parts[0].raw is None
            and self.parts[0].url is None
            and self.parts[0].data is None
        )

    def text_content(self) -> str:
        """Flatten the message to the plain text the engine consumes.

        Text parts are concatenated. A message without text parts
        falls back to a JSON rendering of its data parts, mirroring
        how structured content was stringified before the standard
        message shape was adopted.
        """
        texts = [p.text for p in self.parts if p.text is not None]
        if texts:
            return "".join(texts)
        data = [p.data for p in self.parts if p.data is not None]
        if data:
            return json.dumps(data[0] if len(data) == 1 else data, ensure_ascii=False)
        return ""


class SendMessageConfiguration(BaseModel):
    acceptedOutputModes: list[str] = Field(default_factory=list)
    returnImmediately: Optional[bool] = None
    historyLength: Optional[int] = None

    model_config = {"extra": "allow"}


class SendMessageRequest(BaseModel):
    message: A2AMessage
    configuration: Optional[SendMessageConfiguration] = None
    metadata: Optional[dict[str, Any]] = None

    model_config = {"extra": "allow"}

    def return_immediately(self) -> bool:
        if self.configuration is not None and self.configuration.returnImmediately:
            return True
        # Pre-standard requests carried the flag at the top level.
        extra = self.model_extra or {}
        return bool(extra.get("returnImmediately"))


class TaskStatusBody(BaseModel):
    state: str
    message: Optional[A2AMessage] = None
    timestamp: Optional[str] = None


class Task(BaseModel):
    id: str
    contextId: Optional[str] = None
    status: TaskStatusBody
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    history: list[A2AMessage] = Field(default_factory=list)
    metadata: Optional[dict[str, Any]] = None


class SendMessageResponse(BaseModel):
    task: Task


class ListTasksResponse(BaseModel):
    tasks: list[Task]
    nextPageToken: str = ""
    pageSize: int = 0
    totalSize: int = 0


_TASK_STATE_BY_INTERNAL = {
    "IN_PROGRESS": "TASK_STATE_WORKING",
    "CANCEL_REQUESTED": "TASK_STATE_WORKING",
    "SUCCEEDED": "TASK_STATE_COMPLETED",
    "FAILED": "TASK_STATE_FAILED",
    "CANCELLED": "TASK_STATE_CANCELED",
}


def message_from_stored(
    stored: Any, *, fallback_id: str, default_role: str
) -> Optional[A2AMessage]:
    """Rebuild a standard Message from a stored message dict.

    Handles both the standard shape (parts) and the pre-standard
    shape (role/content) that older task records persist.
    """
    if not isinstance(stored, dict):
        return None
    data = dict(stored)
    if "parts" not in data and "content" in data:
        parts = _parts_from_legacy_content(data.pop("content"))
        data["parts"] = [p.model_dump(exclude_none=True) for p in parts]
    # Non-standard keys stored alongside the message (for example the
    # background job reports the server attaches to its output) are
    # carried in metadata, not as extra message fields.
    known = {
        "messageId",
        "contextId",
        "taskId",
        "role",
        "parts",
        "metadata",
        "extensions",
        "referenceTaskIds",
    }
    extras = {k: v for k, v in data.items() if k not in known}
    if extras:
        data = {k: v for k, v in data.items() if k in known}
        data["metadata"] = {**extras, **(data.get("metadata") or {})}
    message = A2AMessage.model_validate(data)
    if not message.messageId:
        message.messageId = fallback_id
    if not message.role:
        message.role = default_role
    return message


def task_to_model(rec: Any) -> Task:
    history: list[A2AMessage] = []
    context_id: Optional[str] = None
    input_message = message_from_stored(
        rec.input_message, fallback_id=f"{rec.id}:input", default_role=ROLE_USER
    )
    if input_message is not None:
        history.append(input_message)
        context_id = input_message.contextId
    output_message = message_from_stored(
        rec.output_message, fallback_id=f"{rec.id}:output", default_role=ROLE_AGENT
    )
    if output_message is not None:
        history.append(output_message)

    metadata: Optional[dict[str, Any]] = None
    if rec.error:
        metadata = {"error": rec.error}
    return Task(
        id=rec.id,
        contextId=context_id,
        status=TaskStatusBody(
            state=_TASK_STATE_BY_INTERNAL.get(
                str(rec.status), "TASK_STATE_UNSPECIFIED"
            ),
            timestamp=rec.updated_at,
        ),
        history=history,
        metadata=metadata,
    )
