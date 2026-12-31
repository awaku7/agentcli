"""Turn-local identity contracts for Memory V3.

This module deliberately contains no provider-specific authentication logic.  It
normalizes an already selected identity mode into immutable identity/turn
contexts and provides ContextVar helpers for legacy call paths. Web connections
bind their authenticated identity before creating turn contexts.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from datetime import tzinfo
from typing import Any, Callable, Iterator, TypeVar
from uuid import uuid4

from ..env_utils import env_get

KNOWN_IDENTITY_MODES = (
    "browser",
    "local",
    "oidc",
    "oauth",
    "trusted_proxy",
    "windows_ad",
    "token",
    "external",
)


class IdentityConfigurationError(RuntimeError):
    """Raised when the configured identity mode cannot be selected safely."""


class IdentityResolutionError(RuntimeError):
    """Raised when an identity resolver cannot produce a valid principal."""


@dataclass(frozen=True)
class IdentityContext:
    """Resolved principal metadata for authenticated users and browser guests."""

    principal_id: str
    authenticated: bool
    authn_kind: str
    issuer: str = ""
    subject: str = ""
    display_name: str = ""
    groups: tuple[str, ...] = ()
    username: str = ""

    def __post_init__(self) -> None:
        principal_id = str(self.principal_id or "").strip()
        authn_kind = str(self.authn_kind or "").strip().lower()
        if not principal_id:
            raise IdentityResolutionError("principal_id is required")
        if not authn_kind:
            raise IdentityResolutionError("authn_kind is required")
        object.__setattr__(self, "principal_id", principal_id)
        object.__setattr__(self, "authn_kind", authn_kind)
        object.__setattr__(self, "issuer", str(self.issuer or "").strip())
        object.__setattr__(self, "subject", str(self.subject or "").strip())
        object.__setattr__(self, "display_name", str(self.display_name or "").strip())
        object.__setattr__(
            self, "username", self.username if type(self.username) is str else ""
        )
        object.__setattr__(
            self,
            "groups",
            tuple(
                sorted(
                    {str(group).strip() for group in self.groups if str(group).strip()}
                )
            ),
        )


@dataclass(frozen=True)
class TurnContext:
    """Immutable actor/workspace/session boundary for one user turn."""

    principal_id: str
    room_id: str
    project_id: str
    session_id: str
    entry_point: str
    authenticated: bool
    authn_kind: str
    groups: tuple[str, ...] = ()
    private_session: bool = False
    server_bound_project: bool = False
    # How the person reads times; it is not part of the identity boundary.
    time_zone: tzinfo | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        principal_id = str(self.principal_id or "").strip()
        entry_point = str(self.entry_point or "").strip().lower()
        authn_kind = str(self.authn_kind or "").strip().lower()
        if not principal_id:
            raise IdentityResolutionError("turn principal_id is required")
        if not entry_point:
            raise IdentityResolutionError("turn entry_point is required")
        if not authn_kind:
            raise IdentityResolutionError("turn authn_kind is required")
        if type(self.private_session) is not bool:
            raise IdentityResolutionError("turn private_session must be a boolean")
        if type(self.server_bound_project) is not bool:
            raise IdentityResolutionError("turn server_bound_project must be a boolean")
        object.__setattr__(self, "principal_id", principal_id)
        object.__setattr__(self, "room_id", str(self.room_id or "").strip())
        object.__setattr__(self, "project_id", str(self.project_id or "").strip())
        object.__setattr__(self, "session_id", str(self.session_id or "").strip())
        object.__setattr__(self, "entry_point", entry_point)
        object.__setattr__(self, "authn_kind", authn_kind)
        object.__setattr__(
            self,
            "groups",
            tuple(
                sorted(
                    {str(group).strip() for group in self.groups if str(group).strip()}
                )
            ),
        )

    @classmethod
    def from_identity(
        cls,
        identity: IdentityContext,
        *,
        room_id: str = "",
        project_id: str = "",
        session_id: str = "",
        entry_point: str,
        private_session: bool = False,
        server_bound_project: bool = False,
        time_zone: tzinfo | None = None,
    ) -> "TurnContext":
        return cls(
            principal_id=identity.principal_id,
            room_id=room_id,
            project_id=project_id,
            session_id=session_id,
            entry_point=entry_point,
            authenticated=identity.authenticated,
            authn_kind=identity.authn_kind,
            groups=identity.groups,
            private_session=private_session,
            server_bound_project=server_bound_project,
            time_zone=time_zone,
        )


class IdentityResolver(ABC):
    """Authentication-provider-neutral principal resolver interface."""

    mode: str = ""

    @abstractmethod
    def resolve(self, request_context: Any = None) -> IdentityContext:
        """Resolve one trusted request context into a stable principal."""
        raise NotImplementedError


class BrowserIdentityResolver(IdentityResolver):
    """Resolve an anonymous guest identity from an opaque browser cookie."""

    mode = "browser"

    def resolve(self, request_context: Any = None) -> IdentityContext:
        cookies = getattr(request_context, "cookies", None)
        token = str((cookies or {}).get("uag_browser_session") or "").strip()
        from .browser_identity import browser_identity_from_token

        return browser_identity_from_token(token)


class LocalIdentityResolver(IdentityResolver):
    """Single-user/local resolver used by CLI, GUI, and local deployments."""

    mode = "local"

    def resolve(self, request_context: Any = None) -> IdentityContext:
        del request_context
        return IdentityContext(
            principal_id="local",
            authenticated=True,
            authn_kind="local",
        )


class OIDCIdentityResolver(IdentityResolver):
    """Resolve a Web request from the server-side OIDC session cookie."""

    mode = "oidc"
    cookie_name = "uag_oidc_session"

    def resolve(self, request_context: Any = None) -> IdentityContext:
        cookies = getattr(request_context, "cookies", None)
        token = str((cookies or {}).get(self.cookie_name) or "").strip()
        if not token:
            raise IdentityResolutionError("OIDC session cookie is missing")
        from ..auth.oidc_sessions import get_oidc_session_store

        identity = get_oidc_session_store().resolve(token)
        if identity is None:
            raise IdentityResolutionError("OIDC session is invalid or expired")
        return identity


def resolve_identity_mode(mode: str | None = None) -> str:
    """Return the selected identity mode; Web defaults to browser guest cookies."""
    raw = mode if mode is not None else env_get("UAGENT_IDENTITY_MODE", "browser")
    selected = str(raw or "browser").strip().lower()
    if selected not in KNOWN_IDENTITY_MODES:
        raise IdentityConfigurationError(f"unsupported identity mode: {selected}")
    return selected


def create_identity_resolver(mode: str | None = None) -> IdentityResolver:
    """Create the configured resolver without implicit fallback.

    ``browser`` resolves a signed anonymous guest cookie, ``local`` resolves the
    process-local principal, and ``oidc`` resolves an authenticated server-side
    browser session cookie. Enterprise modes delegate credential validation to
    their selected adapter without fallback.
    """
    selected = resolve_identity_mode(mode)
    if selected == "browser":
        return BrowserIdentityResolver()
    if selected == "local":
        return LocalIdentityResolver()
    if selected == "oidc":
        return OIDCIdentityResolver()
    from .enterprise_identity import enterprise_resolver

    return enterprise_resolver(selected)


def resolve_turn_context(
    *,
    entry_point: str,
    room_id: str = "",
    project_id: str = "",
    session_id: str = "",
    request_context: Any = None,
    resolver: IdentityResolver | None = None,
    mode: str | None = None,
) -> tuple[IdentityContext, TurnContext]:
    """Resolve identity and create the immutable context for one turn."""
    if resolver is not None and mode is not None:
        raise ValueError("resolver and mode are mutually exclusive")
    active_mode = mode
    if (
        resolver is None
        and active_mode is None
        and str(entry_point).strip().lower() != "web"
    ):
        # Browser-cookie identity is the Web default only; CLI, GUI, A2A and
        # other host-only contexts retain the single-user local principal.
        active_mode = "local"
    active_resolver = resolver or create_identity_resolver(active_mode)
    identity = active_resolver.resolve(request_context)
    turn = TurnContext.from_identity(
        identity,
        room_id=room_id,
        project_id=project_id,
        session_id=session_id,
        entry_point=entry_point,
    )
    return identity, turn


_CURRENT_IDENTITY: ContextVar[IdentityContext | None] = ContextVar(
    "uagent_identity_context", default=None
)
_CURRENT_TURN: ContextVar[TurnContext | None] = ContextVar(
    "uagent_turn_context", default=None
)
_EXTERNAL_INTERRUPT: ContextVar[bool] = ContextVar(
    "uagent_external_interrupt", default=False
)
_EXTERNAL_INTERRUPT_OWNER: ContextVar[Any] = ContextVar(
    "uagent_external_interrupt_owner", default=None
)


@contextmanager
def bind_external_interrupt(owner: Any = None) -> Iterator[None]:
    """Mark this scope as having an external interrupt responder.

    Some entry points deny human-in-the-loop prompts at once because
    nobody in the server process can answer them (the A2A
    confirmation path).  A frontend that carries such prompts to an
    external responder and routes the answer back — the AG-UI
    endpoint, whose client answers through the run's answer POST —
    binds this for the duration of the turn so those prompts take
    their normal ask path instead of the immediate denial.  An
    unanswered prompt still fails closed on its own timeout.

    ``owner`` is an opaque token identifying the responder (the
    AG-UI endpoint passes its run object).  The human_ask tool
    publishes it with the ask it registers, so a frontend mirroring
    the process-global ask state can tell which responder the ask
    belongs to and never present — or accept an answer for — another
    responder's ask.
    """
    token = _EXTERNAL_INTERRUPT.set(True)
    owner_token = _EXTERNAL_INTERRUPT_OWNER.set(owner)
    try:
        yield
    finally:
        _EXTERNAL_INTERRUPT.reset(token)
        _EXTERNAL_INTERRUPT_OWNER.reset(owner_token)


def external_interrupt_bound() -> bool:
    """Whether an external interrupt responder is bound here."""
    return bool(_EXTERNAL_INTERRUPT.get())


def external_interrupt_owner() -> Any:
    """The owner token bound by :func:`bind_external_interrupt`."""
    return _EXTERNAL_INTERRUPT_OWNER.get()


_TOOL_HOOK_RESPONDER: ContextVar[Any] = ContextVar(
    "uagent_tool_hook_responder", default=None
)


@contextmanager
def bind_tool_hook_responder(responder: Any) -> Iterator[None]:
    """Bind the PreToolUse hook responder for this scope.

    The responder is a callable ``(tool_name, args) -> decision``
    consulted at the top of the shared tool dispatcher.  A decision
    is a dict with ``behavior`` (``"allow"`` / ``"deny"``), an
    optional deny ``message``, and an optional ``updatedArgs`` dict
    that replaces the call's arguments.  The AG-UI endpoint binds
    its run's responder for runs whose client declared PreToolUse
    hooks; every other entry point leaves this unbound and tool
    dispatch is unchanged.
    """
    token = _TOOL_HOOK_RESPONDER.set(responder)
    try:
        yield
    finally:
        _TOOL_HOOK_RESPONDER.reset(token)


def tool_hook_responder() -> Any:
    """The bound PreToolUse hook responder, or None."""
    return _TOOL_HOOK_RESPONDER.get()


_MESSAGE_BOUNDARY: ContextVar[Any] = ContextVar("uagent_message_boundary", default=None)


@contextmanager
def bind_message_boundary(boundary: Any) -> Iterator[None]:
    """Bind the streamed-answer boundary for this scope.

    The boundary is a zero-argument callable that closes the answer
    message currently being streamed, so the next delta opens a
    fresh message with its own id.  The AG-UI endpoint binds its
    run's ``close_open_message``; the engine calls it when a turn's
    answer is superseded inside the same run (the structured-output
    repair turn), so a client reconstructing the conversation from
    text events never sees two answers concatenated into one
    message.  Entry points without streamed messages leave this
    unbound.
    """
    token = _MESSAGE_BOUNDARY.set(boundary)
    try:
        yield
    finally:
        _MESSAGE_BOUNDARY.reset(token)


def message_boundary() -> Any:
    """The bound streamed-answer boundary, or None."""
    return _MESSAGE_BOUNDARY.get()


_STRUCTURED_UNSET: Any = object()


_HOOK_CONSULTANT: ContextVar[Any] = ContextVar("uagent_hook_consultant", default=None)


@contextmanager
def bind_hook_consultant(consultant: Any) -> Iterator[None]:
    """Bind the context-hook consultant for this scope.

    The consultant is a callable ``(point, excerpt) -> str | None``
    asked at the SessionStart and UserPromptSubmit points of a run;
    a returned string is injected as context, None means no context.
    At the Stop point the same consultant is asked whether the run
    should continue: a returned string is the reason, appended as a
    user message for one more turn; None ends the run.
    Unlike the PreToolUse responder these points are advisory: no
    answer (or a failing consultant) simply means no context, never
    a blocked run.  The AG-UI endpoint binds its run's consultant;
    every other entry point leaves this unbound and no consultation
    happens.
    """
    token = _HOOK_CONSULTANT.set(consultant)
    try:
        yield
    finally:
        _HOOK_CONSULTANT.reset(token)


def hook_consultant() -> Any:
    """The bound context-hook consultant, or None."""
    return _HOOK_CONSULTANT.get()


# Wire-name prefix for client-declared (external) tools.  A tool the
# hosting application declares for one run is offered to the model
# under this prefix, so its name can never collide with a built-in
# tool name, and the dispatcher recognizes the call by the prefix
# alone.  The prefix exists only on the wire: declarations, events,
# and the application's own handler all use the plain name.
EXTERNAL_TOOL_PREFIX = "app__"


@dataclass(frozen=True)
class DeclaredSubAgent:
    """One client-declared sub-agent definition for a hosted run.

    The declaration is Claude-shaped (name, description, prompt,
    optional tool allowlist, optional model); the run's model calls
    it through the existing ``run_sub_agent`` tool, which resolves
    the name against the bound scope after its built-in and
    file-loaded roles.  ``tools`` narrows the sub-agent tool set's
    safe read-only base — it never widens it.
    """

    name: str
    description: str
    prompt: str
    tools: tuple[str, ...] = ()
    model: str = ""


@dataclass(frozen=True)
class ExternalTool:
    """One client-declared tool for a hosted run.

    The declaration is the Claude-shaped triple (name, description,
    input schema); the tool executes in the client's process, never
    in this one — the dispatcher routes the call to the bound
    external-tool executor instead of a registered runner.
    """

    name: str
    description: str = ""
    parameters: dict[str, Any] = field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )

    @property
    def wire_name(self) -> str:
        """The name the model sees: the plain name plus the prefix."""
        return f"{EXTERNAL_TOOL_PREFIX}{self.name}"

    def spec(self) -> dict[str, Any]:
        """The provider-facing function spec for this tool."""
        return {
            "type": "function",
            "function": {
                "name": self.wire_name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


_EXTERNAL_TOOL_EXECUTOR: ContextVar[Any] = ContextVar(
    "uagent_external_tool_executor", default=None
)


@contextmanager
def bind_external_tool_executor(executor: Any) -> Iterator[None]:
    """Bind the external-tool executor for this scope.

    The executor is a callable ``(plain_name, args) -> str`` that
    carries one client-declared tool call to the client and returns
    its result text.  The AG-UI endpoint binds its run's executor;
    every other entry point leaves this unbound, and a prefixed call
    then falls through to normal dispatch (which reports it as an
    unknown tool).
    """
    token = _EXTERNAL_TOOL_EXECUTOR.set(executor)
    try:
        yield
    finally:
        _EXTERNAL_TOOL_EXECUTOR.reset(token)


def external_tool_executor() -> Any:
    """The bound external-tool executor, or None."""
    return _EXTERNAL_TOOL_EXECUTOR.get()


@dataclass
class RunScope:
    """Per-run options and outcome accumulators for one hosted run.

    A hosting frontend that starts a run with caller-chosen options
    (the AG-UI endpoint: model override, extra system prompt text, a
    tool-round limit, client-declared tools) binds one of these for
    the turn's duration.
    The engine reads the options through :func:`current_run_scope`
    and reports back into the same object as the turn runs: token
    usage totals per round and the reason the round loop stopped.
    Entry points that never bind a scope leave every consumer on its
    existing defaults, so behavior outside hosted runs is unchanged.
    """

    # Unique per scope instance: lets per-run state shared across
    # runs (such as the sub-agent duplicate guard) tell two runs
    # apart without either run knowing the other's identity.
    scope_id: str = field(default_factory=lambda: uuid4().hex)
    model: str | None = None
    # The provider / model the hosting engine actually built for
    # this run (the override above when one applies), recorded when
    # the turn's client is constructed.  The AG-UI terminal usage
    # entry names this pair; both stay empty for hosts that never
    # record them.
    effective_provider: str = ""
    effective_model: str = ""
    system_prompt_append: str | None = None
    max_tool_rounds: int | None = None
    output_schema: dict[str, Any] | None = None
    external_tools: tuple[ExternalTool, ...] = ()
    sub_agents: tuple[DeclaredSubAgent, ...] = ()
    # The run's declared permission mode ("default" / "plan"), or
    # None when the client declared none.  The policy layer reads
    # it through permission_from_environment(): "plan" caps the
    # run at read-only, "default" changes nothing.
    permission_mode: str | None = None
    # A run that makes one tool call and never asks a model (see
    # a2a/direct_tool.py): the tool's name and arguments, and
    # afterwards its {"status", "content"}.
    tool_call: tuple[str, dict[str, Any]] | None = None
    tool_result: dict[str, str] | None = None
    usage_totals: dict[str, int] = field(default_factory=dict)
    stop_reason: str = ""
    structured_output: Any = field(default_factory=lambda: _STRUCTURED_UNSET)
    structured_output_invalid: bool = False
    # How each of the run's attachments reached the model (see
    # agui_attachments.delivery_report), and an optional callback the
    # hosting frontend sets to publish it as soon as it is known.
    attachment_delivery: list[dict[str, Any]] = field(default_factory=list)
    on_attachment_delivery: Any = None
    # Optional callback the hosting frontend sets to receive image
    # generation progress (partial and final images) as it happens;
    # see record_image_event.
    on_image_event: Any = None


_RUN_SCOPE: ContextVar[RunScope | None] = ContextVar("uagent_run_scope", default=None)


@contextmanager
def bind_run_scope(scope: RunScope | None) -> Iterator[None]:
    """Bind the per-run scope for this context (None clears it)."""
    token = _RUN_SCOPE.set(scope)
    try:
        yield
    finally:
        _RUN_SCOPE.reset(token)


def current_run_scope() -> RunScope | None:
    """The bound per-run scope, or None outside a hosted run."""
    return _RUN_SCOPE.get()


def record_run_usage(usage_delta: Any) -> None:
    """Add one round's token usage delta into the bound run scope.

    ``usage_delta`` uses the telemetry shape (``<field>_delta`` keys);
    fields are stored under their plain names.  No-op when no scope
    is bound or the delta carries nothing countable.
    """
    scope = _RUN_SCOPE.get()
    if scope is None or not isinstance(usage_delta, dict):
        return
    for key, value in usage_delta.items():
        if not key.endswith("_delta"):
            continue
        # Zero is a real report (a provider saying "none used"), not
        # a missing value: reconcile_usage only emits fields the
        # provider actually reported, so keep zeros and drop only
        # negative or non-integer counts.
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            continue
        field_name = key[: -len("_delta")]
        if field_name == "context_tokens":
            # The size of the conversation, not consumption: never add it up.
            continue
        scope.usage_totals[field_name] = scope.usage_totals.get(field_name, 0) + value


def record_attachment_delivery(report: list[dict[str, Any]]) -> None:
    """Record the turn's per-attachment delivery into the bound run scope."""
    scope = _RUN_SCOPE.get()
    if scope is None or not report:
        return
    scope.attachment_delivery = [dict(item) for item in report]
    callback = scope.on_attachment_delivery
    if callable(callback):
        try:
            callback(list(scope.attachment_delivery))
        except Exception:
            # Reporting never fails the turn.
            pass


