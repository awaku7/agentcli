# src/uagent/tools/pdf_export_tool.py
from __future__ import annotations

import base64
import asyncio
import json
import os
from typing import Any

from ._pdf_export_html import render_conversation
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:pdf_export"

DEFAULT_MAX_MESSAGES = 500
# Rendering every message of a long session takes well over Playwright's 30 s.
RENDER_TIMEOUT_MS = 600_000

TOOL_SPEC: dict[str, Any] = {
    "load_order": 10,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "tool_level": 1,
    "x_parallel_safe": False,
    "function": {
        "name": "pdf_export",
        "description": _(
            "tool.description",
            default="Convert a conversation log file (JSONL) to PDF using Playwright.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "pdf export",
                "pdf_export",
                "pdf",
                "PDF",
                "export",
                "convert",
                "conversation",
                "jsonl",
                "export pdf",
                "log to pdf",
                "save as pdf",
            ],
        ),
        "x_search_terms_en": [
            "pdf export",
            "pdf_export",
            "pdf",
            "PDF",
            "export",
            "convert",
            "conversation",
            "jsonl",
            "export pdf",
            "log to pdf",
            "save as pdf",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "log_path": {
                    "type": "string",
                    "description": _(
                        "param.log_path.description",
                        default="Path to the JSONL log file to convert.",
                    ),
                },
                "output_path": {
                    "type": "string",
                    "description": _(
                        "param.output_path.description",
                        default="Output path for the PDF file. Defaults to log_path with .pdf extension.",
                    ),
                },
                "max_messages": {
                    "type": "integer",
                    "minimum": 0,
                    "default": DEFAULT_MAX_MESSAGES,
                    "description": _(
                        "param.max_messages.description",
                        default="Number of newest messages to include. 0 includes all messages. Default: 500.",
                    ),
                },
                "full": {
                    "type": "boolean",
                    "default": False,
                    "description": _(
                        "param.full.description",
                        default="If true, output every message verbatim, including system prompts and complete tool results. Default: false (easy-to-read layout).",
                    ),
                },
            },
            "required": ["log_path"],
        },
    },
}


def _generate_pdf_from_html(html: str, output_path: str) -> None:
    """Use Playwright to generate PDF from HTML."""

    async def _run():
        from .._pip_auto import install_playwright_with_chromium as _install_pw

        if not _install_pw():
            raise RuntimeError(
                "Playwright with Chromium is required but could not be installed. "
                "Run: python -m pip install playwright && "
                "python -m playwright install chromium"
            )
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                page.set_default_timeout(RENDER_TIMEOUT_MS)
                await page.set_content(html, wait_until="load")
                await page.pdf(
                    path=output_path,
                    format="A4",
                    print_background=True,
                    margin={
                        "top": "16mm",
                        "bottom": "18mm",
                        "left": "15mm",
                        "right": "15mm",
                    },
                    display_header_footer=True,
                    header_template="<span></span>",
                    footer_template=(
                        '<div style="width:100%;text-align:center;font-size:8px;'
                        'color:#777"><span class="pageNumber"></span> / '
                        '<span class="totalPages"></span></div>'
                    ),
                )
            finally:
                await browser.close()

    asyncio.run(_run())


def export_messages(
    messages: list[dict[str, Any]],
    output_path: str,
    *,
    source: str,
    full: bool = False,
    max_messages: int = DEFAULT_MAX_MESSAGES,
    details: list[str] | None = None,
) -> str:
    """Write ``messages`` to a PDF and return a standard tool response."""
    try:
        html, count = render_conversation(
            messages, full=full, max_messages=max_messages, details=details
        )
        if not count:
            return make_std_response(
                True, f"No messages found in '{source}'.", {"messages": 0}
            )

        out_dir = os.path.dirname(output_path)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)

        _generate_pdf_from_html(html, output_path)

        with open(output_path, "rb") as pdf_file:
            pdf_b64 = base64.b64encode(pdf_file.read()).decode("ascii")
        try:
            from ..runtime.artifact_helpers import register_artifacts

            artifacts = register_artifacts(
                [output_path],
                metadata={"kind": "pdf_export", "source_log": source},
            )
        except Exception:
            artifacts = []
        return make_std_response(
            True,
            f"Successfully created PDF at '{output_path}' ({count} messages).",
            {
                "artifacts": artifacts,
                "saved_files": [output_path],
                "attachments": [
                    {
                        "type": "file",
                        "mime": "application/pdf",
                        "name": os.path.basename(output_path),
                        "path": output_path,
                        "data_base64": pdf_b64,
                    }
                ],
            },
        )
    except Exception as e:
        return make_std_response(False, f"Error generating PDF: {e}")


def run_tool(args: dict[str, Any]) -> str:
    log_path = args.get("log_path", "")
    if not log_path:
        return make_std_response(
            False,
            _(
                "err.log_path_required",
                default="Error: log_path is required.",
            ),
            status="invalid_args",
        )

    max_messages = args.get("max_messages")
    if max_messages is None:
        max_messages = DEFAULT_MAX_MESSAGES
    if (
        isinstance(max_messages, bool)
        or not isinstance(max_messages, int)
        or max_messages < 0
    ):
        return make_std_response(
            False,
            "Error: max_messages must be an integer of 0 or more.",
            status="invalid_args",
        )

    if not os.path.exists(log_path):
        return make_std_response(False, f"Error: Log file '{log_path}' does not exist.")

    try:
        messages = []
        with open(log_path, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue  # skip blank and malformed lines
                if isinstance(message, dict):
                    messages.append(message)
    except Exception as e:
        return make_std_response(False, f"Error reading log file: {e}")

    return export_messages(
        messages,
        args.get("output_path") or os.path.splitext(log_path)[0] + ".pdf",
        source=str(log_path),
        full=args.get("full") is True,
        max_messages=max_messages,
        details=[os.path.basename(log_path)],
    )
