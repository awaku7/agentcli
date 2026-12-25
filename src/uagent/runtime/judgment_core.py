"""The host as Auto-Pilot's reviewer request sees it.

The reviewer asks about the conversation from outside. Its request must not
continue the stored response of the conversation, and its answer must not end
up in the conversation, the session record or on the screen. Auto-Pilot prints
the verdict itself.
"""

from __future__ import annotations

from typing import Any


def _ignore(*_args: Any, **_kwargs: Any) -> None:
    return None


def _own_state() -> dict[str, Any]:
    """What the request keeps for itself. The rest is shared with the host."""
    return {
        # The Responses session and the record of the session.
        "responses_state": {},
        "responses_runtime": None,
        "set_active_response": None,
        "clear_responses_continuation": None,
        "last_recovery_update": None,
        "session_store": None,
        "session_id": "",
        "_session_store_active_id": None,
        "_xai_compaction_memo": None,
        "_claude_compaction_memo": None,
        "log_message": _ignore,
        # The answer and the reasoning while they arrive.
        "print_stream_delta": _ignore,
        "print_reasoning_delta": _ignore,
        # What was prepared for, or read from, the conversation.
        "context_plan": None,
        "context_projection_id": "",
        "context_tool_specs": None,
        "memory_projection_snapshot": None,
        "_responses_tool_search_history_provider": None,
        "_last_responses_output_items": None,
        "_last_claude_content_blocks": None,
        "_last_converse_content_blocks": None,
        "_last_gemini_content": None,
        "_empty_no_tool_recovery_pending": False,
        "_gemini_cache_needs_refresh": False,
        "_lmstudio_sdk_messages": None,
        "_lmstudio_sdk_cache_mgr": None,
        "auto_pilot_complete_regex": None,
        # The reviewer only judges; it gets no tools.
        "computer_use_runtime": None,
        "computer_use_native_tool": None,
        "computer_use_native_headers": None,
        "computer_use_native_provider": None,
        "computer_use_native_active": None,
    }


class JudgmentCore:
    """Pass everything to the host's core except the state of ``_own_state``."""

    def __init__(self, core: Any) -> None:
        object.__setattr__(self, "_host", core)
        object.__setattr__(self, "_own", _own_state())

    def __getattr__(self, name: str) -> Any:
        own = object.__getattribute__(self, "_own")
        if name in own:
            return own[name]
        return getattr(object.__getattribute__(self, "_host"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        own = object.__getattribute__(self, "_own")
        if name in own:
            own[name] = value
        else:
            setattr(object.__getattribute__(self, "_host"), name, value)


__all__ = ["JudgmentCore"]