def record_image_event(event: dict[str, Any]) -> None:
    """Pass one image-generation progress event to the bound run scope.

    The image tools report streamed partial and final images through
    the core ``image_event`` callback; the A2A server points that
    callback here, and the hosting frontend's scope callback (the
    AG-UI run) publishes each event as it happens.  Unlike the
    attachment delivery report nothing is stored on the scope: the
    events carry image bytes and the stream itself is the record.
    No-op when no scope is bound or the scope has no callback.
    """
    scope = _RUN_SCOPE.get()
    if scope is None or not isinstance(event, dict):
        return
    callback = scope.on_image_event
    if callable(callback):
        try:
            callback(dict(event))
        except Exception:
            # Reporting never fails the turn.
            pass


def record_run_stop_reason(reason: str) -> None:
    """Record why the round loop stopped into the bound run scope."""
    scope = _RUN_SCOPE.get()
    if scope is not None:
        scope.stop_reason = str(reason or "")


def structured_output_of(scope: RunScope | None) -> tuple[bool, Any]:
    """(present, value) for the scope's validated structured output.

    A separate presence check is needed because a schema may
    legitimately validate the JSON value ``null``.
    """
    if scope is None or scope.structured_output is _STRUCTURED_UNSET:
        return False, None
    return True, scope.structured_output


