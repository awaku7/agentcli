"""HTML rendering for conversation PDFs (used by ``pdf_export``).

Two layouts share one page style:

- the default one is meant to be read or handed to someone: Markdown answers are
  formatted, system prompts are left out and tool traffic is shortened;
- ``full=True`` keeps every message verbatim, for debugging.
"""

from __future__ import annotations

import datetime
import json
from html import escape
from typing import Any

from ..utils.secret_mask import mask_args
from .i18n_helper import make_tool_translator

_ = make_tool_translator(__file__)

TITLE_CHARS = 60
TOOL_ARGS_CHARS = 200
TOOL_RESULT_CHARS = 400
TOOL_RESULT_LINES = 6
TIME_FORMAT = "%Y-%m-%d %H:%M"
ELLIPSIS = "\u2026"
FAILED_MARK = "\u2717"

_SYSTEM_ROLES = {"system", "developer"}
_KNOWN_ROLES = {"user", "assistant", "tool"} | _SYSTEM_ROLES

_CSS = """
  body {
    font-family: "Hiragino Sans", "Noto Sans JP", "Noto Sans CJK JP", "Yu Gothic",
      "Segoe UI", sans-serif;
    font-size: 10.5pt; line-height: 1.65; color: #1a1a1a; margin: 0;
    overflow-wrap: anywhere;
  }
  h1.title { font-size: 17pt; line-height: 1.4; margin: 0 0 6px; }
  .meta { font-size: 9pt; color: #666; }
  .header { border-bottom: 2px solid #333; padding-bottom: 10px; margin-bottom: 18px; }
  .note { font-size: 9pt; color: #8a4b00; background: #fff4e0; padding: 6px 10px;
    margin-bottom: 14px; border-radius: 4px; }
  .message { margin-bottom: 12px; padding: 8px 14px; border-radius: 4px;
    border-left: 4px solid #ddd; }
  .msg-label { font-weight: 600; font-size: 9pt; color: #555; margin-bottom: 3px;
    break-after: avoid; }
  .msg-time { font-weight: 400; color: #777; margin-left: 8px; }
  .msg-user { border-left-color: #1565c0; background: #f2f7ff; }
  .msg-user .msg-label { color: #1565c0; }
  .msg-assistant { border-left-color: #c24a00; }
  .msg-assistant .msg-label { color: #c24a00; }
  .msg-system { border-left-color: #999; background: #f8f8f8; }
  .msg-tool { border-left-color: #6a1b9a; background: #faf7fc; }
  .msg-tool .msg-label { color: #6a1b9a; }
  .text { white-space: pre-wrap; }
  pre, code { font-family: "SF Mono", Consolas, "Courier New", "Noto Sans Mono CJK JP",
    "Noto Sans JP", monospace; font-size: 8.5pt; }
  pre { white-space: pre-wrap; line-height: 1.45; margin: 4px 0; }
  .markdown > :first-child { margin-top: 0; }
  .markdown > :last-child { margin-bottom: 0; }
  .markdown h1 { font-size: 14pt; } .markdown h2 { font-size: 13pt; }
  .markdown h3, .markdown h4, .markdown h5, .markdown h6 { font-size: 11.5pt; }
  .markdown h1, .markdown h2, .markdown h3, .markdown h4 { margin: 14px 0 6px;
    line-height: 1.4; break-after: avoid; }
  .markdown p, .markdown ul, .markdown ol, .markdown table { margin: 6px 0; }
  .markdown ul, .markdown ol { padding-left: 22px; }
  .markdown pre { background: #f5f5f5; border: 1px solid #e3e3e3; padding: 8px 10px;
    border-radius: 4px; }
  .markdown :not(pre) > code { background: #f0f0f0; padding: 1px 4px; border-radius: 3px; }
  .markdown table { border-collapse: collapse; font-size: 9.5pt; }
  .markdown th, .markdown td { border: 1px solid #ccc; padding: 4px 9px; }
  .markdown th { background: #f3f3f3; }
  .markdown tr { break-inside: avoid; }
  .markdown blockquote { margin: 6px 0; padding-left: 12px; border-left: 3px solid #ccc;
    color: #555; }
  .tool-call { background: #f0f0f0; padding: 2px 8px; margin: 4px 0; border-radius: 3px;
    font-size: 8.5pt; color: #555; font-family: monospace; }
  .more { font-size: 8.5pt; color: #777; }
"""


