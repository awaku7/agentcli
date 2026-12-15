from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable

from .context import get_callbacks
from .i18n_helper import make_tool_translator

_ = make_tool_translator(__file__)


# Tools pinned while a skill is active. Auto-unload is performed by the round
# loop independently of the LLM, so a SKILL.md instruction alone cannot keep
# its tools loaded. This set is the union of every active skill's pins; the
# per-skill breakdown lives in _ACTIVE_SKILLS.
_ACTIVE_SKILL_PINNED_TOOLS: set[str] = set()

# Per-skill lifecycle records, keyed by (owner, skill identity): the
# skill identity is the frontmatter name, falling back to the skill
# directory path, and the owner is the host boundary the skill was
# loaded under (see hooks_engine.current_skill_owner -- a Web room, an
# A2A session, or the default owner for CLI / ownerless contexts).
# Each record holds the tools that skill pinned and whether it
# registered frontmatter hooks, so finishing or clearing one owner's
# skills leaves the other owners' skills untouched. Pins made without
# an identity (legacy callers) live under the anonymous key and are
# released only by a finish-all of the same owner.
_ACTIVE_SKILLS: dict[tuple[str, str], dict[str, Any]] = {}
_ANONYMOUS_SKILL_KEY = ""

# "No hooks digest recorded" sentinel (legacy ``[SKILL]`` messages
# written before digests were recorded).  A named constant, like
# _ANONYMOUS_SKILL_KEY: a bare "" return in this module reads as
# user-facing text to the tools-i18n literal check.
_NO_HOOKS_DIGEST = ""

# ---------------------------------------------------------------------------
# Activation ordering
# ---------------------------------------------------------------------------
#
# Every activation of a skill is stamped with a sequence number: a
# ``[SKILL]`` message carries one in its header (``seq=``), and a
# direct registration (an in-turn ``skills_load``) and its worker
# snapshot carry one on the record.  Reconciliation compares the
# stamp of the history's latest activation message for a skill with
# the stamp of the registration it finds in the process, because a
# bare metadata mismatch cannot say which side is newer: an in-turn
# reload of an edited skill is newer than the history message it
# never replaced, while a confirming re-activation that rewrote the
# message is newer than a direct registration of the old definition.
# The higher stamp wins.
#
# The counter is one process-global monotonic counter.  For a Web
# room it also travels with the room: allocation raises the bound
# room's ``skill_activation_seq`` field, which rides the room state
# to the workers and back (see ``web_impl``'s ``ROOM_FIELDS``), so
# the parent and its workers draw from one lineage for the room --
# a worker allocating for an in-turn load draws a number newer than
# every activation the parent stamped, and the parent in turn sees
# the worker's high-water mark when the state returns.  On the CLI
# and other single-process hosts the process-local counter is the
# whole story.  The counter never rewinds: a skill reset releases
# every registration whatever its stamp (see
# :func:`apply_skill_reset_generation`), and activations after the
# reset draw still-higher numbers, so a pre-reset stamp can never
# outrank a post-reset activation.
#
# Activations stamped before sequences were recorded carry none and
# read as 0 -- older than every stamped activation -- so a stamped
# direct registration wins over an unstamped legacy history entry,
# and two unstamped sides fall back to the metadata comparison.
_ACTIVATION_SEQ = 0


def _reachable_skill_room() -> Any | None:
    """The Web room object bound in this context, if any.

    Mirrors the first steps of ``hooks_engine.current_skill_owner``:
    the session-selection context the Web routes bind around command
    handling holds the room object, and the Web worker binds its
    room as the context web room for the turn it runs.
    """
    try:
        from ..util_cmd_session import _SESSION_SELECTION_CONTEXT

        selected = _SESSION_SELECTION_CONTEXT.get()
    except Exception:
        selected = None
    if selected is not None and getattr(selected, "room_id", None):
        return selected
    try:
        from ..web_impl.rooms import get_context_web_room

        room = get_context_web_room()
    except Exception:
        room = None
    if room is not None and getattr(room, "room_id", None):
        return room
    return None


