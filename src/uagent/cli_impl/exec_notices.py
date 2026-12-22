"""CLI display for background exec completion notices.

Mirrors the sub-agent job notice rendering in ``sub_agent_jobs``:
a short lifecycle line printed without disturbing the foreground
prompt or stream state.
"""

from __future__ import annotations

import re
import sys
from typing import Any

from ..i18n import _
from ..runtime.state_labels import state_label
from .prompt_session import print_text_above_toolkit_prompt

_TERMINAL_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _safe_terminal_text(value: Any, limit: int = 4000) -> str:
    text = _TERMINAL_CONTROL_RE.sub("", str(value or ""))
    return text[: max(0, limit)]


def format_exec_notice(notice: dict[str, Any]) -> str:
    exec_id = _safe_terminal_text(notice.get("exec_id") or "unknown", 64)
    tool = _safe_terminal_text(notice.get("tool") or "exec", 64)
    state = _safe_terminal_text(notice.get("state") or "completed", 32)
    detail = state_label(state)
    facts: list[str] = []
    returncode = notice.get("returncode")
    if state == "failed" and returncode is not None:
        facts.append(_("exit code %(code)s") % {"code": returncode})
    elapsed = notice.get("elapsed_sec")
    if isinstance(elapsed, (int, float)):
        facts.append(f"{float(elapsed):.1f}s")
    if facts:
        detail += " (" + ", ".join(facts) + ")"
    if notice.get("unread_output"):
        detail += " - " + _("There is unread output.")
    return f"[{exec_id} {tool}] {detail}"


def format_exec_notice_prompt(notice: dict[str, Any]) -> str:
    """LLM-facing text for a completion notice.

    The CLI feeds this to the model as a timer-style event at the next
    round boundary, so a background exec the model stopped watching
    still reports back.  Bounded on purpose: the output itself is
    never inlined — the model fetches it with ``exec_poll``.
    """
    exec_id = _safe_terminal_text(notice.get("exec_id") or "unknown", 64)
    tool = _safe_terminal_text(notice.get("tool") or "exec", 64)
    label = _safe_terminal_text(notice.get("label") or "", 200)
    state = _safe_terminal_text(notice.get("state") or "finished", 32)
    facts = state
    returncode = notice.get("returncode")
    if returncode is not None:
        facts += f", returncode={returncode}"
    elapsed = notice.get("elapsed_sec")
    if isinstance(elapsed, (int, float)):
        facts += f", elapsed {float(elapsed):.1f}s"
    head = f"[Background exec {exec_id} finished] {tool}"
    if label:
        head += f": {label}"
    text = f"{head} — {facts}."
    if notice.get("unread_output"):
        text += (
            f' Output not yet read; call exec_poll with exec_id "{exec_id}"'
            " to fetch it."
        )
    else:
        text += " All output has already been read with exec_poll."
    return text


def display_exec_notice(core: Any, notice: dict[str, Any]) -> str:
    """Print a short lifecycle notice without changing foreground BUSY state."""
    text = format_exec_notice(notice)
    toolkit_prompt = bool(getattr(core, "_cli_prompt_toolkit_active", False))
    busy = bool(getattr(core, "status_busy", False))
    lock = getattr(core, "print_lock", None)
    if lock is None:
        print(text, flush=True)
        return text

    with lock:
        if toolkit_prompt and print_text_above_toolkit_prompt(core, text):
            # The prompt application erased and redrew itself around the
            # notice, edit buffer intact; the line-tracking flags belong
            # to the prompt and stay untouched.
            return text
        if not toolkit_prompt:
            if getattr(core, "_stream_line_open", False) or getattr(
                core, "_prompt_line_open", False
            ):
                try:
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                except Exception:
                    print("")
            core._stream_line_open = False
            core._reasoning_stream_open = False
            core._prompt_line_open = False
        print(text, flush=True)
        if not busy and not toolkit_prompt:
            core.prompt_needs_redraw = True
    return text
