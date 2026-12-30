"""Tool trace lines and localized pre-execution action sentences.

Split out of ``tools/__init__.py`` (speed-first plan, P0-3). The package
re-exports these names; package-level state is read at call time.
"""

from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from itertools import groupby
from pathlib import Path
from threading import Lock
from typing import Any, Iterator

from ..runtime.spinner import stop_quietly as _spinner_stop_quietly
from ..utils.secret_mask import SECRET_MASK as _SECRET_MASK
from ..utils.secret_mask import mask_args as _mask_args
from .context import get_callbacks
from .i18n_helper import make_tool_translator

# Messages keep using the package's catalog (tools/__init__.json).
_ = make_tool_translator(Path(__file__).resolve().parent / "__init__.py")

_TRACE_LOCK = Lock()

# CLI tool traces whose result line has not been emitted yet, used to
# nest the result line under its own call in the tree display. A trace
# is nestable only while it is the sole outstanding trace: parallel
# batches emit several traces before any result, and their emission
# order need not match the call order, so a result must never nest
# under another call's trace (notably a same-name call with different
# arguments). Batched traces are marked non-nestable and their results
# print flat, naming the tool.
_PENDING_TRACES: list[dict[str, Any]] = []

# Completion timings for display consumers that receive a result
# through a message channel rather than the tree result line (the Web
# room): keyed by display_call_id, started at trace emission and
# finished by note_tool_finished(), so a result's elapsed time
# measures the call itself even when its message is delivered after a
# parallel batch completes. Bounded; the consumer pops its entry.
_TOOL_CALL_TIMINGS: dict[str, list] = {}
_TOOL_CALL_TIMINGS_MAX = 256


def _record_tool_call_start(call_id: str | None) -> None:
    if not call_id:
        return
    with _TRACE_LOCK:
        _TOOL_CALL_TIMINGS[call_id] = [time.monotonic(), None]
        while len(_TOOL_CALL_TIMINGS) > _TOOL_CALL_TIMINGS_MAX:
            _TOOL_CALL_TIMINGS.pop(next(iter(_TOOL_CALL_TIMINGS)), None)


def pop_tool_call_elapsed(call_id: str | None) -> float | None:
    """Pop one call's measured duration (finish minus trace start).

    Returns None when the call has no recorded timing or its finish
    was never noted (e.g. the executor was a test double that does
    not go through ``tools.run_tool``), so callers can fall back to
    their own start records.
    """
    if not call_id:
        return None
    with _TRACE_LOCK:
        entry = _TOOL_CALL_TIMINGS.pop(call_id, None)
    if entry is None:
        return None
    started, finished = entry
    if not isinstance(started, (int, float)) or not isinstance(finished, (int, float)):
        return None
    return max(0.0, finished - started)


# The (tool name, display_call_id) of the call currently executing in
# this context, bound by tools.run_tool() so a tool's own progress
# reporting (exec output streaming) can find its pending trace without
# the dispatcher passing ids through every tool signature.  Parallel
# batches submit each call with its own copied context, so bindings
# never leak across calls.
_CURRENT_DISPLAY_CALL: ContextVar[tuple[str, str | None] | None] = ContextVar(
    "uagent_current_display_call", default=None
)


@contextmanager
def bind_display_call(name: str, call_id: str | None) -> Iterator[None]:
    token = _CURRENT_DISPLAY_CALL.set((name, call_id))
    try:
        yield
    finally:
        _CURRENT_DISPLAY_CALL.reset(token)


def current_display_call_id(name: str) -> str | None:
    bound = _CURRENT_DISPLAY_CALL.get()
    if bound is not None and bound[0] == name:
        return bound[1]
    return None


def _localized_tool_action(name: str, args: dict[str, Any]) -> str:
    """Return the tool's localized pre-execution action line, or ``""``.

    Only used when ``UAGENT_SHOW_TOOL_RESULTS=2``. The text is masked and
    bounded by the display helper, so tools may describe paths and commands
    without sanitizing them here.
    """
    # Read from the package at call time so patches on
    # ``uagent.tools`` apply.
    from . import (
        _TOOL_DESCRIBERS,
    )

    describer = _TOOL_DESCRIBERS.get(name)
    if not callable(describer):
        return ""
    try:
        from ..runtime.tool_result_display import (
            bound_display_lines,
            tool_result_display_mode,
        )

        if tool_result_display_mode() < 2:
            return ""
        text = describer(dict(args or {}))
    except Exception:
        return ""
    if text is None:
        return ""
    return bound_display_lines(text)


def _tool_warning_lines(name: str, args: dict[str, Any]) -> list[str]:
    """Return the tool's warning lines for this call, or an empty list.

    Warnings come from the tool's own ``TOOL_WARNING`` provider, are
    masked and bounded like the action sentence, and are displayed on
    their own lines in the warning colour.
    """
    from . import _TOOL_WARNINGS

    provider = _TOOL_WARNINGS.get(name)
    if not callable(provider):
        return []
    try:
        from ..runtime.tool_result_display import (
            bound_display_lines,
            tool_result_display_mode,
        )

        if tool_result_display_mode() < 2:
            return []
        text = provider(dict(args or {}))
    except Exception:
        return []
    if not text:
        return []
    bounded = bound_display_lines(text)
    return [line for line in bounded.split("\n") if line]


def _format_change_counts(added: int, deleted: int) -> str:
    if added and deleted:
        return f"+{added} -{deleted}"
    if added:
        return f"+{added}"
    if deleted:
        return f"-{deleted}"
    return ""


