from __future__ import annotations

# src/scheck/tools/calculator_tool.py
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .arg_util import get_str

_ = make_tool_translator(__file__)

from typing import Any
import math
from .context import get_callbacks

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "calculator",
        "description": _(
            "tool.description",
            default="Calculates a mathematical expression and returns the result. Use this for complex calculations or when precision is required.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "calculator",
                "calculate",
                "math",
                "expression",
                "formula",
                "compute",
                "arithmetic",
                "evaluate",
                "solve",
                "numeric",
            ],
        ),
        "x_search_terms_en": [
            "calculator",
            "calculate",
            "math",
            "expression",
            "formula",
            "compute",
            "arithmetic",
            "evaluate",
            "solve",
            "numeric",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "expression": {
                    "type": "string",
                    "description": _(
                        "param.expression.description",
                        default="The mathematical expression to evaluate (e. g.",
                    ),
                }
            },
            "required": ["expression"],
        },
    },
}


def run_tool(args: dict[str, Any]) -> str:
    cb = get_callbacks()
    expression = get_str(args, "expression", "")
    if not expression:
        return make_std_response(
            False,
            _(
                "err.expression_missing",
                default="[calculator]\\nError: No expression provided.",
            ),
            status="invalid_args",
        )

    # Expose math module functions and constants
    allowed_names = {k: v for k, v in math.__dict__.items() if not k.startswith("__")}
    # Allow basic built-in functions
    allowed_names.update(
        {
            "abs": abs,
            "round": round,
            "min": min,
            "max": max,
            "pow": pow,
            "sum": sum,
            "len": len,
        }
    )

    try:
        # Execute eval in a restricted environment
        result = eval(expression, {"__builtins__": {}}, allowed_names)
        output = f"[calculator]\nExpression: {expression}\nResult: {result}"
        failed = False
    except Exception as e:
        output = _("err.eval", default=f"[calculator]\\nError: {type(e).__name__}: {e}")
        failed = True

    if cb.truncate_output:
        output = cb.truncate_output("calculator", output, limit=1000)
    if failed:
        return make_std_response(False, output)
    return make_std_response(True, output)
