from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "mermaid_to_excel",
        "description": _(
            "tool.description",
            default="Convert a supported Mermaid flowchart into editable Excel shapes without pywin32.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=["mermaid", "excel", "xlsx", "shapes", "flowchart"],
        ),
        "x_search_terms_en": ["mermaid", "excel", "xlsx", "shapes", "flowchart"],
        "parameters": {
            "type": "object",
            "properties": {
                "mermaid": {
                    "type": "string",
                    "description": _(
                        "param.mermaid.description",
                        default="Mermaid source text.",
                    ),
                },
                "source_path": {
                    "type": "string",
                    "description": _(
                        "param.source_path.description",
                        default="Optional Mermaid file path.",
                    ),
                },
                "output_path": {
                    "type": "string",
                    "description": _(
                        "param.output_path.description",
                        default="Output .xlsx path.",
                    ),
                },
            },
            "required": ["output_path"],
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    mermaid = str(args.get("mermaid", "") or "")
    source_path = str(args.get("source_path", "") or "").strip()
    output_path = str(args.get("output_path", "") or "").strip()

    if source_path:
        mermaid = Path(source_path).read_text(encoding="utf-8")
    if not mermaid.strip():
        raise ValueError(
            _(
                "error.source_required",
                default="mermaid or source_path is required",
            )
        )
    if not output_path:
        raise ValueError(_("error.output_required", default="output_path is required"))
    if not output_path.lower().endswith(".xlsx"):
        raise ValueError(
            _(
                "error.output_extension",
                default="output_path must end with .xlsx",
            )
        )

    # The implementation is kept pywin32-free and uses OOXML directly.
    from .mermaid_excel_impl.drawingml import generate_drawing_xml
    from .mermaid_excel_impl.layout import layout_graph
    from .mermaid_excel_impl.parser import parse_mermaid
    from .mermaid_excel_impl.xlsx import write_xlsx

    graph = parse_mermaid(mermaid)
    positions = layout_graph(graph)
    drawing_xml = generate_drawing_xml(graph, positions)
    write_xlsx(output_path, drawing_xml)

    return json.dumps(
        {
            "ok": True,
            "output_path": str(Path(output_path).resolve()),
            "nodes": len(graph.nodes),
            "edges": len(graph.edges),
        },
        ensure_ascii=False,
    )


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope."""
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # Already an envelope (an early validation return).
        return raw
    message = payload.get("message")
    data = {
        key: value
        for key, value in payload.items()
        if key not in ("ok", "error")
        and not (key == "message" and isinstance(message, str))
    }
    if payload.get("ok", True):
        summary = message if isinstance(message, str) and message else "ok"
        return make_std_response(True, summary, data)
    error = payload.get("error")
    code = ""
    if isinstance(error, dict):
        summary = str(error.get("message") or "")
        code = str(error.get("code") or "")
        data["error"] = error
    elif error is not None:
        summary = message if isinstance(message, str) and message else str(error)
    else:
        summary = message if isinstance(message, str) else ""
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, summary or "error", data, status=status)