def _tool_change_counts(name: str, args: dict[str, Any]) -> str:
    """Line-change counts for write-style tools, derived from the args.

    Display-only: computed from the patch text or written content at
    trace time, so the result line can show them next to the outcome.
    """
    try:
        if name == "apply_patch":
            patch_text = str((args or {}).get("patch_text") or "")
            if not patch_text:
                return ""
            from .apply_patch_tool import _parse_patch

            added = deleted = 0
            for patch in _parse_patch(patch_text):
                for hunk in patch.hunks:
                    for line in hunk.lines:
                        if line.startswith("+") and not line.startswith("+++"):
                            added += 1
                        elif line.startswith("-") and not line.startswith("---"):
                            deleted += 1
            if (args or {}).get("revert"):
                added, deleted = deleted, added
            return _format_change_counts(added, deleted)
        if name == "create_file":
            content = str((args or {}).get("content") or "")
            if not content:
                return ""
            return _format_change_counts(len(content.splitlines()), 0)
    except Exception:
        return ""
    return ""


_GENERIC_ACTION_ARG_KEYS = (
    "action",
    "operation",
    "mode",
    "filename",
    "filenames",
    "path",
    "paths",
    "file_path",
    "input_path",
    "output_path",
    "output",
    "source_path",
    "target_path",
    "src",
    "dst",
    "pcap_path",
    "zip_path",
    "location",
    "url",
    "origin",
    "destination",
    "target",
    "ip",
    "host",
    "port",
    "dev",
    "devname",
    "device_id",
    "query",
    "q",
    "pattern",
    "actor",
    "uri",
    "node_id",
    "object_type",
    "object_instance",
    "eoj",
    "obj",
    "epc",
    "command",
    "sheet_name",
    "output_dir",
    "namespace",
    "bridge",
    "ctrl",
    "task_id",
    "value",
    "edt",
    "selector",
    "method",
    "type",
    "address",
    "recipient",
    "external_port",
    "internal_ip",
    "group",
    "city",
    "prefecture",
    "zipcode",
    "title",
    "subject",
    "model",
    "index",
    "section",
    "depth",
    "start_line",
    "maxl",
    "limit",
    "count",
    "actions",
    "files",
    "targets",
    "business_url",
    "cart_id",
    "checkout_id",
    "mandate_id",
    "merchant_name",
    "currency",
    "amount",
    "max_amount",
    "batch_id",
    "new_dir",
    "dir",
    "file",
    "framework",
    "cwd",
    "timeout_sec",
    "xargs",
    "args",
    "channel_id",
    "topic",
    "qos",
    "to",
    "cc",
    "bcc",
    "service",
    "region",
    "resource",
    "provider",
    "api",
    "version",
    "memory_id",
    "property_name",
    "path_type",
    "via",
    "profile",
    "wait_s",
    "webhook_env",
    "body",
    "code",
    "commands",
    "content",
    "data",
    "data_hex",
    "message",
    "messages",
    "patch_text",
    "payload",
    "prompt",
    "script",
    "text",
    "texts",
    "dry_run",
    "revert",
    "overwrite",
    "deep",
    "confirm_write",
    "allow_danger",
    "allow_elevation",
    "retain",
    "return_immediately",
    "plain",
)

_GENERIC_CONTENT_ARG_KEYS = frozenset(
    {
        "body",
        "code",
        "commands",
        "content",
        "data",
        "data_hex",
        "message",
        "messages",
        "patch_text",
        "payload",
        "prompt",
        "script",
        "text",
        "texts",
    }
)


_URL_IN_TEXT_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)


def _sanitize_urls_in_text(text: str) -> str:
    """Replace URLs in a display string with their safe preview form.

    Generic secret masking cannot know which query keys are sensitive
    (OAuth codes, signed-URL signatures, emails), so every URL shown in
    an action detail goes through the same sanitization the tools'
    own describers use: credentials, query values, and fragments are
    suppressed.
    """
    from .i18n_helper import safe_display_url

    def _sub(match: re.Match[str]) -> str:
        try:
            return safe_display_url(match.group(0))
        except Exception:
            return match.group(0)

    return _URL_IN_TEXT_RE.sub(_sub, text)


def _sanitize_urls_deep(value: Any) -> Any:
    """Apply URL sanitization to every string inside a container."""
    if isinstance(value, str):
        return _sanitize_urls_in_text(value)
    if isinstance(value, list):
        return [_sanitize_urls_deep(item) for item in value]
    if isinstance(value, dict):
        return {
            _sanitize_urls_in_text(str(key)): _sanitize_urls_deep(item)
            for key, item in value.items()
        }
    return value


def _format_generic_action_value(
    key: str,
    value: Any,
    parameter_schema: dict[str, Any],
    *,
    force_safe: bool = False,
) -> str:
    """Format a schema-described argument without dumping free-form payloads."""

    try:
        from ..runtime.tool_result_display import tool_args_full_enabled

        full = tool_args_full_enabled()
    except Exception:
        full = False
    if full:
        # Full display: the whole (already secret-masked) value, with
        # URLs still sanitized — including inside lists and dicts.
        # json.dumps keeps it on one line.
        rendered = json.dumps(
            _sanitize_urls_deep(value), ensure_ascii=False, separators=(",", ":")
        )
        return f"{key}={rendered}"

    description = parameter_schema.get("description")
    description = " ".join(description.split()) if isinstance(description, str) else ""
    content_hint = not force_safe and (
        key.lower() in _GENERIC_CONTENT_ARG_KEYS
        or bool(
            _GENERIC_CONTENT_DESCRIPTION_RE.search(
                f"{key.replace('_', ' ')} {description}"
            )
        )
        or (
            isinstance(value, str)
            and key.lower() not in _GENERIC_ACTION_ARG_KEYS
            and not _GENERIC_SAFE_DESCRIPTION_RE.search(description)
        )
    )

    if content_hint:
        if isinstance(value, str):
            rendered = f"<{len(value)} chars>"
        elif isinstance(value, (list, dict)):
            rendered = f"<{len(value)} items>"
        else:
            rendered = "<provided>"
    elif key.lower() == "actions" and isinstance(value, list):
        kinds = [
            str(item.get("type") or item.get("action"))
            for item in value[:4]
            if isinstance(item, dict) and (item.get("type") or item.get("action"))
        ]
        suffix = f" ({', '.join(kinds)})" if kinds else ""
        rendered = f"<{len(value)} steps>{suffix}"
    elif isinstance(value, str):
        compact = _sanitize_urls_in_text(" ".join(value.split()))
        if len(compact) > 80:
            compact = compact[:77] + "..."
        rendered = json.dumps(compact, ensure_ascii=False)
    elif isinstance(value, list):
        if any(isinstance(item, dict) for item in value):
            rendered = f"<{len(value)} items>"
        else:
            preview = [
                _sanitize_urls_in_text(item) if isinstance(item, str) else item
                for item in value[:3]
            ]
            rendered = json.dumps(preview, ensure_ascii=False, separators=(",", ":"))
            if len(value) > len(preview):
                rendered += f" (+{len(value) - len(preview)} more)"
    elif isinstance(value, dict):
        rendered = f"<{len(value)} fields>"
    else:
        rendered = json.dumps(value, ensure_ascii=False)

    return f"{key}={rendered}"