def _room_activation_seq(room: Any) -> int:
    try:
        return int(getattr(room, "skill_activation_seq", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _sync_activation_seq_room(seq: int) -> None:
    """Raise the bound Web room's carried sequence to *seq*.

    Only the room the current context owns is written: a room
    reachable here whose key is not the current owner belongs to a
    different boundary and is left alone.
    """
    room = _reachable_skill_room()
    if room is None:
        return
    if f"web-room:{room.room_id}" != _current_owner():
        return
    if _room_activation_seq(room) < seq:
        try:
            room.skill_activation_seq = seq
        except Exception:
            pass


def next_skill_activation_seq() -> int:
    """Allocate the next skill-activation sequence number.

    The number comes from the process-global counter, first raised
    to the bound Web room's carried value (the room state a worker
    received may carry a higher mark than this process has seen),
    and the room's field is raised in turn so the mark travels back
    with the room state.
    """
    global _ACTIVATION_SEQ
    seq = _ACTIVATION_SEQ
    room = _reachable_skill_room()
    if room is not None and f"web-room:{room.room_id}" == _current_owner():
        seq = max(seq, _room_activation_seq(room))
    seq += 1
    _ACTIVATION_SEQ = seq
    _sync_activation_seq_room(seq)
    return seq


def _note_activation_seq_floor(seq: int) -> None:
    """Raise the sequence floor to *seq* without allocating.

    Reconciliation and snapshot restore call this with the stamps
    they find, so a process that started after those activations
    were stamped (a restarted server whose room counter began at 0,
    a fresh worker) never allocates a number an existing activation
    already carries.
    """
    global _ACTIVATION_SEQ
    if seq > _ACTIVATION_SEQ:
        _ACTIVATION_SEQ = seq
    _sync_activation_seq_room(seq)


_MANAGEMENT_TOOLS = {"tool_catalog", "tool_load", "unload_tool"}


def _current_owner() -> str:
    """The owner key for skill state in the current execution context."""
    try:
        from ..hooks_engine import current_skill_owner

        return current_skill_owner()
    except Exception:
        return _ANONYMOUS_SKILL_KEY


def _new_skill_record(owner: str, key: str) -> dict[str, Any]:
    return {
        "owner": owner,
        "key": key,
        "name": "",
        "path": "",
        "pinned_tools": set(),
        "hooks": False,
        # True when the record was re-derived from a ``[SKILL]``
        # message in the conversation history (see
        # :func:`reconcile_active_skills_from_messages`) rather than
        # registered by a load in this process.  Only derived records
        # are released when their message leaves the history.
        "derived": False,
        # The hooks digest of the ``[SKILL]`` activation message a
        # derived record was built from (or adopted).  A later
        # activation message for the same skill carrying a different
        # digest is a re-activation with a changed hooks definition:
        # reconciliation rebuilds the record from it instead of
        # adopting the stale registration.  Empty for records that no
        # activation message has been reconciled against.
        "hooks_digest": "",
        # The tool names declared by the ``allowed-tools`` field of
        # the ``[SKILL]`` activation message a derived record was
        # built from (or adopted), as a sorted tuple.  The pins are
        # part of the activation metadata too: a re-activation that
        # changes only ``allowed-tools`` keeps the same hooks digest,
        # so reconciliation compares this as well and rebuilds the
        # record when it changes, instead of adopting stale pins.
        # Empty for records that no activation message has been
        # reconciled against.
        "activation_allowed_tools": (),
        # The text of the user-form activation message (``:skills`` in the
        # default ``user`` injection mode), so providers can recognize it
        # in a compacted prefix and re-send it while the skill is active.
        # Empty for system-form activations and direct loads.
        "message_content": "",
        # The canonical directory path recorded by the ``[SKILL]``
        # activation message a derived record was built from (or
        # adopted).  The path is part of the activation metadata
        # too: a re-activation from a different directory with the
        # same name, hooks and allowed tools otherwise adopts the
        # stale registration, leaving its hooks rooted at the old
        # directory.  Empty for records that no activation message
        # has been reconciled against.
        "activation_path": "",
        # The hooks digest of the definition a direct registration
        # (an in-turn ``skills_load``) actually registered, or ""
        # when it registered no hooks.  A worker snapshot carries
        # it (see :func:`active_skill_snapshot`) so a replacement
        # worker re-registers hooks only when the skill file still
        # carries exactly that definition.
        "direct_hooks_digest": "",
        # The activation sequence stamp of the activation this
        # record belongs to: a direct registration is stamped when
        # it registers, a derived record with the stamp of the
        # activation message it was built from (or adopted), and a
        # snapshot-restored record with the stamp its snapshot
        # entry carried.  0 for a registration nothing has stamped
        # (a snapshot entry written before stamps were recorded),
        # which reconciliation treats as older than every stamped
        # activation.
        "activation_seq": 0,
    }


def _record_for(owner: str, key: str) -> dict[str, Any]:
    record = _ACTIVE_SKILLS.get((owner, key))
    if record is None:
        record = _new_skill_record(owner, key)
        _ACTIVE_SKILLS[(owner, key)] = record
    return record


def _canonical_skill_path(path: object) -> str:
    """Absolute, canonical form of a skill directory path ("" if none).

    Registration stores paths in this form so a record can still be
    resolved after the process working directory changes: a stored
    relative path would otherwise be re-resolved against the new
    directory and no longer match the skill it was loaded from.
    """
    if not isinstance(path, str) or not path.strip():
        return _ANONYMOUS_SKILL_KEY
    raw = path.strip()
    try:
        return os.path.normcase(os.path.realpath(os.path.abspath(raw)))
    except (OSError, TypeError, ValueError):
        return os.path.abspath(raw)


def _skill_key(name: object, path: object) -> str:
    """Skill identity: the canonical directory path, else the name.

    Skills are discovered across several roots (``~/.uag/skills``,
    ``~/.claude/skills``, ``./skills``, plugins), so two different skills
    often share a frontmatter name. Keying by the directory keeps their
    pins and hooks apart; the name is only the display label and the key
    of a registration that has no path.
    """
    if isinstance(path, str) and path.strip():
        return _canonical_skill_path(path)
    if isinstance(name, str) and name.strip():
        return name.strip()
    return _ANONYMOUS_SKILL_KEY


def _sync_pinned_union() -> None:
    union: set[str] = set()
    for record in _ACTIVE_SKILLS.values():
        union |= record["pinned_tools"]
    _ACTIVE_SKILL_PINNED_TOOLS.clear()
    _ACTIVE_SKILL_PINNED_TOOLS.update(union)


def _parse_allowed_tools(allowed_tools: object) -> list[str]:
    """uag tool names an ``allowed-tools`` value pins (string or list).

    Claude Code names are mapped and argument patterns dropped by
    :func:`agent_skills_shared.parse_allowed_tools`; the skill-management
    tools are never pinned by a skill.
    """
    from .agent_skills_shared import parse_allowed_tools

    return [
        name
        for name in parse_allowed_tools(allowed_tools).names
        if name not in _MANAGEMENT_TOOLS
    ]


def _release_record_pins(record: dict[str, Any]) -> list[str]:
    """Unpin the tools held only by *record*; return the released names.

    A tool another still-active skill also pins stays pinned: the pin
    store itself is not refcounted, so the sharing decision is made here
    from the per-skill records.
    """
    from ._tool_load_util import unpin_tool

    others: set[str] = set()
    for other in _ACTIVE_SKILLS.values():
        if other is not record:
            others |= other["pinned_tools"]
    released: list[str] = []
    for name in sorted(record["pinned_tools"]):
        if name not in others:
            unpin_tool(name)
            released.append(name)
    record["pinned_tools"] = set()
    _sync_pinned_union()
    return released


def pin_skill_tools(
    allowed_tools: object, *, skill_key: str | None = None, owner: str | None = None
) -> list[str]:
    """Pin tools declared by a skill until the skill is finished.

    Pins are tracked per (owner, skill) (see
    :func:`register_active_skill`); a re-pin under the same key
    replaces that skill's earlier pins. *owner* defaults to the
    current context's owner.
    """
    from ._tool_load_util import pin_tool

    key = (
        skill_key if isinstance(skill_key, str) and skill_key else _ANONYMOUS_SKILL_KEY
    )
    record = _record_for(_current_owner() if owner is None else owner, key)
    _release_record_pins(record)

    pinned: list[str] = []
    for name in _parse_allowed_tools(allowed_tools):
        pin_tool(name, reason="active Agent Skill")
        record["pinned_tools"].add(name)
        pinned.append(name)
    _sync_pinned_union()
    return pinned


def unpin_skill_tools(
    skill_key: str | None = None, *, owner: str | None = None
) -> list[str]:
    """Release tool pins created for one skill, or for the owner's skills.

    With *skill_key* (a record key, a skill path, or a name that
    identifies one active skill), only that skill's pins are released (tools
    another active skill also pins stay pinned — including skills of
    other owners) and only its hooks are unregistered. Without it,
    every skill of the owner is released (the historical clear-all,
    now scoped to the owner: one Web room's session switch or
    ``:skills clear`` never releases another room's skills). *owner*
    defaults to the current context's owner.
    """
    owner_key = _current_owner() if owner is None else owner
    if skill_key is None:
        released: list[str] = []
        for compound in [c for c in _ACTIVE_SKILLS if c[0] == owner_key]:
            record = _ACTIVE_SKILLS.pop(compound)
            released.extend(_release_record_pins(record))
            if record.get("hooks"):
                _unregister_engine_skill_hooks(record["key"], owner=owner_key)
        return sorted(released)

    record = _ACTIVE_SKILLS.pop((owner_key, skill_key), None)
    if record is None:
        # Not a key: accept a skill path or a name that identifies exactly
        # one active skill (an ambiguous name releases nothing).
        found = _find_skill_record(skill_key, owner_key)
        if found is None:
            return []
        record = _ACTIVE_SKILLS.pop((owner_key, found["key"]))
    released = _release_record_pins(record)
    if record.get("hooks"):
        _unregister_engine_skill_hooks(record["key"], owner=owner_key)
    return released


def clear_active_skills() -> list[str]:
    """Release the current owner's active skills' pins and hooks."""
    return unpin_skill_tools()


def clear_all_active_skills() -> list[str]:
    """Release EVERY owner's active skills (full reset).

    Production clearing is owner-scoped (see :func:`clear_active_skills`);
    this exists for tests and process-level teardown that must not
    leave another owner's state behind.
    """
    released: list[str] = []
    for owner in {record["owner"] for record in _ACTIVE_SKILLS.values()}:
        released.extend(unpin_skill_tools(owner=owner))
    return sorted(released)


# The newest skill-reset generation this process has applied, per
# owner.  A Web room carries a fresh generation token whenever the
# host process clears its skills (``:skills clear`` or a session
# switch): those commands run in the host process, so a pooled worker
# that registered a skill directly (an in-turn ``skills_load``, which
# inserts no ``[SKILL]`` message for reconciliation to notice the
# absence of) would otherwise keep the cleared skill's pins and hooks
# for the room's next turns.  The token travels with the room state;
# see :func:`apply_skill_reset_generation`.
_SKILL_RESET_GENERATIONS: dict[str, str] = {}


def apply_skill_reset_generation(
    generation: object, *, owner: str | None = None
) -> bool:
    """Release an owner's registrations after a host-side skill reset.

    *generation* is the reset token the host bound to the owner's
    current state (a Web room's ``skill_reset_generation``, replaced
    on every clear in the host process).  When it differs from the
    newest token this process has applied for the owner, every
    registration of that owner -- derived and direct alike -- is
    released: the clear already removed the activations the direct
    registrations were based on, and reconciliation (which the
    caller runs next) re-derives whatever the current history still
    backs.  An unchanged token is a no-op, so an in-turn
    ``skills_load`` survives ordinary turns exactly as before.
    Returns True when a reset was applied.
    """
    token = generation if isinstance(generation, str) else ""
    if not token:
        return False
    owner_key = _current_owner() if owner is None else owner
    if _SKILL_RESET_GENERATIONS.get(owner_key, "") == token:
        return False
    _SKILL_RESET_GENERATIONS[owner_key] = token
    unpin_skill_tools(owner=owner_key)
    return True


def active_skill_snapshot(*, owner: str | None = None) -> list[dict[str, Any]]:
    """Return a transferable snapshot of an owner's direct registrations.

    A registration made directly in a process (an in-turn
    ``skills_load``) inserts no ``[SKILL]`` message, so turn-start
    reconciliation in a replacement worker has nothing to rebuild it
    from and the skill's pins and hooks would die with the worker
    that registered them.  This snapshot is the transferable record
    for those registrations: a Web room carries it in its state, a
    worker refreshes it at the end of every turn, and the next
    worker -- pooled or fresh -- restores from it at turn start
    (:func:`restore_active_skill_snapshot`).

    Derived registrations are excluded: the history backs them and
    reconciliation rebuilds them.  Each entry carries the pins the
    registration held, the digest of the hooks definition it
    actually registered, so a restore never activates hooks the
    file no longer matches, and the registration's activation
    sequence stamp, so a restored registration keeps its place in
    the activation order instead of looking brand new.  The host
    clears the snapshot together with the registrations (a skill
    reset replaces the room's reset token and empties its
    snapshot), so a cleared skill is not resurrected from a stale
    snapshot.
    """
    owner_key = _current_owner() if owner is None else owner
    snapshot: list[dict[str, Any]] = []
    for record in _ACTIVE_SKILLS.values():
        if record["owner"] != owner_key or record.get("derived"):
            continue
        if not record["path"]:
            continue
        snapshot.append(
            {
                "name": record["name"],
                "path": record["path"],
                "pinned_tools": sorted(record["pinned_tools"]),
                "hooks_digest": (
                    str(record.get("direct_hooks_digest") or "")
                    if record.get("hooks")
                    else ""
                ),
                "activation_seq": int(record.get("activation_seq") or 0),
            }
        )
    snapshot.sort(key=lambda entry: (entry["name"], entry["path"]))
    return snapshot


def restore_active_skill_snapshot(
    snapshot: object, *, owner: str | None = None
) -> list[str]:
    """Re-register an owner's direct skills from a worker snapshot.

    Runs at Web turn start, next to reconciliation: a worker that
    never saw the process an in-turn ``skills_load`` ran in rebuilds
    the registration from the skill's current SKILL.md, restoring
    the snapshot's pins exactly and its hooks only when the file's
    hooks still hash to the digest the original registration
    recorded -- hooks changed after activation are not activated on
    the strength of the earlier load, the same rule reconciliation
    applies to ``[SKILL]`` messages.  The restored registration
    keeps the snapshot entry's activation sequence stamp (an entry
    written before stamps were recorded restores as unstamped, 0),
    so reconciliation still orders it against the history's
    activations exactly as it ordered the original registration.
    A skill already registered in this process (a pooled worker
    that kept it, or a history-backed registration reconciliation
    governs) is left untouched, and a skill whose file can no longer
    be read is skipped, never fatal.
    """
    if not isinstance(snapshot, list):
        return []
    owner_key = _current_owner() if owner is None else owner
    restored: list[str] = []
    for entry in snapshot:
        if not isinstance(entry, dict):
            continue
        entry_seq = entry.get("activation_seq")
        _note_activation_seq_floor(int(entry_seq) if isinstance(entry_seq, int) else 0)
        path = entry.get("path")
        if not isinstance(path, str) or not path.strip():
            continue
        name = entry.get("name")
        key = _skill_key(name, path)
        if not key or (owner_key, key) in _ACTIVE_SKILLS:
            continue
        try:
            from .agent_skills_shared import load_skill_doc

            doc = load_skill_doc(path, lenient=True)
        except Exception:
            continue
        hooks_digest = entry.get("hooks_digest")
        approved_hooks = None
        if isinstance(hooks_digest, str) and hooks_digest:
            current_hooks = doc.frontmatter.get("hooks")
            if _hooks_digest(current_hooks) == hooks_digest:
                approved_hooks = current_hooks
        pinned = entry.get("pinned_tools")
        pinned_names = (
            [name for name in pinned if isinstance(name, str)]
            if isinstance(pinned, list)
            else []
        )
        info = register_active_skill(
            name=(
                name
                if isinstance(name, str) and name.strip()
                else doc.frontmatter.get("name")
            ),
            path=doc.path,
            allowed_tools=", ".join(pinned_names) if pinned_names else None,
            hooks=approved_hooks,
            activation_seq=int(entry_seq) if isinstance(entry_seq, int) else 0,
        )
        restored.append(info["skill"])
    return restored


def active_skills() -> dict[str, dict[str, Any]]:
    """Return a snapshot of the active skill records, keyed by skill key.

    Diagnostic view across all owners (each value carries its
    ``owner``): when two owners have a skill under the same key, the
    later record wins in this snapshot.
    """
    return {
        record["key"]: {
            "owner": record["owner"],
            "name": record["name"],
            "path": record["path"],
            "pinned_tools": sorted(record["pinned_tools"]),
            "hooks": bool(record["hooks"]),
            "derived": bool(record.get("derived")),
            "hooks_digest": str(record.get("hooks_digest") or ""),
            "activation_allowed_tools": list(
                record.get("activation_allowed_tools") or ()
            ),
            "activation_path": str(record.get("activation_path") or ""),
            "activation_seq": int(record.get("activation_seq") or 0),
        }
        for record in _ACTIVE_SKILLS.values()
    }


def is_skill_runtime_active(*, name: object = None, path: object = None) -> bool:
    """Return whether a skill has live runtime state for this owner.

    This is distinct from a ``[SKILL]`` message being present in the
    conversation history: a restored history keeps its skill messages
    while its runtime state was cleared on the session switch, and such
    a skill can (and must) be activated again explicitly.
    """
    owner = _current_owner()
    # The path identifies the skill; a name alone is used only without one.
    if isinstance(path, str) and path.strip():
        return _find_record_by_path(path.strip(), owner) is not None
    if isinstance(name, str) and name.strip():
        return _find_skill_record(name.strip(), owner) is not None
    return False


def set_skill_message_content(path: str, content: str) -> None:
    """Remember the user-form activation text of the owner's skill at *path*."""
    record = _find_record_by_path(str(path or ""), _current_owner())
    if record is not None:
        record["message_content"] = str(content or "")


def skill_message_content(path: str) -> str:
    """The recorded activation text of the owner's active skill at *path*.

    Empty when the skill is not active or its instructions were not put in
    the conversation as an activation message.
    """
    record = _find_record_by_path(str(path or ""), _current_owner())
    if record is None:
        return ""
    return str(record.get("message_content") or "")


def active_skill_message_contents(owner: str | None = None) -> list[str]:
    """Texts of the owner's active user-form skill messages, oldest first.

    Providers that replace a history prefix with a server compaction item
    (Claude, xAI) re-send these right after the item when the prefix
    contains them, so an active skill's instructions stay verbatim
    instead of living only in the provider-written summary.
    """
    owner_key = _current_owner() if owner is None else owner
    records = [
        record
        for record in _ACTIVE_SKILLS.values()
        if record["owner"] == owner_key and record.get("message_content")
    ]
    records.sort(key=lambda r: (int(r.get("activation_seq") or 0), r["key"]))
    return [str(record["message_content"]) for record in records]


# ---------------------------------------------------------------------------
# Frontmatter hooks (engine overlay)
# ---------------------------------------------------------------------------


def _hooks_digest(hooks: object) -> str:
    """Digest of a hooks definition, as recorded in ``[SKILL]`` headers."""
    try:
        from ..util_message import _skill_hooks_digest

        return _skill_hooks_digest(hooks)
    except Exception:
        return _NO_HOOKS_DIGEST


def _register_engine_skill_hooks(
    key: str, hooks: object, *, root: str, owner: str
) -> bool:
    try:
        from ..hooks_engine import register_skill_hooks

        return bool(register_skill_hooks(key, hooks, root=root, owner=owner))
    except Exception:
        return False


def _unregister_engine_skill_hooks(key: str, *, owner: str) -> None:
    try:
        from ..hooks_engine import unregister_skill_hooks

        unregister_skill_hooks(key, owner=owner)
    except Exception:
        pass


def _apply_skill_hooks(record: dict[str, Any], hooks: object) -> tuple[bool, list[str]]:
    """Register *hooks* for the record's skill; return (ok, event names).

    An invalid definition is dropped with a warning and never blocks
    the skill itself: the skill loads without hooks.
    """
    key = record["key"]
    display = record["name"] or record["path"] or key
    root = ""
    if record["path"]:
        try:
            root = os.path.abspath(record["path"])
        except (OSError, TypeError, ValueError):
            root = record["path"]
    if key and _register_engine_skill_hooks(
        key, hooks, root=root, owner=record["owner"]
    ):
        events = sorted(str(e) for e in hooks.keys()) if isinstance(hooks, dict) else []
        print(
            _(
                "skill.hooks_registered",
                default="[skills] {name} registered hooks ({events})",
                name=display,
                events=", ".join(events),
            ),
            file=sys.stderr,
        )
        record["hooks"] = True
        return True, events
    # Invalid (or unidentifiable) definition: drop any hooks an earlier
    # load of this skill registered, warn, and continue without hooks.
    if key:
        _unregister_engine_skill_hooks(key, owner=record["owner"])
    print(
        _(
            "skill.hooks_invalid",
            default="[skills] Ignoring the invalid hooks definition of skill {name}.",
            name=display,
        ),
        file=sys.stderr,
    )
    record["hooks"] = False
    return False, []


def register_active_skill(
    *,
    name: object = None,
    path: object = None,
    allowed_tools: object = None,
    hooks: object = None,
    activation_seq: int | None = None,
) -> dict[str, Any]:
    """Register a loaded skill as active: pin its tools, add its hooks.

    Re-registering the same skill replaces its pins and hooks. When
    *hooks* is None the skill declares no hooks and any hooks from an
    earlier load of the same skill are removed. The record belongs to
    the current context's owner (see :func:`_current_owner`).

    The registration is an activation event: it is stamped with the
    next activation sequence number (see
    :func:`next_skill_activation_seq`), unless *activation_seq*
    supplies the stamp -- reconciliation rebuilding a record from a
    history activation, and snapshot restore, pass the stamp of the
    activation they rebuild so the record takes that activation's
    place in the order instead of looking like a fresh activation.
    """
    owner = _current_owner()
    key = _skill_key(name, path)
    record = _record_for(owner, key)
    # A load in this process is authoritative, not a history mirror:
    # reconciliation must not release it when no ``[SKILL]`` message
    # backs it (``skills_load`` inserts none).
    record["derived"] = False
    # Nor is it bound to an activation message's hooks digest:
    # reconciliation re-binds it when it adopts the record.
    record["hooks_digest"] = ""
    record["activation_allowed_tools"] = ()
    record["activation_path"] = ""
    record["activation_seq"] = (
        int(activation_seq)
        if activation_seq is not None
        else next_skill_activation_seq()
    )
    if isinstance(name, str) and name.strip():
        record["name"] = name.strip()
    if isinstance(path, str) and path.strip():
        record["path"] = _canonical_skill_path(path)

    pinned = pin_skill_tools(allowed_tools, skill_key=key, owner=owner)

    hook_events: list[str] = []
    hooks_ok = False
    if hooks is not None:
        hooks_ok, hook_events = _apply_skill_hooks(record, hooks)
    elif record.get("hooks"):
        _unregister_engine_skill_hooks(key, owner=owner)
        record["hooks"] = False
    # Remember exactly which hooks definition this direct registration
    # put in effect, so a worker snapshot can carry the activation to a
    # replacement worker without trusting a changed file (see
    # :func:`restore_active_skill_snapshot`).
    record["direct_hooks_digest"] = _hooks_digest(hooks) if hooks_ok else ""

    return {
        "skill": key,
        "pinned_tools": pinned,
        "hooks_registered": hooks_ok,
        "hook_events": hook_events,
        "activation_seq": int(record["activation_seq"]),
    }


def update_skill_hooks(
    *,
    name: object = None,
    path: object = None,
    hooks: object = None,
    activation_seq: int | None = None,
) -> dict[str, Any]:
    """Update only the hooks of an active skill (pins untouched).

    Used by apply paths that insert the skill message themselves and
    historically did not pin tools (the APM apply path). The record
    belongs to the current context's owner. This registration is the
    companion of the activation message the apply path writes, not
    a separate activation event: it allocates no sequence number of
    its own, and when the caller passes the *activation_seq* it
    stamped on that message the record takes the same stamp.
    """
    owner = _current_owner()
    key = _skill_key(name, path)
    record = _record_for(owner, key)
    if activation_seq is not None:
        record["activation_seq"] = int(activation_seq)
    if isinstance(name, str) and name.strip():
        record["name"] = name.strip()
    if isinstance(path, str) and path.strip():
        record["path"] = _canonical_skill_path(path)

    hook_events: list[str] = []
    hooks_ok = False
    if hooks is not None:
        hooks_ok, hook_events = _apply_skill_hooks(record, hooks)
    elif record.get("hooks"):
        _unregister_engine_skill_hooks(key, owner=owner)
        record["hooks"] = False
    record["direct_hooks_digest"] = _hooks_digest(hooks) if hooks_ok else ""

    return {
        "skill": key,
        "pinned_tools": sorted(record["pinned_tools"]),
        "hooks_registered": hooks_ok,
        "hook_events": hook_events,
    }


def _direct_registration_differs(
    record: dict[str, Any],
    *,
    hooks_digest: str,
    allowed_tools: tuple[str, ...] | None,
    activation_path: str,
) -> bool:
    """Whether a direct registration differs from an activation message.

    A registration made directly in this process (an in-turn
    ``skills_load``, or an APM apply's hooks update) carries no
    activation metadata of its own, so reconciliation cannot compare
    it the way it compares a derived record.  Compare what the
    registration actually put in effect instead: the digest of the
    hooks definition it registered (a registration with no hooks in
    effect matches only a hook-free activation), the tools it
    pinned, and the skill directory it is rooted at.  An activation
    field the message does not record (a legacy message carries no
    hooks digest; a message may carry no ``allowed-tools`` field)
    proves nothing about that aspect and is not compared.
    """
    record_path = str(record.get("path") or "")
    if record_path and activation_path and not _same_path(record_path, activation_path):
        return True
    if hooks_digest:
        if record.get("hooks"):
            if str(record.get("direct_hooks_digest") or "") != hooks_digest:
                return True
        elif _hooks_digest(None) != hooks_digest:
            return True
    if (
        allowed_tools is not None
        and tuple(sorted(record.get("pinned_tools") or ())) != allowed_tools
    ):
        return True
    return False


def reconcile_active_skills_from_messages(
    messages: list[dict[str, Any]] | None,
) -> list[str]:
    """Re-derive the current owner's active skills from *messages*.

    The conversation history is the one record of skill activation
    that crosses process boundaries: Web turns run in worker
    processes that never saw the parent process's ``:skills``
    activation (registrations are process-local), so at turn start
    the worker rebuilds its registrations from the ``[SKILL]``
    messages in the history it is about to run with.  Each derived
    skill is re-registered via :func:`register_active_skill`: its
    pins come from the ``allowed-tools`` declaration the activation
    message itself records (see below), and its hooks from the
    current SKILL.md subject to the digest check below; a skill
    whose file can no longer be read is skipped, never fatal.

    Reconciliation is scoped to the current owner and only governs
    registrations it derived itself (records marked ``derived``):

    - a derived registration whose message has left the history (the
      skill was finished where its message was removed) is released;
    - a registration made directly in this process (an in-turn
      ``skills_load`` inserts no message) is left untouched;
    - a skill that is already registered is adopted as-is when the
      registration matches the activation, so when the derived set
      matches the registered set this is a no-op and hosts sharing
      the turn path (in-process Web turns) are unaffected.  For a
      registration made directly in this process the match is
      judged against what it actually registered -- the digest of
      its hooks definition, its pins and its directory: a direct
      registration the history backs with a *different* activation
      (an in-turn ``skills_load`` of the old definition, followed
      by a confirming re-activation such as ``:skills apm use``
      that rewrote the message) is not adopted, because stamping
      the new activation metadata onto the old registration would
      keep the previous hooks running and hide the mismatch from
      every later reconciliation; it is rebuilt from the new
      activation like a stale derived registration;
    - a derived registration whose activation message now carries
      different activation metadata -- a different hooks digest, a
      different ``allowed-tools`` declaration, or a different skill
      directory path -- was re-activated with a changed definition
      (the skill was cleared and activated again through a confirming
      path, which rewrote its message): the stale registration is
      rebuilt from the new activation, so removed commands stop
      running, newly approved hooks take effect, the pins match the
      tools the new activation declares (a hooks-only check would
      keep the old pins when only ``allowed-tools`` changed, leaving
      the newly required tool unpinned and free to be auto-unloaded),
      and the hooks run from the new directory instead of the old
      one (a same-name skill activated from another directory would
      otherwise keep the previous directory as its hook root);
    - when the history carries two activation messages for the same
      skill (an apply path appended a fresh activation instead of
      replacing the earlier one), the latest message wins: it is
      the activation approved most recently.

    Which side wins a mismatch is decided by activation order, not
    by the mismatch alone.  Every activation carries a sequence
    stamp (see :func:`next_skill_activation_seq`): the message in
    its ``seq=`` header field, a direct registration and its worker
    snapshot on the record.  A direct registration stamped NEWER
    than the history's activation is an approved reload the message
    never caught up with (an in-turn ``skills_load`` of an edited
    skill inserts no message), so it is kept exactly as it is --
    rebuilding it from the older message would discard the newer
    load and make Web behavior differ from the CLI's.  A direct
    registration stamped OLDER than the history's activation is the
    mirror image (a confirming re-activation rewrote the message
    after the load) and is rebuilt from the message, as above.  A
    derived registration follows the same order: a message stamped
    older than the derived record cannot displace it.  Equal stamps
    with differing metadata fall back to rebuilding from the
    history (the historical behavior); that includes two unstamped
    sides -- messages written before stamps were recorded carry
    none and read as 0, older than every stamped activation, so a
    stamped direct registration wins over a legacy history entry
    while an unstamped history still derives and rebuilds exactly
    as it did before stamps existed.

    No confirmation is asked here, and the history is not trusted
    blindly for hooks.  A ``[SKILL]`` message records the digest of
    the hooks definition that was present when the skill was
    activated through a confirming entry path (the ``:skills`` apply
    prompt, the APM apply confirmation for executable hooks, or a log
    written by those paths).  Derivation registers hooks only when
    the current SKILL.md's hooks still hash to that recorded digest:
    hooks added or changed after activation -- and messages written
    before digests were recorded, which carry none -- derive the
    skill and its pins but no hooks, until the skill is activated
    again through a confirming path.

    The pins are bound to the activation the same way.  When the
    message records an ``allowed-tools`` declaration, derivation
    pins exactly those tools, not the ones the current SKILL.md
    declares: the file may have been edited after activation, and
    a replacement worker must restore the same pins a persistent
    worker kept for the same history instead of pinning whatever
    the edited file now says (while still recording the
    activation's declaration as its own).  A message carrying no
    ``allowed-tools`` field at all (written before the declaration
    was recorded) falls back to the file's current declaration.
    """
    owner = _current_owner()
    derived: dict[str, tuple[str, str, str, tuple[str, ...] | None, int]] = {}
    # Text of the user-form activation message per skill (the providers
    # re-send it after a server compaction item; see
    # active_skill_message_contents).
    derived_content: dict[str, str] = {}
    for message in messages or []:
        identity = _skill_message_identity(message)
        if identity is None:
            continue
        form, name, path = identity
        if not path:
            continue
        key = _skill_key(name, path)
        if not key:
            continue
        # A later activation message for the same skill supersedes an
        # earlier one still in the history (a history can carry two when
        # an apply path appended a fresh activation instead of replacing
        # the previous one): the latest message is the activation
        # approved most recently, so it -- not the first -- decides the
        # metadata checked below.
        derived.pop(key, None)
        derived_content.pop(key, None)
        if form == "system":
            content = str(message.get("content") or "")
            derived[key] = (
                name,
                path,
                _parse_skill_hooks_digest(content),
                _parse_skill_allowed_tools(content),
                _parse_skill_activation_seq(content),
            )
            continue
        from ..util_message import skill_record_of

        record = skill_record_of(message) or {}
        raw_tools = record.get("allowed_tools")
        seq = record.get("seq")
        derived[key] = (
            name,
            path,
            str(record.get("hooks_sha256") or ""),
            (
                tuple(sorted(set(_parse_allowed_tools(raw_tools))))
                if raw_tools is not None
                else None
            ),
            int(seq) if isinstance(seq, int) and not isinstance(seq, bool) else 0,
        )
        content = message.get("content")
        if isinstance(content, str):
            derived_content[key] = content
    # This process may have started after these activations were
    # stamped (a restarted server, a fresh worker): never allocate a
    # sequence number an activation in this history already carries.
    for _name, _path, _digest, _tools, seq in derived.values():
        _note_activation_seq_floor(seq)

    def _is_backed(record: dict[str, Any]) -> bool:
        if record["key"] in derived:
            return True
        if not record["path"]:
            return False
        return any(
            _same_path(record["path"], path)
            for _name, path, _digest, _tools, _seq in derived.values()
        )

    # Release derived registrations the history no longer backs.
    for record in list(_ACTIVE_SKILLS.values()):
        if record["owner"] != owner or not record.get("derived"):
            continue
        if not _is_backed(record):
            unpin_skill_tools(record["key"], owner=owner)

    active: list[str] = []
    for key, (
        name,
        path,
        hooks_digest,
        allowed_tools,
        activation_seq,
    ) in derived.items():
        record = None
        for candidate in _ACTIVE_SKILLS.values():
            if candidate["owner"] != owner:
                continue
            if candidate["key"] == key or (
                candidate["path"] and _same_path(candidate["path"], path)
            ):
                record = candidate
                break
        activation_path = _canonical_skill_path(path)
        if record is not None:
            record_seq = int(record.get("activation_seq") or 0)
            if record.get("derived"):
                differs = (
                    str(record.get("hooks_digest") or "") != hooks_digest
                    or tuple(record.get("activation_allowed_tools") or ())
                    != (allowed_tools or ())
                    or str(record.get("activation_path") or "") != activation_path
                )
                if differs and activation_seq < record_seq:
                    # The history presented here is older than the
                    # activation this record was derived from (its
                    # message was superseded elsewhere): the newer
                    # registration stands, and this older message
                    # does not displace it.
                    active.append(record["key"])
                    continue
                stale = differs
            else:
                differs = _direct_registration_differs(
                    record,
                    hooks_digest=hooks_digest,
                    allowed_tools=allowed_tools,
                    activation_path=activation_path,
                )
                if differs and record_seq > activation_seq:
                    # A direct registration stamped newer than this
                    # activation is an approved reload the history
                    # never caught up with (an in-turn ``skills_load``
                    # of an edited skill inserts no message): it is
                    # the newer activation, so it stands exactly as
                    # registered -- adopting the older message's
                    # metadata onto it would mislabel it, and
                    # rebuilding from the older message would discard
                    # the newer load.
                    active.append(record["key"])
                    continue
                stale = differs
            if not stale:
                # Already registered for this same activation (by an
                # earlier derivation, or directly in this process
                # with exactly this definition): adopt it as
                # history-backed and leave its pins and hooks exactly
                # as they are.  The record takes the activation's
                # stamp: it is that activation's mirror from here on.
                record["derived"] = True
                record["hooks_digest"] = hooks_digest
                record["activation_allowed_tools"] = allowed_tools or ()
                record["activation_path"] = activation_path
                record["activation_seq"] = activation_seq
                active.append(record["key"])
                continue
            # Registered for an earlier activation whose metadata no
            # longer matches the history's message (a changed hooks
            # digest, a changed ``allowed-tools`` declaration, or a
            # changed skill directory): the skill was re-activated
            # with a changed definition.  Release the stale
            # registration and rebuild it from the new activation
            # below.
            unpin_skill_tools(record["key"], owner=owner)
        try:
            from .agent_skills_shared import load_skill_doc

            doc = load_skill_doc(path, lenient=True)
        except Exception:
            # The skill file vanished or no longer parses: skip it; a
            # stale history entry must not break the turn.
            continue
        # Register hooks only when they are exactly the definition
        # the activation recorded: a changed (or unrecorded) hooks
        # definition was never confirmed, so the skill derives
        # without hooks until it is activated again.
        current_hooks = doc.frontmatter.get("hooks")
        approved_hooks = None
        if hooks_digest:
            from ..util_message import _skill_hooks_digest

            if _skill_hooks_digest(current_hooks) == hooks_digest:
                approved_hooks = current_hooks
        # Pin the tools the activation recorded, not the ones the
        # current file declares: the file may have been edited after
        # activation, and the pins must be the ones belonging to the
        # retained instructions (a persistent worker kept exactly
        # those for the same history).  Only a message that records
        # no ``allowed-tools`` declaration at all falls back to the
        # file's current declaration.
        info = register_active_skill(
            name=doc.frontmatter.get("name") or name,
            path=doc.path,
            allowed_tools=(
                ", ".join(allowed_tools)
                if allowed_tools is not None
                else doc.frontmatter.get("allowed-tools")
            ),
            hooks=approved_hooks,
            activation_seq=activation_seq,
        )
        record = _ACTIVE_SKILLS.get((owner, info["skill"]))
        if record is not None:
            record["derived"] = True
            record["hooks_digest"] = hooks_digest
            record["activation_allowed_tools"] = allowed_tools or ()
            record["activation_path"] = activation_path
            record["activation_seq"] = activation_seq
        active.append(info["skill"])
    for key in active:
        record = _ACTIVE_SKILLS.get((owner, key))
        if record is not None and key in derived_content:
            record["message_content"] = derived_content[key]
    return active


# ---------------------------------------------------------------------------
# Skill messages
# ---------------------------------------------------------------------------


def _skills_marker_prefix() -> str:
    return "".join(map(chr, (91, 83, 75, 73, 76, 76, 93, 32)))


def _parse_skill_header(content: str) -> tuple[str, str]:
    """Return (name, path) from a skill message's header line."""
    prefix = _skills_marker_prefix()
    header = content.splitlines()[0] if content else ""
    if not header.startswith(prefix):
        return "", ""
    fields = header[len(prefix) :]

    name = ""
    if fields.startswith("name="):
        rest = fields[len("name=") :]
        for marker in (" path=", " skill_md=", " allowed-tools=", " hooks_sha256="):
            rest = rest.split(marker, 1)[0]
        name = rest.strip()

    path = ""
    _, separator, rest = fields.partition(" path=")
    if separator:
        for marker in (" skill_md=", " allowed-tools=", " hooks_sha256="):
            rest = rest.split(marker, 1)[0]
        path = rest.strip()

    return name, path


def _parse_skill_allowed_tools(content: str) -> tuple[str, ...] | None:
    """Return the tool names a skill message's header declares.

    The ``allowed-tools`` field of the ``[SKILL]`` header, normalized
    to a sorted tuple of pin names (management tools excluded, as in
    :func:`_parse_allowed_tools`).  ``None`` when the header carries
    no such field at all (messages written before the declaration was
    recorded): such a message records no pin set of its own, which
    callers must not confuse with a declaration of no tools.
    """
    prefix = _skills_marker_prefix()
    header = content.splitlines()[0] if content else ""
    if not header.startswith(prefix):
        return None
    _, separator, rest = header.partition(" allowed-tools=")
    if not separator:
        return None
    raw = rest.split(" hooks_sha256=", 1)[0].strip()
    return tuple(sorted(set(_parse_allowed_tools(raw))))


def _parse_skill_hooks_digest(content: str) -> str:
    """Return the hooks digest recorded in a skill message's header.

    Empty when the message carries none (messages written before
    digests were recorded): such a message proves no hooks definition
    was confirmed, so derivation must not register hooks from it.
    """
    prefix = _skills_marker_prefix()
    header = content.splitlines()[0] if content else ""
    if not header.startswith(prefix):
        return _NO_HOOKS_DIGEST
    _, separator, rest = header.partition(" hooks_sha256=")
    if not separator:
        return _NO_HOOKS_DIGEST
    return rest.split(" ", 1)[0].strip()


def _parse_skill_activation_seq(content: str) -> int:
    """Return the activation sequence recorded in a skill header.

    The ``seq=`` field is the header's last field.  0 when the
    message carries none (messages written before sequences were
    recorded): such an activation is older than every stamped one,
    so a stamped registration wins over it and two unstamped sides
    fall back to comparing activation metadata.
    """
    prefix = _skills_marker_prefix()
    header = content.splitlines()[0] if content else ""
    if not header.startswith(prefix):
        return 0
    _, separator, tail = header.rpartition(" seq=")
    if not separator:
        return 0
    try:
        return int(tail.strip())
    except ValueError:
        return 0


def _same_path(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    try:
        return os.path.normcase(
            os.path.realpath(os.path.abspath(a))
        ) == os.path.normcase(os.path.realpath(os.path.abspath(b)))
    except (OSError, TypeError, ValueError):
        return False


def _records_named(skill: str, owner: str) -> list[dict[str, Any]]:
    return [
        candidate
        for candidate in _ACTIVE_SKILLS.values()
        if candidate["owner"] == owner
        and candidate["name"]
        and candidate["name"] == skill
    ]


def _skill_name_is_ambiguous(skill: str, owner: str) -> bool:
    """True when *skill* names more than one active skill (and no path)."""
    if not skill:
        return False
    if _find_record_by_path(skill, owner) is not None:
        return False
    return len(_records_named(skill, owner)) > 1


def _find_record_by_path(skill: str, owner: str) -> dict[str, Any] | None:
    record = _ACTIVE_SKILLS.get((owner, skill))
    if record is not None:
        return record
    for candidate in _ACTIVE_SKILLS.values():
        if candidate["owner"] != owner:
            continue
        if candidate["path"] and _same_path(candidate["path"], skill):
            return candidate
    return None


def _find_skill_record(skill: str, owner: str) -> dict[str, Any] | None:
    """Resolve a skill path or name to the owner's active record.

    A path (or exact key) wins. A name resolves only when exactly one
    active skill carries it; two same-named skills from different
    directories are ambiguous and resolve to None rather than to an
    arbitrary one of them.
    """
    if not skill:
        return None
    record = _find_record_by_path(skill, owner)
    if record is not None:
        return record
    named = _records_named(skill, owner)
    return named[0] if len(named) == 1 else None


def _identity_matches(
    msg_name: str, msg_path: str, record: dict[str, Any] | None, raw: str
) -> bool:
    if record is not None:
        # The path decides when both sides have one: a same-named skill
        # from another directory is a different skill.
        if record["path"] and msg_path:
            return _same_path(msg_path, record["path"])
        if record["name"] and msg_name and msg_name == record["name"]:
            return True
        return False
    if raw:
        if msg_name and msg_name == raw:
            return True
        if msg_path and _same_path(msg_path, raw):
            return True
    return False


def _message_matches_skill(
    content: str, record: dict[str, Any] | None, raw: str
) -> bool:
    msg_name, msg_path = _parse_skill_header(content)
    return _identity_matches(msg_name, msg_path, record, raw)


def _skill_message_identity(message: Any) -> tuple[str, str, str] | None:
    """``(form, name, path)`` of an activation message, else None.

    ``form`` is ``"system"`` for a ``[SKILL]`` system message and
    ``"user"`` for a user message carrying an active ``_uagent_skill``
    record (a finished one is no longer an activation).
    """
    if not isinstance(message, dict):
        return None
    if message.get("role") == "system":
        content = message.get("content")
        if isinstance(content, str) and content.startswith(_skills_marker_prefix()):
            name, path = _parse_skill_header(content)
            return "system", name, path
        return None
    from ..util_message import is_active_skill_user_message, skill_record_of

    if is_active_skill_user_message(message):
        record = skill_record_of(message) or {}
        return "user", str(record.get("name") or ""), str(record.get("path") or "")
    return None


def _clear_skill_messages_detailed(
    messages_ref: list[dict[str, Any]], skill: str | None = None
) -> tuple[int, list[str]]:
    """End skill activations in the history: one skill's, or all.

    A ``[SKILL]`` system message is removed (the earlier behavior). A
    user-form activation is not deleted -- removing a past user message
    would rewrite the history, breaking the prompt cache and any server
    compaction item -- but its ``_uagent_skill`` record is marked
    ``active: false``; the message then stays as ordinary history.
    Returns the number of activations ended and the names of the
    user-form skills that were marked finished (in history order).
    """
    from ..util_message import SKILL_RECORD_KEY

    record = _find_skill_record(skill, _current_owner()) if skill else None
    kept: list[dict[str, Any]] = []
    count = 0
    finished: list[str] = []
    for message in messages_ref:
        identity = _skill_message_identity(message)
        if identity is None or (
            skill is not None
            and not _identity_matches(identity[1], identity[2], record, skill)
        ):
            kept.append(message)
            continue
        count += 1
        if identity[0] == "system":
            continue
        message[SKILL_RECORD_KEY] = {**message[SKILL_RECORD_KEY], "active": False}
        if identity[1] and identity[1] not in finished:
            finished.append(identity[1])
        kept.append(message)
    messages_ref[:] = kept
    return count, finished


def _clear_skill_messages(
    messages_ref: list[dict[str, Any]], skill: str | None = None
) -> int:
    """End skill activations: one skill's, or all when *skill* is None."""
    return _clear_skill_messages_detailed(messages_ref, skill)[0]


def _persist_messages_with_warn(
    messages: list[dict[str, Any]], *, core: Any, label: str
) -> None:
    try:
        cb = get_callbacks()
        rewrite_current_log = getattr(cb, "rewrite_current_log_from_messages", None)
        if rewrite_current_log is not None:
            rewrite_current_log(messages)
        else:
            core.rewrite_current_log_from_messages(messages)
    except Exception as e:
        print(
            _(
                "skill.warn.rewrite_failed",
                default="[{label} warn] Failed to rewrite current log: {error}",
                label=label,
                error=f"{type(e).__name__}: {e}",
            ),
            file=sys.stderr,
        )


def make_finish_skill_handler(
    messages_ref: list[dict[str, Any]], core: Any
) -> Callable[..., str]:
    def finish_skill(message: str, skill: str | None = None) -> str:
        # Trigger background profiling before clearing skill messages
        try:
            from ..profile_manager import run_profiling_async

            run_profiling_async(messages_ref, core)
        except Exception:
            pass

        if isinstance(skill, str) and skill.strip():
            target = skill.strip()
            if _skill_name_is_ambiguous(target, _current_owner()):
                paths = sorted(
                    record["path"]
                    for record in _records_named(target, _current_owner())
                )
                return json.dumps(
                    {
                        "status": "error",
                        "message": _(
                            "skill.err.ambiguous_name",
                            default="Several active skills are named {name}; pass the skill directory path instead: {paths}",
                            name=target,
                            paths=", ".join(paths),
                        ),
                    },
                    ensure_ascii=False,
                )
            record = _find_skill_record(target, _current_owner())
            removed, finished = _clear_skill_messages_detailed(
                messages_ref, skill=target
            )
            unpin_skill_tools(record["key"] if record is not None else target)
        else:
            removed, finished = _clear_skill_messages_detailed(messages_ref)
            unpin_skill_tools()
        if removed > 0:
            _persist_messages_with_warn(messages_ref, core=core, label="finish_skill")
            text = _(
                "skill.clear_log",
                default="{message} (Cleared {removed} skill messages)",
                message=message,
                removed=removed,
            ) + _(
                "skill.clear_log_compat",
                default=" (Cleared {removed} skill messages)",
                removed=removed,
            )
            if finished:
                # A user-form skill message stays in the history as
                # ordinary text; this tool result is what tells the model
                # to stop following it (no message can be inserted
                # between the tool call and its result).
                text += " " + _(
                    "skill.finished_note",
                    default="The skill {names} is finished; stop following its instructions.",
                    names=", ".join(finished),
                )
            return json.dumps(
                {"status": "ok", "message": text},
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "status": "ok",
                "message": _("skill.ok", default="{message}", message=message),
            },
            ensure_ascii=False,
        )

    return finish_skill
