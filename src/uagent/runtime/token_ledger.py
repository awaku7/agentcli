"""Session token ledger behind the token counts of every interface.

It keeps two different numbers that are easy to mix up:

- the *context*: how much of the model's window the conversation fills now.
  It shrinks when the history is compressed.
- the *session totals*: input, cached and output tokens used so far. They
  only grow, and they include every model call that was billed.

The context is not estimated from scratch. Each response reports the exact
size of the prompt it answered; the ledger takes that as the balance and
estimates only the messages added since. The next response corrects it, so
estimation errors never add up.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import re
import threading
from typing import Any

from .provider_usage import context_after_response

_NON_ASCII_RE = re.compile(r"[^\x00-\x7f]")
_ASCII_TOKENS_PER_CHAR = 0.3
_NON_ASCII_TOKENS_PER_CHAR = 0.9
# Vision models bill an image by its size, not by its encoded bytes.
_IMAGE_TOKENS = 1500
_DATA_URL_PREFIX = "data:"
# Fields that carry encoded files; the same characters elsewhere are text.
_BINARY_FIELDS = frozenset({"data", "b64_json", "file_data"})
_LONG_BASE64_RE = re.compile(r"[A-Za-z0-9+/=_-]{2000,}")
_TOTAL_KEYS = ("input_tokens", "cache_read_input_tokens", "output_tokens")

# Tools the provider runs itself. The model may run several times inside one
# response, and the reported input can add those runs up.
_HOSTED_ITEM_TYPES = frozenset(
    {
        "server_tool_use",
        "web_search_call",
        "file_search_call",
        "code_interpreter_call",
        "mcp_call",
        "tool_search_call",
    }
)


def estimate_added_tokens(value: Any) -> int:
    """Estimate the tokens of a few added messages from their characters."""
    ascii_chars = other_chars = images = 0
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if item.startswith(_DATA_URL_PREFIX):
                images += 1
                continue
            other = len(_NON_ASCII_RE.findall(item))
            other_chars += other
            ascii_chars += len(item) - other
        elif isinstance(item, Mapping):
            for key, field in item.items():
                if (
                    key in _BINARY_FIELDS
                    and isinstance(field, str)
                    and _LONG_BASE64_RE.fullmatch(field)
                ):
                    images += 1
                else:
                    stack.append(field)
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return round(
        ascii_chars * _ASCII_TOKENS_PER_CHAR
        + other_chars * _NON_ASCII_TOKENS_PER_CHAR
        + images * _IMAGE_TOKENS
    )


def ran_hosted_tools(items: Any) -> bool:
    """Whether provider-native items show a tool the provider ran itself."""
    return isinstance(items, (list, tuple)) and any(
        isinstance(item, Mapping)
        and item.get("type") in _HOSTED_ITEM_TYPES
        and item.get("execution") != "client"
        for item in items
    )


def _message_ran_hosted_tools(message: Mapping[str, Any]) -> bool:
    return any(ran_hosted_tools(value) for value in message.values())


@dataclass(frozen=True)
class ContextSize:
    tokens: int
    measured: bool


@dataclass(frozen=True)
class _Balance:
    tokens: int
    model: str
    message_count: int
    last_message: Any


def _short_count(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}".rstrip("0").rstrip(".") + "M"
    if value >= 1_000:
        return f"{round(value / 1_000)}k"
    return str(value)


@dataclass(frozen=True)
class TokenUsage:
    """The counts to show at one moment. Unknown values are left out."""

    context: ContextSize | None
    window: int | None
    # Only what the provider reported, under the names of _TOTAL_KEYS.
    totals: Mapping[str, int]

    def to_dict(self) -> dict[str, dict[str, Any]]:
        """Return the form that programs receive."""
        result: dict[str, dict[str, Any]] = {}
        if self.context is not None:
            result["context"] = {
                "tokens": self.context.tokens,
                "estimated": not self.context.measured,
            }
            if self.window:
                result["context"]["window"] = self.window
        if self.totals:
            result["usage"] = dict(self.totals)
        return result

    def lines(self) -> tuple[str, str]:
        """Return the full and the narrow status text."""
        context = ""
        if self.context is not None:
            tokens = self.context.tokens
            context = f"ctx {'' if self.context.measured else '~'}{tokens:,}"
            if self.window:
                share = round(tokens * 100 / self.window)
                context += f"/{_short_count(self.window)} ({share}%)"
        parts = [
            f"{label} {self.totals[key]:,}"
            for key, label in zip(_TOTAL_KEYS, ("in", "cached", "out"))
            if key in self.totals
        ]
        session = "Session: " + " / ".join(parts) if parts else ""
        full = " | ".join(part for part in (context, session) if part)
        narrow = context or (
            " / ".join(
                f"{label} {self.totals.get(key, 0):,}"
                for key, label in zip(_TOTAL_KEYS, ("in", "c", "out"))
            )
            if parts
            else ""
        )
        return full, narrow


class TokenLedger:
    """Thread-safe token balance of one session at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session_id: str | None = None
        self._totals = dict.fromkeys(_TOTAL_KEYS, 0)
        self._reported: set[str] = set()
        self._balance: _Balance | None = None
        # Set on a copy, whose history was copied too.
        self._compare_by_value = False

    def _is_last_message(self, message: Any, balance: _Balance) -> bool:
        if message is balance.last_message:
            return True
        return self._compare_by_value and message == balance.last_message

    def __getstate__(self) -> dict[str, Any]:
        # A Web room carries its ledger to its worker process and back.
        with self._lock:
            state = self.__dict__.copy()
        del state["_lock"]
        return state

    def __setstate__(self, state: dict[str, Any]) -> None:
        self.__dict__.update(state)
        self._lock = threading.Lock()
        self._compare_by_value = True

    def _enter_session(self, session_id: str | None) -> None:
        if session_id is None or session_id == self._session_id:
            return
        if self._session_id is not None or self._balance is not None:
            self._totals = dict.fromkeys(_TOTAL_KEYS, 0)
            self._reported.clear()
            self._balance = None
        self._session_id = session_id

    def record(
        self,
        usage: Mapping[str, Any],
        messages: Sequence[Any],
        *,
        model: str = "",
        session_id: str | None = None,
        output_items: Any = None,
    ) -> int | None:
        """Book one response. *messages* already contains its reply.

        Returns how many messages, up to and including the reply, the reported
        size covers; None when the response gave no trustworthy size.
        """
        counts = {
            key: value
            for key in _TOTAL_KEYS
            if type(value := usage.get(key)) is int and value >= 0
        }
        with self._lock:
            self._enter_session(session_id)
            for key in _TOTAL_KEYS:
                if key in counts:
                    self._totals[key] += counts[key]
                    self._reported.add(key)

            reply_index = next(
                (
                    index
                    for index in range(len(messages) - 1, -1, -1)
                    if isinstance(messages[index], Mapping)
                    and messages[index].get("role") == "assistant"
                ),
                None,
            )
            if reply_index is None:
                return None
            reply = messages[reply_index]
            tokens = context_after_response(usage)
            if tokens is None or (
                "context_tokens" not in usage
                and (ran_hosted_tools(output_items) or _message_ran_hosted_tools(reply))
            ):
                # Not a trustworthy size: keep the older balance.
                return None
            self._balance = _Balance(tokens, model, reply_index + 1, reply)
            self._compare_by_value = False
            return reply_index + 1

    def context(
        self,
        messages: Sequence[Any],
        *,
        model: str = "",
        session_id: str | None = None,
    ) -> ContextSize | None:
        """Current context size, or None when no balance applies.

        A balance stops applying when the session or the model changed, or
        when the history it was taken from was compressed or replaced.
        """
        with self._lock:
            balance = self._balance
            if session_id is not None and session_id != self._session_id:
                return None
        if (
            balance is None
            or balance.model != model
            or len(messages) < balance.message_count
            or not self._is_last_message(messages[balance.message_count - 1], balance)
        ):
            return None
        added = messages[balance.message_count :]
        if not added:
            return ContextSize(balance.tokens, True)
        return ContextSize(balance.tokens + estimate_added_tokens(added), False)

    def usage(
        self,
        messages: Sequence[Any],
        *,
        model: str = "",
        session_id: str | None = None,
        window: int | None = None,
        estimate: Callable[[], int] | None = None,
    ) -> TokenUsage:
        """Return the counts to show now.

        ``estimate`` sizes the whole request when no balance applies.
        """
        size = self.context(messages, model=model, session_id=session_id)
        if size is None and estimate is not None:
            try:
                size = ContextSize(max(0, int(estimate())), False)
            except Exception:
                size = None
        with self._lock:
            same_session = session_id is None or session_id == self._session_id
            totals = {
                key: self._totals[key]
                for key in _TOTAL_KEYS
                if same_session and key in self._reported
            }
        return TokenUsage(size, window, totals)

    def lines(self, messages: Sequence[Any], **query: Any) -> tuple[str, str]:
        """Return the full and the narrow status text; see :meth:`usage`."""
        return self.usage(messages, **query).lines()


__all__ = [
    "ContextSize",
    "TokenLedger",
    "TokenUsage",
    "estimate_added_tokens",
    "ran_hosted_tools",
]