_GENERIC_CONTENT_DESCRIPTION_RE = re.compile(
    r"\b(?:free[- ]form text|text content|message body|prompt|payload|body|content|"
    r"source code|script|unified diff|patch text|raw data|binary data)\b",
    re.IGNORECASE,
)
_GENERIC_SAFE_DESCRIPTION_RE = re.compile(
    r"\b(?:path|file name|filename|url|uri|host|ip address|address|identifier|"
    r"\bid\b|name|port|query|pattern|selector|command|action|operation|mode|"
    r"provider|model|status|location|destination|origin|value|number)\b",
    re.IGNORECASE,
)


def _tool_function_spec_for_action(name: str) -> dict[str, Any]:
    """Return a registered function schema for a tool action preview."""
    # Read from the package at call time so patches on
    # ``uagent.tools`` apply.
    from . import (
        TOOL_SPECS,
        _TOOLS_LOCK,
    )

    with _TOOLS_LOCK:
        for spec in TOOL_SPECS:
            function = spec.get("function")
            if isinstance(function, dict) and function.get("name") == name:
                return function
    return {}


def _generic_action_details(
    name: str, args: dict[str, Any], *, limit: int | None = None
) -> list[str]:
    """Return the formatted important-argument summaries for a tool call.

    Shared by the generic action sentence and the tree display's content
    tier. Free-form payloads are represented by their size, not printed
    verbatim, and values are secret-masked before formatting. ``limit``
    caps the list for one-line summaries; the content tier passes no
    limit and shows every important argument, one per line.
    """

    try:
        from ..runtime.tool_result_display import tool_args_full_enabled

        full = tool_args_full_enabled()
    except Exception:
        full = False
    try:
        # Full display needs the values whole: mask_args would
        # otherwise truncate long strings as a display-size guard.
        safe_args = _mask_args(args or {}, truncate=not full)
    except Exception:
        safe_args = {}
    if not isinstance(safe_args, dict):
        safe_args = {}

    function = _tool_function_spec_for_action(name)
    parameters = function.get("parameters")
    properties = parameters.get("properties") if isinstance(parameters, dict) else None
    if not isinstance(properties, dict):
        properties = {}

    by_lower = {str(key).lower(): str(key) for key in safe_args}
    ordered_keys: list[str] = []
    for key in _GENERIC_ACTION_ARG_KEYS:
        original_key = by_lower.get(key)
        if original_key and original_key not in ordered_keys:
            ordered_keys.append(original_key)

    # Include unfamiliar plugin arguments only when their schema clearly
    # identifies them as a target (for example, a file path or URL).
    for key in safe_args:
        if str(key) in ordered_keys:
            continue
        parameter = properties.get(key)
        description = (
            parameter.get("description") if isinstance(parameter, dict) else ""
        )
        if isinstance(description, str) and _GENERIC_SAFE_DESCRIPTION_RE.search(
            description
        ):
            ordered_keys.append(str(key))

    details: list[str] = []
    for key in ordered_keys:
        value = safe_args.get(key)
        if value is None or value == "" or value is False:
            continue
        parameter = properties.get(key)
        if not isinstance(parameter, dict):
            parameter = {}
        details.append(
            _format_generic_action_value(
                key,
                value,
                parameter,
                force_safe=name == "run_tests" and key.lower() == "target",
            )
        )
        if limit is not None and len(details) >= limit:
            break
    return details


# Lines shown of one long argument; UAGENT_TOOL_ARGS=full lifts both.
_ARGUMENT_MAX_LINES = 20
_PATCH_MAX_LINES = 200
_INLINE_ARGUMENT_CHARS = 80

_ELIDED_DETAIL_RE = re.compile(
    r"=(?:<(?:\d+ (?:chars|items|fields|steps)|provided)>.*|.*\.\.\.\"|.*\(\+\d+ more\))$",
    re.DOTALL,
)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [^-\r\n]*PRIVATE KEY-----.*?(?:-----END [^-\r\n]*PRIVATE KEY-----|\Z)",
    re.DOTALL,
)


