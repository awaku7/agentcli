"""Immediate save for explicitly marked memory notes.

Users can prefix a message with ``remember:`` or ``記憶：`` to ask for a
note to be kept. Historically those markers were only collected as
candidates that a human had to approve with ``:sessions approve``; the
agent-managed memory design saves them immediately at write time
instead. This module is the fallback path for models that do not call
the memory tools reliably: detection happens when the message is
written to the session store, the save goes through the same checked
save path as the tools, and re-writes of the same history cannot save
the same marker twice (nor resurrect it after it was forgotten),
because the save is keyed by a content-derived ``source_id``. A
marker written again as a NEW message after a forget is different:
that is fresh intent, so it saves again as a new record (without the
forgotten record's ``source_id``); only re-scans of old history stay
behind the forget boundary.

Plain-language requests at the very start of a message count as a
marker too: an imperative "remember" phrase followed by a separator
(``覚えておいて、…``, ``覚えて：…``, ``remember that …``). The phrase
must be followed by a separator so a question such as ``覚えてる？``
does not match, and a note ending in a question mark is not saved.
The phrases are matched in every language listed below whatever the
UI locale, since users often type in a language other than the UI's.
Only English and Japanese are listed, the same languages as the
string markers; other languages rely on the agent's memory tools.

Opt out with ``UAGENT_MEMORY_MARKER=0`` (or the master
``UAGENT_MEMORY=0``). Under the local identity the note lands in the
legacy unscoped store; non-local Web turns are fenced off from that
store the same way the legacy memory API is, but an authenticated
principal in a private Web session saves into their own scoped
personal memory instead.
"""

from __future__ import annotations

import hashlib
from typing import Any

from ..env_utils import env_get

_MARKER_PREFIXES = ("remember:", "記憶：", "記憶:")

# Plain-language "remember" requests, by language. Each phrase only
# counts at the start of a message and when a separator follows it.
# Longer phrases come first so the longest match wins. Matching does
# not depend on the UI locale. To add a language, add its imperative
# forms here with tests; keep them unambiguous requests to remember,
# never forms that also read as questions ("do you remember").
_NATURAL_PHRASES: dict[str, tuple[str, ...]] = {
    "ja": (
        "覚えておいてください",
        "覚えておいてほしい",
        "覚えておいてね",
        "覚えておいて",
        "覚えといてね",
        "覚えといて",
        "覚えてください",
        "覚えてね",
        "覚えて",
    ),
    "en": (
        # Not a bare "please remember": a message like
        # "please remember: …" keeps its existing no-marker meaning.
        "please remember that",
        "remember that",
    ),
}
_NATURAL_SEPARATORS = ("、", "，", ",", "：", ":", " ", "\u3000")
_QUESTION_ENDINGS = ("?", "？")


def _natural_phrases() -> list[str]:
    phrases = [p for group in _NATURAL_PHRASES.values() for p in group]
    return sorted(phrases, key=len, reverse=True)


def _extract_natural_phrase(text: str) -> str | None:
    lowered = text.lower()
    for phrase in _natural_phrases():
        if not lowered.startswith(phrase):
            continue
        rest = text[len(phrase) :]
        if not rest or not rest.startswith(_NATURAL_SEPARATORS):
            return None
        value = rest.lstrip("".join(_NATURAL_SEPARATORS)).strip()
        if not value or value.endswith(_QUESTION_ENDINGS):
            return None
        return value
    return None


def extract_memory_marker(content: str) -> str | None:
    """Return the note text after a leading memory marker, or None.

    A string marker (``remember:``) or a plain-language request at the
    start of the message (``覚えておいて、…``) both count; see the
    module docstring for the matching rules.
    """
    text = str(content or "")
    lowered = text.lower()
    for prefix in _MARKER_PREFIXES:
        if lowered.startswith(prefix):
            value = text[len(prefix) :].strip()
            return value or None
    return _extract_natural_phrase(text)


def marker_enabled() -> bool:
    """Whether the string-marker fallback is active."""
    master = (env_get("UAGENT_MEMORY") or "").strip().lower()
    if master in ("0", "false", "no", "off"):
        return False
    value = (env_get("UAGENT_MEMORY_MARKER") or "1").strip().lower()
    return value not in ("0", "false", "no", "off")


def marker_source_id(note: str) -> str:
    """Stable origin id for one marked note (content-derived)."""
    digest = hashlib.sha256(str(note).encode("utf-8")).hexdigest()
    return f"marker:{digest}"


