"""Run identity for A2A agent runs under a configured principal.

PR #798 exposed the Memory V3 personal shelf over the AG-UI
endpoints under the principal named by ``UAGENT_A2A_MEMORY_PRINCIPAL``.
This module is the run-side counterpart: when that setting names a
principal, agent runs started through this server run *as* that
principal, so the memory they recall and save during the run is the
principal's V3 personal shelf -- the same behavior as a multi-user
Web run. When the setting is unset, runs keep the exact identity
they have always had here: the single-user local principal and the
legacy shelf.

The scoped turn mirrors the Web private-session turn, because that
is the only turn shape the V3 machinery serves personal memory to:

- ``project_id`` is the server binding (the same
  :func:`agui_me_memories._bound_project` the endpoints use:
  ``UAGENT_MEMORY_PROJECT``, else the server workspace project);
- ``private_session`` is true and the turn is bound to the
  principal's private room for that project. Personal records are
  only ever served inside a verified private session, and the
  projection additionally requires the room binding, so the run
  ensures the principal's private room exists -- created through
  ``RoomAccessPolicy.create_private_room``, the same call the Web
  private-session route makes -- and touches its activity on later
  runs. The room id is a deterministic digest of (principal,
  project), so it cannot collide with a Web room name and stays
  stable across runs;
- ``authn_kind`` is the dedicated value ``a2a_configured``. Every
  consumer in the tree branches on ``authn_kind == "local"`` versus
  anything else (the specific ``oidc`` / ``browser`` checks live on
  Web-only paths an A2A turn never enters), and the enterprise
  resolvers set the kind to the mechanism that produced the
  identity; a configured principal was produced by server
  configuration, not by any credential check, so it gets its own
  kind instead of borrowing ``oidc`` or ``token``.

Preparation is fail-closed, mirroring how the Web side refuses a
scoped turn it cannot establish: the SQLite backend the V3 store
requires, a server project binding, and the principal's membership
of the bound project (``ProjectAccessPolicy.require_access``,
viewer; a global admin via ``UAGENT_ADMIN_PRINCIPALS`` also passes)
are all checked before the run starts, and a refusal fails the run
with the store's own message. Memberships are never created or
widened here -- the operator grants them through the usual project
administration, exactly as for the #798 endpoints. (The private
room is the one record this creates: it is the principal's own
session room, created by the same trusted call the Web makes for
that principal, and ``create_private_room`` itself re-checks the
project membership before binding anything. The call passes
``preserve_project_membership=True``: the method's default path
grants editor access to a principal literally named ``local`` as a
single-user convenience, which for a configuration-derived identity
would silently widen an operator's viewer grant -- or materialize
a membership row for a global admin who has none.)

The documented switch, stated plainly: with a principal configured,
A2A runs see ONLY that person's V3 personal shelf. The legacy local
memories are not visible to those runs -- the scoped projection
never returns legacy rows, and marked-note saves land in the scoped
store -- and unsetting the setting restores today's behavior
exactly. The #798 caveat extends to runs: the bearer token
effectively acts as the configured principal, now including what
runs remember and recall as that person.

Everything else that follows a non-local turn follows the principal
here too, exactly as it does for scoped Web turns, because the turn
is the same shape: the profile is keyed by principal (projection
guidance and profile rebuilds), telemetry identifies the actor as
the principal instead of the server's OS account, memory
consolidation passes and the past-session search stay fenced off
(they are local-only), and tool-save notices queue under the
principal's scope key. The projection's directory-policy sync does
not run for this identity: it reconciles memberships from verified
directory groups, which a configuration-derived identity does not
carry, and syncing its empty group set would read as removal from
every group and revoke the principal's directory-policy memberships
(the personal-memory endpoints skip it for the same reason). The
projection therefore only checks the principal's existing
membership, exactly as prepared above.
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Callable, TypeVar
from uuid import uuid4

from ..runtime.identity_context import (
    IdentityContext,
    TurnContext,
    bind_turn_context,
)
from ..runtime.memory_access import MemoryAccessError
from ..runtime.project_access import ProjectAccessPolicy
from ..runtime.room_access import RoomAccessPolicy
from ..runtime.turn_context_runtime import resolved_turn_context
from .agui_me_memories import _bound_project, _configured_principal, _open_store

#: The authn_kind of a turn whose principal came from this server's
#: configuration. See the module docstring for why it is dedicated.
RUN_PRINCIPAL_AUTHN_KIND = "a2a_configured"

_ROOM_ENSURE_LOCK = threading.Lock()

_T = TypeVar("_T")


class A2ARunIdentityError(RuntimeError):
    """The configured run principal's scoped turn cannot be established.

    Raised only on the configured path, so ``engine.run_once`` can
    surface it as a run-level FAILED_PRECONDITION while unrelated
    RuntimeErrors keep their existing handling.
    """


def _run_room_id(principal: str, project_id: str) -> str:
    """The deterministic private-room id for one (principal, project).

    A digest keeps the id bounded and free of characters a principal
    or project name may carry, and the ``a2a-private-`` prefix keeps
    it out of the Web room namespace.
    """
    digest = hashlib.sha256(f"{principal}\0{project_id}".encode("utf-8")).hexdigest()
    return f"a2a-private-{digest[:32]}"


def _prepare_scoped_turn(session_id: str) -> tuple[IdentityContext, TurnContext]:
    """Build the configured principal's scoped turn, refusing early.

    Every refusal raises :class:`A2ARunIdentityError` carrying the
    underlying check's own message: the V3 store's SQLite
    requirement, the missing project binding, or the membership
    policy's refusal.
    """
    principal = _configured_principal()
    try:
        store = _open_store()
    except RuntimeError as exc:
        raise A2ARunIdentityError(str(exc)) from None
    try:
        try:
            project_id = _bound_project()
            if not project_id:
                raise MemoryAccessError("server project binding is required")
            ProjectAccessPolicy(store).require_access(principal, project_id, "viewer")
            room_id = _run_room_id(principal, project_id)
            rooms = RoomAccessPolicy(store)
            with _ROOM_ENSURE_LOCK:
                owner = rooms.private_room_owner(room_id)
                if owner is None:
                    rooms.create_private_room(
                        principal,
                        room_id,
                        project_id=project_id,
                        session_id=session_id or uuid4().hex,
                        preserve_project_membership=True,
                    )
                elif owner != principal:
                    raise MemoryAccessError(
                        "A2A run room is bound to another principal"
                    )
                else:
                    rooms.touch_private_room(room_id)
        finally:
            store.close()
    except MemoryAccessError as exc:
        raise A2ARunIdentityError(str(exc)) from None
    except RuntimeError as exc:
        raise A2ARunIdentityError(str(exc)) from None
    identity = IdentityContext(
        principal_id=principal,
        authenticated=True,
        authn_kind=RUN_PRINCIPAL_AUTHN_KIND,
    )
    turn = TurnContext.from_identity(
        identity,
        room_id=room_id,
        project_id=project_id,
        session_id=session_id,
        entry_point="a2a",
        private_session=True,
        server_bound_project=True,
    )
    return identity, turn


@contextmanager
def a2a_run_turn_context(*, session_id: str = "") -> Iterator[TurnContext]:
    """Bind the turn identity for one A2A run.

    Without a configured principal this is exactly the host-neutral
    local resolution every non-Web entry point uses today. With one,
    the scoped turn is prepared (and its refusals raised) before the
    run body starts, then bound for the whole run.
    """
    if not _configured_principal():
        with resolved_turn_context(
            entry_point="a2a",
            project_path=os.getcwd(),
            session_id=session_id,
        ) as turn:
            yield turn
        return
    identity, turn = _prepare_scoped_turn(session_id)
    with bind_turn_context(turn, identity_context=identity):
        try:
            from ..runtime.execution import apply_turn_context_to_current_agent_span

            apply_turn_context_to_current_agent_span(turn)
        except Exception:
            pass
        yield turn


def call_with_a2a_run_turn(
    fn: Callable[..., _T],
    *args: Any,
    session_id: str = "",
    **kwargs: Any,
) -> _T:
    """Call ``fn`` inside :func:`a2a_run_turn_context`."""
    with a2a_run_turn_context(session_id=session_id):
        return fn(*args, **kwargs)


__all__ = [
    "RUN_PRINCIPAL_AUTHN_KIND",
    "A2ARunIdentityError",
    "a2a_run_turn_context",
    "call_with_a2a_run_turn",
]