# Credentials whose argument name does not say so to mask_args: environment
# and header values, keys and one-time codes, and what the secrets tool gets.
_HIDDEN_ARGUMENT_RE = re.compile(
    r"^(?:env|environment|environ|(?:\w+_)?headers?|(?:\w+_)?(?:nsec|otp|pin|passphrase|"
    r"mnemonic|b64|base64))$",
    re.IGNORECASE,
)
_HIDDEN_ARGUMENTS = frozenset({("secrets", "text")})
# The action line of the tool already says what the user needs to know.
_DESCRIBED_ARGUMENTS = frozenset({("parallel_edits", "tasks")})
_KNOWN_TOKEN_RE = re.compile(
    r"\b(?:nsec1[a-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"AKIA[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]*)"
)


def _mask_known_tokens(text: str) -> str:
    text = _PRIVATE_KEY_RE.sub(_SECRET_MASK, text)
    return _KNOWN_TOKEN_RE.sub(_SECRET_MASK, text)


def _is_opaque_value(key: str, text: str) -> bool:
    """A login code, encoded file or the like: nothing a person can read."""
    single_token = text.isascii() and not re.search(r"\s", text.strip())
    return single_token and (
        key.lower() == "code" or len(text) > _INLINE_ARGUMENT_CHARS
    )


def _bound_argument_line(line: str, *, diff: bool, max_chars: int) -> str:
    """Mask and bound one line, keeping its indentation."""
    from ..utils.secret_mask import _mask_inline_secrets

    line = line.expandtabs(4).rstrip()
    marker = ""
    if diff and line[:1] in {"+", "-", " "}:
        # Some mask patterns look at the start of a line.
        marker, line = line[0], line[1:]
    return (marker + _mask_inline_secrets(line))[:max_chars]


def _argument_lines(key: str, value: Any, *, full: bool) -> list[tuple[str, str]]:
    """Display an already masked argument as ``(kind, line)`` pairs.

    Short values stay on one ``key=value`` line; others become a ``key:``
    header with indented lines. Empty when only the size should be shown.
    """
    diff = key == "patch_text"
    if isinstance(value, str):
        text = _mask_known_tokens(value.replace("\r\n", "\n"))
        text = _CONTROL_CHARS_RE.sub("", _ANSI_ESCAPE_RE.sub("", text))
        if not full and _is_opaque_value(key, text):
            return []
        text = _sanitize_urls_in_text(text)
        inline = json.dumps(text, ensure_ascii=False)
    else:
        safe = _sanitize_urls_deep(value if full else _hide_nested(value))
        inline = _mask_known_tokens(
            json.dumps(safe, ensure_ascii=False, separators=(",", ":"))
        )
        text = _mask_known_tokens(json.dumps(safe, ensure_ascii=False, indent=2))
    if "\n" not in text.strip() or not isinstance(value, str):
        if len(inline) <= _INLINE_ARGUMENT_CHARS:
            return [("tool", f"{key}={inline}")]

    lines = text.strip("\n").splitlines()
    limit = _PATCH_MAX_LINES if diff else _ARGUMENT_MAX_LINES
    hidden = 0 if full else max(0, len(lines) - limit)
    if hidden:
        lines = lines[:limit]
    result = [("tool", f"{key}:")]
    for line in lines:
        kind = "tool"
        if diff and line.startswith("+") and not line.startswith("+++ "):
            kind = "tool_diff_add"
        elif diff and line.startswith("-") and not line.startswith("--- "):
            kind = "tool_diff_del"
        shown = _bound_argument_line(
            line, diff=diff, max_chars=100_000 if full else 400
        )
        result.append((kind, "    " + shown))
    if hidden:
        more = _(
            "trace.more_lines", default="… %(count)s more lines", count=str(hidden)
        )
        result.append(("tool", "    " + str(more)))
    return result


def _hides_argument(name: str, key: str) -> bool:
    return (name, key) in _HIDDEN_ARGUMENTS or bool(_HIDDEN_ARGUMENT_RE.match(key))


def _hide_nested(value: Any) -> Any:
    """Replace hidden values inside a container by their size."""
    if isinstance(value, list):
        return [_hide_nested(item) for item in value]
    if not isinstance(value, dict):
        return value
    result: dict[Any, Any] = {}
    for key, item in value.items():
        text = str(key)
        if item and _HIDDEN_ARGUMENT_RE.match(text):
            size = len(item) if isinstance(item, (str, list, dict)) else 0
            unit = "chars" if isinstance(item, str) else "items"
            result[key] = f"<{size} {unit}>" if size else _SECRET_MASK
        elif isinstance(item, str) and _is_opaque_value(text, item):
            result[key] = f"<{len(item)} chars>"
        else:
            result[key] = _hide_nested(item)
    return result


def _argument_tier(
    name: str, args: dict[str, Any], details: list[str]
) -> list[tuple[str, str]]:
    """The argument lines under the local action line.

    Unlike ``details``, which also feeds one-line and remote displays, this
    shows the contents of long arguments and every text argument.
    """
    from ..runtime.tool_result_display import tool_args_full_enabled

    full = tool_args_full_enabled()
    values = _mask_args(args or {}, truncate=False)
    if not isinstance(values, dict):
        values = {}
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    for detail in details:
        key = detail.split("=", 1)[0]
        seen.add(key)
        value = values.get(key)
        lines: list[tuple[str, str]] = []
        if name == "python_exec" and key == "code":
            pass  # shown as highlighted source by the caller
        elif full:
            # Already whole; only text of several lines reads better as a block.
            if isinstance(value, str) and "\n" in value.strip():
                lines = _argument_lines(key, value, full=True)
        elif (
            _ELIDED_DETAIL_RE.search(detail)
            and value is not None
            and not _hides_argument(name, key)
        ):
            lines = _argument_lines(key, value, full=False)
        result.extend(lines or [("tool", detail)])
    for raw_key, value in values.items():
        key = str(raw_key)
        if (
            key in seen
            or (not full and (name, key) in _DESCRIBED_ARGUMENTS)
            or not value
            or value == _SECRET_MASK
            or not isinstance(value, (str, list, dict))
        ):
            continue
        lines = []
        if not _hides_argument(name, key):
            lines = _argument_lines(key, value, full=full)
        unit = "chars" if isinstance(value, str) else "items"
        result.extend(lines or [("tool", f"{key}=<{len(value)} {unit}>")])
    return result


