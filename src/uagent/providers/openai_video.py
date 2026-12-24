"""Temporary OpenAI Responses video_read attachment preparation."""

from __future__ import annotations

import base64
import logging
import os
from copy import deepcopy
from typing import Any

from ..attachment_routing import (
    NATIVE,
    OPENAI_VIDEO_READ_MODELS,
    route_attachment,
)

_LOG = logging.getLogger(__name__)
_MAX_VIDEO_BYTES = 50_000_000


# Added to the instructions of a request that has only the hosted video tool.
VIDEO_TURN_NOTE = (
    "This request carries a video, so video_read is the only tool available; the "
    "local tools are not. Answer from the video. If the user also asked for "
    "something that needs a local tool (such as saving a file), do not claim to "
    "have done it: say that it can be done in the next message."
)


def openai_video_read_enabled(model: str | None) -> bool:
    """Whether the documented OpenAI hosted video_read model is selected."""
    return str(model or "").strip().lower() in OPENAI_VIDEO_READ_MODELS


def has_video_reference(messages: list[dict[str, Any]]) -> bool:
    """Whether request messages contain a prepared OpenAI video file ID."""
    for message in messages or []:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        attachments = message.get("attachments")
        if not isinstance(attachments, list):
            continue
        for attachment in attachments:
            if (
                isinstance(attachment, dict)
                and attachment.get("native") is not False
                and str(attachment.get("mime") or "").lower() == "video/mp4"
                and isinstance(attachment.get("file_id"), str)
                and attachment["file_id"].strip()
            ):
                return True
    return False


def _pending_video(attachment: Any, model: str) -> tuple[str, str] | None:
    """Where to read an MP4 this request must upload, or None.

    ``("data", <base64>)`` or ``("path", <local path>)``. The attachment's own
    bytes win: an AG-UI entry's ``saved_path`` is relative to the task's
    sandbox workspace, not to this process.
    """
    if not isinstance(attachment, dict) or attachment.get("native") is False:
        return None
    mime = (
        str(
            attachment.get("mime")
            or attachment.get("mime_type")
            or attachment.get("content_type")
            or ""
        )
        .strip()
        .lower()
    )
    if mime != "video/mp4" or attachment.get("file_id"):
        return None
    source: tuple[str, str] | None = None
    size = 0
    data_url = attachment.get("data_url")
    if isinstance(data_url, str) and data_url.startswith("data:"):
        header, _, data = data_url.partition(",")
        if ";base64" in header and data:
            source = ("data", data)
            size = len(data) * 3 // 4 - data[-2:].count("=")
    if source is None:
        path = (
            attachment.get("saved_path")
            or attachment.get("path")
            or attachment.get("file_path")
        )
        if not isinstance(path, str) or not os.path.isfile(path.strip()):
            return None
        source = ("path", path.strip())
        size = os.path.getsize(source[1])
    if size > _MAX_VIDEO_BYTES:
        return None
    routed = route_attachment(
        media_type=mime,
        size=size,
        provider="openai",
        model=model,
        use_responses_api=True,
    )
    return source if routed == NATIVE else None


def _turn_attachments(messages: list[dict[str, Any]]) -> list[Any]:
    """The attachments of this turn's user messages, in order.

    OpenAI refuses a hosted ``video_read`` next to tools that the client runs,
    so a request with a video has none of our tools. Only the turn that brings
    the video therefore sends it; from the next question on the tools are back
    and the video is named by its path in the text.
    """
    found: list[Any] = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        if message.get("role") == "assistant":
            found.clear()
            continue
        if message.get("role") != "user":
            continue
        attachments = message.get("attachments")
        if isinstance(attachments, list):
            found.extend(attachments)
    return found


def needs_video_upload(
    messages: list[dict[str, Any]],
    *,
    provider: str,
    model: str,
    use_responses_api: bool,
) -> bool:
    """Whether this round must upload a video before its request."""
    if not use_responses_api or str(provider or "").strip().lower() != "openai":
        return False
    if not openai_video_read_enabled(model):
        return False
    return any(
        _pending_video(attachment, model) is not None
        for attachment in _turn_attachments(messages)
    )


def prepare_video_references(
    client: Any,
    messages: list[dict[str, Any]],
    *,
    model: str,
    uploaded_files: dict[tuple[str, str], str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Upload routed MP4s for this request and return temporary file IDs.

    The original conversation is not mutated. Callers must delete the returned
    IDs in a ``finally`` block after the Responses request finishes.

    ``uploaded_files`` keeps the uploads of one round, so a repeated request
    uses the same files. Its owner deletes them, also when this call fails;
    without it a failed call deletes its own uploads. The error of the Files API
    is raised as it is, so the round's retry rules can read its status.
    """
    if not openai_video_read_enabled(model):
        return messages, []

    prepared = deepcopy(messages)
    uploaded_ids: list[str] = []
    try:
        for attachment in _turn_attachments(prepared):
            source = _pending_video(attachment, model)
            if source is None:
                continue
            known_id = (uploaded_files or {}).get(source)
            if known_id:
                uploaded_ids.append(known_id)
                attachment["file_id"] = known_id
                continue
            kind, value = source
            if kind == "data":
                name = os.path.basename(str(attachment.get("name") or ""))
                uploaded = client.files.create(
                    file=(name or "video.mp4", base64.b64decode(value), "video/mp4"),
                    purpose="user_data",
                )
            else:
                with open(value, "rb") as video_file:
                    uploaded = client.files.create(
                        file=video_file,
                        purpose="user_data",
                    )
            file_id = getattr(uploaded, "id", None)
            if isinstance(uploaded, dict):
                file_id = uploaded.get("id", file_id)
            if not isinstance(file_id, str) or not file_id.strip():
                raise RuntimeError("OpenAI Files API returned no video file ID")
            file_id = file_id.strip()
            uploaded_ids.append(file_id)
            attachment["file_id"] = file_id
            if uploaded_files is not None:
                uploaded_files[source] = file_id
    except Exception:
        if uploaded_files is None:
            delete_uploaded_video_files(client, uploaded_ids)
        raise

    return prepared, uploaded_ids


def delete_uploaded_video_files(client: Any, file_ids: list[str]) -> None:
    """Best-effort deletion of temporary OpenAI Files API uploads."""
    files_api = getattr(client, "files", None)
    delete = getattr(files_api, "delete", None)
    if not callable(delete):
        return
    for file_id in file_ids or []:
        try:
            delete(file_id)
        except Exception as exc:
            _LOG.warning(
                "Could not delete temporary OpenAI video file (%s)",
                type(exc).__name__,
            )


__all__ = [
    "delete_uploaded_video_files",
    "has_video_reference",
    "needs_video_upload",
    "openai_video_read_enabled",
    "prepare_video_references",
]