def reset_structured_output(scope: RunScope) -> None:
    """Clear the scope's structured-output verdict.

    Validation describes the answer that is final when it runs; a
    run with several final answers (a Stop continuation) must not
    let an earlier turn's value — or its invalid flag — leak into
    the result the run reports.
    """
    scope.structured_output = _STRUCTURED_UNSET
    scope.structured_output_invalid = False


def get_current_identity_context() -> IdentityContext | None:
    """Return the identity bound to the current execution context."""
    return _CURRENT_IDENTITY.get()


def get_current_turn_context() -> TurnContext | None:
    """Return the turn bound to the current execution context."""
    return _CURRENT_TURN.get()


def current_turn_is_local() -> bool:
    """Whether the bound turn (if any) runs under the local identity.

    Legacy unscoped stores are fenced to local mode (the same boundary
    as the legacy memory API), so writers to those stores use this to
    decide whether the current turn may write. No bound turn means a
    plain local entry point.
    """
    turn = get_current_turn_context()
    if turn is None:
        return True
    return str(turn.authn_kind or "").strip().lower() == "local"


def current_notice_scope_key() -> tuple[str, str, str]:
    """Identity boundary for queued memory-save notices.

    Notice queues can be process-wide while printed lines go to the
    current identity (in a Web process, the current room), so a
    queued notice carries this key and may only be drained by a turn
    with the same key. No bound turn means a local entry point.
    """
    turn = get_current_turn_context()
    if turn is None:
        return ("local", "", "")
    return (
        str(turn.authn_kind or "").strip().lower(),
        str(turn.principal_id or ""),
        str(turn.room_id or ""),
    )


