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

    The Rust function returns the slug as plain text and raises
    ValueError when the text argument is missing, which is an argument
    problem (the call never ran).
    """
    try:
        slug = str(_rust_mod.run_slugify(args))
    except ValueError as exc:
        return make_std_response(False, str(exc), status="invalid_args")
    return make_std_response(True, slug or "ok", {"slug": slug})


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "std": 1,
    "x_build": "rust",
    "tool_level": 0,
    "function": {
        "name": "slugify",
        "description": _(
            "tool.description",
            default="Convert text to a URL-friendly slug (e.g. 'Hello World' -> 'hello-world').",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=["slugify", "slug", "url slug", "text to slug"],
        ),
        "x_search_terms_en": [
            "slugify",
            "slug",
            "url slug",
            "text to slug",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": _("tool.text", default="Text to convert to a slug"),
                },
                "separator": {
                    "type": "string",
                    "description": _(
                        "tool.separator",
                        default="Word separator (default: '-')",
                    ),
                },
            },
            "required": ["text"],
        },
    },
}
