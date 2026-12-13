from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any, Optional

try:
    from pydantic import BaseModel, Field, model_serializer
except ImportError:
    from .._pip_auto import install_with_status as _install_pd

    _install_pd("pydantic")
    from pydantic import BaseModel, Field, model_serializer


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


# The content fields of a Part, in the priority order text_content()
# flattens them: the first non-None field is the part's content.
_PART_CONTENT_FIELDS = ("text", "data", "raw", "url")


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

    @model_serializer(mode="wrap")
    def _serialize_part(self, handler: Any) -> dict[str, Any]:
        out = handler(self)
        # The content fields share a oneof in the A2A schema, and
        # ``data`` is a google.protobuf.Value, for which a JSON null
        # is a present value rather than an unset field: a text part
        # serialized with ``"data": null`` alongside its text parses
        # back as a data part and loses the text. Emit only the
        # active content field. An explicitly supplied ``data: null``
        # is a real JSON-null value, not an absent field, so it is
        # kept when no other content field is active.
        active = next(
            (name for name in _PART_CONTENT_FIELDS if getattr(self, name) is not None),
            None,
        )
        for name in _PART_CONTENT_FIELDS:
            if name == active:
                continue
            if name == "data" and active is None and "data" in self.model_fields_set:
                # Keep the JSON null even when the wire form drops unset
                # (None) fields with exclude_none.
                out["data"] = None
                continue
            out.pop(name, None)
        return out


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

        Every part contributes, in order: a text part verbatim, a
        data part as JSON, a raw part verbatim and a url part as the
        URL itself. Returning only the text parts when a message
        mixes text with data would execute an incomplete request
        (an instruction whose measurements sit in the data part),
        and a file/url-only message would reach the engine empty.
        A message made only of data parts keeps the JSON rendering
        structured content had before the standard message shape
        was adopted.
        """
        if all(p.text is None and p.raw is None and p.url is None for p in self.parts):
            data = [p.data for p in self.parts if p.data is not None]
            if data:
                return json.dumps(
                    data[0] if len(data) == 1 else data, ensure_ascii=False
                )
            return ""
        segments: list[str] = []
        for part in self.parts:
            if part.text is not None:
                segments.append(part.text)
            elif part.data is not None:
                segments.append(json.dumps(part.data, ensure_ascii=False))
            elif part.raw is not None:
                segments.append(part.raw)
            elif part.url is not None:
                segments.append(part.url)
        return "\n".join(segments)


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

    def history_length(self) -> Optional[int]:
        if (
            self.configuration is not None
            and self.configuration.historyLength is not None
        ):
            return self.configuration.historyLength
        # Pre-standard requests carried the field at the top level.
        extra = self.model_extra or {}
        value = extra.get("historyLength")
        return value if isinstance(value, int) and not isinstance(value, bool) else None


class TaskStatusBody(BaseModel):
    state: str
    message: Optional[A2AMessage] = None
    timestamp: Optional[str] = None


class Artifact(BaseModel):
    """An A2A 1.0 Artifact: a discrete output produced by a task."""

    artifactId: str
    name: Optional[str] = None
    description: Optional[str] = None
    parts: list[Part] = Field(default_factory=list)
    metadata: Optional[dict[str, Any]] = None
    extensions: list[str] = Field(default_factory=list)

    model_config = {"extra": "allow"}


class Task(BaseModel):
    id: str
    contextId: Optional[str] = None
    status: TaskStatusBody
    artifacts: list[Artifact] = Field(default_factory=list)
    history: list[A2AMessage] = Field(default_factory=list)
    metadata: Optional[dict[str, Any]] = None


class SendMessageResponse(BaseModel):
    """SendMessage result: a Task, or a Message when the agent answers directly."""

    task: Optional[Task] = None
    message: Optional[A2AMessage] = None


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
    "INPUT_REQUIRED": "TASK_STATE_INPUT_REQUIRED",
}

# Key of a stored history message that holds the text replayed to the
# model for that turn (the agent's work before it asked, and its
# question). Server-private: never part of the A2A message.
REPLAY_KEY = "uagReplay"

# Every TaskState in the A2A 1.0 specification (section 4.1.3).
_TASK_STATES = {
    "TASK_STATE_UNSPECIFIED",
    "TASK_STATE_SUBMITTED",
    "TASK_STATE_WORKING",
    "TASK_STATE_COMPLETED",
    "TASK_STATE_FAILED",
    "TASK_STATE_CANCELED",
    "TASK_STATE_INPUT_REQUIRED",
    "TASK_STATE_REJECTED",
    "TASK_STATE_AUTH_REQUIRED",
}


def is_known_task_state(state: str) -> bool:
    """Whether a value is a TaskState from the A2A 1.0 specification."""
    return state in _TASK_STATES


def internal_statuses_for_task_state(state: str) -> tuple[str, ...]:
    """Internal task statuses whose standard state is ``state``.

    More than one internal status can share a standard state (both
    IN_PROGRESS and CANCEL_REQUESTED are TASK_STATE_WORKING), and a
    standard state with no entry here is one no stored task can be
    in, so filtering by it matches nothing.
    """
    return tuple(
        internal
        for internal, standard in _TASK_STATE_BY_INTERNAL.items()
        if standard == state
    )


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


def task_to_model(
    rec: Any,
    *,
    history_length: Optional[int] = None,
    include_artifacts: bool = True,
) -> Task:
    history: list[A2AMessage] = []
    context_id: Optional[str] = None
    input_message = message_from_stored(
        rec.input_message, fallback_id=f"{rec.id}:input", default_role=ROLE_USER
    )
    if input_message is not None:
        history.append(input_message)
        context_id = input_message.contextId
    # Later exchanges of a task that asked for input: its questions
    # and the requester's answers, in order.
    status_message: Optional[A2AMessage] = None
    for index, stored in enumerate(getattr(rec, "history", None) or []):
        if not isinstance(stored, dict):
            continue
        stored = {k: v for k, v in stored.items() if k != REPLAY_KEY}
        exchanged = message_from_stored(
            stored, fallback_id=f"{rec.id}:history:{index}", default_role=ROLE_USER
        )
        if exchanged is None:
            continue
        if exchanged.contextId is None:
            exchanged.contextId = context_id
        if exchanged.taskId is None:
            exchanged.taskId = rec.id
        history.append(exchanged)
        status_message = exchanged if exchanged.role == ROLE_AGENT else None
    if str(rec.status) != "INPUT_REQUIRED":
        # Only an input-required task's status names a message: the
        # question it is waiting on (A2A §6.3).
        status_message = None
    output_message = message_from_stored(
        rec.output_message, fallback_id=f"{rec.id}:output", default_role=ROLE_AGENT
    )
    artifacts: list[Artifact] = []
    if output_message is not None:
        # Engine outputs carry only role/content, but the A2A Message
        # contract requires a server message to name its context and,
        # when a task was created, its task. Attach the containing
        # task's identifiers instead of leaving both null, so clients
        # can associate the returned agent message with the correct
        # interaction (including on later task retrieval).
        if output_message.contextId is None:
            output_message.contextId = context_id
        if output_message.taskId is None:
            output_message.taskId = rec.id
        history.append(output_message)
        if include_artifacts:
            # The engine's result is a task output, not just a history
            # entry: standard clients read results from artifacts and are
            # told not to rely on history persistence, so publish the
            # stored output as an artifact as well. ListTasks callers
            # pass include_artifacts=False (the standard default) so a
            # listing view carries no output payload; the stored output
            # itself is untouched and GetTask still returns it.
            artifacts.append(
                Artifact(
                    artifactId=f"{rec.id}:artifact",
                    parts=output_message.parts,
                    metadata=output_message.metadata,
                )
            )

    if history_length is not None:
        # SendMessageConfiguration.historyLength caps the messages in
        # this response only; the stored history stays whole (a later
        # GetTask still returns it) and artifacts are not trimmed, so
        # the result remains retrievable even with a limit of zero.
        if history_length <= 0:
            history = []
        else:
            history = history[-history_length:]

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
            message=status_message,
            timestamp=rec.updated_at,
        ),
        artifacts=artifacts,
        history=history,
        metadata=metadata,
    )