def _local_identity_turn() -> bool:
    """Whether the current turn runs under the local identity.

    Marker saves land in the legacy (unscoped) memory store, whose owner
    resolves to the server's OS login, and the Web memory API fences
    that store to local mode (``_legacy_local_only``). The marker
    fallback keeps the same boundary: it fires only when there is no
    turn context (plain local entry points) or the turn's identity is
    the local one. Non-local Web identities (token, OIDC, browser
    guests) never write local memory as a side effect of message
    logging; private-session principals use their scoped store
    instead (see :func:`_save_scoped_marker`).
    """
    try:
        from .identity_context import current_turn_is_local

        return current_turn_is_local()
    except Exception:
        return True


def save_memory_marker(
    content: str, *, allow_scoped: bool = True, replay: bool = False
) -> dict[str, Any] | None:
    """Save the marked note in ``content`` immediately, if it has a marker.

    Returns the save result dict when a marker was present (saved or
    not), or None when the message carries no marker or the fallback is
    disabled. Never raises: the marker path must not break message
    logging. ``allow_scoped=False`` (history rewrites) suppresses the
    scoped save: the scoped store forgets by hard deletion, so a
    rewrite re-scan could otherwise resurrect a forgotten scoped note.
    ``replay=True`` (also history rewrites) applies the forget boundary
    to the local save: a re-scanned marker is not fresh intent, so a
    note the user has since forgotten stays forgotten even when the
    marker itself was only ever a duplicate of a background save.
    Without ``replay`` the marker is a new statement: if its note was
    forgotten earlier, it saves again as a new record (see
    :func:`uagent.tools.long_memory._save_long_memory_checked`).
    """
    if not marker_enabled():
        return None
    note = extract_memory_marker(content)
    if note is None:
        return None
    if not _local_identity_turn():
        if not allow_scoped:
            return None
        return _save_scoped_marker(note)
    try:
        from ..tools.long_memory import save_long_memory

        return save_long_memory(
            note, source="marker", source_id=marker_source_id(note), replay=replay
        )
    except Exception:
        return {"saved": False, "reason": "error", "memory_id": ""}


def _save_scoped_marker(note: str) -> dict[str, Any] | None:
    """Save a marked note into the turn principal's scoped personal memory.

    Non-local turns cannot write the legacy unscoped store (see
    :func:`_local_identity_turn`), but an authenticated principal in a
    private session has a scoped store of their own. The same screens
    as the checked save path apply (length, credentials) and duplicates
    are refused. The scoped store forgets by hard deletion, so — as in
    the scoped Web API itself — a marker written again as a new message
    after a forget saves again; there is no tombstone to match against.
    History rewrites never re-fire scoped saves (see save_memory_marker).
    Room (non-private)
    turns and the JSONL backend have no scoped personal store to write
    to, so they return None (no save), keeping the local-only fence
    for them.
    """
    try:
        from .identity_context import get_current_turn_context

        turn = get_current_turn_context()
        if turn is None or not turn.authenticated or not turn.private_session:
            return None
        from ..tools.long_memory import (
            NOTE_MAX_CHARS,
            _sqlite_path,
            _use_sqlite,
            looks_like_secret,
            note_key_for,
        )

        if not _use_sqlite():
            return None
        text = str(note or "").strip()
        if not text:
            return {"saved": False, "reason": "empty", "memory_id": ""}
        if len(text) > NOTE_MAX_CHARS:
            return {"saved": False, "reason": "too_long", "memory_id": ""}
        if looks_like_secret(text):
            return {"saved": False, "reason": "secret", "memory_id": ""}
        from .memory_access import MemoryAccessContext, ScopedMemoryStore
        from .memory_store import open_memory_store

        store = open_memory_store(_sqlite_path())
        try:
            context = MemoryAccessContext.from_turn(turn, private_session=True)
            scoped = ScopedMemoryStore(store, context)
            key = note_key_for(text)
            for record in scoped.records():
                if str(record.get("owner_id") or "") != turn.principal_id:
                    # Notes shared through read grants are readable but
                    # are not the principal's own records: they must not
                    # block (or stand in for) the principal's own save.
                    continue
                if note_key_for(str(record.get("note") or "")) == key:
                    # A repeated explicit marker still marks the existing
                    # record as user-pinned, matching the local store's
                    # duplicate handling in save_long_memory.
                    try:
                        scoped.set_pinned(
                            str(record.get("memory_id") or ""),
                            True,
                            expected_revision=int(record.get("revision") or 0),
                        )
                    except Exception:
                        pass
                    return {
                        "saved": False,
                        "reason": "duplicate",
                        "memory_id": str(record.get("memory_id") or ""),
                    }
            record = scoped.append(text, pinned=True)
            return {
                "saved": True,
                "reason": "saved",
                "memory_id": str(record.get("memory_id") or ""),
            }
        finally:
            store.close()
    except Exception:
        return None