def _load_markdown_it() -> Any:
    """Return the MarkdownIt class, or None when it cannot be installed."""
    try:
        from .._pip_auto import install_with_status

        if not install_with_status("markdown-it-py", "markdown_it"):
            return None
        from markdown_it import MarkdownIt

        return MarkdownIt
    except Exception:
        return None


def _markdown_renderer() -> Any:
    cls = _load_markdown_it()
    if cls is None:
        return None
    # Raw HTML stays escaped, and images are not rendered: the page is opened in
    # a real browser, so a logged image URL would otherwise be fetched.
    parser = cls("commonmark", {"html": False, "breaks": True})
    return parser.enable(["table", "strikethrough"]).disable("image").render


def _role_label(role: str) -> str:
    if role == "user":
        return _("page.you", default="You")
    if role == "assistant":
        return _("page.assistant", default="Assistant")
    if role == "tool":
        return _("page.tool", default="Tool")
    if role in _SYSTEM_ROLES:
        return _("page.system", default="System")
    return role.capitalize()


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _split_content(content: Any) -> tuple[str, list[tuple[str, Any]]]:
    """Return the readable text and the inline tool calls of ``content``."""
    if content is None:
        return "", []
    if not isinstance(content, list):
        return _as_text(content), []
    texts: list[str] = []
    calls: list[tuple[str, Any]] = []
    for block in content:
        if isinstance(block, str):
            texts.append(block)
            continue
        if not isinstance(block, dict):
            continue
        kind = str(block.get("type") or "")
        if isinstance(block.get("text"), str):
            texts.append(block["text"])
        elif kind == "tool_use":
            calls.append((str(block.get("name") or "?"), block.get("input")))
        elif kind == "tool_result":
            texts.append(_split_content(block.get("content"))[0])
        elif "image" in kind:
            texts.append("[Image]")
        elif kind:
            texts.append(f"[{kind}]")
    return "\n\n".join(text for text in texts if text.strip()), calls


def _tool_calls(message: dict[str, Any]) -> list[tuple[str, Any]]:
    calls = message.get("tool_calls")
    result: list[tuple[str, Any]] = []
    for call in calls if isinstance(calls, list) else []:
        function = call.get("function") if isinstance(call, dict) else None
        if isinstance(function, dict):
            result.append((str(function.get("name") or "?"), function.get("arguments")))
    return result


