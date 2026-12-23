"""Where a turn's token counts go besides the CLI status line.

The CLI has one conversation and one screen, so it uses ``core.token_ledger``
and the console view. Hosts that show the counts elsewhere, or run several
conversations at once, bind a :class:`UsageReport` around the turn.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from .token_ledger import TokenLedger, TokenUsage


@dataclass(frozen=True)
class UsageReport:
    """``listener`` returns whether the user sees the counts there."""

    listener: Callable[[TokenUsage], bool | None]
    # The conversation's own ledger; None uses the process-wide one.
    ledger: TokenLedger | None = None
    # The session of ``ledger``; None when it only ever holds one.
    session_id: Callable[[], str] | None = None


_REPORT: ContextVar[UsageReport | None] = ContextVar(
    "uagent_usage_report", default=None
)


def current_usage_report() -> UsageReport | None:
    return _REPORT.get()


@contextmanager
def bind_usage_report(report: UsageReport) -> Iterator[None]:
    token = _REPORT.set(report)
    try:
        yield
    finally:
        _REPORT.reset(token)
