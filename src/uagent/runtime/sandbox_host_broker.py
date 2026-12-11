"""Host-side operations offered to sandboxed turns (issue #680, route B).

A sandboxed turn's tools run inside an isolated workspace with no network
and no API keys.  Some useful operations need both, such as
transcribing an audio file through a speech-to-text API.  The host runs
them on the sandbox's behalf, with tight rules:

- the only file input is a **workspace-relative path** in the calling
  scope's own workspace.  The host resolves it there, refuses absolute
  paths, ``..``, symbolic links and anything that is not a regular file,
  and reads the file itself.  No host path and no URL can be given;
- a per-file size cap (``--attachment-transcribe-max-bytes``);
- API keys stay on the host.  Only the operation's result text returns,
  naming the workspace path, never the host path;
- the call goes through the scope checks of every sandbox call (the
  manager checks the scope out exactly like ``run_tool``).

The operations are offered to the model with the sandbox tool specs
(:func:`host_brokered_tool_specs`), independent of host plugins.
"""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Any

HOST_BROKERED_TOOL_NAMES = frozenset({"audio_transcribe"})

_TRANSCRIBE_ARGS = frozenset(
    {
        "path",
        "model",
        "language",
        "prompt",
        "diarize",
        "keyterm",
        "filler_words",
        "itn_format",
    }
)


def host_brokered_tool_specs() -> list[dict[str, Any]]:
    """Function specs for the host-brokered operations (static, English)."""
    return [
        {
            "type": "function",
            "function": {
                "name": "audio_transcribe",
                "description": (
                    "Transcribe an audio file in the workspace to text with the "
                    "server's speech-to-text service. The file is read by the "
                    "host on the sandbox's behalf; give its workspace-relative "
                    "path (for example an attachment's path)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Workspace-relative path of the audio file."
                            ),
                        },
                        "model": {
                            "type": "string",
                            "description": (
                                "Transcription model; omit for the provider default."
                            ),
                        },
                        "language": {
                            "type": "string",
                            "description": "Language hint, e.g. ja or en.",
                        },
                        "prompt": {
                            "type": "string",
                            "description": "Optional context to guide the transcription.",
                        },
                        "diarize": {
                            "type": "boolean",
                            "description": "Grok/xAI only: speaker diarization.",
                        },
                        "keyterm": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Grok/xAI only: terms to bias toward.",
                        },
                        "filler_words": {
                            "type": "boolean",
                            "description": "Grok/xAI only: keep filler words.",
                        },
                        "itn_format": {
                            "type": "boolean",
                            "description": (
                                "Grok/xAI only: inverse text normalization."
                            ),
                        },
                    },
                    "required": ["path"],
                    "additionalProperties": False,
                },
            },
        }
    ]


def _error(message: str) -> str:
    return f"[sandbox broker] {message}"


def _check_relative(relative: Any) -> str:
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError("path must be a non-empty workspace-relative path")
    relative = relative.strip()
    candidate = Path(relative)
    if (
        candidate.is_absolute()
        or candidate.drive
        or "\\" in relative
        or ":" in relative
        or any(part in {"..", ".", ""} for part in relative.split("/"))
    ):
        raise ValueError("path must be a plain workspace-relative path")
    return relative


def read_workspace_file(workspace: Path, relative: Any, max_bytes: int) -> bytes:
    """The bytes of the regular file ``relative`` names inside ``workspace``.

    The sandbox can change its workspace while the host reads it, so the
    file is opened without following symbolic links at any step (each
    directory is opened relative to the previous one with ``O_NOFOLLOW``
    where the platform has ``dir_fd``) and checked on the open handle.
    Raises ValueError for anything else.
    """
    relative = _check_relative(relative)
    parts = relative.split("/")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory_flag = getattr(os, "O_DIRECTORY", 0)
    if os.open in os.supports_dir_fd and nofollow:
        fd = os.open(str(workspace), os.O_RDONLY | directory_flag)
        try:
            for part in parts[:-1]:
                try:
                    next_fd = os.open(
                        part, os.O_RDONLY | directory_flag | nofollow, dir_fd=fd
                    )
                except OSError:
                    raise ValueError(
                        f"file not found in the workspace: {relative}"
                    ) from None
                os.close(fd)
                fd = next_fd
            try:
                file_fd = os.open(parts[-1], os.O_RDONLY | nofollow, dir_fd=fd)
            except OSError:
                raise ValueError(
                    f"file not found in the workspace (or a link): {relative}"
                ) from None
        finally:
            os.close(fd)
    else:
        # No dir_fd (Windows): refuse links on the way, then confirm the
        # opened file is still inside the workspace.
        root = Path(workspace).resolve()
        cursor = root
        for part in parts:
            cursor = cursor / part
            try:
                if stat.S_ISLNK(os.lstat(cursor).st_mode):
                    raise ValueError("path crosses a symbolic link")
            except OSError:
                raise ValueError(
                    f"file not found in the workspace: {relative}"
                ) from None
        if root not in cursor.resolve().parents:
            raise ValueError("path escapes the workspace")
        try:
            file_fd = os.open(str(cursor), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        except OSError:
            raise ValueError(f"file not found in the workspace: {relative}") from None
    info = os.fstat(file_fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(file_fd)
        raise ValueError(f"not a regular file: {relative}")
    with os.fdopen(file_fd, "rb") as handle:
        if info.st_size > max_bytes:
            raise ValueError(
                f"file is {info.st_size} bytes; the limit for this operation "
                f"is {max_bytes} bytes"
            )
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(
            f"file is over the limit for this operation ({max_bytes} bytes)"
        )
    return data


def run_host_brokered(workspace: Path, name: str, args: Any) -> str:
    """Run one host-brokered operation for the scope owning ``workspace``."""
    if name not in HOST_BROKERED_TOOL_NAMES:
        return _error(f"unknown operation: {name}")
    if not isinstance(args, dict):
        return _error("arguments must be an object")
    unknown = sorted(set(args) - _TRANSCRIBE_ARGS)
    if unknown:
        # "url" lands here too: the broker never fetches a URL.
        return _error(f"unsupported arguments: {', '.join(unknown)}")
    from .attachment_settings import attachment_settings

    relative = args.get("path")
    try:
        data = read_workspace_file(
            workspace, relative, attachment_settings().transcribe_max_bytes
        )
    except ValueError as exc:
        return _error(str(exc))
    relative = str(relative).strip()
    from ..tools.audio_transcribe_tool import transcribe_trusted_file

    # Transcribe a host-side copy: nothing the sandbox does to its
    # workspace meanwhile can change what the host sends.
    suffix = Path(relative).suffix[:16]
    handle = tempfile.NamedTemporaryFile(
        prefix="uagent-broker-", suffix=suffix, delete=False
    )
    try:
        with handle:
            handle.write(data)
        options = {key: value for key, value in args.items() if key != "path"}
        return transcribe_trusted_file(handle.name, options, display_path=relative)
    finally:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
