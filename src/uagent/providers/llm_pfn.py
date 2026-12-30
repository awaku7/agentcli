"""PLaMo / Preferred Networks Chat Completions compatibility.

PLaMo exposes an OpenAI-compatible endpoint, but its documented Function
Calling shape differs from the generic OpenAI path: streaming tool-call
deltas are not documented. The live endpoint also validates function
parameters as an object despite the documentation saying ``string``. Keep
these workarounds isolated here so other providers retain their normal behaviour.
"""

from __future__ import annotations

import json
from typing import Any

from ..i18n import _
from ..llm_helpers import iter_until_stopped


def _pfn_messages(
    messages: list[dict[str, Any]], *, send_tools_this_round: bool
) -> list[dict[str, Any]]:
    """Add explicit catalog-first steering for PLaMo's lazy tool surface."""
    if not send_tools_this_round:
        return messages
    out = [dict(message) for message in messages]
    instruction = _(
        "pfn.catalog_steering",
        default=(
            "When a user request may require an external tool, do not claim that "
            "the tool is unavailable. First call tool_catalog with a concise query "
            "to find the required tool, then call tool_load if needed, and only "
            "then answer the user. Use the available tool functions rather than "
            "printing a JSON example."
        ),
    )
    for index, message in enumerate(out):
        if message.get("role") == "system":
            content = message.get("content")
            if isinstance(content, str):
                out[index]["content"] = content.rstrip() + "\n\n" + instruction
            else:
                out[index]["content"] = instruction
            return out
    out.insert(0, {"role": "system", "content": instruction})
    return out


def _value(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _embedded_tool_call(content: str) -> list[dict[str, Any]]:
    """Recover PFN's JSON-in-content tool-call fallback.

    Some PLaMo responses emit ``{"name": ..., "arguments": ...}`` as
    assistant content instead of populating ``message.tool_calls``. Only
    accept a complete JSON object with this exact shape; ordinary prose is
    never treated as a tool invocation.
    """
    text = content.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text[3:-3].strip()
        if text.lower().startswith("json"):
            text = text[4:].lstrip()
    try:
        value = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(value, dict):
        return []
    name = value.get("name")
    arguments = value.get("arguments", {})
    if not isinstance(name, str) or not name:
        return []
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments, ensure_ascii=False)
    return [
        {
            "id": "pfn-content-tool-call",
            "type": "function",
            "function": {"name": name, "arguments": arguments},
        }
    ]


def parse_pfn_response(resp: Any) -> tuple[str, list[dict[str, Any]]]:
    """Parse a complete PLaMo Chat Completions response."""
    choices = _value(resp, "choices") or []
    if not choices:
        return "", []
    msg = _value(choices[0], "message") or {}
    content = _value(msg, "content", "")
    if content is None:
        content = ""
    if not isinstance(content, str):
        content = str(content)

    result: list[dict[str, Any]] = []
    for raw in _value(msg, "tool_calls", []) or []:
        tc_id = _value(raw, "id", "") or "pfn-tool-call"
        fn = _value(raw, "function", {}) or {}
        name = _value(fn, "name", "")
        arguments = _value(fn, "arguments", "{}")
        if not isinstance(name, str) or not name:
            continue
        if isinstance(arguments, dict):
            arguments = json.dumps(arguments, ensure_ascii=False)
        elif arguments is None:
            arguments = "{}"
        elif not isinstance(arguments, str):
            arguments = str(arguments)
        result.append(
            {
                "id": str(tc_id),
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            }
        )
    # PLaMo may emit a tool call as ordinary content even when tools were
    # supplied. Convert that narrow fallback into the common tool-call shape
    # so the existing execution loop can dispatch it.
    if not result:
        embedded = _embedded_tool_call(content)
        if embedded:
            return "", embedded
    return content, result


def iter_pfn_stream_content(stream: Any, core: Any = None):
    """Yield text deltas from PFN's stream without host-side side effects."""
    for chunk in iter_until_stopped(stream, core):
        choices = _value(chunk, "choices") or []
        if not choices:
            continue
        delta = _value(choices[0], "delta") or {}
        text = _value(delta, "content")
        if isinstance(text, str) and text:
            yield text


def parse_pfn_stream_content(stream: Any) -> str:
    """Collect PFN stream text without inspecting a host or callbacks."""
    return "".join(iter_pfn_stream_content(stream))