@contextmanager
def bind_turn_context(
    turn_context: TurnContext,
    *,
    identity_context: IdentityContext | None = None,
) -> Iterator[TurnContext]:
    """Bind identity/turn data for the duration of one execution scope."""
    identity = identity_context or get_current_identity_context()
    if identity is None:
        identity = IdentityContext(
            principal_id=turn_context.principal_id,
            authenticated=turn_context.authenticated,
            authn_kind=turn_context.authn_kind,
        )
    if identity.principal_id != turn_context.principal_id:
        raise IdentityResolutionError("identity/turn principal mismatch")
    if identity.authenticated != turn_context.authenticated:
        raise IdentityResolutionError("identity/turn authentication mismatch")
    if identity.authn_kind != turn_context.authn_kind:
        raise IdentityResolutionError("identity/turn authn_kind mismatch")

    identity_token = _CURRENT_IDENTITY.set(identity)
    turn_token = _CURRENT_TURN.set(turn_context)
    try:
        yield turn_context
    finally:
        _CURRENT_TURN.reset(turn_token)
        _CURRENT_IDENTITY.reset(identity_token)


_T = TypeVar("_T")


def call_with_turn_context(
    turn_context: TurnContext,
    fn: Callable[..., _T],
    *args: Any,
    identity_context: IdentityContext | None = None,
    **kwargs: Any,
) -> _T:
    """Call ``fn`` with a turn-local ContextVar binding."""
    with bind_turn_context(turn_context, identity_context=identity_context):
        return fn(*args, **kwargs)


def submit_with_current_context(
    executor: Any,
    fn: Callable[..., _T],
    *args: Any,
    **kwargs: Any,
) -> Any:
    """Submit work while explicitly propagating all current ContextVars."""
    context = copy_context()
    return executor.submit(context.run, fn, *args, **kwargs)


__all__ = [
    "KNOWN_IDENTITY_MODES",
    "IdentityConfigurationError",
    "IdentityContext",
    "IdentityResolutionError",
    "IdentityResolver",
    "BrowserIdentityResolver",
    "LocalIdentityResolver",
    "OIDCIdentityResolver",
    "TurnContext",
    "bind_turn_context",
    "call_with_turn_context",
    "create_identity_resolver",
    "get_current_identity_context",
    "current_turn_is_local",
    "get_current_turn_context",
    "resolve_identity_mode",
    "resolve_turn_context",
    "submit_with_current_context",
]
