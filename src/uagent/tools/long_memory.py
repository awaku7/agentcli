# tools/long_memory.py
"""Long-term memory utilities."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any

from ..env_utils import env_get

from .i18n_helper import make_tool_translator

_ = make_tool_translator(__file__)

JSONL_SCHEMA_VERSION = 2
_MIGRATION_MISSING_NOTE = "missing_note"
_MIGRATION_INVALID_JSON = "invalid_json"
_MIGRATION_NOT_OBJECT = "not_object"


class MemoryMigrationError(RuntimeError):
    """Raised when a JSONL migration cannot be completed without data loss."""

    def __init__(self, code: str, *, index: int):
        self.code = code
        self.index = index
        super().__init__(code)


def _get_base_log_dir() -> str:
    from uagent.utils.paths import get_log_dir

    return str(get_log_dir())


def _use_sqlite() -> bool:
    return (env_get("UAGENT_MEMORY_BACKEND") or "sqlite").strip().lower() == "sqlite"


def is_sqlite_backend() -> bool:
    """Return whether personal memory is configured to use SQLite."""
    return _use_sqlite()


def _sqlite_path() -> str:
    return env_get("UAGENT_MEMORY_DB") or os.path.join(
        _get_base_log_dir(), "memory.sqlite3"
    )


def get_memory_file_path() -> str:
    """Return the resolved path to the personal long-memory JSONL file."""
    base_log_dir = _get_base_log_dir()
    return env_get("UAGENT_MEMORY_FILE") or os.path.join(
        base_log_dir, "scheck_memory.jsonl"
    )


def get_max_memory_bytes() -> int:
    return 200_000


def _resolve_project(project: str = "") -> str:
    if project.strip():
        return project.strip()
    from ..runtime.memory_scope import resolve_memory_project

    return resolve_memory_project()


#: Upper bound for one memory note saved through the checked save path.
NOTE_MAX_CHARS = 1000


def looks_like_secret(text: str) -> bool:
    """Return True when a note clearly carries a credential value.

    The rule is the session store's redaction rule, shared through
    :func:`uagent.utils.secret_mask.contains_secret`: anything
    ``redact_sensitive`` would mask out of a conversation record is
    refused here, so a credential cannot reach long-term memory by
    being phrased in a way only one of the two checks recognizes.
    Ordinary notes that merely mention passwords or tokens, with no
    value attached, are not rejected.
    """
    from ..utils.secret_mask import contains_secret

    return contains_secret(text)


# Sentence punctuation ignored by _note_key: ideographic comma (U+3001),
# ideographic full stop (U+3002) and katakana middle dot (U+30FB).
# Written as escapes: utility modules keep non-ASCII out of code literals.
_SENTENCE_PUNCTUATION = frozenset("\u3001\u3002\u30fb")
_EDGE_PUNCTUATION = ".!?"


def note_key_for(text: str) -> str:
    """Public alias of :func:`_note_key` for cross-module comparisons."""
    return _note_key(text)


def _note_key(text: str) -> str:
    """Normalize a note for duplicate comparison.

    NFKC + casefold, with whitespace and sentence punctuation (、。・)
    ignored and sentence-final punctuation (. ! ?) ignored at the edges.
    Punctuation inside the text is kept, because it can carry meaning:
    "/tmp/a-b" and "/tmp/ab" are different notes, not duplicates.
    """
    normalized = unicodedata.normalize("NFKC", str(text or "")).casefold()
    key = "".join(
        char
        for char in normalized
        if not char.isspace() and char not in _SENTENCE_PUNCTUATION
    )
    return key.strip(_EDGE_PUNCTUATION)


MAX_ALIASES = 8


def _clean_aliases(note: str, aliases: Any) -> list[str]:
    """Normalize caller-supplied aliases for one note.

    Aliases are alternative phrasings the writer expects future
    conversations to use for the same fact; retrieval matches them in
    addition to the note itself. Empty entries, duplicates (under the
    same normalization as note dedup), the note itself, overlong
    entries and anything that looks like a credential are dropped, and
    the list is capped so a note stays cheap to match.
    """
    if aliases is None:
        return []
    if isinstance(aliases, str):
        candidates: list[Any] = [aliases]
    elif isinstance(aliases, (list, tuple)):
        candidates = list(aliases)
    else:
        return []
    note_key = _note_key(note)
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        text = str(item or "").strip()
        if not text or len(text) > NOTE_MAX_CHARS:
            continue
        if looks_like_secret(text):
            continue
        key = _note_key(text)
        if not key or key == note_key or key in seen:
            continue
        seen.add(key)
        cleaned.append(text)
        if len(cleaned) >= MAX_ALIASES:
            break
    return cleaned


def _is_active(record: dict[str, Any]) -> bool:
    status = str(record.get("status") or "active").strip().lower()
    return status in {"", "active"}


def _is_tombstoned(record: dict[str, Any]) -> bool:
    """Whether a record forms the forget boundary (deleted/superseded).

    Expired records are non-active too, but they are NOT tombstones:
    expiry is the memory quietly going stale, not a deliberate
    forgetting, so an expired note's content must not block
    re-learning or hide past-session excerpts (see the forgetting
    design).
    """
    status = str(record.get("status") or "active").strip().lower()
    return status in {"deleted", "superseded"}


def _same_scope(record: dict[str, Any], owner: str, project: str) -> bool:
    """Whether a record lives in the owner/project scope being saved to.

    Duplicate detection is scope-local: the same note may legitimately
    exist once per project, and retrieval never crosses project borders,
    so an out-of-scope record must not block (or claim) a save.
    """
    return (
        str(record.get("owner") or "") == owner
        and str(record.get("project") or "") == project
    )


def _env_disabled(name: str) -> bool:
    return (env_get(name) or "").strip().lower() in ("0", "false", "no", "off")


def tool_save_enabled() -> bool:
    """Whether the agent-facing memory write tools are offered at all.

    Opt out per feature with ``UAGENT_MEMORY_TOOL_SAVE=0`` (or everything
    memory-related with the master ``UAGENT_MEMORY=0``). Read access via
    get_long_memory is not affected.
    """
    if _env_disabled("UAGENT_MEMORY"):
        return False
    return not _env_disabled("UAGENT_MEMORY_TOOL_SAVE")


#: Save sources that re-derive notes from past logs in the background.
#: They must never resurrect a forgotten note: when a tombstone with
#: the same content exists in the target scope, the save is refused
#: with reason "deleted" even if the source_id is new. Interactive
#: saves (the agent tools acting on the current conversation) are not
#: in this set: a user re-stating a fact in conversation is fresh
#: intent, not a re-learn. History-rewrite replays are treated the
#: same way via the ``replay`` parameter: re-scanning an old marker is
#: mechanical, not fresh intent, and a marker that was only ever a
#: duplicate of a background save carries no provenance of its own on
#: the record (the store keeps one primary source_id), so the source
#: check alone cannot keep its replays out.
_BACKGROUND_SOURCES = frozenset({"consolidation"})


_NO_SUPERSEDE_TARGET = ""


def _resolve_supersede_target(
    records: list[dict[str, Any]],
    supersedes_id: str,
    *,
    owner: str,
    project: str,
    exclude_id: str = "",
) -> str:
    """Return ``supersedes_id`` when it names a record this save may retire.

    The target must be active, in the save's owner/project scope, and
    different from ``exclude_id`` (the record the save resolves to, so
    a note never supersedes itself). Anything else is ignored: a stale
    or foreign id must not block or corrupt an otherwise valid save.
    """
    if not supersedes_id:
        return _NO_SUPERSEDE_TARGET
    for record in records:
        if (
            str(record.get("memory_id") or "") == supersedes_id
            and supersedes_id != exclude_id
            and _is_active(record)
            and _same_scope(record, owner, project)
        ):
            return supersedes_id
    return _NO_SUPERSEDE_TARGET


_pending_tool_save_notices: list[tuple[tuple[str, str, str], str]] = []
# Tool saves and drains can run on different threads (Web rooms share
# one process), so queue updates are serialized. The queue is also
# bounded: notices for a room that never takes another turn would
# otherwise stay queued for the life of the process.
_pending_tool_save_notices_lock = threading.Lock()
#: Serializes every JSONL memory-file access in this process. The
#: JSONL writers are read-modify-rewrite (or append) sequences over a
#: snapshot, so holding this lock across a whole sequence -- not just
#: the final write -- is what keeps a concurrent writer's rows from
#: being erased by a stale snapshot (and a reader from seeing a
#: half-rewritten file). It is an RLock because the public helpers
#: call each other (a listing resolves legacy ids, an index update
#: resolves to a by-id update, and both go through the locked load
#: and rewrite primitives). The AG-UI routes run these helpers in
#: worker threads, which is exactly the concurrency this covers;
#: the SQLite backend has its own store locking and does not use it.
_jsonl_file_lock = threading.RLock()
_MAX_PENDING_TOOL_SAVE_NOTICES = 200


def _notice_scope_key() -> tuple[str, str, str]:
    """Identity boundary a queued save notice belongs to."""
    try:
        from ..runtime.identity_context import current_notice_scope_key

        return current_notice_scope_key()
    except Exception:
        return ("local", "", "")


def pop_pending_tool_save_notices() -> list[str]:
    """Return and clear this identity's tool-saved notes.

    The CLI drains this to show the user what the agent saved (the
    marker and consolidation paths have their own notice channels).
    Notices queued under another identity or room stay queued.
    """
    key = _notice_scope_key()
    with _pending_tool_save_notices_lock:
        notices = [text for scope, text in _pending_tool_save_notices if scope == key]
        if notices:
            _pending_tool_save_notices[:] = [
                (scope, text)
                for scope, text in _pending_tool_save_notices
                if scope != key
            ]
    return notices


def _queue_tool_save_notice(note: str) -> None:
    entry = (_notice_scope_key(), str(note or "").strip())
    with _pending_tool_save_notices_lock:
        _pending_tool_save_notices.append(entry)
        overflow = len(_pending_tool_save_notices) - _MAX_PENDING_TOOL_SAVE_NOTICES
        if overflow > 0:
            del _pending_tool_save_notices[:overflow]


def save_long_memory(
    note: str,
    *,
    owner: str = "",
    project: str = "",
    source: str = "",
    source_id: str = "",
    replay: bool = False,
    supersedes_id: str = "",
    aliases: Any = None,
) -> dict[str, Any]:
    """Save one note; see :func:`_save_long_memory_checked`.

    A successful save made through the agent tool (``source="tool"``)
    also queues the note text for the save notices shown to the user.
    """
    result = _save_long_memory_checked(
        note,
        owner=owner,
        project=project,
        source=source,
        source_id=source_id,
        replay=replay,
        supersedes_id=supersedes_id,
        aliases=aliases,
    )
    if result.get("saved") and source == "tool":
        _queue_tool_save_notice(note)
    return result


def _save_long_memory_checked(
    note: str,
    *,
    owner: str = "",
    project: str = "",
    source: str = "",
    source_id: str = "",
    replay: bool = False,
    supersedes_id: str = "",
    aliases: Any = None,
) -> dict[str, Any]:
    """Save one note through the checked save path used by agent-facing writers.

    Returns a result dict with ``saved`` plus a ``reason`` of ``saved``,
    ``duplicate``, ``secret``, ``too_long``, ``empty`` or ``error`` and the
    ``memory_id`` when a record exists. The checks keep credentials and
    exact re-saves out of the store; ``source``/``source_id`` record the
    provenance and make repeated saves of the same origin idempotent
    within the same owner/project scope (the same content saved under
    another project is a different note). ``replay=True`` marks a save
    re-derived from stored history (a history-rewrite re-scan); replays
    get the background forget boundary described at
    ``_BACKGROUND_SOURCES``. ``supersedes_id`` names an existing active
    record in the same scope that this note replaces (a changed fact):
    on a successful save the old record is marked ``superseded`` — it
    stops being retrieved, stays restorable, and background re-learning
    will not resurrect it — and the new record links back to it.
    An unknown, inactive, or out-of-scope ``supersedes_id`` is ignored.
    The result carries ``superseded_id`` when a record was superseded.
    ``aliases`` optionally carries alternative phrasings of the note
    (see :func:`_clean_aliases`); they are stored on the new record and
    matched at retrieval time, but never shown as the note itself.
    A successful supersede also propagates a forget invalidation
    (:func:`_propagate_memory_forget`), like a tombstone: the retired
    fact must leave in-flight projections and provider continuations
    at once, not at the next turn.
    When the retired record was pinned, the pin carries over to the
    record that replaces it: the pin was the user's explicit mark on
    the fact, and a routine update must not silently turn a pinned
    fact into an expirable one. Carrying it does not create a new
    user pin — it preserves the existing one across the replacement.
    One tombstone exception: a fresh explicit marker save
    (``source="marker"``, not a replay) whose content matches a
    tombstoned record (deleted or superseded) that carries the
    marker's own source_id saves as a new record after all -- the
    user is stating the fact again, and a deliberate re-statement
    outranks both the earlier forget and an earlier correction that
    replaced it. The new record does not inherit the tombstone's
    source_id, so the tombstone keeps blocking replays and
    background re-learning of the old statement. The record that
    replaced it stays active: the re-statement does not retire it,
    and sorting out the contradiction is left to ``supersedes_id``,
    as when the same content is saved again through the tool path.
    """
    from ..runtime.memory_scope import resolve_memory_owner

    text = str(note or "").strip()
    if not text:
        return {"saved": False, "reason": "empty", "memory_id": ""}
    if len(text) > NOTE_MAX_CHARS:
        return {"saved": False, "reason": "too_long", "memory_id": ""}
    if looks_like_secret(text):
        return {"saved": False, "reason": "secret", "memory_id": ""}

    owner = resolve_memory_owner(owner)
    project = _resolve_project(project)
    key = _note_key(text)
    cleaned_aliases = _clean_aliases(text, aliases)
    if _use_sqlite():
        try:
            from ..runtime.memory_store import open_memory_store

            store = open_memory_store(_sqlite_path())
            try:
                source_id_stale = False
                if source_id:
                    for record in store.records(include_inactive=True):
                        if str(
                            record.get("source_id") or ""
                        ) == source_id and _same_scope(record, owner, project):
                            if _note_key(str(record.get("note") or "")) != key:
                                # The record was edited after this
                                # source saved it: the source_id was
                                # derived from the original text and no
                                # longer describes the record's current
                                # content. Matching on it alone would
                                # revive (or report as a duplicate) a
                                # different fact than the one being
                                # saved, so this is not a match for the
                                # incoming text at all.
                                if replay or source in _BACKGROUND_SOURCES:
                                    # A re-scan or a background save is
                                    # not fresh intent, though: the
                                    # source_id match is also the fence
                                    # that keeps the pre-edit text from
                                    # being re-learned after a
                                    # correction (or a deletion), so
                                    # these paths stop here instead of
                                    # saving the old text as new.
                                    return {
                                        "saved": False,
                                        "reason": (
                                            "duplicate"
                                            if _is_active(record)
                                            else "deleted"
                                        ),
                                        "memory_id": str(record.get("memory_id") or ""),
                                    }
                                # A fresh save falls through to the
                                # content-based paths, keeping the
                                # stale source_id off whatever they
                                # save or bind.
                                source_id_stale = True
                                continue
                            if _is_active(record):
                                if source == "marker" and not replay:
                                    # A repeated explicit marker still
                                    # marks the existing record as
                                    # user-pinned (explicit saves never
                                    # expire under the forgetting design).
                                    # A replay is a mechanical re-scan of
                                    # old history, not fresh intent: it
                                    # must not resurrect a pin the user
                                    # has since removed.
                                    try:
                                        store.set_pinned(
                                            str(record.get("memory_id") or ""), True
                                        )
                                    except Exception:
                                        pass
                                return {
                                    "saved": False,
                                    "reason": "duplicate",
                                    "memory_id": str(record.get("memory_id") or ""),
                                }
                            if str(record.get("status") or "") == "expired":
                                # An expired record is not a tombstone:
                                # the fact came up again, so the record
                                # simply returns to active use (with a
                                # fresh 90 days from the restore). A
                                # fresh marker save also pins it again,
                                # like any explicit marker save; a
                                # replay does not.
                                # A replay is a mechanical re-scan of old
                                # history, not the fact coming up again:
                                # it must not revive a record that went
                                # stale (the same reason a replay never
                                # re-pins, in the duplicate path above).
                                if replay:
                                    return {
                                        "saved": False,
                                        "reason": "duplicate",
                                        "memory_id": str(record.get("memory_id") or ""),
                                    }
                                # A background save must still respect
                                # the forget boundary: the same fact may
                                # have been saved again under a new
                                # record and then explicitly deleted, and
                                # reviving this expired record would
                                # resurrect that deletion. Check for a
                                # tombstone with the same content before
                                # restoring, like the content-based check
                                # below (which this branch would
                                # otherwise return before reaching).
                                if source in _BACKGROUND_SOURCES:
                                    for other in store.records(include_inactive=True):
                                        if (
                                            _is_tombstoned(other)
                                            and _same_scope(other, owner, project)
                                            and _note_key(str(other.get("note") or ""))
                                            == key
                                        ):
                                            return {
                                                "saved": False,
                                                "reason": "deleted",
                                                "memory_id": str(
                                                    other.get("memory_id") or ""
                                                ),
                                            }
                                # The same fact may already be back as a
                                # different active record (saved again
                                # while this one was expired): reviving
                                # this one too would leave two active
                                # copies. Report the live one as the
                                # duplicate instead, and bind this
                                # source to it like the content-based
                                # duplicate path below does.
                                for other in store.records():
                                    if str(other.get("memory_id") or "") == str(
                                        record.get("memory_id") or ""
                                    ):
                                        continue
                                    if _note_key(
                                        str(other.get("note") or "")
                                    ) == key and _same_scope(other, owner, project):
                                        other_id = str(other.get("memory_id") or "")
                                        if not str(other.get("source_id") or ""):
                                            try:
                                                store.bind_source_id(
                                                    other_id,
                                                    source=source,
                                                    source_id=source_id,
                                                )
                                            except Exception:
                                                pass
                                        if source == "marker":
                                            try:
                                                store.set_pinned(other_id, True)
                                            except Exception:
                                                pass
                                        if cleaned_aliases:
                                            try:
                                                store.add_aliases(
                                                    other_id, cleaned_aliases
                                                )
                                            except Exception:
                                                pass
                                        # A supersedes_id the caller
                                        # named must not be dropped on
                                        # this path either: retire the
                                        # predecessor in favour of the
                                        # live duplicate, carrying its
                                        # pin like the revival path does.
                                        dup_superseded_id = ""
                                        target = _resolve_supersede_target(
                                            store.records(include_inactive=True),
                                            supersedes_id,
                                            owner=owner,
                                            project=project,
                                            exclude_id=other_id,
                                        )
                                        if target:
                                            try:
                                                target_record = store.get(target)
                                                if store.supersede_by_id(target):
                                                    dup_superseded_id = target
                                                    _propagate_memory_forget()
                                                    if (
                                                        target_record is not None
                                                        and target_record.get("pinned")
                                                    ):
                                                        try:
                                                            store.set_pinned(
                                                                other_id, True
                                                            )
                                                        except Exception:
                                                            pass
                                            except Exception:
                                                dup_superseded_id = ""
                                        return {
                                            "saved": False,
                                            "reason": "duplicate",
                                            "memory_id": other_id,
                                            "superseded_id": dup_superseded_id,
                                        }
                                existing_id = str(record.get("memory_id") or "")
                                try:
                                    # The expiry-specific restore
                                    # fences on the observed status and
                                    # revision: a foreground deletion
                                    # landing after the read above must
                                    # not be undone by this save.
                                    revived = store.restore_expired_by_id(
                                        existing_id,
                                        expected_revision=int(
                                            record.get("revision") or 0
                                        ),
                                    )
                                except Exception:
                                    revived = False
                                if not revived:
                                    return {
                                        "saved": False,
                                        "reason": "error",
                                        "memory_id": existing_id,
                                    }
                                if source == "marker":
                                    try:
                                        store.set_pinned(existing_id, True)
                                    except Exception:
                                        pass
                                if cleaned_aliases:
                                    try:
                                        store.add_aliases(existing_id, cleaned_aliases)
                                    except Exception:
                                        pass
                                # A revival is a save like any other:
                                # a supersedes_id the caller named must
                                # not be silently dropped on this path.
                                revived_superseded_id = ""
                                target = _resolve_supersede_target(
                                    store.records(include_inactive=True),
                                    supersedes_id,
                                    owner=owner,
                                    project=project,
                                    exclude_id=existing_id,
                                )
                                if target:
                                    try:
                                        target_record = store.get(target)
                                        if store.supersede_by_id(target):
                                            revived_superseded_id = target
                                            _propagate_memory_forget()
                                            if (
                                                target_record is not None
                                                and target_record.get("pinned")
                                            ):
                                                try:
                                                    store.set_pinned(existing_id, True)
                                                except Exception:
                                                    pass
                                    except Exception:
                                        revived_superseded_id = ""
                                return {
                                    "saved": True,
                                    "reason": "saved",
                                    "memory_id": existing_id,
                                    "superseded_id": revived_superseded_id,
                                }
                            if (
                                source == "marker"
                                and not replay
                                and _is_tombstoned(record)
                            ):
                                # A fresh explicit marker is fresh
                                # intent, not a re-learn: the user is
                                # stating the fact again, so it saves
                                # below as a new record. A superseded
                                # record gets the same fall-through: a
                                # deliberate re-statement outranks the
                                # earlier correction that replaced it,
                                # and the replacement record stays
                                # active -- sorting out the
                                # contradiction is left to
                                # supersedes_id, as when the same
                                # content is saved again through the
                                # tool path. The tombstone itself is
                                # untouched -- replays and background
                                # saves keep stopping at it -- and the
                                # new record must not inherit this
                                # source_id: the id stays bound to the
                                # tombstone, so a later replay of the
                                # old message still stops there. Treat
                                # the source_id as stale, like an
                                # edited record's, and fall through to
                                # the content-based paths.
                                source_id_stale = True
                                continue
                            return {
                                "saved": False,
                                "reason": "deleted",
                                "memory_id": str(record.get("memory_id") or ""),
                            }
                if source in _BACKGROUND_SOURCES or replay:
                    for record in store.records(include_inactive=True):
                        if (
                            _is_tombstoned(record)
                            and _same_scope(record, owner, project)
                            and _note_key(str(record.get("note") or "")) == key
                        ):
                            return {
                                "saved": False,
                                "reason": "deleted",
                                "memory_id": str(record.get("memory_id") or ""),
                            }
                if replay:
                    # A re-scan must not bring back a fact that went
                    # stale, whatever source_id the original save
                    # carried: the source_id branch above only sees
                    # records saved from the same origin, so a fact
                    # first saved by consolidation and later marked
                    # by the user would otherwise be appended again
                    # (pinned, for a marker replay) by the fall-through
                    # below. An expired record with the same content
                    # in scope ends the replay save here.
                    for record in store.records(include_inactive=True):
                        if (
                            str(record.get("status") or "") == "expired"
                            and _same_scope(record, owner, project)
                            and _note_key(str(record.get("note") or "")) == key
                        ):
                            return {
                                "saved": False,
                                "reason": "duplicate",
                                "memory_id": str(record.get("memory_id") or ""),
                            }
                for record in store.records():
                    if _note_key(str(record.get("note") or "")) == key and _same_scope(
                        record, owner, project
                    ):
                        if (
                            source_id
                            and not source_id_stale
                            and not str(record.get("source_id") or "")
                        ):
                            # Remember where this content also came from, so
                            # a later tombstone still blocks replays of that
                            # source even though this save added no record.
                            store.bind_source_id(
                                str(record.get("memory_id") or ""),
                                source=source,
                                source_id=source_id,
                            )
                        if source == "marker" and not replay:
                            # Same explicit-marker pin as the source_id
                            # duplicate path above (fresh intent only:
                            # a replay must not resurrect a removed pin).
                            try:
                                store.set_pinned(
                                    str(record.get("memory_id") or ""), True
                                )
                            except Exception:
                                pass
                        # A duplicate save can still retire the record it
                        # replaces: the replacement fact may have been
                        # saved earlier without naming its predecessor.
                        superseded_id = ""
                        target = _resolve_supersede_target(
                            store.records(include_inactive=True),
                            supersedes_id,
                            owner=owner,
                            project=project,
                            exclude_id=str(record.get("memory_id") or ""),
                        )
                        if target:
                            try:
                                target_record = store.get(target)
                                if store.supersede_by_id(target):
                                    superseded_id = target
                                    # The invalidation of the retired
                                    # fact comes first: the pin carry
                                    # below must never be able to skip
                                    # it (or rewrite the result) when
                                    # the carry itself fails.
                                    _propagate_memory_forget()
                                    if (
                                        target_record is not None
                                        and target_record.get("pinned")
                                        and not record.get("pinned")
                                    ):
                                        # The duplicate record is the
                                        # replacement: it inherits the
                                        # retired record's pin. Best
                                        # effort, in its own try: the
                                        # supersede already stands.
                                        try:
                                            store.set_pinned(
                                                str(record.get("memory_id") or ""),
                                                True,
                                            )
                                        except Exception:
                                            pass
                            except Exception:
                                superseded_id = ""
                        return {
                            "saved": False,
                            "reason": "duplicate",
                            "memory_id": str(record.get("memory_id") or ""),
                            "superseded_id": superseded_id,
                        }
                supersede_target = _resolve_supersede_target(
                    store.records(include_inactive=True),
                    supersedes_id,
                    owner=owner,
                    project=project,
                )
                supersede_target_record = (
                    store.get(supersede_target) if supersede_target else None
                )
                record = store.append(
                    text,
                    owner=owner,
                    project=project,
                    source=source,
                    source_id="" if source_id_stale else source_id,
                    supersedes_id=supersede_target,
                    aliases=cleaned_aliases,
                    # The pin carry is part of the insert itself, not a
                    # follow-up write: a later failure must not be able
                    # to lose the pin or mask the supersede (the JSONL
                    # path builds its record the same way).
                    pinned=(
                        source == "marker"
                        or (
                            supersede_target_record is not None
                            and bool(supersede_target_record.get("pinned"))
                        )
                    ),
                )
                if supersede_target == str(record.get("memory_id") or ""):
                    # append() returned the target itself (its source_id
                    # dedup): a record never supersedes itself.
                    supersede_target = ""
                if supersede_target:
                    try:
                        store.supersede_by_id(supersede_target)
                        _propagate_memory_forget()
                    except Exception:
                        # The save itself already committed; a failed
                        # supersede leaves both records active, which is
                        # recoverable, never corrupting.
                        supersede_target = ""
                return {
                    "saved": True,
                    "reason": "saved",
                    "memory_id": str(record.get("memory_id") or ""),
                    "superseded_id": supersede_target,
                }
            finally:
                store.close()
        except Exception:
            return {"saved": False, "reason": "error", "memory_id": ""}
    with _jsonl_file_lock:
        memory_file = get_memory_file_path()
        try:
            existing = _load_jsonl_records(include_deleted=True)
            source_id_stale = False
            if source_id:
                for record in existing:
                    if str(record.get("source_id") or "") == source_id and _same_scope(
                        record, owner, project
                    ):
                        if _note_key(str(record.get("note") or "")) != key:
                            # Same stale-source guard as the SQLite
                            # path: the record was edited after this
                            # source saved it, so the source_id no
                            # longer describes its current content.
                            # Replays and background saves stop here;
                            # only a fresh save falls through.
                            if replay or source in _BACKGROUND_SOURCES:
                                return {
                                    "saved": False,
                                    "reason": (
                                        "duplicate" if _is_active(record) else "deleted"
                                    ),
                                    "memory_id": str(record.get("memory_id") or ""),
                                }
                            source_id_stale = True
                            continue
                        if _is_active(record):
                            if (
                                source == "marker"
                                and not replay
                                and not record.get("pinned")
                            ):
                                # Same explicit-marker pin as the
                                # note-key duplicate path below (fresh
                                # intent only, as in the SQLite path).
                                record["pinned"] = 1
                                _rewrite_jsonl_records(existing)
                            return {
                                "saved": False,
                                "reason": "duplicate",
                                "memory_id": str(record.get("memory_id") or ""),
                            }
                        if source == "marker" and not replay and _is_tombstoned(record):
                            # Same fresh-marker fall-through as the
                            # SQLite path: a new explicit statement
                            # after a forget -- or after a correction
                            # replaced the note -- saves as a new
                            # record without the tombstone's
                            # source_id, while replays and background
                            # saves stay blocked.
                            source_id_stale = True
                            continue
                        return {
                            "saved": False,
                            "reason": "deleted",
                            "memory_id": str(record.get("memory_id") or ""),
                        }
            if source in _BACKGROUND_SOURCES or replay:
                for record in existing:
                    if (
                        _is_tombstoned(record)
                        and _same_scope(record, owner, project)
                        and _note_key(str(record.get("note") or "")) == key
                    ):
                        return {
                            "saved": False,
                            "reason": "deleted",
                            "memory_id": str(record.get("memory_id") or ""),
                        }
            for record in existing:
                if (
                    _is_active(record)
                    and _note_key(str(record.get("note") or "")) == key
                    and _same_scope(record, owner, project)
                ):
                    changed = False
                    if (
                        source_id
                        and not source_id_stale
                        and not str(record.get("source_id") or "")
                    ):
                        # Same provenance binding as the SQLite path: record
                        # where this content also came from so a later
                        # tombstone still blocks replays of that source.
                        record["source_id"] = source_id
                        if source and not str(record.get("source") or ""):
                            record["source"] = source
                        changed = True
                    if source == "marker" and not replay and not record.get("pinned"):
                        # Same explicit-marker pin as the SQLite path
                        # (fresh intent only, as in the SQLite path).
                        record["pinned"] = 1
                        changed = True
                    # Same duplicate-save supersede as the SQLite path.
                    superseded_id = ""
                    target_id = _resolve_supersede_target(
                        existing,
                        supersedes_id,
                        owner=owner,
                        project=project,
                        exclude_id=str(record.get("memory_id") or ""),
                    )
                    if target_id:
                        for candidate in existing:
                            if str(candidate.get("memory_id") or "") == target_id:
                                candidate["status"] = "superseded"
                                candidate["updated_at"] = time.time()
                                candidate["revision"] = (
                                    int(candidate.get("revision") or 1) + 1
                                )
                                superseded_id = target_id
                                changed = True
                                if candidate.get("pinned") and not record.get("pinned"):
                                    # The duplicate record is the
                                    # replacement: it inherits the
                                    # retired record's pin.
                                    record["pinned"] = 1
                                break
                    if changed and not _rewrite_jsonl_records(existing):
                        superseded_id = ""
                    elif superseded_id:
                        _propagate_memory_forget()
                    return {
                        "saved": False,
                        "reason": "duplicate",
                        "memory_id": str(record.get("memory_id") or ""),
                        "superseded_id": superseded_id,
                    }
            dirpath = os.path.dirname(memory_file)
            if dirpath:
                os.makedirs(dirpath, exist_ok=True)
            supersede_target = _resolve_supersede_target(
                existing,
                supersedes_id,
                owner=owner,
                project=project,
            )
            supersede_record: dict[str, Any] | None = None
            if supersede_target:
                for existing_record in existing:
                    if str(existing_record.get("memory_id") or "") == supersede_target:
                        supersede_record = existing_record
                        break
            now = time.time()
            record = {
                "schema_version": JSONL_SCHEMA_VERSION,
                "memory_id": uuid.uuid4().hex,
                "created_at": now,
                "updated_at": now,
                "ts": now,
                "note": text,
                "owner": owner,
                "project": project,
                "kind": "note",
                "source": source,
                "source_id": "" if source_id_stale else source_id,
                "revision": 1,
                "status": "active",
                "supersedes_id": supersede_target,
                "aliases": cleaned_aliases,
                "last_used_at": now,
                # A replacement inherits the retired record's pin (see
                # the docstring), in addition to a marker save's own pin.
                "pinned": (
                    1
                    if source == "marker"
                    or (supersede_record is not None and supersede_record.get("pinned"))
                    else 0
                ),
            }
            with open(memory_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            if supersede_record is not None:
                supersede_record["status"] = "superseded"
                supersede_record["updated_at"] = time.time()
                supersede_record["revision"] = (
                    int(supersede_record.get("revision") or 1) + 1
                )
                existing.append(record)
                if not _rewrite_jsonl_records(existing):
                    # The new note is saved either way; a failed rewrite
                    # leaves the old record active, which is recoverable.
                    supersede_target = ""
                else:
                    _propagate_memory_forget()
            return {
                "saved": True,
                "reason": "saved",
                "memory_id": record["memory_id"],
                "superseded_id": supersede_target,
            }
        except Exception:
            return {"saved": False, "reason": "error", "memory_id": ""}


def append_long_memory(
    note: str, *, owner: str = "", project: str = "", source: str = ""
) -> bool:
    """Append one personal memory record and report whether it was saved.

    Kept for existing callers; new agent-facing writers should use
    :func:`save_long_memory` so duplicates are screened out too.
    Secrets are refused here as well (``False``): the remaining
    callers are user-facing write surfaces (the Web and AG-UI local
    memory endpoints, ``MemoryManager.remember``), and a credential
    must not reach the store by picking an unchecked entry point.
    """
    from ..runtime.memory_scope import resolve_memory_owner

    if looks_like_secret(str(note or "")):
        return False
    owner = resolve_memory_owner(owner)
    project = _resolve_project(project)
    if _use_sqlite():
        try:
            from ..runtime.memory_store import open_memory_store

            store = open_memory_store(_sqlite_path())
            try:
                store.append(note, owner=owner, project=project, source=source)
            finally:
                store.close()
            return True
        except Exception:
            return False
    with _jsonl_file_lock:
        memory_file = get_memory_file_path()
        try:
            dirpath = os.path.dirname(memory_file)
            if dirpath:
                os.makedirs(dirpath, exist_ok=True)
            now = time.time()
            record = {
                "schema_version": JSONL_SCHEMA_VERSION,
                "memory_id": uuid.uuid4().hex,
                "created_at": now,
                "updated_at": now,
                "ts": now,
                "note": note,
                "owner": owner,
                "project": project,
                "kind": "note",
                "source": source,
                "source_id": "",
                "revision": 1,
                "status": "active",
            }
            with open(memory_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            return True
        except Exception:
            return False


def _legacy_jsonl_memory_id(record: dict[str, Any], index: int) -> str:
    payload = json.dumps(
        {
            "index": index,
            "created_at": record.get("created_at", record.get("ts")),
            "note": str(record.get("note") or ""),
        },
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    return "legacy-jsonl-" + hashlib.sha256(payload).hexdigest()[:32]


def _normalize_jsonl_record(record: dict[str, Any], index: int) -> dict[str, Any]:
    note = str(record.get("note") or "").strip()
    try:
        schema_version = int(record.get("schema_version") or 0)
    except (TypeError, ValueError):
        schema_version = 0
    is_legacy = schema_version < JSONL_SCHEMA_VERSION or not record.get("memory_id")
    if not note:
        raise MemoryMigrationError(_MIGRATION_MISSING_NOTE, index=index)
    created_at = record.get("created_at", record.get("ts"))
    if created_at is None:
        created_at = time.time()
    try:
        revision = max(1, int(record.get("revision") or 1))
    except (TypeError, ValueError):
        revision = 1
    normalized = dict(record)
    normalized.update(
        {
            "schema_version": JSONL_SCHEMA_VERSION,
            "memory_id": str(
                record.get("memory_id") or _legacy_jsonl_memory_id(record, index)
            ),
            "created_at": created_at,
            "updated_at": record.get("updated_at", created_at),
            "ts": record.get("ts", created_at),
            "note": note,
            "kind": str(record.get("kind") or "note"),
            "revision": revision,
            "status": str(record.get("status") or "active"),
        }
    )
    if is_legacy and not normalized.get("source"):
        normalized["source"] = "legacy_jsonl"
    return normalized


def migrate_long_memory_jsonl(
    path: str | os.PathLike[str] | None = None, *, backup: bool = True
) -> dict[str, Any]:
    """Migrate legacy JSONL records atomically to the structured schema.

    The operation is explicit: normal reads never rewrite the memory file.
    Invalid non-empty lines abort before the original file is modified.
    """
    with _jsonl_file_lock:
        memory_path = Path(path or get_memory_file_path()).expanduser()
        if not memory_path.exists():
            return {
                "path": str(memory_path),
                "changed": False,
                "record_count": 0,
                "backup_path": None,
            }

        raw_lines = memory_path.read_text(encoding="utf-8").splitlines()
        normalized_records: list[dict[str, Any]] = []
        changed = False
        for index, raw_line in enumerate(raw_lines):
            if not raw_line.strip():
                continue
            try:
                record = json.loads(raw_line)
            except (TypeError, ValueError) as exc:
                raise MemoryMigrationError(
                    _MIGRATION_INVALID_JSON, index=index + 1
                ) from exc
            if not isinstance(record, dict):
                raise MemoryMigrationError(_MIGRATION_NOT_OBJECT, index=index)
            normalized = _normalize_jsonl_record(record, index)
            normalized_records.append(normalized)
            if json.dumps(normalized, ensure_ascii=False, sort_keys=True) != json.dumps(
                record, ensure_ascii=False, sort_keys=True
            ):
                changed = True

        if not changed:
            return {
                "path": str(memory_path),
                "changed": False,
                "record_count": len(normalized_records),
                "backup_path": None,
            }

        backup_path: str | None = None
        if backup:
            candidate = memory_path.with_name(memory_path.name + ".bak")
            if candidate.exists():
                candidate = memory_path.with_name(
                    memory_path.name + f".bak.{int(time.time())}"
                )
            shutil.copy2(memory_path, candidate)
            backup_path = str(candidate)

        temporary_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                newline="\n",
                dir=memory_path.parent,
                prefix=memory_path.name + ".",
                suffix=".tmp",
                delete=False,
            ) as stream:
                temporary_path = stream.name
                for record in normalized_records:
                    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, memory_path)
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.remove(temporary_path)

        return {
            "path": str(memory_path),
            "changed": True,
            "record_count": len(normalized_records),
            "backup_path": backup_path,
        }


def load_long_memory_raw() -> str:
    """Load the configured personal-memory backend as bounded JSONL text."""
    max_bytes = get_max_memory_bytes()
    try:
        if _use_sqlite():
            records = load_long_memory_records()
            if not records:
                return _("msg.no_memory", default="(no long-term memory yet)")
            data = "".join(
                json.dumps(record, ensure_ascii=False) + "\n" for record in records
            )
        else:
            records = _load_jsonl_records(include_deleted=False)
            if not records:
                return _("msg.no_memory", default="(no long-term memory yet)")
            data = "".join(
                json.dumps(record, ensure_ascii=False) + "\n" for record in records
            )
    except FileNotFoundError:
        return _("msg.no_memory", default="(no long-term memory yet)")
    except Exception as e:
        return _("err.load", default="[long_memory error] {err_type}: {err}").format(
            err_type=type(e).__name__, err=str(e)
        )

    truncated_note = ""
    if len(data) > max_bytes:
        data = data[:max_bytes]
        truncated_note = _(
            "msg.truncated",
            default="\n[long_memory truncated: limited to {max_bytes} chars]",
        ).format(max_bytes=max_bytes)

    return data + truncated_note


class MemoryLoadError(RuntimeError):
    """A backend read failed; the error message intentionally contains no data."""

    def __init__(self, cause_type: str):
        self.cause_type = cause_type
        super().__init__(cause_type)


def _legacy_memory_ids(store: Any) -> set[str]:
    """Ids of the rows on the legacy shelf of an open SQLite store.

    The base record dicts do not carry audience/owner_id, so query
    for the legacy rows directly: V3 scoped rows always carry an
    audience and an owner_id, legacy rows never do. This is the same
    predicate :func:`_read_forgotten_note_keys` uses, and the one
    ``map_legacy_owner`` migrates rows by.
    """
    rows = store.db.execute(
        "SELECT memory_id FROM memories "
        "WHERE audience_type = 'legacy' AND (owner_id IS NULL OR owner_id = '')"
    ).fetchall()
    return {str(row["memory_id"]) for row in rows}


def load_long_memory_records() -> list[dict[str, Any]]:
    """Load personal memory records from the configured backend.

    Only legacy-shelf records are returned. V3 scoped records live in
    the same SQLite database but belong to the ScopedMemoryStore
    surfaces, so the SQLite branch filters the store's rows to the
    legacy shelf (see :func:`_legacy_memory_ids`); the JSONL backend
    holds legacy records only by construction. Every list/read
    surface in this module (and the by-id helpers, which resolve
    through this load) inherits the fence.
    """
    if _use_sqlite():
        try:
            from ..runtime.memory_store import open_memory_store

            store = open_memory_store(_sqlite_path())
            try:
                legacy_ids = _legacy_memory_ids(store)
                return [
                    {
                        **row,
                        "ts": row.get("created_at", row.get("ts")),
                    }
                    for row in store.records()
                    if str(row.get("memory_id") or "") in legacy_ids
                ]
            finally:
                store.close()
        except Exception as exc:
            raise MemoryLoadError(type(exc).__name__) from None
    return _load_jsonl_records(include_deleted=False)


def load_long_memory_records_with_ids() -> list[dict[str, Any]]:
    """Load active records, resolving a stable memory_id for each.

    Pre-migration JSONL rows may carry no ``memory_id``; each such row
    is resolved through :func:`_entry_memory_id`, which persists the
    deterministic legacy id in place, so an id handed out from this
    listing is the same id the by-id find/update/delete helpers
    resolve afterwards. SQLite rows always carry an id (the store
    assigns one on migration), so for that backend this is a plain
    load and a row that still has no id keeps none.
    """
    with _jsonl_file_lock:
        records = load_long_memory_records()
        for index, record in enumerate(records):
            if str(record.get("memory_id") or ""):
                continue
            memory_id = _entry_memory_id(records, index)
            if memory_id:
                record["memory_id"] = memory_id
        return records


def _load_jsonl_records(*, include_deleted: bool) -> list[dict[str, Any]]:
    """Read JSONL memory rows, hiding tombstoned rows unless requested."""
    with _jsonl_file_lock:
        memory_file = get_memory_file_path()
        records: list[dict[str, Any]] = []
        try:
            with open(memory_file, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception as exc:
                        raise MemoryLoadError(type(exc).__name__) from None
                    if isinstance(obj, dict) and "note" in obj:
                        if include_deleted or _is_active(obj):
                            records.append(obj)
        except FileNotFoundError:
            pass
        except MemoryLoadError:
            raise
        except Exception as exc:
            raise MemoryLoadError(type(exc).__name__) from None
        return records


def _rewrite_jsonl_records(records: list[dict[str, Any]]) -> bool:
    """Rewrite the JSONL memory file with the full row set (incl. tombstones)."""
    with _jsonl_file_lock:
        memory_file = get_memory_file_path()
        try:
            dirpath = os.path.dirname(memory_file)
            if dirpath:
                os.makedirs(dirpath, exist_ok=True)
            with open(memory_file, "w", encoding="utf-8") as f:
                for rec in records:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            return False
        return True


def list_deleted_long_memory_records() -> list[dict[str, Any]]:
    """Return non-active records (deleted, superseded, expired), newest first.

    This is the ``:mem-restore`` listing: everything the user can
    bring back, including records that only went stale and expired.
    """
    if _use_sqlite():
        try:
            from ..runtime.memory_store import open_memory_store

            store = open_memory_store(_sqlite_path())
            try:
                legacy_ids = _legacy_memory_ids(store)
                records = [
                    record
                    for record in store.records(include_inactive=True)
                    if str(record.get("memory_id") or "") in legacy_ids
                ]
            finally:
                store.close()
        except Exception:
            return []
    else:
        try:
            records = _load_jsonl_records(include_deleted=True)
        except MemoryLoadError:
            return []
    deleted = [r for r in records if not _is_active(r)]
    deleted.sort(key=lambda r: float(r.get("updated_at") or r.get("ts") or 0))
    return deleted


def forgotten_note_keys() -> set[str]:
    """Note keys of tombstoned local records — the forget boundary.

    Background re-learning paths (profile extraction, consolidation)
    compare candidate notes against this set so content the user
    deliberately forgot is not silently re-created from old logs.
    Scoped (Web) records are excluded here: their saves never flow
    through the local re-learning paths. Tombstones are kept as long
    as the memory store itself is kept, which is also how long the
    session logs they guard against remain re-readable.

    One superseded shape is NOT on the boundary: a record retired
    by a dedup merge judged ``same``, for as long as the survivor
    end of its merge chain is still kept. That retirement is
    automatic duplicate cleanup, not a forget — the loser's fact
    still lives, word for word in information, on the survivor —
    so its text must not suppress past-session excerpts or profile
    items that carry the still-active fact. Deleting that survivor
    puts the loser's wording back on the boundary with it, so the
    deleted fact cannot resurface in its older phrasing. A merge
    judged ``updated`` is a replacement and stays on the boundary,
    as does every ``deleted`` record and every foreground
    supersede. The background-save tombstone refusal is a separate
    check on the rows themselves and is unaffected: a merged
    loser's text still cannot be silently re-saved.

    Read failures are swallowed and reported as an empty boundary;
    callers that must not proceed without the boundary use
    :func:`forgotten_note_keys_strict` instead.
    """
    try:
        return _read_forgotten_note_keys()
    except Exception:
        return set()


def forgotten_note_keys_strict() -> set[str]:
    """Same keys as :func:`forgotten_note_keys`, but raises on failure.

    Screening content before showing it (for example past-session
    excerpts) must fail closed: an unreadable memory store must not
    look like an empty forget boundary.
    """
    return _read_forgotten_note_keys()


def _verdict_revision(value: Any) -> int:
    """An int revision from stored bookkeeping (0 when unusable).

    The dedup verdict map is machine-written JSON, but a hand-edited
    or corrupted value must exempt nothing rather than raise: the
    forget boundary fails closed by treating the entry as absent.
    """
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _same_merge_chain_still_kept(
    merge_verdicts: dict[str, Any],
    records_by_id: dict[str, tuple[str, int]],
    loser_id: str,
    loser_revision: int,
) -> bool:
    """Whether a superseded row's retirement was a ``same`` dedup
    merge whose fact is still kept at the end of the merge chain.

    ``merge_verdicts`` maps a merge's loser id to ``[the loser's
    revision right after that merge, the verdict, the survivor's
    id]`` (written by the dedup pass inside the merge transaction).
    The row itself must match the recorded revision and verdict
    first; then the survivor link is followed — a survivor later
    merged onward under ``same`` hands the fact to the next record,
    so chains are judged by the record that finally holds it. The
    chain keeps the fact only when that final record is still kept
    (``active``, or ``expired`` like the survivor's own wording,
    which expiry deliberately leaves unscreened). Anything else —
    no verdict, a stale revision, an ``updated`` link, a deleted or
    replaced final record, a broken or cyclic chain — means the
    retirement stands as a forget.
    """
    verdict = merge_verdicts.get(loser_id)
    if not (
        isinstance(verdict, (list, tuple))
        and len(verdict) == 3
        and _verdict_revision(verdict[0]) == loser_revision
        and loser_revision > 0
        and str(verdict[1]) == "same"
    ):
        return False
    survivor_id = str(verdict[2] or "")
    seen: set[str] = set()
    while survivor_id and survivor_id not in seen:
        seen.add(survivor_id)
        target = records_by_id.get(survivor_id)
        if target is None:
            return False
        status, revision = target
        if status in ("active", "expired"):
            return True
        if status != "superseded":
            return False
        verdict = merge_verdicts.get(survivor_id)
        if not (
            isinstance(verdict, (list, tuple))
            and len(verdict) == 3
            and _verdict_revision(verdict[0]) == revision
            and revision > 0
            and str(verdict[1]) == "same"
        ):
            return False
        survivor_id = str(verdict[2] or "")
    return False


def _read_forgotten_note_keys() -> set[str]:
    keys: set[str] = set()
    if _use_sqlite():
        # The base record dicts do not carry owner_id, so query for the
        # local rows directly: scoped (Web) rows always set owner_id,
        # local rows never do.
        from ..runtime.memory_store import open_memory_store

        store = open_memory_store(_sqlite_path())
        try:
            rows = store.db.execute(
                "SELECT memory_id, note, status, revision FROM memories "
                "WHERE status IN ('deleted', 'superseded') "
                "AND (owner_id IS NULL OR owner_id = '')"
            ).fetchall()
            # The dedup pass records the verdict each merge landed
            # under (see memory_dedup), keyed by loser id and fenced
            # by the loser's post-merge revision. An unreadable or
            # malformed map exempts nothing: the boundary fails
            # closed, exactly as a missing verdict does.
            merge_verdicts: dict[str, Any] = {}
            try:
                parsed = json.loads(store.metadata_text("dedup_merge_verdicts") or "{}")
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                merge_verdicts = parsed
            # Statuses and revisions of every record, for following
            # a merge chain to the record that finally holds the
            # fact (see _same_merge_chain_still_kept).
            records_by_id: dict[str, tuple[str, int]] = {}
            for entry in store.db.execute(
                "SELECT memory_id, status, revision FROM memories"
            ).fetchall():
                entry = dict(entry)
                records_by_id[str(entry.get("memory_id") or "")] = (
                    str(entry.get("status") or ""),
                    _verdict_revision(entry.get("revision")),
                )
        finally:
            store.close()
        for row in rows:
            record = dict(row)
            if str(record.get("status") or "") == "superseded" and (
                _same_merge_chain_still_kept(
                    merge_verdicts,
                    records_by_id,
                    str(record.get("memory_id") or ""),
                    _verdict_revision(record.get("revision")),
                )
            ):
                # Retired by a ``same`` dedup merge whose survivor
                # end is still kept: the fact still lives there, so
                # this row is not a forget. Any later retirement of
                # this record (a restore moves the revision, then a
                # genuine supersede or delete lands on top) no
                # longer matches the recorded revision and stays on
                # the boundary, as does a chain whose survivor the
                # user deleted in the meantime.
                continue
            note = str(record.get("note") or "")
            if note:
                keys.add(_note_key(note))
        return keys
    # Read the JSONL rows directly: list_deleted_long_memory_records()
    # swallows load errors into an empty list, which is exactly the
    # failure this reader exists to propagate.
    records = _load_jsonl_records(include_deleted=True)
    for record in records:
        if not _is_tombstoned(record):
            continue
        note = str(record.get("note") or "")
        if note:
            keys.add(_note_key(note))
    return keys


def find_long_memory_by_id(memory_id: str) -> dict[str, Any] | None:
    """Return the active record for ``memory_id``, or None.

    A legacy JSONL row whose deterministic id has not been persisted
    yet also resolves: each id-less row is assigned its stable id
    through :func:`_entry_memory_id` (the same resolution the index
    helpers and :func:`load_long_memory_records_with_ids` use) and
    compared, so a by-id caller holding that id finds the row even
    without a prior listing or index-based edit.
    """
    with _jsonl_file_lock:
        target = str(memory_id or "").strip()
        if not target:
            return None
        try:
            records = load_long_memory_records()
        except MemoryLoadError:
            return None
        for record in records:
            if str(record.get("memory_id") or "") == target:
                return record
        if _use_sqlite():
            return None
        for index, record in enumerate(records):
            if str(record.get("memory_id") or ""):
                continue
            resolved = _entry_memory_id(records, index)
            if resolved is not None and resolved == target:
                return {**record, "memory_id": resolved}
        return None


def find_deletable_long_memory_by_id(memory_id: str) -> dict[str, Any] | None:
    """Return the record :func:`delete_long_memory_by_id` may tombstone.

    Unlike :func:`find_long_memory_by_id` (active records only), an
    expired record also resolves: forgetting a stale record for good
    must not require restoring it first. The legacy-shelf fence is
    the same — a scoped (V3) id is treated as not found.
    """
    target = str(memory_id or "").strip()
    if not target:
        return None
    if _use_sqlite():
        try:
            from ..runtime.memory_store import open_memory_store

            store = open_memory_store(_sqlite_path())
            try:
                if target not in _legacy_memory_ids(store):
                    return None
                record = store.get(target)
            finally:
                store.close()
        except Exception:
            return None
        if record is not None and str(record.get("status") or "") in (
            "active",
            "expired",
        ):
            return record
        return None
    try:
        records = _load_jsonl_records(include_deleted=True)
    except MemoryLoadError:
        return None
    for record in records:
        if str(record.get("memory_id") or "") == target and (
            _is_active(record) or str(record.get("status") or "") == "expired"
        ):
            return record
    return None


def _jsonl_assign_legacy_id(index: int) -> str | None:
    """Give the legacy JSONL record at active-list ``index`` a stable id.

    Pre-migration JSONL rows may carry no memory_id; index-based update
    and delete resolve through this so those rows stay editable instead
    of failing the id check. The assigned id is the deterministic one
    :func:`_legacy_jsonl_memory_id` derives from the row's position in
    the full record list, and it is persisted in place; the explicit
    migration keeps ids that are already present, so the two never
    disagree once a row has been touched here. Returns None when the
    index does not resolve to a record.
    """
    with _jsonl_file_lock:
        try:
            records = _load_jsonl_records(include_deleted=True)
        except MemoryLoadError:
            return None
        active_seen = -1
        for position, record in enumerate(records):
            if not _is_active(record):
                continue
            active_seen += 1
            if active_seen != index:
                continue
            memory_id = str(record.get("memory_id") or "")
            if memory_id:
                return memory_id
            memory_id = _legacy_jsonl_memory_id(record, position)
            record["memory_id"] = memory_id
            if not _rewrite_jsonl_records(records):
                return None
            return memory_id
        return None


def _entry_memory_id(records: list[dict[str, Any]], index: int) -> str | None:
    """Resolve an active-list index to a memory_id, migrating legacy rows."""
    memory_id = str(records[index].get("memory_id") or "")
    if memory_id:
        return memory_id
    if _use_sqlite():
        return None
    return _jsonl_assign_legacy_id(index)


def update_long_memory_entry(index: int, note: str) -> bool:
    """Update one record by active-list index. Returns True on success."""
    with _jsonl_file_lock:
        try:
            records = load_long_memory_records()
        except MemoryLoadError:
            return False
        if index < 0 or index >= len(records):
            return False
        memory_id = _entry_memory_id(records, index)
        if not memory_id:
            return False
        return bool(update_long_memory_by_id(memory_id, note)["saved"])


def update_long_memory_by_id(memory_id: str, note: str) -> dict[str, Any]:
    """Replace the text of one active record, addressed by memory_id.

    Returns a result dict like :func:`save_long_memory` (``saved`` is True
    when the record now holds the new text). Secret-looking replacements
    are rejected with reason ``secret``.
    """
    text = str(note or "").strip()
    if not text:
        return {"saved": False, "reason": "empty", "memory_id": ""}
    if len(text) > NOTE_MAX_CHARS:
        return {"saved": False, "reason": "too_long", "memory_id": ""}
    if looks_like_secret(text):
        return {"saved": False, "reason": "secret", "memory_id": ""}
    target = find_long_memory_by_id(memory_id)
    if target is None:
        return {"saved": False, "reason": "not_found", "memory_id": ""}
    target_id = str(target.get("memory_id") or "")
    if _use_sqlite():
        try:
            from ..runtime.memory_store import open_memory_store

            store = open_memory_store(_sqlite_path())
            try:
                updated = store.update_by_id(
                    target_id,
                    text,
                    expected_revision=int(target.get("revision") or 1),
                )
            finally:
                store.close()
            if updated is None:
                return {"saved": False, "reason": "not_found", "memory_id": ""}
            return {"saved": True, "reason": "saved", "memory_id": target_id}
        except Exception:
            return {"saved": False, "reason": "error", "memory_id": ""}
    with _jsonl_file_lock:
        records = _load_jsonl_records(include_deleted=True)
        for record in records:
            if str(record.get("memory_id") or "") == target_id and _is_active(record):
                record["note"] = text
                record["updated_at"] = time.time()
                record["ts"] = record["updated_at"]
                # Same last-used advance as the SQLite update path.
                record["last_used_at"] = record["updated_at"]
                record["revision"] = int(record.get("revision") or 1) + 1
                if not _rewrite_jsonl_records(records):
                    return {"saved": False, "reason": "error", "memory_id": ""}
                return {"saved": True, "reason": "saved", "memory_id": target_id}
        return {"saved": False, "reason": "not_found", "memory_id": ""}


def delete_long_memory_by_id(memory_id: str, *, core: Any | None = None) -> bool:
    """Tombstone one active or expired record by memory_id.

    The row stays in the store with status ``deleted`` so the deletion can
    be undone with :func:`restore_long_memory_by_id`; projections stop
    using it immediately and the forget propagation invalidates any
    in-flight snapshot. Expired records are accepted so a stale record
    can be forgotten for good directly, without restoring it first —
    once deleted it joins the forget boundary like any other explicit
    deletion.
    """
    target = find_deletable_long_memory_by_id(memory_id)
    if target is None:
        return False
    target_id = str(target.get("memory_id") or "")
    if _use_sqlite():
        try:
            from ..runtime.memory_store import open_memory_store

            store = open_memory_store(_sqlite_path())
            try:
                deleted = store.tombstone_by_id(
                    target_id,
                    expected_revision=int(target.get("revision") or 1),
                )
            finally:
                store.close()
        except Exception:
            return False
        if deleted:
            _propagate_memory_forget(core)
        return deleted
    with _jsonl_file_lock:
        records = _load_jsonl_records(include_deleted=True)
        for record in records:
            if str(record.get("memory_id") or "") == target_id and (
                _is_active(record) or str(record.get("status") or "") == "expired"
            ):
                record["status"] = "deleted"
                record["updated_at"] = time.time()
                record["revision"] = int(record.get("revision") or 1) + 1
                if not _rewrite_jsonl_records(records):
                    return False
                _propagate_memory_forget(core)
                return True
        return False


def restore_long_memory_by_id(memory_id: str) -> bool:
    """Undo a tombstone, returning the record to active status.

    Restoring advances the record's last-used timestamp to the
    restore time, like the SQLite store's restore_by_id. A record is
    not restored when the same fact is already active again under a
    different record (saved again while this one was deleted or
    expired): restoring would leave two active copies of one fact,
    so the restore is refused and the live copy stays the only one.
    """
    target_id = str(memory_id or "").strip()
    if not target_id:
        return False
    if _use_sqlite():
        try:
            from ..runtime.memory_store import open_memory_store

            store = open_memory_store(_sqlite_path())
            try:
                # Restore is a by-id write in this legacy layer, so it
                # is fenced like the other by-id helpers: a non-legacy
                # (V3 scoped) id is treated as not found and its row is
                # left untouched.
                if target_id not in _legacy_memory_ids(store):
                    return False
                target = store.get(target_id)
                if target is not None and not _is_active(target):
                    key = _note_key(str(target.get("note") or ""))
                    for other in store.records():
                        if str(other.get("memory_id") or "") == target_id:
                            continue
                        if _note_key(str(other.get("note") or "")) == key and (
                            str(other.get("owner") or "")
                            == str(target.get("owner") or "")
                            and str(other.get("project") or "")
                            == str(target.get("project") or "")
                        ):
                            return False
                return store.restore_by_id(target_id)
            finally:
                store.close()
        except Exception:
            return False
    with _jsonl_file_lock:
        records = _load_jsonl_records(include_deleted=True)
        target_record = next(
            (
                record
                for record in records
                if str(record.get("memory_id") or "") == target_id
                and not _is_active(record)
            ),
            None,
        )
        if target_record is not None:
            key = _note_key(str(target_record.get("note") or ""))
            for other in records:
                if str(other.get("memory_id") or "") == target_id:
                    continue
                if (
                    _is_active(other)
                    and _note_key(str(other.get("note") or "")) == key
                    and _same_scope(
                        other,
                        str(target_record.get("owner") or ""),
                        str(target_record.get("project") or ""),
                    )
                ):
                    return False
        for record in records:
            if str(record.get("memory_id") or "") == target_id and not _is_active(
                record
            ):
                record["status"] = "active"
                record["updated_at"] = time.time()
                record["last_used_at"] = record["updated_at"]
                record["revision"] = int(record.get("revision") or 1) + 1
                return _rewrite_jsonl_records(records)
        return False


def _propagate_memory_forget(core: Any | None = None) -> None:
    """Best-effort invalidation of memory-derived runtime state."""
    try:
        from ..runtime.memory_forget import invalidate_memory_runtime

        invalidate_memory_runtime(core)
    except Exception:
        pass


def delete_long_memory_entry(index: int, *, core: Any | None = None) -> bool:
    """Tombstone one record by active-list index.

    Deletion is a tombstone (see :func:`delete_long_memory_by_id`), not a
    physical removal, so it can be undone and re-learning paths can still
    see that the content was deliberately forgotten.
    """
    with _jsonl_file_lock:
        try:
            records = load_long_memory_records()
        except MemoryLoadError:
            return False
        if index < 0 or index >= len(records):
            return False
        memory_id = _entry_memory_id(records, index)
        if not memory_id:
            return False
        return delete_long_memory_by_id(memory_id, core=core)


def set_long_memory_pinned(index: int, pinned: bool) -> bool:
    """Pin or unpin one record by active-list index (the :mem-list order).

    The pin is the user's explicit "do not expire this" mark from the
    forgetting design; it is only ever set by a user operation like
    this one (or an explicit marker save), never by the agent tools.
    """
    with _jsonl_file_lock:
        try:
            records = load_long_memory_records()
        except MemoryLoadError:
            return False
        if index < 0 or index >= len(records):
            return False
        memory_id = _entry_memory_id(records, index)
        if not memory_id:
            return False
        if _use_sqlite():
            try:
                from ..runtime.memory_store import open_memory_store

                store = open_memory_store(_sqlite_path())
                try:
                    return store.set_pinned(memory_id, pinned)
                finally:
                    store.close()
            except Exception:
                return False
        all_records = _load_jsonl_records(include_deleted=True)
        for record in all_records:
            if str(record.get("memory_id") or "") == memory_id and _is_active(record):
                record["pinned"] = 1 if pinned else 0
                return _rewrite_jsonl_records(all_records)
        return False


def vacuum_long_memory() -> bool:
    """Reclaim unused pages in the SQLite personal-memory database."""
    if not _use_sqlite():
        return False
    try:
        from ..runtime.memory_store import open_memory_store

        store = open_memory_store(_sqlite_path())
        try:
            store.vacuum()
        finally:
            store.close()
        return True
    except Exception:
        return False
