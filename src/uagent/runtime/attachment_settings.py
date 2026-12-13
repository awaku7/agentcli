"""Attachment limits and delivery switches, shared by every entry point.

The values used to be constants in ``a2a/agui_attachments.py``.  They
are parameters now (issue #680): a CLI option on ``uaga`` / ``uagw`` /
``uagg`` sets the matching ``UAGENT_ATTACHMENT_*`` environment
variable at startup, and :func:`attachment_settings` reads the
environment (option over environment over default).  An invalid
environment value falls back to the default and is logged, so a typo
never disables a limit.

- ``max_count`` / ``max_total_bytes``: the per-run request caps of an
  AG-UI run (``POST /agui/run`` ``attachments``).
- ``inline_max_chars``: how much of a text attachment is inlined into
  the message (0 inlines nothing; the file is still given by path).
- ``native``: ``auto`` sends an attachment in the provider's own form
  when both the model (llmcapa) and the adapter support it; ``off``
  never does, so every attachment is given by path only.
- ``native_max_bytes``: an optional per-file ceiling for native
  delivery (0 = none); a larger file is given by path only.
- ``native_max_pages``: the PDF pages one request may carry natively
  (0 = each adapter's default: Claude 100, Gemini 1000, OpenAI none).
  A value raises or lowers that, but never above the model's own limit
  (llmcapa's ``document.max_pages``, e.g. 600 for Claude models with a
  1M-token context); see ``attachment_routing.pdf_page_limit``.
- ``transcribe_max_bytes``: the largest workspace file the host
  transcribes for a sandboxed turn (runtime/sandbox_host_broker.py).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from typing import Any, Callable

from ..env_utils import env_get
from ..i18n import _

ENV_MAX_COUNT = "UAGENT_ATTACHMENT_MAX_COUNT"
ENV_MAX_TOTAL_BYTES = "UAGENT_ATTACHMENT_MAX_TOTAL_BYTES"
ENV_INLINE_MAX_CHARS = "UAGENT_ATTACHMENT_INLINE_MAX_CHARS"
ENV_NATIVE = "UAGENT_ATTACHMENT_NATIVE"
ENV_NATIVE_MAX_BYTES = "UAGENT_ATTACHMENT_NATIVE_MAX_BYTES"
ENV_NATIVE_MAX_PAGES = "UAGENT_ATTACHMENT_NATIVE_MAX_PAGES"
ENV_TRANSCRIBE_MAX_BYTES = "UAGENT_ATTACHMENT_TRANSCRIBE_MAX_BYTES"

DEFAULT_MAX_COUNT = 8
DEFAULT_MAX_TOTAL_BYTES = 10 * 1024 * 1024
DEFAULT_INLINE_MAX_CHARS = 100_000
DEFAULT_NATIVE = "auto"
DEFAULT_NATIVE_MAX_BYTES = 0
DEFAULT_NATIVE_MAX_PAGES = 0
DEFAULT_TRANSCRIBE_MAX_BYTES = 25 * 1024 * 1024

NATIVE_MODES = ("auto", "off")

# Sanity bounds: a value outside them is rejected (CLI) or ignored
# (environment), never clamped silently into something else.
_MAX_COUNT_RANGE = (1, 256)
_MAX_TOTAL_BYTES_RANGE = (1, 1024 * 1024 * 1024)
_INLINE_MAX_CHARS_RANGE = (0, 10_000_000)
_NATIVE_MAX_BYTES_RANGE = (0, 1024 * 1024 * 1024)
_NATIVE_MAX_PAGES_RANGE = (0, 100_000)
_TRANSCRIBE_MAX_BYTES_RANGE = (1, 1024 * 1024 * 1024)


@dataclass(frozen=True)
class AttachmentSettings:
    max_count: int = DEFAULT_MAX_COUNT
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES
    inline_max_chars: int = DEFAULT_INLINE_MAX_CHARS
    native: str = DEFAULT_NATIVE
    native_max_bytes: int = DEFAULT_NATIVE_MAX_BYTES
    native_max_pages: int = DEFAULT_NATIVE_MAX_PAGES
    transcribe_max_bytes: int = DEFAULT_TRANSCRIBE_MAX_BYTES


def _int_in_range(raw: str, bounds: tuple[int, int]) -> int | None:
    try:
        value = int(raw.strip().replace("_", ""))
    except (TypeError, ValueError):
        return None
    low, high = bounds
    return value if low <= value <= high else None


def _env_int(name: str, default: int, bounds: tuple[int, int]) -> int:
    raw = (env_get(name, "") or "").strip()
    if not raw:
        return default
    value = _int_in_range(raw, bounds)
    if value is None:
        _log_invalid(name, raw, default)
        return default
    return value


def _log_invalid(name: str, raw: str, default: Any) -> None:
    try:
        from .logging_setup import log_event

        log_event(
            "attachment.settings_invalid",
            name=name,
            value=raw[:32],
            fallback=str(default),
        )
    except Exception:
        pass


def attachment_settings() -> AttachmentSettings:
    """The effective settings (read from the environment on each call)."""
    native = (env_get(ENV_NATIVE, "") or "").strip().lower() or DEFAULT_NATIVE
    if native not in NATIVE_MODES:
        _log_invalid(ENV_NATIVE, native, DEFAULT_NATIVE)
        native = DEFAULT_NATIVE
    return AttachmentSettings(
        max_count=_env_int(ENV_MAX_COUNT, DEFAULT_MAX_COUNT, _MAX_COUNT_RANGE),
        max_total_bytes=_env_int(
            ENV_MAX_TOTAL_BYTES, DEFAULT_MAX_TOTAL_BYTES, _MAX_TOTAL_BYTES_RANGE
        ),
        inline_max_chars=_env_int(
            ENV_INLINE_MAX_CHARS, DEFAULT_INLINE_MAX_CHARS, _INLINE_MAX_CHARS_RANGE
        ),
        native=native,
        native_max_bytes=_env_int(
            ENV_NATIVE_MAX_BYTES, DEFAULT_NATIVE_MAX_BYTES, _NATIVE_MAX_BYTES_RANGE
        ),
        native_max_pages=_env_int(
            ENV_NATIVE_MAX_PAGES, DEFAULT_NATIVE_MAX_PAGES, _NATIVE_MAX_PAGES_RANGE
        ),
        transcribe_max_bytes=_env_int(
            ENV_TRANSCRIBE_MAX_BYTES,
            DEFAULT_TRANSCRIBE_MAX_BYTES,
            _TRANSCRIBE_MAX_BYTES_RANGE,
        ),
    )


# --- CLI ---------------------------------------------------------------


def _bounded_int(bounds: tuple[int, int]) -> Callable[[str], int]:
    def parse(raw: str) -> int:
        value = _int_in_range(raw, bounds)
        if value is None:
            raise argparse.ArgumentTypeError(
                _("must be an integer from %(low)d to %(high)d")
                % {"low": bounds[0], "high": bounds[1]}
            )
        return value

    return parse


def add_attachment_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the attachment options to an entry point's parser."""
    parser.add_argument(
        "--attachment-max-count",
        dest="attachment_max_count",
        type=_bounded_int(_MAX_COUNT_RANGE),
        default=None,
        help=_(
            "Maximum number of attachments per run (default: 8). "
            "Overrides UAGENT_ATTACHMENT_MAX_COUNT."
        ),
    )
    parser.add_argument(
        "--attachment-max-total-bytes",
        dest="attachment_max_total_bytes",
        type=_bounded_int(_MAX_TOTAL_BYTES_RANGE),
        default=None,
        help=_(
            "Maximum total size of a run's attachments in bytes (default: "
            "10485760). Overrides UAGENT_ATTACHMENT_MAX_TOTAL_BYTES."
        ),
    )
    parser.add_argument(
        "--attachment-inline-max-chars",
        dest="attachment_inline_max_chars",
        type=_bounded_int(_INLINE_MAX_CHARS_RANGE),
        default=None,
        help=_(
            "Characters of a text attachment inlined into the message "
            "(default: 100000; 0 inlines nothing). Overrides "
            "UAGENT_ATTACHMENT_INLINE_MAX_CHARS."
        ),
    )
    parser.add_argument(
        "--attachment-native",
        dest="attachment_native",
        choices=NATIVE_MODES,
        default=None,
        help=_(
            "Send attachments in the model's own input form when the model "
            "and provider support it (auto, default) or always give them by "
            "path only (off). Overrides UAGENT_ATTACHMENT_NATIVE."
        ),
    )
    parser.add_argument(
        "--attachment-native-max-bytes",
        dest="attachment_native_max_bytes",
        type=_bounded_int(_NATIVE_MAX_BYTES_RANGE),
        default=None,
        help=_(
            "Largest file sent in the model's own input form, in bytes (default: "
            "0, no limit beyond the model's). Overrides "
            "UAGENT_ATTACHMENT_NATIVE_MAX_BYTES."
        ),
    )
    parser.add_argument(
        "--attachment-native-max-pages",
        dest="attachment_native_max_pages",
        type=_bounded_int(_NATIVE_MAX_PAGES_RANGE),
        default=None,
        help=_(
            "PDF pages one request may send in the model's own input form "
            "(default: 0, each provider's default: Claude 100, Gemini 1000). "
            "Never above the model's own limit. Overrides "
            "UAGENT_ATTACHMENT_NATIVE_MAX_PAGES."
        ),
    )
    parser.add_argument(
        "--attachment-transcribe-max-bytes",
        dest="attachment_transcribe_max_bytes",
        type=_bounded_int(_TRANSCRIBE_MAX_BYTES_RANGE),
        default=None,
        help=_(
            "Largest file the host transcribes for a sandboxed turn, in bytes "
            "(default: 26214400). Overrides UAGENT_ATTACHMENT_TRANSCRIBE_MAX_BYTES."
        ),
    )


_ARG_TO_ENV = {
    "attachment_transcribe_max_bytes": ENV_TRANSCRIBE_MAX_BYTES,
    "attachment_max_count": ENV_MAX_COUNT,
    "attachment_max_total_bytes": ENV_MAX_TOTAL_BYTES,
    "attachment_inline_max_chars": ENV_INLINE_MAX_CHARS,
    "attachment_native": ENV_NATIVE,
    "attachment_native_max_bytes": ENV_NATIVE_MAX_BYTES,
    "attachment_native_max_pages": ENV_NATIVE_MAX_PAGES,
}


def apply_attachment_arguments(args: Any) -> None:
    """Export the given options as ``UAGENT_ATTACHMENT_*`` for this process.

    ``args`` is an argparse namespace or a dict.  Options that were not
    given leave the environment as it is.
    """
    import os

    values = args if isinstance(args, dict) else vars(args)
    for dest, env_name in _ARG_TO_ENV.items():
        value = values.get(dest)
        if value is not None:
            os.environ[env_name] = str(value)
