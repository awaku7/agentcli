"""The verbosity level as an instruction to the model.

It is about style only. It never limits the output tokens: such a limit also
counts the model's reasoning and what it writes into tool calls, so that long
work ended in the middle of a file.
"""

from __future__ import annotations

from typing import Any

from ..env_utils import env_get
from ..i18n import _


def verbosity_instruction() -> str:
    """The text for the configured level in the user's language, "" when off."""
    level = (env_get("UAGENT_VERBOSITY", "") or "").strip().lower()
    if level == "low":
        return _("Verbosity=low: be concise; avoid extra explanation unless asked.")
    if level == "medium":
        return _("Verbosity=medium: normal level of detail; include key steps.")
    if level == "high":
        return _(
            "Verbosity=high: be detailed; explain reasoning at a high level; include important edge cases."
        )
    return ""


def with_verbosity_instruction(
    messages: list[dict[str, Any]], *, provider: str, use_responses_api: bool
) -> list[dict[str, Any]]:
    """Tell the level in the system prompt of a request copy, where needed.

    Gemini's adapters add it themselves, and the Responses API has a field for
    it that Perplexity and vLLM do not take.
    """
    text = verbosity_instruction()
    name = (provider or "").strip().lower()
    if (
        not text
        or name in {"gemini", "vertexai"}
        or (use_responses_api and name not in {"perplexity", "vllm"})
    ):
        return messages
    first = messages[0] if messages else {}
    if first.get("role") == "system" and isinstance(first.get("content"), str):
        system = {**first, "content": f"{first['content']}\n\n{text}"}
        return [system, *messages[1:]]
    return [{"role": "system", "content": text}, *messages]


__all__ = ["verbosity_instruction", "with_verbosity_instruction"]