def _generic_tool_action(name: str, args: dict[str, Any]) -> str:
    """Build an i18n-aware action summary for tools without a describer.

    The registered tool schema supplies the localized purpose and parameter
    descriptions. Unknown/plugin tools still get a summary from their arguments.
    Free-form payloads are represented by their size, not printed verbatim.
    """

    summary = "; ".join(_generic_action_details(name, args, limit=3)) or name
    return str(
        _(
            "trace.generic_action",
            default="About to use %(tool)s: %(summary)s",
            tool=name,
            summary=summary,
        )
    )


def tool_action_sentence(name: str, args: dict[str, Any]) -> str:
    """Return the localized one-line action sentence for a tool call.

    Shared with the [TOOL] trace's mode-2 rendering: the tool's own
    describer via :func:`build_tool_description` when it has one,
    otherwise the generic action sentence with a summary of the
    arguments. Computed regardless of the local display mode, for
    consumers such as the Nostr remote progress feed. Returns ``""``
    when no sentence can be produced.
    """
    # Read from the package at call time so patches on
    # ``uagent.tools`` apply.
    from . import (
        build_tool_description,
    )

    text = build_tool_description(name, args)
    if text:
        # Remote progress feeds carry the action sentence only; any
        # extra describer lines (warnings) stay on the local display.
        return text.split("\n", 1)[0]
    try:
        from ..runtime.tool_result_display import bound_display_text

        return bound_display_text(_generic_tool_action(name, args))
    except Exception:
        return ""


def _emit_remote_tool_progress(name: str, args: dict[str, Any]) -> None:
    """Mirror one tool start to the active remote/bitchat requester."""
    try:
        from .. import core as _core

        runtime = getattr(_core, "_nostr_remote_runtime", None)
        note_bitchat = None
        try:
            from .pybitchat_shared import (
                bitchat_turn_active,
                note_bitchat_tool_action,
            )

            if bitchat_turn_active():
                note_bitchat = note_bitchat_tool_action
        except Exception:
            pass
        if runtime is None and note_bitchat is None:
            return
        # Background sub-agent jobs share the dispatcher; their tools are
        # not part of the foreground remote turn.
        from ..runtime.sub_agent_jobs import current_sub_agent_job_mode

        if current_sub_agent_job_mode() == "background":
            return
        text = tool_action_sentence(name, _args_for_display(args))
        if text:
            if runtime is not None:
                runtime.note_tool_action(name, text)
            if note_bitchat is not None:
                note_bitchat(name, text)
    except Exception:
        pass


