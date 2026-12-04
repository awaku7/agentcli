from __future__ import annotations

# tools/get_env_tool.py
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

from typing import Any
from ..env_utils import env_get

from .context import get_callbacks

BUSY_LABEL = False

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "get_env",
        "description": _(
            "tool.description",
            default="Gets the value of a specified environment variable and returns it. Optionally masks the value.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "get_env",
                "get env",
                "environment variable",
                "config",
                "secret",
                "env var",
            ],
        ),
        "x_search_terms_en": [
            "get_env",
            "get env",
            "environment variable",
            "config",
            "secret",
            "env var",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": _(
                        "param.name.description",
                        default="The name of the environment variable to read.",
                    ),
                },
                "skip": {
                    "type": "boolean",
                    "description": _(
                        "param.skip.description",
                        default="If true, returns '(not set)' instead of an error if the variable is missing. Default is false.",
                    ),
                },
                "mask": {
                    "type": "boolean",
                    "description": _(
                        "param.mask.description",
                        default="If true, masks the value (e.g., for secrets). Default is true.",
                    ),
                },
                "unmasked_chars": {
                    "type": "integer",
                    "description": _(
                        "param.unmasked_chars.description",
                        default="Number of characters to keep visible at the start and end when masking. Default is 2.",
                    ),
                },
            },
            "required": ["name"],
        },
    },
}


def _mask_value(val: str, keep: int = 2) -> str:
    if val is None:
        return ""
    s = str(val)
    if keep < 0:
        keep = 0
    # Short values: fully mask
    if len(s) <= keep * 2 + 1:
        return "***"
    head = s[:keep] if keep else ""
    tail = s[-keep:] if keep else ""
    return f"{head}***{tail}"


def run_tool(args: dict[str, Any]) -> str:
    # NOTE:
    # - Tool call traces are handled centrally in tools/__init__.py.
    # - Avoid extra debug prints here to prevent duplicate output.

    cb = get_callbacks()

    name = str(args.get("name", "") or "").strip()
    # Accept both schema name "skip" and legacy/test alias "missing_ok".
    missing_ok = bool(args.get("skip", args.get("missing_ok", False)))

    # Security default: mask unless explicitly disabled.
    mask = True if args.get("mask") is None else bool(args.get("mask"))
    try:
        unmasked_chars = int(args.get("unmasked_chars", 2))
    except Exception:
        unmasked_chars = 2

    if not name:
        return make_std_response(
            False, _("err.name_required", default="[get_env error] 'name' is required")
        )

    try:
        # Prefer host-provided getter (it may enforce policies)
        if cb.get_env is not None:
            try:
                val = cb.get_env(name)
            except (SystemExit, ValueError):
                # Host get_env may raise ValueError (or legacy SystemExit) when missing
                if missing_ok:
                    _idx_text = f"{name}=(not set)"
                    return make_std_response(
                        True,
                        _idx_text.splitlines()[0] if _idx_text else "",
                        {"text": _idx_text},
                    )
                _idx_text = f"[get_env error] {name} is not set"
                return make_std_response(
                    False,
                    _idx_text.splitlines()[0] if _idx_text else "",
                    {"text": _idx_text},
                )

            out_val = _mask_value(val, keep=unmasked_chars) if mask else str(val)
            _idx_text = f"{name}={out_val}"
            return make_std_response(
                True,
                _idx_text.splitlines()[0] if _idx_text else "",
                {"text": _idx_text},
            )

        # Fallback: direct os.environ
        val2 = env_get(name)
        if val2 is None:
            if missing_ok:
                _idx_text = f"{name}=(not set)"
                return make_std_response(
                    True,
                    _idx_text.splitlines()[0] if _idx_text else "",
                    {"text": _idx_text},
                )
            _idx_text = f"[get_env error] {name} is not set"
            return make_std_response(
                False,
                _idx_text.splitlines()[0] if _idx_text else "",
                {"text": _idx_text},
            )

        out_val2 = _mask_value(val2, keep=unmasked_chars) if mask else str(val2)
        _idx_text = f"{name}={out_val2}"
        return make_std_response(
            True,
            _idx_text.splitlines()[0] if _idx_text else "",
            {"text": _idx_text},
        )

    except Exception as e:
        _idx_text = f"[get_env error] {type(e).__name__}: {e}"
        return make_std_response(
            False,
            _idx_text.splitlines()[0] if _idx_text else "",
            {"text": _idx_text},
        )
