"""Temporary OpenAI Responses video_read attachment preparation."""

from __future__ import annotations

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


def prepare_video_references(
    client: Any,
    messages: list[dict[str, Any]],
    *,
    model: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Upload routed MP4s for this request and return temporary file IDs.

    The original conversation is not mutated. Callers must delete the returned
    IDs in a ``finally`` block after the Responses request finishes. Full history
    is replayed for video turns so later questions can re-upload the local video
    instead of depending on a persistent remote file.
    """
    if not openai_video_read_enabled(model):
        return messages, []

    prepared = deepcopy(messages)
    uploaded_ids: list[str] = []
    try:
        for message in prepared:
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            attachments = message.get("attachments")
            if not isinstance(attachments, list):
                continue
            for attachment in attachments:
                if (
                    not isinstance(attachment, dict)
                    or attachment.get("native") is False
                ):
                    continue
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
                    continue
                path = (
                    attachment.get("saved_path")
                    or attachment.get("path")
                    or attachment.get("file_path")
                )
                if not isinstance(path, str) or not path.strip():
                    continue
                path = path.strip()
                if not os.path.isfile(path):
                    continue
                size = os.path.getsize(path)
                if size > _MAX_VIDEO_BYTES:
                    continue
                if (
                    route_attachment(
                        media_type=mime,
                        size=size,
                        provider="openai",
                        model=model,
                        use_responses_api=True,
                    )
                    != NATIVE
                ):
                    continue
                with open(path, "rb") as video_file:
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
    except Exception as exc:
        delete_uploaded_video_files(client, uploaded_ids)
        raise RuntimeError("Could not prepare an OpenAI video for Responses") from exc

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
    "openai_video_read_enabled",
    "prepare_video_references",
]
