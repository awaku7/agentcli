from __future__ import annotations

import os
from typing import Any

from uagent.tools.i18n_helper import make_tool_translator
from uagent.tools.response_util import make_std_response
from uagent.tools.rust_helper import load_rust_pyd

_ = make_tool_translator(__file__)

_rust_mod = load_rust_pyd(
    "uag_tools_rust",
    pyd_path=os.path.join(
        os.path.dirname(__file__), "target", "release", "uag_tools_rust.pyd"
    ),
)


def run_tool(args: dict[str, Any]) -> str:
    """Wrap the Rust implementation in the standard result envelope.

    The Rust function returns the UUIDs as plain text (one per line) and
    raises ValueError for an out-of-range count, which is an argument
    problem (the call never ran).
    """
    try:
        raw = _rust_mod.run_uuid_gen(args)
    except ValueError as exc:
        return make_std_response(False, str(exc), status="invalid_args")
    uuids = [line.strip() for line in str(raw).splitlines() if line.strip()]
    return make_std_response(True, f"Generated {len(uuids)} UUID(s).", {"uuids": uuids})


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "std": 1,
    "x_build": "rust",
    "tool_level": 0,
    "function": {
        "name": "uuid_gen",
        "description": _(
            "tool.description",
            default="Generate one or more UUID v4 strings. Returns one per line.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=["uuid", "uuid_gen", "generate uuid", "guid"],
        ),
        "x_search_terms_en": [
            "uuid",
            "uuid_gen",
            "generate uuid",
            "guid",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "count": {
                    "type": "integer",
                    "description": _(
                        "tool.count",
                        default="Number of UUIDs to generate (1-100, default 1)",
                    ),
                }
            },
        },
    },
}
