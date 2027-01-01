# tools/delete_long_memory_tool.py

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
    "load_order": 7002,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "delete_long_memory",
        "description": _(
            "tool.description",
            default=(
                "Delete a saved long-term memory by ID when requested or obsolete; it can be restored."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "delete_long_memory",
                "delete long memory",
                "forget memory",
                "remove memory",
                "memory note",
                "long term memory",
            ],
        ),
        "x_search_terms_en": [
            "delete_long_memory",
            "delete long memory",
            "forget memory",
            "remove memory",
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
                        default="The memory_id of the note to forget, as returned by get_long_memory or add_long_memory.",
                    ),
                },
            },
            "required": ["memory_id"],
        },
    },
}


def run_tool(args: dict[str, Any]) -> str:
    memory_id = str(args.get("memory_id") or "").strip()
    if not memory_id:
        return make_std_response(
            False,
            _(
                "err.memory_id_empty",
                default="[delete_long_memory error] memory_id is empty",
            ),
            status="invalid_args",
        )
    target = long_memory.find_deletable_long_memory_by_id(memory_id)
    if target is None:
        return make_std_response(
            False,
            _(
                "err.not_found",
                default="[delete_long_memory error] no active memory with that memory_id",
            ),
        )
    if not long_memory.delete_long_memory_by_id(memory_id):
        return make_std_response(
            False,
            _(
                "err.delete",
                default="[delete_long_memory error] failed to delete memory",
            ),
        )
    _idx_text = _(
        "result.deleted",
        default="[delete_long_memory] forgotten (memory_id: %(memory_id)s)",
        memory_id=memory_id,
    )
    return make_std_response(
        True,
        _idx_text.splitlines()[0] if _idx_text else "",
        {"text": _idx_text},
    )


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    return _("describe.delete", default="Forgetting long-term memory")


TOOL_DESCRIBER = describe
