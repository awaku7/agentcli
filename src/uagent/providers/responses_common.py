"""Shared utilities for Responses API implementations (OpenAI, Azure, Bedrock, etc.)."""

from __future__ import annotations

import html
import json
import re
import sys
import time
import uuid
from typing import Any, Optional

from ..runtime.provider_usage import usage_field
from ..env_utils import env_get
from ..i18n import _
from ..runtime.tool_discovery import note_client_tool_search
from ..util_tools import image_file_to_data_url

# ---------------------------------------------------------------------------
# String helpers
# ---------------------------------------------------------------------------


# Providers whose client-executed Responses tool_search_call items UAG
# fulfills locally through tool_catalog (DeepSeek, and Bedrock's official
# endpoints for OpenAI models).
_CLIENT_TOOL_SEARCH_PROVIDERS = frozenset({"deepseek", "bedrock"})


def _is_client_tool_search_provider(provider: Any) -> bool:
    return (provider or "").strip().lower() in _CLIENT_TOOL_SEARCH_PROVIDERS


def as_str(x: Any) -> str:
    if x is None:
        return ""
    return str(x)


def _emit_compaction_notice(core: Any = None) -> None:
    """Print compaction notices through the stream-aware console writer."""
    message = (
        chr(10)
        + "[Responses API] "
        + _("Server-side compaction triggered (context compressed).")
        + chr(10)
    )
    target = core or sys.modules.get("uagent.core")
    stream_writer = getattr(target, "print_stream_delta", None)
    if callable(stream_writer):
        stream_writer(message)
    else:
        print(message, end="", flush=True)


_OPENROUTER_INVOKE_RE = re.compile(
    r"<invoke\b(?P<attrs>[^>]*)>(?P<body>.*?)</invoke>", re.I | re.S
)
_OPENROUTER_PARAM_RE = re.compile(
    r"<parameter\b(?P<attrs>[^>]*)>(?P<body>.*?)</parameter>", re.I | re.S
)
_OPENROUTER_ATTR_RE = re.compile(
    r'(?P<key>[A-Za-z_:][A-Za-z0-9_.:-]*)\s*=\s*(?:"(?P<dq>.*?)"|\'(?P<sq>.*?)\'|(?P<bare>[^\s>]+))',
    re.S,
)


