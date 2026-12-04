# tools/update_long_memory_tool.py

from __future__ import annotations

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

from typing import Any

from . import long_memory

BUSY_LABEL = False


def is_loadable() -> bool:
    """UAGENT_MEMORY_TOOL_SAVE=0 opts out of agent-managed memory writes."""
    return long_memory.tool_save_enabled()


TOOL_SPEC: dict[str, Any] = {
    "load_order": 7001,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "update_long_memory",
        "description": _(
            "tool.description",
            default=(
                "Replace the text of one saved long-term memory note, addressed by its memory_id (see get_long_memory). "
                "Use this when the user corrects or updates something you previously saved, instead of adding a second, conflicting note."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "update_long_memory",
                "update long memory",
                "edit memory",
                "correct memory",
                "memory note",
                "long term memory",
            ],
        ),
        "x_search_terms_en": [
            "update_long_memory",
            "update long memory",
            "edit memory",
            "correct memory",
            "memory note",
            "long term memory",
        ],
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "memory_id": {
                    "type": "string",
                    "description": _(
                        "param.memory_id.description",
                        default="The memory_id of the note to replace, as returned by get_long_memory or add_long_memory.",
                    ),
                },
                "note": {
                    "type": "string",
                    "description": _(
                        "param.note.description",
                        default="The full replacement text for the note (one concise note, Japanese preferred).",
                    ),
                },
            },
            "required": ["memory_id", "note"],
        },
    },
}


def run_tool(args: dict[str, Any]) -> str:
    memory_id = str(args.get("memory_id") or "").strip()
    note = (args.get("note") or "").strip()
    if not memory_id:
        return make_std_response(
            False,
            _(
                "err.memory_id_empty",
                default="[update_long_memory error] memory_id is empty",
            ),
            status="invalid_args",
        )
    if not note:
        return make_std_response(
            False,
            _("err.note_empty", default="[update_long_memory error] note is empty"),
            status="invalid_args",
        )
    result = long_memory.update_long_memory_by_id(memory_id, note)
    if result["saved"]:
        _idx_text = _(
            "result.updated",
            default="[update_long_memory] updated (memory_id: %(memory_id)s)",
            memory_id=result["memory_id"],
        )
        return make_std_response(
            True,
            _idx_text.splitlines()[0] if _idx_text else "",
            {"text": _idx_text},
        )
    if result["reason"] == "not_found":
        return make_std_response(
            False,
            _(
                "err.not_found",
                default="[update_long_memory error] no active memory with that memory_id",
            ),
        )
    if result["reason"] == "secret":
        return make_std_response(
            False,
            _(
                "err.secret",
                default=(
                    "[update_long_memory error] note looks like it contains a "
                    "credential; credentials must not be stored in memory"
                ),
            ),
            status="policy",
        )
    if result["reason"] == "too_long":
        return make_std_response(
            False,
            _(
                "err.too_long",
                default="[update_long_memory error] note is too long; keep it to one concise note",
            ),
            status="invalid_args",
        )
    return make_std_response(
        False,
        _(
            "err.save",
            default="[update_long_memory error] failed to update memory",
        ),
    )


def describe(args: dict[str, Any]) -> str:
    """Describe the memory update without echoing the private note."""
    return str(_("describe.update", default="Updating long-term memory"))


TOOL_DESCRIBER = describe