def _format_call(name: str, arguments: Any, *, full: bool) -> str:
    """Render one call with secret-masked arguments."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            pass  # partial or non-JSON arguments are masked as plain text
    # Masking runs on the whole value, before any shortening below.
    arguments = mask_args(arguments, truncate=not full)
    if isinstance(arguments, dict):
        text = ", ".join(f"{key}={_as_text(val)}" for key, val in arguments.items())
    else:
        text = _as_text(arguments) if arguments else ""
    if not full:
        text = " ".join(text.split())
        if len(text) > TOOL_ARGS_CHARS:
            text = text[:TOOL_ARGS_CHARS] + ELLIPSIS
    return "".join((name, "(", text, ")"))


def _summarize_tool_result(text: str) -> tuple[str, int]:
    """Return a short form of a tool result and how many characters it drops."""
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("ok"), bool):
        # Standard tool envelope: {"ok", "st", "msg", "d"}.
        lines = [str(parsed.get("msg") or "").strip()]
        if not parsed["ok"]:
            lines[0] = f"{FAILED_MARK} {lines[0]}".strip()
        payload = parsed.get("d", parsed.get("data"))
        if payload:
            lines.append(_as_text(payload))
        text = "\n".join(line for line in lines if line) or "OK"
    text = text.strip()
    short = "\n".join(text.splitlines()[:TOOL_RESULT_LINES])[:TOOL_RESULT_CHARS]
    return short, len(text) - len(short)


def format_time(value: Any) -> str:
    """Format a stored timestamp in local time; "" when it is not one."""
    text = ""
    try:
        moment = None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            moment = datetime.datetime.fromtimestamp(value, datetime.timezone.utc)
        elif isinstance(value, str) and value.strip():
            moment = datetime.datetime.fromisoformat(value.strip())
            if moment.tzinfo is None:
                # SQLite CURRENT_TIMESTAMP is UTC without an offset.
                moment = moment.replace(tzinfo=datetime.timezone.utc)
        if moment is not None:
            text = moment.astimezone().strftime(TIME_FORMAT)
    except (ValueError, OverflowError, OSError):
        pass
    return text


def _guess_title(messages: list[dict[str, Any]]) -> str:
    for message in messages:
        if message.get("role") != "user":
            continue
        text = " ".join(_split_content(message.get("content"))[0].split())
        if text:
            return text[:TITLE_CHARS] + (ELLIPSIS if len(text) > TITLE_CHARS else "")
    return _("page.title", default="Conversation Log")


def _is_readable(message: dict[str, Any]) -> bool:
    if message.get("role") not in {"user", "assistant", "tool"}:
        return False
    text, calls = _split_content(message.get("content"))
    return bool(text.strip() or calls or _tool_calls(message))


def render_conversation(
    messages: list[dict[str, Any]],
    *,
    full: bool = False,
    max_messages: int = 0,
    details: list[str] | None = None,
) -> tuple[str, int]:
    """Return the HTML page and the number of messages on it.

    ``max_messages`` keeps the newest N messages of the chosen layout; 0 keeps all.
    """
    title = _guess_title(messages)
    visible = messages if full else [m for m in messages if _is_readable(m)]
    total = len(visible)
    first = max(0, total - max_messages) if max_messages > 0 else 0
    shown = visible[first:]

    names: dict[str, str] = {}
    for message in messages:
        for call in message.get("tool_calls") or []:
            if isinstance(call, dict) and isinstance(call.get("function"), dict):
                names[str(call.get("id"))] = str(call["function"].get("name") or "")

    render_markdown = None
    if not full and any(m.get("role") == "assistant" for m in shown):
        render_markdown = _markdown_renderer()

    rows = []
    for number, message in enumerate(shown, first + 1):
        role = str(message.get("role") or "unknown")
        text, calls = _split_content(message.get("content"))
        calls = _tool_calls(message) + calls
        label = _role_label(role)
        if role == "tool":
            name = message.get("name") or names.get(str(message.get("tool_call_id")))
            label = f"{label}: {name}" if name else label

        body = ""
        if text.strip():
            if full:
                body = f"<pre>{escape(text)}</pre>"
            elif role == "tool":
                short, dropped = _summarize_tool_result(text)
                body = f"<pre>{escape(short)}</pre>"
                if dropped > 0:
                    more = _(
                        "page.more_characters",
                        default="%(count)s more characters",
                    ) % {"count": f"{dropped:,}"}
                    body += f'<div class="more">{ELLIPSIS} {escape(more)}</div>'
            elif role == "assistant" and render_markdown is not None:
                body = f'<div class="markdown">{render_markdown(text)}</div>'
            else:
                body = f'<div class="text">{escape(text.strip())}</div>'
        for name, arguments in calls:
            call_text = _format_call(name, arguments, full=full)
            body += f'<div class="tool-call">{escape(call_text)}</div>'

        css_role = role if role in _KNOWN_ROLES else "unknown"
        css_role = "system" if css_role in _SYSTEM_ROLES else css_role
        time_text = format_time(message.get("created_at"))
        time_html = f'<span class="msg-time">{time_text}</span>' if time_text else ""
        rows.append(
            f'<div class="message msg-{css_role}">'
            f'<div class="msg-label">#{number} {escape(label)}{time_html}</div>'
            f"{body}</div>"
        )

    now = datetime.datetime.now().strftime(TIME_FORMAT)
    meta = [
        *(details or []),
        _("page.message_count", default="Messages: %(count)s")
        % {"count": f"{len(shown):,}"},
        _("page.generated", default="Generated: %(time)s") % {"time": now},
    ]
    note = ""
    if first:
        text = _(
            "page.showing_last",
            default="Showing the last %(shown)s of %(total)s messages.",
        ) % {"shown": f"{len(shown):,}", "total": f"{total:,}"}
        note = f'<div class="note">{escape(text)}</div>'
    page = (
        '<!DOCTYPE html>\n<html><head><meta charset="utf-8">'
        f"<title>{escape(title)}</title><style>{_CSS}</style></head><body>"
        f'<div class="header"><h1 class="title">{escape(title)}</h1>'
        f'<div class="meta">{escape(" / ".join(meta))}</div></div>'
        f"{note}{''.join(rows)}</body></html>"
    )
    return page, len(shown)