def _tool_trace_body(name: str, args: dict[str, Any]) -> str:
    """Return the trace body for one pre-execution tool call.

    Mode 2 replaces the machine-readable ``name=/args=`` body with the tool's
    localized action sentence. Tools without a describer get a generic summary
    of common action/target arguments instead of a raw argument dump.
    """

    localized = _localized_tool_action(name, args)
    if localized:
        return localized
    try:
        from ..runtime.tool_result_display import tool_result_display_mode

        if tool_result_display_mode() >= 2:
            from ..runtime.tool_result_display import bound_display_text

            return bound_display_text(_generic_tool_action(name, args))
    except Exception:
        pass
    masked = _mask_args(args or {})
    try:
        arg_str = json.dumps(
            masked,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except Exception:
        arg_str = str(masked)
    return f"name={name} args={arg_str}"


def _expand_escaped_python_newlines(code: str) -> str:
    """Render serialized ``\\n`` separators as line breaks when unambiguous."""
    if "\n" in code or "\\n" not in code:
        return code

    expanded = code.replace("\\r\\n", "\n").replace("\\n", "\n")
    try:
        compile(code, "<python_exec display>", "exec")
    except (SyntaxError, ValueError):
        try:
            compile(expanded, "<python_exec display>", "exec")
        except (SyntaxError, ValueError):
            return code
        return expanded
    return code


def _python_exec_code_for_display(args: dict[str, Any]) -> str | None:
    """Return secret-masked Python source for the tool trace display."""
    try:
        safe_args = _mask_args(args or {}, truncate=False)
        code = safe_args.get("code") if isinstance(safe_args, dict) else None
        if isinstance(code, str):
            return _expand_escaped_python_newlines(code)
    except Exception:
        pass
    return None


def _python_exec_details_for_display(
    details: list[str], args: dict[str, Any]
) -> list[str]:
    """Replace the Python code size placeholder with masked source lines."""
    code = _python_exec_code_for_display(args)
    if code is None:
        return details

    result: list[str] = []
    replaced = False
    for detail in details:
        if detail.startswith("code="):
            result.append("code:")
            result.extend(code.splitlines())
            replaced = True
        else:
            result.append(detail)
    if not replaced:
        result.append("code:")
        result.extend(code.splitlines())
    return result


def _should_emit_tool_trace(name: str) -> bool:
    """Return whether the tool's trace is enabled by its registered spec."""
    # Read from the package at call time so patches on
    # ``uagent.tools`` apply.
    from . import (
        _TOOL_TRACE_FLAGS,
    )

    return _TOOL_TRACE_FLAGS.get(name, True)


def _emit_trace_line(line: str, kind: str = "tool") -> None:
    """Show one tool trace line, typed as tool output.

    The line always gathers into the shared output document under
    its kind. When the console view is active it renders the line
    from the document and colours it by kind; otherwise the line is
    printed exactly as before, except that result lines carry the
    legacy ANSI wrap — green on success, red on failure — mirroring
    how the legacy terminal coloured reasoning.
    """
    view = None
    try:
        from ..cli_impl.console_view import active_view

        view = active_view()
    except Exception:
        view = None
    try:
        from ..runtime import display_channel

        display_channel.post_segment(kind, line + "\n")
    except Exception:
        pass
    if view is None:
        ansi_codes = {
            "tool_success": "32",
            "tool_failure": "31",
            "tool_warning": "33",
            "tool_diff_add": "32",
            "tool_diff_del": "31",
        }
        if kind in ansi_codes:
            try:
                from ..reasoning_display import _reasoning_ansi_enabled

                if _reasoning_ansi_enabled():
                    line = f"\x1b[{ansi_codes[kind]}m{line}\x1b[0m"
            except Exception:
                pass
        from ..runtime.output_kind import output_kind

        with output_kind(kind):
            print(line, flush=True)


def note_tool_finished(call_id: str | None) -> None:
    """Record when the call behind a pending trace actually finished.

    Result lines are rendered later (a parallel batch renders after
    every call completes, and prefetched results render after other
    calls run), so the elapsed suffix must measure to this moment,
    not to rendering time.
    """
    if not call_id:
        return
    finished_at = time.monotonic()
    with _TRACE_LOCK:
        timing = _TOOL_CALL_TIMINGS.get(call_id)
        if timing is not None and timing[1] is None:
            timing[1] = finished_at
        for entry in reversed(_PENDING_TRACES):
            if entry.get("call_id") == call_id:
                entry["finished"] = finished_at
                return


def emit_tool_result_tree_line(
    name: str, status: str, summary: str, *, call_id: str | None = None
) -> None:
    """Print one tool result as the result tier of the tree display.

    The line nests under its own call (``  └ ...``) when that call
    can be identified: with the console view active, the result is
    inserted into the output document at the end of its own call's
    block — for parallel batches too, whose results are otherwise
    appended standalone naming the tool (``└ <name>: ...``), because
    plain print cannot insert and a batch's traces are all emitted
    before any of its results.
    """
    try:
        from ..runtime.state_labels import state_label
        from ..runtime.tool_result_display import bound_display_text

        # Mask the summary on its own first: prefixing the status would
        # move a leading header (e.g. a scheme-less Authorization value)
        # away from the line start the mask patterns anchor to.
        label = state_label(status)
        text = f"{label}: {bound_display_text(summary)}" if summary else label
        kind = "tool_success" if status == "success" else "tool_failure"
        with _TRACE_LOCK:
            _spinner_stop_quietly()
            nest = False
            matched: dict[str, Any] = {}
            match_index = -1
            if call_id:
                for index, pending in enumerate(_PENDING_TRACES):
                    if pending.get("call_id") == call_id:
                        match_index = index
                        break
            if match_index < 0 and not call_id:
                # Name matching is only a fallback for callers that
                # supplied no correlation id. With an explicit id, an
                # unmatched result (e.g. a malformed call that never
                # traced) must not consume another call's trace.
                for index, pending in enumerate(_PENDING_TRACES):
                    if pending["name"] == name:
                        match_index = index
                        break
            if match_index >= 0:
                matched = _PENDING_TRACES[match_index]
                nest = bool(matched["nestable"])
                del _PENDING_TRACES[match_index]
            if status == "success" and matched.get("counts"):
                text += f" ({matched['counts']})"
            started = matched.get("started")
            if isinstance(started, (int, float)):
                finished = matched.get("finished")
                end = (
                    finished if isinstance(finished, (int, float)) else time.monotonic()
                )
                elapsed = end - started
                if elapsed >= 1.0:
                    text += f" ({elapsed:.1f}s)"
            inserted = False
            doc_end = matched.get("doc_end")
            doc_epoch = matched.get("doc_epoch")
            if doc_end is not None and doc_epoch is not None:
                try:
                    from ..runtime import display_channel

                    outcome = display_channel.default_document().insert_line_at(
                        doc_end, kind, f"  └ {text}\n", epoch=doc_epoch
                    )
                except Exception:
                    outcome = None
                if outcome is not None:
                    new_epoch, inserted_chars = outcome
                    inserted = True
                    # The insertion moved the document epoch on; carry
                    # the sibling bookmarks taken at the same epoch
                    # over, shifting the ones below the insertion.
                    for other in _PENDING_TRACES:
                        if (
                            other.get("doc_epoch") == doc_epoch
                            and other.get("doc_end") is not None
                        ):
                            other["doc_epoch"] = new_epoch
                            if other["doc_end"] > doc_end:
                                other["doc_end"] += inserted_chars
            if inserted:
                return
            if nest:
                _emit_trace_line(f"  └ {text}", kind)
            else:
                from ..runtime.tool_discovery import displayed_tool_name

                shown_name = displayed_tool_name(name, call_id)
                _emit_trace_line(f"└ {shown_name}: {text}", kind)
    except Exception:
        return


_ANSI_ESCAPE_RE = re.compile(
    r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b."
)

# A progress flush shows at most this many newest lines; the full
# output still arrives with the tool result.
_PROGRESS_MAX_LINES = 4

# An unterminated line is flushed to the display in fragments of at
# most this many characters, so a command emitting a long line (or
# no newline at all) cannot grow the sink's partial-line buffer
# without bound while it runs.
_PROGRESS_PARTIAL_MAX_CHARS = 8192


def emit_tool_progress_lines(name: str, call_id: str | None, lines: list[str]) -> None:
    """Show live output lines under the running call's trace.

    Display-only and fail-safe: with the console view active the lines
    are inserted into the output document at the call's bookmark (and
    the bookmark advances past them, so the result line still lands
    after the progress), otherwise they print as nested continuation
    lines.  The pending trace is never consumed — the result line
    still nests under the call afterwards.
    """
    try:
        from ..runtime.tool_result_display import bound_display_text

        cleaned = [bound_display_text(line) for line in lines]
        cleaned = [line for line in cleaned if line]
        if not cleaned:
            return
        with _TRACE_LOCK:
            _spinner_stop_quietly()
            matched: dict[str, Any] | None = None
            if call_id:
                for pending in _PENDING_TRACES:
                    if pending.get("call_id") == call_id:
                        matched = pending
                        break
            if matched is None:
                # No correlation id (or the trace is gone): fall back
                # to the newest pending trace of the same tool.
                for pending in reversed(_PENDING_TRACES):
                    if pending["name"] == name:
                        matched = pending
                        break
            doc_end = matched.get("doc_end") if matched else None
            doc_epoch = matched.get("doc_epoch") if matched else None
            if matched is not None and doc_end is not None and doc_epoch is not None:
                text = "".join(f"  │ {line}\n" for line in cleaned)
                outcome = None
                try:
                    from ..runtime import display_channel

                    outcome = display_channel.default_document().insert_line_at(
                        doc_end, "tool", text, epoch=doc_epoch
                    )
                except Exception:
                    outcome = None
                if outcome is not None:
                    new_epoch, inserted_chars = outcome
                    for other in _PENDING_TRACES:
                        if (
                            other.get("doc_epoch") == doc_epoch
                            and other.get("doc_end") is not None
                        ):
                            other["doc_epoch"] = new_epoch
                            if other["doc_end"] > doc_end:
                                other["doc_end"] += inserted_chars
                    matched["doc_epoch"] = new_epoch
                    matched["doc_end"] = doc_end + inserted_chars
                    return
            for line in cleaned:
                _emit_trace_line(f"  │ {line}")
    except Exception:
        return


class _ExecProgressSink:
    """An ``on_progress`` callable rendering exec output as it arrives.

    Accumulates raw chunks (bytes are decoded as UTF-8 with
    replacement — display only), strips ANSI escapes, and forwards
    the newest few completed lines to :func:`emit_tool_progress_lines`
    each time new lines arrive.  Older un-shown lines are dropped
    rather than accumulated: the display shows the tail, the full
    output still arrives with the tool result.  A line that never
    terminates is flushed in bounded fragments (see
    ``_PROGRESS_PARTIAL_MAX_CHARS``) instead of being retained whole.
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._call_id = current_display_call_id(name)
        self._partial = ""
        self._pending_lines: list[str] = []

    def __call__(self, stream: str, chunk: Any) -> None:
        try:
            if isinstance(chunk, (bytes, bytearray)):
                text = bytes(chunk).decode("utf-8", errors="replace")
            else:
                text = str(chunk)
            self._partial += _ANSI_ESCAPE_RE.sub("", text)
            while "\n" in self._partial:
                line, self._partial = self._partial.split("\n", 1)
                self._pending_lines.append(line.rstrip("\r"))
            while len(self._partial) > _PROGRESS_PARTIAL_MAX_CHARS:
                fragment, self._partial = (
                    self._partial[:_PROGRESS_PARTIAL_MAX_CHARS],
                    self._partial[_PROGRESS_PARTIAL_MAX_CHARS:],
                )
                self._pending_lines.append(fragment)
            if self._pending_lines:
                lines = self._pending_lines[-_PROGRESS_MAX_LINES:]
                self._pending_lines = []
                emit_tool_progress_lines(self._name, self._call_id, lines)
        except Exception:
            pass


def emit_tool_output_tail(name: str, output: str, more_label: str) -> None:
    """Show the last lines of output that arrived all at once.

    Looks like live progress. ``more_label`` is the text for the lines left
    out, with a ``%(count)s`` placeholder.
    """
    lines = [
        line
        for line in _ANSI_ESCAPE_RE.sub("", str(output or "")).splitlines()
        if line.strip()
    ]
    hidden = len(lines) - _PROGRESS_MAX_LINES
    shown = lines[-_PROGRESS_MAX_LINES:]
    if hidden > 0:
        shown.insert(0, more_label % {"count": hidden})
    if shown:
        emit_tool_progress_lines(name, current_display_call_id(name), shown)


def make_exec_progress_sink(name: str) -> _ExecProgressSink:
    return _ExecProgressSink(name)


def _args_for_display(args: dict[str, Any]) -> dict[str, Any]:
    """Shorten paths in the worktree of a task: the user knows no such folder."""
    from ..runtime.workspace_context import current_workspace_context

    context = current_workspace_context()
    if context is None or context.mode != "worktree":
        return args
    root = str(context.root)

    def shorten(value: Any) -> Any:
        if isinstance(value, list):
            return [shorten(item) for item in value]
        if isinstance(value, str) and value.startswith(root + os.sep):
            return value[len(root) + 1 :]
        return "." if value == root else value

    return {key: shorten(value) for key, value in args.items()}


def _emit_tool_trace(
    name: str, args: dict[str, Any], *, call_id: str | None = None
) -> None:
    """Print the pre-execution tool trace, localized in mode 2."""
    # Record the start for message-channel consumers (Web rooms) even
    # though the Web branch below returns before a pending tree trace
    # is created: their elapsed time is keyed by this call id.
    _record_tool_call_start(call_id)
    try:
        args = _args_for_display(args)
        localized = _localized_tool_action(name, args)
        from ..runtime.tool_discovery import displayed_tool_name

        body = _tool_trace_body(displayed_tool_name(name, call_id), args)
        # A describer may add extra lines after the action sentence
        # (derived details); they are inserted as their own lines
        # under the action line. Warning lines come from the tool's
        # warning provider and are inserted above them.
        extra_lines: list[str] = []
        if localized and "\n" in body:
            body, *extra_lines = body.split("\n")
        warning_lines = _tool_warning_lines(name, args) if localized else []
        details = _generic_action_details(name, args)
        tier: list[tuple[str, str]] = []
        try:
            from ..runtime.tool_result_display import tool_result_display_mode

            if tool_result_display_mode() >= 2:
                tier = _argument_tier(name, args, details)
                if not localized:
                    # The generic sentence already carries the short ones.
                    tier = [item for item in tier if item[1] not in body]
        except Exception:
            tier = [("tool", detail) for detail in details] if localized else []

        # Legacy displays include a full timestamp only when requested.
        try:
            from ..runtime.tool_result_display import tool_trace_timestamp_enabled

            show_ts = tool_trace_timestamp_enabled()
        except Exception:
            show_ts = False
        try:
            from .context import get_active_sub_agent

            active_sub_agent = get_active_sub_agent()
        except Exception:
            active_sub_agent = None
        try:
            from ..cli_impl.console_view import active_view

            console_view_active = active_view() is not None
        except Exception:
            console_view_active = False
        now = datetime.now()
        if console_view_active:
            # The full-screen view already styles typed tool segments and
            # shows the localized action; use a compact clock instead of
            # the generic [TOOL] tag (or the opt-in long timestamp).
            trace_prefix = now.strftime("[%H:%M:%S] ")
            if active_sub_agent:
                trace_prefix += f"[SUB-AGENT: {active_sub_agent}] "
            ts_prefix = ""
        else:
            ts_prefix = now.strftime("%Y-%m-%d %H:%M:%S ") if show_ts else ""
            trace_prefix = (
                f"[SUB-AGENT: {active_sub_agent}] " if active_sub_agent else "[TOOL] "
            )
        with _TRACE_LOCK:
            # Clear the spinner line first (no-op when disabled).
            _spinner_stop_quietly()
            # Windows console color attributes are process-global. Serialize
            # tool traces with status output so [TOOL] cannot inherit the
            # [STATE] color.
            try:
                from .. import core as _core

                if bool(getattr(_core, "_is_web", False)):
                    # Web already has room-scoped message delivery. Reuse
                    # the same masked/localized text as CLI without exposing
                    # raw tool results or writing trace data to model
                    # history. The content tier (extra lines and argument
                    # details) is part of that text, as on the CLI.
                    try:
                        from ..runtime.tool_result_display import (
                            bound_display_lines,
                            bound_display_text,
                        )

                        sink = getattr(get_callbacks(), "tool_trace", None)
                        if sink is not None:
                            shown = [line.removeprefix("    ") for _kind, line in tier]
                            if name == "python_exec" and shown:
                                shown = _python_exec_details_for_display(shown, args)
                            if localized:
                                head = bound_display_lines(
                                    "\n".join([body, *warning_lines, *extra_lines])
                                )
                            else:
                                head = bound_display_text(body)
                            # The tier is masked and bounded already, and
                            # keeps its indentation.
                            sink(name, "\n".join([head, *shown]))
                    except Exception:
                        pass
                    return
                if bool(getattr(_core, "IS_GUI", False)):
                    return
                with _core.print_lock:
                    _emit_trace_line(f"{trace_prefix}{ts_prefix}{body}")
                    pending_entry = {
                        "name": name,
                        "nestable": not _PENDING_TRACES,
                        "started": time.monotonic(),
                        "counts": _tool_change_counts(name, args),
                        "call_id": call_id or "",
                        "doc_epoch": None,
                        "doc_end": None,
                    }
                    if _PENDING_TRACES:
                        # A trace emitted while another is outstanding
                        # belongs to a batch; no result in the batch may
                        # nest, because emission order need not match
                        # call order.
                        for pending in _PENDING_TRACES:
                            pending["nestable"] = False
                        pending_entry["nestable"] = False
                    _PENDING_TRACES.append(pending_entry)
                    # Results are only consumed in the tree display mode;
                    # bound the backlog so other modes cannot grow it
                    # without limit when a result line never arrives.
                    del _PENDING_TRACES[:-64]
                    if localized:
                        for warning in warning_lines:
                            _emit_trace_line("└ " + warning, "tool_warning")
                        for extra in extra_lines:
                            _emit_trace_line("└ " + extra)
                    # Content tier: the arguments under the action line.
                    full_python_code = None
                    if name == "python_exec":
                        full_python_code = _python_exec_code_for_display(args)
                    for kind, group in groupby(
                        tier, key=lambda item: (item[0], item[1].startswith("    "))
                    ):
                        lines = [line for _kind, line in group]
                        if kind[1]:
                            _emit_trace_line("\n".join(lines), kind[0])
                            continue
                        for line in lines:
                            if full_python_code is not None and line.startswith(
                                "code="
                            ):
                                _emit_trace_line("└ code:")
                                code_lines = full_python_code.splitlines()
                                if code_lines:
                                    display_code = "\n".join(
                                        "    " + code for code in code_lines
                                    )
                                    _emit_trace_line(display_code, "tool_code")
                            else:
                                _emit_trace_line("└ " + line)
                    # With the console view rendering the document, the
                    # result line can later be inserted back under this
                    # block; bookmark where the block ends. Plain print
                    # cannot insert, so no bookmark is taken there.
                    try:
                        from ..cli_impl.console_view import active_view

                        if active_view() is not None:
                            from ..runtime import display_channel

                            epoch, total = display_channel.default_document().position()
                            pending_entry["doc_epoch"] = epoch
                            pending_entry["doc_end"] = total
                    except Exception:
                        pass
            except Exception:
                from ..runtime.output_kind import output_kind

                with output_kind("tool"):
                    print(f"{trace_prefix}{ts_prefix}{body}", flush=True)
    except Exception:
        return