def _parse_openrouter_attrs(attr_text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _OPENROUTER_ATTR_RE.finditer(attr_text or ""):
        key = as_str(m.group("key") or "").strip()
        if not key:
            continue
        value = m.group("dq")
        if value is None:
            value = m.group("sq")
        if value is None:
            value = m.group("bare")
        out[key] = html.unescape(as_str(value or "").strip())
    return out


_TOOL_CALLS_MARKER_RE = re.compile(r"\[TOOL_CALLS\]", re.I)
_TOOL_CALLS_NAME_RE = re.compile(r"\s*(?P<name>[A-Za-z0-9_\-\.]+)", re.S)


def _parse_balanced_json_object(s: str, start: int) -> tuple[str | None, int]:
    """Return (json_substring, end_index) starting at s[start]=='{', or (None, start)."""
    if start >= len(s) or s[start] != "{":
        return None, start
    depth = 0
    in_str = False
    esc = False
    quote = ""
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if esc:
                esc = False
            elif c == chr(92):
                esc = True
            elif c == quote:
                in_str = False
        else:
            if c == '"' or c == "'":
                in_str = True
                quote = c
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return s[start : i + 1], i + 1
    return None, start


def _extract_bracket_tool_calls(
    text: str,
) -> tuple[str, list[dict[str, Any]]]:
    """Recover ``[TOOL_CALLS]name{json}`` markers leaked into visible text.

    Small/weak models sometimes emit the textual ``[TOOL_CALLS]`` protocol
    instead of native function calls, e.g.
    ``[TOOL_CALLS]tool_catalog{"query":"weather"}``.  Strip the markers from
    the visible text and return OpenAI-compatible tool_calls.  Never raises.
    """
    tool_calls: list[dict[str, Any]] = []
    cleaned_parts: list[str] = []
    last = 0
    try:
        for m in _TOOL_CALLS_MARKER_RE.finditer(text):
            start = m.start()
            pos = m.end()
            nm = _TOOL_CALLS_NAME_RE.match(text, pos)
            if not nm:
                # Bare marker with no tool name: drop the marker itself.
                cleaned_parts.append(text[last:start])
                last = pos
                continue
            name = (nm.group("name") or "").strip()
            pos = nm.end()
            # Skip whitespace between name and args.
            while pos < len(text) and text[pos] in (" ", chr(9), chr(10), chr(13)):
                pos += 1
            args_str = "{}"
            end = pos
            if pos < len(text) and text[pos] == "{":
                raw, nxt = _parse_balanced_json_object(text, pos)
                if raw is not None:
                    end = nxt
                    try:
                        obj = json.loads(raw)
                        if not isinstance(obj, dict):
                            obj = {}
                        args_str = json.dumps(obj, ensure_ascii=False)
                    except Exception:
                        # Keep raw so the executor can report the error.
                        args_str = raw
                else:
                    # Unbalanced brace: treat as no args.
                    end = pos
            else:
                # No JSON args after the name.
                end = pos
            if not name:
                cleaned_parts.append(text[last:end])
                last = end
                continue
            cleaned_parts.append(text[last:start])
            last = end
            tool_calls.append(
                {
                    "id": f"toolcalls_{uuid.uuid4().hex[:12]}",
                    "type": "function",
                    "function": {"name": name, "arguments": args_str},
                }
            )
    except Exception:
        return text, []
    if not tool_calls:
        return text, []
    cleaned_parts.append(text[last:])
    return "".join(cleaned_parts), tool_calls


def parse_assistant_text_tool_calls(
    text: str,
) -> tuple[str, list[dict[str, Any]]]:
    """Parse assistant text and recover legacy tool-call markup.

    Handles ``<invoke>`` markup and textual ``[TOOL_CALLS]`` markers.
    This is intentionally lightweight in the spirit of LangChain's
    ``StrOutputParser``: preserve the text, but normalize any tool-call markup
    that leaked into the visible response.
    """

    if not isinstance(text, str):
        return text, []
    has_invoke = "<invoke" in text.lower()
    has_bracket = "[tool_calls]" in text.lower()
    if not has_invoke and not has_bracket:
        return text, []

    tool_calls: list[dict[str, Any]] = []
    working = text

    # 1) Legacy <invoke> markup.
    if has_invoke:
        cleaned_parts: list[str] = []
        last = 0
        for match in _OPENROUTER_INVOKE_RE.finditer(working):
            cleaned_parts.append(working[last : match.start()])
            last = match.end()

            invoke_attrs = _parse_openrouter_attrs(match.group("attrs") or "")
            invoke_name = as_str(invoke_attrs.get("name") or "").strip()
            if not invoke_name:
                cleaned_parts.append(match.group(0))
                continue

            params: dict[str, Any] = {}
            body = match.group("body") or ""
            for p_match in _OPENROUTER_PARAM_RE.finditer(body):
                p_attrs = _parse_openrouter_attrs(p_match.group("attrs") or "")
                p_name = as_str(p_attrs.get("name") or "").strip()
                if not p_name:
                    continue
                p_value = html.unescape((p_match.group("body") or "").strip())
                if p_name in params and params[p_name] != p_value:
                    prev = params[p_name]
                    if isinstance(prev, list):
                        prev.append(p_value)
                    else:
                        params[p_name] = [prev, p_value]
                else:
                    params[p_name] = p_value

            tool_calls.append(
                {
                    "id": f"invoke_{uuid.uuid4().hex[:12]}",
                    "type": "function",
                    "function": {
                        "name": invoke_name,
                        "arguments": json.dumps(params, ensure_ascii=False),
                    },
                }
            )

        if tool_calls:
            cleaned_parts.append(working[last:])
            working = "".join(cleaned_parts)

    # 2) Textual [TOOL_CALLS] markers (same rescue point as <invoke>).
    if has_bracket:
        try:
            cleaned_bracket, bracket_calls = _extract_bracket_tool_calls(working)
        except Exception:
            cleaned_bracket, bracket_calls = working, []
        if bracket_calls:
            working = cleaned_bracket
            tool_calls.extend(bracket_calls)

    if not tool_calls:
        return text, []

    return working, tool_calls


# Backward-compatible alias.
recover_openrouter_invoke_tool_calls = parse_assistant_text_tool_calls


def responses_usage_to_dict(usage: Any) -> dict[str, Any]:
    """Convert Responses API usage objects to JSON-friendly data."""
    if usage is None:
        return {}
    result: dict[str, Any] = {}
    if hasattr(usage, "model_dump"):
        try:
            value = usage.model_dump()
            if isinstance(value, dict):
                result = value
        except Exception:
            pass
    if not result:
        for name in (
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "input_tokens_details",
            "output_tokens_details",
        ):
            value = getattr(usage, name, None)
            if value is None:
                continue
            if hasattr(value, "model_dump"):
                try:
                    value = value.model_dump()
                except Exception:
                    pass
            result[name] = value

    # OpenAI Responses reports cached input tokens as a subset under
    # input_tokens_details. Flatten it for the shared usage reconciler/UI,
    # while keeping input_tokens unchanged so cached tokens are not double-counted.
    input_details = result.get("input_tokens_details")
    if isinstance(input_details, dict):
        cached_tokens = input_details.get("cached_tokens")
    else:
        cached_tokens = getattr(input_details, "cached_tokens", None)
    if (
        "cache_read_input_tokens" not in result
        and type(cached_tokens) is int
        and 0 <= cached_tokens <= 10**12
    ):
        result["cache_read_input_tokens"] = cached_tokens
    # Likewise a subset, of the output: it does not stay in the conversation.
    output_details = result.get("output_tokens_details")
    reasoning_tokens = usage_field(output_details, "reasoning_tokens")
    output_tokens = result.get("output_tokens")
    if (
        type(reasoning_tokens) is int
        and type(output_tokens) is int
        and 0 <= reasoning_tokens <= output_tokens
    ):
        result.setdefault("reasoning_output_tokens", reasoning_tokens)
    return result


# ---------------------------------------------------------------------------
# Environment helpers
# ---------------------------------------------------------------------------


def env_truthy(name: str) -> bool:
    return (env_get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def env_json_obj(name: str) -> Optional[dict[str, Any]]:
    raw = (env_get(name) or "").strip()
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def env_enabled_default_true(name: str) -> bool:
    raw = (env_get(name) or "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    return True


# ---------------------------------------------------------------------------
# Content item normalization
# ---------------------------------------------------------------------------


def normalize_content_items(content: Any, *, role: str) -> list[dict[str, Any]]:
    """Normalize a message's content into Responses content items.

    Azure/OpenAI Responses API accepts content items with (at least) these types:
      - input_text, input_image, input_video_reference
      - output_text
      - refusal, input_file, computer_screenshot, summary_text

    Rule in this project:
      - role=user      -> input_text/input_image
      - role=assistant -> output_text (text only)

    Conservative policy:
      - Unknown multimodal items are stringified into a text item.
      - Assistant images in history are stringified into output_text warnings.
    """

    text_type = "output_text" if role == "assistant" else "input_text"

    if content is None:
        return [{"type": text_type, "text": ""}]

    if isinstance(content, str):
        return [{"type": text_type, "text": content}]

    if isinstance(content, list):
        out: list[dict[str, Any]] = []
        for item in content:
            if isinstance(item, dict):
                t = item.get("type")

                if t in ("text", "input_text", "output_text"):
                    out.append(
                        {"type": text_type, "text": as_str(item.get("text", ""))}
                    )
                    continue

                if t == "input_video_reference" and role != "assistant":
                    file_id = item.get("file_id")
                    if (
                        item.get("execution") == "server"
                        and isinstance(file_id, str)
                        and file_id.strip()
                    ):
                        out.append(
                            {
                                "type": "input_video_reference",
                                "execution": "server",
                                "file_id": file_id.strip(),
                            }
                        )
                        continue

                if t in ("image_url", "input_image"):
                    if role == "assistant":
                        out.append(
                            {
                                "type": "output_text",
                                "text": _(
                                    "[WARN] assistant history contained image content; converted to text."
                                ),
                            }
                        )
                        continue

                    iu = item.get("image_url")
                    if isinstance(iu, dict) and iu.get("url"):
                        out.append(
                            {
                                "type": "input_image",
                                "image_url": as_str(iu.get("url")),
                            }
                        )
                        continue
                    if isinstance(iu, str) and iu:
                        out.append({"type": "input_image", "image_url": iu})
                        continue

                    out.append(
                        {
                            "type": "input_text",
                            "text": _("[WARN] invalid image content (missing url)."),
                        }
                    )
                    continue

                if t in ("file", "input_file") and role != "assistant":
                    # A Chat Completions ``file`` part (natively routed
                    # PDFs, see runtime/provider_context.py) becomes a
                    # Responses ``input_file`` item.
                    file_obj = item.get("file") if t == "file" else item
                    if isinstance(file_obj, dict) and (
                        file_obj.get("file_data") or file_obj.get("file_id")
                    ):
                        converted = {"type": "input_file"}
                        for key in ("filename", "file_data", "file_id"):
                            if file_obj.get(key):
                                converted[key] = as_str(file_obj.get(key))
                        out.append(converted)
                        continue

                out.append(
                    {
                        "type": text_type,
                        "text": _("[WARN] unsupported content item: %(item)r")
                        % {"item": item},
                    }
                )
                continue

            out.append(
                {
                    "type": text_type,
                    "text": _("[WARN] unsupported content item: %(item)r")
                    % {"item": item},
                }
            )

        if not out:
            out = [{"type": text_type, "text": ""}]
        return out

    return [{"type": text_type, "text": as_str(content)}]


# ---------------------------------------------------------------------------
# Attachment handling
# ---------------------------------------------------------------------------


def attachment_to_content_item(att: Any) -> Optional[dict[str, Any]]:
    """Convert a stored attachment into an OpenAI Responses content item."""

    if not isinstance(att, dict):
        return None

    att_type = as_str(att.get("type")).strip().lower()
    mime = as_str(att.get("mime") or att.get("mime_type")).strip().lower()
    if att.get("native") is False:
        return None
    if mime == "video/mp4" and att_type in {"file", "video", "video/mp4"}:
        file_id = att.get("file_id")
        if isinstance(file_id, str) and file_id.strip():
            return {
                "type": "input_video_reference",
                "execution": "server",
                "file_id": file_id.strip(),
            }
        return None
    if att_type not in (
        "image",
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
        "image/jpg",
    ):
        return None

    data_url = att.get("data_url") or att.get("dataUrl") or att.get("data")
    if not (isinstance(data_url, str) and data_url.startswith("data:")):
        b64 = att.get("data_base64") or att.get("base64")
        if isinstance(b64, str) and b64:
            mime = as_str(att.get("mime") or "image/png")
            data_url = f"data:{mime};base64,{b64}"
    if isinstance(data_url, str) and data_url.startswith("data:"):
        return {"type": "input_image", "image_url": data_url}

    path = att.get("saved_path") or att.get("path") or att.get("file_path")
    if isinstance(path, str) and path.startswith("data:"):
        return {"type": "input_image", "image_url": path}
    if not isinstance(path, str) or not path.strip():
        return None

    try:
        data_url = image_file_to_data_url(path.strip())
    except Exception:
        return None

    return {"type": "input_image", "image_url": data_url}


# ---------------------------------------------------------------------------
# SDK output item conversion
# ---------------------------------------------------------------------------


def responses_item_to_dict(item: Any) -> dict[str, Any] | None:
    """Convert an SDK Responses output item to a JSON-compatible dict."""
    try:
        if hasattr(item, "model_dump"):
            value = item.model_dump(exclude_none=True)
        elif hasattr(item, "to_dict"):
            value = item.to_dict()
        elif isinstance(item, dict):
            value = dict(item)
        else:
            value = dict(getattr(item, "__dict__", {}) or {})
        return value if isinstance(value, dict) else None
    except Exception:
        return None


def maybe_dict(obj: Any) -> Optional[dict[str, Any]]:
    if isinstance(obj, dict):
        return obj
    if obj is None:
        return None
    out: dict[str, Any] = {}
    for key in (
        "type",
        "url",
        "title",
        "start_index",
        "end_index",
        "text",
        "location",
        "status",
        "id",
        "call_id",
        "action",
        "queries",
        "query",
        "domains",
        "domain",
        "sources",
    ):
        if hasattr(obj, key):
            try:
                out[key] = getattr(obj, key)
            except Exception:
                pass
    return out or None


def get_any(obj: Any, *names: str) -> Any:
    """Get first non-None attribute from nested names."""
    if isinstance(obj, dict):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
    for name in names:
        if hasattr(obj, name):
            try:
                val = getattr(obj, name)
            except Exception:
                continue
            if val is not None:
                return val
    return None


# ---------------------------------------------------------------------------
# URL citation extraction
# ---------------------------------------------------------------------------


def extract_url_citations(content: Any) -> list[dict[str, Any]]:
    citations: list[dict[str, Any]] = []
    items = content if isinstance(content, list) else [content]
    for item in items:
        item_dict = maybe_dict(item)
        if not item_dict:
            continue
        annotations = item_dict.get("annotations")
        if not isinstance(annotations, list):
            continue
        for ann in annotations:
            ann_dict = maybe_dict(ann)
            if not ann_dict:
                continue
            ann_type = as_str(ann_dict.get("type")).strip().lower()
            if ann_type != "url_citation":
                continue
            url = as_str(ann_dict.get("url")).strip()
            title = as_str(ann_dict.get("title")).strip()
            start_index = ann_dict.get("start_index")
            end_index = ann_dict.get("end_index")
            location = as_str(ann_dict.get("location")).strip()
            entry = {
                "type": "url_citation",
                "url": url,
                "title": title,
                "location": location,
                "start_index": start_index,
                "end_index": end_index,
            }
            if entry not in citations:
                citations.append(entry)
    return citations


def extract_web_search_call_info(item: Any) -> Optional[dict[str, Any]]:
    item_dict = maybe_dict(item)
    if not item_dict:
        return None

    item_type = as_str(item_dict.get("type")).strip().lower()
    if "web_search_call" not in item_type:
        return None

    action = item_dict.get("action")
    action_dict = maybe_dict(action) if action is not None else None
    if action_dict is None:
        action_dict = {}

    queries = (
        get_any(action, "queries", "query")
        or action_dict.get("queries")
        or action_dict.get("query")
        or item_dict.get("queries")
        or item_dict.get("query")
        or []
    )
    domains = (
        get_any(action, "domains", "domain")
        or action_dict.get("domains")
        or action_dict.get("domain")
        or item_dict.get("domains")
        or item_dict.get("domain")
        or []
    )
    sources = (
        get_any(action, "sources")
        or action_dict.get("sources")
        or item_dict.get("sources")
        or []
    )

    if not isinstance(queries, list):
        queries = [queries] if queries else []
    if not isinstance(domains, list):
        domains = [domains] if domains else []
    if not isinstance(sources, list):
        sources = [sources] if sources else []

    return {
        "id": as_str(item_dict.get("call_id") or item_dict.get("id") or ""),
        "type": item_type,
        "status": as_str(item_dict.get("status") or action_dict.get("status") or ""),
        "action": as_str(
            get_any(action, "type", "name") or item_dict.get("action") or ""
        ),
        "queries": [q for q in (as_str(x).strip() for x in queries) if q],
        "domains": [d for d in (as_str(x).strip() for x in domains) if d],
        "sources_count": len([s for s in sources if s is not None]),
    }


def append_web_sources_suffix(text: str, citations: list[dict[str, Any]]) -> str:
    if not citations:
        return text
    seen = set()
    lines = ["", "", _("Sources:")]
    for citation in citations:
        url = as_str(citation.get("url")).strip()
        title = as_str(citation.get("title")).strip()
        if not url and not title:
            continue
        key = (url or title).lower()
        if key in seen:
            continue
        seen.add(key)
        label = title or url
        if url:
            lines.append(f"- {label} ({url})")
        else:
            lines.append(f"- {label}")
    if len(lines) <= 3:
        return text
    base = text.rstrip()
    suffix = "\n".join(lines)
    return (base + "\n\n" + suffix).rstrip()


# ---------------------------------------------------------------------------
# Web search event helpers
# ---------------------------------------------------------------------------


def web_emit(core: Any, payload: dict[str, Any]) -> None:
    try:
        if core is not None and bool(getattr(core, "_is_web", False)):
            lm = getattr(core, "log_message", None)
            if callable(lm):
                lm(payload)
    except Exception:
        pass


def websearch_debug_enabled() -> bool:
    return env_truthy("UAGENT_WEBSEARCH_DEBUG")


def debug_stream_enabled() -> bool:
    return websearch_debug_enabled()


def _responses_reasoning_debug_enabled() -> bool:
    return (env_get("UAGENT_RESPONSES_REASONING_DEBUG", "") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _emit_responses_reasoning_debug(
    provider: str, *, reasoning_text: str, summary_text: str
) -> None:
    """Print the two distinct Responses reasoning fields for diagnosis only."""
    if not _responses_reasoning_debug_enabled():
        return
    if (provider or "").strip().lower() not in {"openai", "azure"}:
        return
    print(
        "[Responses debug] reasoning_text:\n"
        + (reasoning_text or "<not returned>")
        + "\n[Responses debug] summary_text:\n"
        + (summary_text or "<not returned>"),
        file=sys.stderr,
        flush=True,
    )


def _reasoning_item_debug_texts(item: Any) -> tuple[str, str]:
    """Return (reasoning_text, summary_text) from a Responses reasoning item."""
    item_dict = item if isinstance(item, dict) else responses_item_to_dict(item)
    if not isinstance(item_dict, dict):
        return "", ""

    def _parts(value: Any) -> list[Any]:
        if value is None:
            return []
        return list(value) if isinstance(value, (list, tuple)) else [value]

    raw_parts: list[str] = []
    summary_parts: list[str] = []
    for part in _parts(item_dict.get("content")):
        part_dict = part if isinstance(part, dict) else responses_item_to_dict(part)
        if not isinstance(part_dict, dict):
            continue
        part_type = as_str(part_dict.get("type")).strip().lower()
        text = as_str(part_dict.get("text") or part_dict.get("reasoning_text") or "")
        if part_type in {"reasoning_text", "reasoning"} and text:
            raw_parts.append(text)
    for part in _parts(item_dict.get("summary")):
        part_dict = part if isinstance(part, dict) else responses_item_to_dict(part)
        if not isinstance(part_dict, dict):
            continue
        part_type = as_str(part_dict.get("type")).strip().lower()
        text = as_str(part_dict.get("text") or part_dict.get("summary_text") or "")
        if part_type in {"summary_text", "text"} and text:
            summary_parts.append(text)
    return "".join(raw_parts), "".join(summary_parts)


def debug_emit(core: Any, stage: str, **payload: Any) -> None:
    if not debug_stream_enabled():
        return
    data: dict[str, Any] = {"type": "debug", "stage": as_str(stage) or "update"}
    for key, value in payload.items():
        if value is None:
            continue
        data[key] = value
    web_emit(core, data)


def emit_web_search_event(core: Any, stage: str, **payload: Any) -> None:
    data: dict[str, Any] = {
        "type": "assistant_web_search",
        "stage": as_str(stage) or "update",
    }
    for key, value in payload.items():
        if value is None:
            continue
        if value == "":
            continue
        if value == []:
            continue
        if value == {}:
            continue
        data[key] = value

    def _action_label(action: str) -> str:
        a = as_str(action).strip().lower()
        if a == "search":
            return _("search")
        if a == "open_page":
            return _("open page")
        if a == "find_in_page":
            return _("find in page")
        return a or _("web search")

    def _progress_text() -> str:
        stage = as_str(data.get("stage") or "update").lower()
        status = as_str(data.get("status") or "").lower()
        st = status or stage
        action = _action_label(as_str(data.get("action") or "web search"))
        queries = data.get("queries") or []
        if isinstance(queries, list) and queries:
            q_text = ", ".join(as_str(x) for x in queries[:3] if as_str(x))
        else:
            q_text = ""

        if st in ("in_progress", "searching"):
            msg = _("Web search: searching")
        elif st == "completed":
            msg = _("Web search: completed")
        else:
            msg = _("Web search: {action}").format(action=action)

        if q_text:
            msg += f" ({q_text})"

        sc = data.get("sources_count")
        if isinstance(sc, int) and sc > 0:
            msg += f" — {sc} sources"
        return msg

    try:
        if core is not None and bool(getattr(core, "_is_web", False)):
            web_emit(core, {"type": "assistant_status", "text": _progress_text()})
            return
    except Exception:
        pass

    try:
        if env_enabled_default_true("UAGENT_WEBSEARCH_STATUS"):
            msg = _progress_text()
            if msg:
                print(msg, file=sys.stderr, flush=True)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Output items that both parsers and the registry runtime handle alike
# ---------------------------------------------------------------------------


def parse_computer_call(item: Any, provider: str) -> tuple[str, dict[str, Any]]:
    """The call ID and the ``computer`` arguments of a native computer call."""
    if (provider or "").strip().lower() == "meta":
        from ..computer_use.adapters.meta import MetaComputerAdapter

        item_dict = responses_item_to_dict(item)
        if item_dict is None:
            raise ValueError("Meta computer_call could not be decoded")
        call = MetaComputerAdapter().parse_call(item_dict)
        arguments: dict[str, Any] = {
            "actions": list(call.raw_actions),
            "pending_safety_checks": list(call.pending_safety_checks),
        }
        if call.meta_safety_replay_receipt is not None:
            arguments["meta_safety_replay_receipt"] = call.meta_safety_replay_receipt
        return call.call_id, arguments
    call_id = get_any(item, "call_id") or get_any(item, "id")
    actions = [
        responses_item_to_dict(action) or {}
        for action in (get_any(item, "actions") or [])
    ]
    return as_str(call_id or f"computer_{int(time.time() * 1000)}"), {
        "actions": actions
    }


def show_output_item(item: Any, core: Any) -> None:
    """Tell the user about a web search or a compaction in the output."""
    item_type = as_str(get_any(item, "type")).lower()
    if "web_search_call" in item_type:
        info = extract_web_search_call_info(item)
        if info:
            emit_web_search_event(core, "update", **info)
    elif item_type == "compaction":
        _emit_compaction_notice(core)


def show_stream_event(event: Any, core: Any) -> None:
    """The same for one event of a stream."""
    event_type = as_str(get_any(event, "type")).lower()
    if "web_search_call" in event_type:
        info = extract_web_search_call_info(event)
        if info:
            emit_web_search_event(core, "update", **info)
    elif event_type == "response.compaction.done":
        _emit_compaction_notice(core)
    elif event_type == "response.output_item.done":
        show_output_item(get_any(event, "item"), core)
    elif event_type == "response.output_item.added":
        item = get_any(event, "item")
        if as_str(get_any(item, "type")).lower() != "compaction":
            show_output_item(item, core)


# ---------------------------------------------------------------------------
# Response parser (non-streaming)
# ---------------------------------------------------------------------------


def parse_responses_response(
    resp: Any, *, core: Any = None, provider: str = "openai"
) -> tuple[str, str, list[dict[str, Any]], Optional[str], list[dict[str, Any]]]:
    """Parse a Responses API response and preserve output items for replay."""

    response_id: Optional[str] = None
    try:
        response_id = as_str(getattr(resp, "id", None) or "")
    except Exception:
        pass
    if not response_id:
        response_id = None

    assistant_text = ""
    reasoning_content = ""
    tool_calls_list: list[dict[str, Any]] = []
    is_openai_responses = (provider or "").strip().lower() in {"openai", "azure"}
    debug_reasoning_text_parts: list[str] = []
    debug_summary_text_parts: list[str] = []
    output_items: list[dict[str, Any]] = []
    seen_web_search_ids: set[str] = set()

    if hasattr(resp, "output") and resp.output:
        for item in resp.output:
            item_dict = responses_item_to_dict(item)
            if item_dict is not None:
                output_items.append(item_dict)
            item_type = (
                as_str((item_dict or {}).get("type") or getattr(item, "type", ""))
                .strip()
                .lower()
            )
            if item_type == "message":
                for c in getattr(item, "content", []) or []:
                    ct = getattr(c, "type", None)
                    if ct in ("output_text", "text"):
                        assistant_text += as_str(getattr(c, "text", ""))
                    elif ct == "reasoning":
                        rc = as_str(getattr(c, "text", ""))
                        if rc:
                            reasoning_content += rc
                citations = extract_url_citations(getattr(item, "content", []) or [])
                if citations:
                    debug_emit(
                        None,
                        "parse_responses_response",
                        note="OPENAI_RESPONSES_URL_CITATION",
                        citations=citations,
                    )

            # Meta may expose reasoning only as summary_text blocks on a
            # reasoning output item. Preserve those summaries for display.
            elif item_type == "reasoning":
                raw_text, summary_text = _reasoning_item_debug_texts(
                    item_dict if item_dict is not None else item
                )
                debug_reasoning_text_parts.append(raw_text)
                debug_summary_text_parts.append(summary_text)
                if is_openai_responses:
                    reasoning_content += summary_text
                    continue
                parts = getattr(item, "summary", None)
                if not parts:
                    parts = getattr(item, "content", None)
                parts = parts or []
                if not isinstance(parts, (list, tuple)):
                    parts = [parts]
                for part in parts:
                    part_type = as_str(getattr(part, "type", "")).lower()
                    accepted_types = (
                        {"summary_text", "text"}
                        if is_openai_responses
                        else {"summary_text", "text", "reasoning"}
                    )
                    if part_type in accepted_types:
                        text = as_str(
                            getattr(part, "text", None)
                            or getattr(part, "summary_text", None)
                            or ""
                        )
                        if text:
                            reasoning_content += text

            elif item_type == "computer_call":
                cid, call_args = parse_computer_call(item, provider)
                tool_calls_list.append(
                    {
                        "id": cid,
                        "type": "function",
                        "function": {
                            "name": "computer",
                            "arguments": json.dumps(call_args, ensure_ascii=False),
                        },
                    }
                )
            elif (
                item_type == "tool_search_call"
                and _is_client_tool_search_provider(provider)
                and (item_dict or {}).get("execution") == "client"
            ):
                args_val = (item_dict or {}).get("arguments")
                args_str = (
                    json.dumps(args_val, ensure_ascii=False)
                    if isinstance(args_val, dict)
                    else as_str(args_val or "{}")
                )
                cid = as_str((item_dict or {}).get("call_id") or "")
                if cid:
                    note_client_tool_search(cid)
                    tool_calls_list.append(
                        {
                            "id": cid,
                            "type": "function",
                            "function": {
                                "name": "tool_catalog",
                                "arguments": args_str,
                            },
                        }
                    )
            elif getattr(item, "type", None) == "function_call":
                args_val = getattr(item, "arguments", None)
                if isinstance(args_val, dict):
                    args_str = json.dumps(args_val, ensure_ascii=False)
                elif args_val is None:
                    args_str = "{}"
                else:
                    args_str = as_str(args_val)

                cid = (
                    getattr(item, "call_id", None)
                    or getattr(item, "id", None)
                    or f"call_{int(time.time() * 1000)}"
                )

                tool_calls_list.append(
                    {
                        "id": cid,
                        "type": "function",
                        "function": {
                            "name": getattr(item, "name", "unknown"),
                            "arguments": args_str,
                        },
                    }
                )
            elif "web_search_call" in item_type:
                info = extract_web_search_call_info(item)
                if info:
                    wid = as_str(info.get("id"))
                    if wid and wid in seen_web_search_ids:
                        continue
                    if wid:
                        seen_web_search_ids.add(wid)
                    emit_web_search_event(core, "update", **info)

            elif item_type == "compaction":
                _emit_compaction_notice(core)

    # OpenAI-compatible Responses implementations may populate the SDK's
    # convenience ``output_text`` field without exposing a message item in
    # ``output``. Match the streaming/registry adapter and retain that final
    # text instead of treating a completed response as empty.
    if not assistant_text:
        convenience_text = getattr(resp, "output_text", None)
        if isinstance(convenience_text, str):
            assistant_text = convenience_text

    if not tool_calls_list:
        assistant_text, recovered_tool_calls = parse_assistant_text_tool_calls(
            assistant_text
        )
        if recovered_tool_calls:
            tool_calls_list = recovered_tool_calls

    _emit_responses_reasoning_debug(
        provider,
        reasoning_text="".join(debug_reasoning_text_parts),
        summary_text="".join(debug_summary_text_parts),
    )

    if core is not None:
        try:
            setattr(core, "_last_responses_output_items", output_items)
            usage_snapshot = responses_usage_to_dict(getattr(resp, "usage", None))
            from ..runtime.observability.runtime import response_metadata_snapshot

            usage_snapshot.update(response_metadata_snapshot(resp))
            setattr(core, "_last_responses_usage", usage_snapshot)
        except Exception:
            pass
    return assistant_text, reasoning_content, tool_calls_list, response_id, output_items
