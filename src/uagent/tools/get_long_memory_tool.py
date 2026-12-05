from __future__ import annotations

# tools/get_long_memory_tool.py
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

from typing import Any

from . import long_memory

BUSY_LABEL = False

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "get_long_memory",
        "description": _(
            "tool.description", default="Get all saved long-term memory notes (JSONL)."
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "get_long_memory",
                "get long memory",
                "memory",
                "notes",
                "history",
                "long term memory",
            ],
        ),
        "x_search_terms_en": [
            "get_long_memory",
            "get long memory",
            "memory",
            "notes",
            "history",
            "long term memory",
        ],
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
}


def run_tool(args: dict[str, Any]) -> str:
    """Retrieve the entire long-term memory as JSONL text."""
    text = long_memory.load_long_memory_raw()
    return make_std_response(True, text.splitlines()[0] if text else "", {"text": text})
