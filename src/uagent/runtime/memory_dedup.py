"""Duplicate cleanup of long-term memory records (forgetting design, stage 3).

The background consolidation pass runs this alongside its extraction
work: records that state the same fact in different words — or an old
wording of a fact that has since changed — are merged, so the store
does not accumulate one row per phrasing. Cleanup never happens at
save time (that would slow every conversation turn and widen the
save failure surface); until the next consolidation pass, duplicates
simply stay.

The pass works in two stages, per the forgetting design. First a
deterministic narrowing picks candidate pairs inside one scope —
never across scopes, since the same words in a personal record and
a project record are different facts owned by different audiences.
A pair is a candidate when the normalized note texts are equal (the
save-time duplicate normalization), when the records share a
normalized alias, or when the notes' token containment reaches 0.6.
Only then does the model judge each pair: ``same`` fact,
``different`` facts, ``updated`` (the newer note replaces the older
one's fact), or ``unknown``. ``different`` and ``unknown`` keep both
records — the pass must never fall on the side of deleting something
it could not tell apart.

The survivor rule is fixed: for ``same``, the pinned record wins,
else the newer one; for ``updated``, the newer one wins. The loser
becomes ``superseded`` and its aliases move to the survivor, so the
phrasings that used to find the retired fact keep finding it. One
exception, decided by the owner on 2027-01-02: when the older record
of an ``updated`` pair is pinned, both records are kept — a pin is
the user's explicit "do not forget this", and an automatic pass
must not retire a pinned record just because a newer wording
appeared.

Judged pairs are remembered in ``memory_metadata`` (key
``dedup_judged_pairs``) with the revisions they were judged at, so
the same pair is not re-judged — and re-billed — on every pass. A
record whose revision moves (an edit, a restore) reopens its pairs.
At most ``max_pairs`` pairs are judged per pass; the rest wait for
the next one.

The pass operates on the SQLite store only: the merge is a
revision-checked transaction in that store, and the JSONL backend
has no equivalent. Unlike expiry, dedup does not depend on usage
recording, so projection being disabled does not stop it. Opt out
with ``UAGENT_MEMORY_DEDUP=0`` (or the master ``UAGENT_MEMORY=0``);
the consolidation opt-out stops the pass too, since dedup only ever
rides along with a consolidation pass.

Every failure is swallowed: dedup is background bookkeeping and
must never disturb a conversation turn. A failed pass simply leaves
the duplicates for the next one.
"""

from __future__ import annotations

import json
import time
from typing import Any

from ..env_utils import env_get

#: Token containment at or above which two notes become candidates.
CONTAINMENT_THRESHOLD = 0.6

#: Default cap on pairs judged (one model call each) per pass.
MAX_PAIRS_PER_PASS = 10

_JUDGED_PAIRS_KEY = "dedup_judged_pairs"

_DISABLED = ("0", "false", "no", "off")

_VERDICTS = ("same", "different", "updated", "unknown")

_JUDGE_PROMPT = (
    "You are a memory deduplication judge. You are given two notes "
    "from a user's long-term memory, oldest first, each with the "
    "date it was saved and whether the user pinned it as important. "
    "Decide how the two notes relate:\n"
    '- "same": both notes state the same fact, in different words.\n'
    '- "updated": the newer note replaces or changes the fact in '
    "the older note (a move, a new job, a corrected detail).\n"
    '- "different": the notes state different facts, even if they '
    "are about the same topic.\n"
    '- "unknown": you cannot tell.\n'
    "You MUST respond ONLY with a valid JSON object matching this "
    "schema:\n"
    '{"verdict": "same"}\n'
    'The verdict value must be one of "same", "different", '
    '"updated", "unknown".'
)


def dedup_enabled() -> bool:
    """Whether the duplicate-cleanup pass is active."""
    master = (env_get("UAGENT_MEMORY") or "").strip().lower()
    if master in _DISABLED:
        return False
    value = (env_get("UAGENT_MEMORY_DEDUP") or "1").strip().lower()
    return value not in _DISABLED


def _scope_key(record: dict[str, Any]) -> tuple[str, str, str]:
    """The scope a record belongs to; pairs form only within one key.

    The project is part of every key: retrieval is project-filtered,
    so merging across projects would leave one project without its
    memory. Legacy records also keep the owner boundary that
    ``long_memory._same_scope`` enforces for saves — the same note
    under another owner is a different fact.
    """
    audience = str(record.get("audience_type") or "legacy")
    project = str(record.get("project") or "")
    if audience == "legacy":
        return ("legacy", str(record.get("owner") or ""), project)
    return (audience, str(record.get("audience_id") or ""), project)


def _newness(record: dict[str, Any]) -> tuple[float, int, int]:
    """Ordering key for "the newer one": creation, then revision, then id."""
    return (
        float(record.get("created_at") or 0.0),
        int(record.get("revision") or 0),
        int(record.get("id") or 0),
    )


def _candidate_pairs(
    records: list[dict[str, Any]],
) -> list[tuple[float, str, dict[str, Any], dict[str, Any]]]:
    """Narrow the active records to candidate duplicate pairs.

    Deterministic only — this stage never decides, it just picks the
    pairs worth a model call. Returns (score, pair key, first,
    second) tuples with the two records ordered by memory id, sorted
    by score descending (exact and alias matches count as 1.0), then
    by pair key, so every pass works the same pairs in the same
    order.
    """
    from ..tools.long_memory import note_key_for
    from .memory_retrieval import _tokens

    prepared: dict[
        tuple[str, str, str], list[tuple[dict[str, Any], str, set[str], set[str]]]
    ] = {}
    for record in records:
        note = str(record.get("note") or "")
        alias_keys = {
            key
            for alias in record.get("aliases") or []
            if (key := note_key_for(str(alias)))
        }
        prepared.setdefault(_scope_key(record), []).append(
            (record, note_key_for(note), alias_keys, _tokens(note))
        )
    pairs: list[tuple[float, str, dict[str, Any], dict[str, Any]]] = []
    for group in prepared.values():
        for index, (first, first_key, first_aliases, first_tokens) in enumerate(group):
            for second, second_key, second_aliases, second_tokens in group[index + 1 :]:
                score: float | None = None
                if first_key and first_key == second_key:
                    score = 1.0
                elif first_aliases & second_aliases:
                    score = 1.0
                elif first_tokens and second_tokens:
                    containment = len(first_tokens & second_tokens) / min(
                        len(first_tokens), len(second_tokens)
                    )
                    if containment >= CONTAINMENT_THRESHOLD:
                        score = containment
                if score is None:
                    continue
                low, high = sorted(
                    (first, second),
                    key=lambda record: str(record.get("memory_id") or ""),
                )
                pair_key = f"{low.get('memory_id') or ''}|{high.get('memory_id') or ''}"
                pairs.append((score, pair_key, low, high))
    pairs.sort(key=lambda item: (-item[0], item[1]))
    return pairs


def _load_judged_pairs(store: Any, active_ids: set[str]) -> dict[str, list[Any]]:
    """Read the judged-pair marks, dropping pairs no longer active.

    The map is ``"idA|idB"`` (ids sorted) -> ``[revision_a,
    revision_b, verdict]``. A pair whose records left the active set
    can never form again, so its mark is pruned instead of letting
    the map grow with the store's history.
    """
    try:
        payload = json.loads(store.metadata_text(_JUDGED_PAIRS_KEY) or "{}")
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    judged: dict[str, list[Any]] = {}
    for pair_key, entry in payload.items():
        if not isinstance(entry, (list, tuple)) or len(entry) != 3:
            continue
        ids = str(pair_key).split("|")
        if len(ids) != 2 or not all(part in active_ids for part in ids):
            continue
        try:
            judged[str(pair_key)] = [int(entry[0]), int(entry[1]), str(entry[2])]
        except Exception:
            continue
    return judged


def _parse_verdict(raw_response: str) -> str:
    """Parse the judge response; anything unusable counts as unknown."""
    cleaned = str(raw_response or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        payload = json.loads(cleaned)
    except Exception:
        return "unknown"
    if isinstance(payload, dict):
        verdict = str(payload.get("verdict") or "").strip().lower()
        if verdict in _VERDICTS:
            return verdict
    return "unknown"


def _saved_date(record: dict[str, Any]) -> str:
    try:
        return time.strftime(
            "%Y-%m-%d", time.gmtime(float(record.get("created_at") or 0.0))
        )
    except Exception:
        return "unknown date"


def _judge_pair(
    provider: Any,
    client: Any,
    model_name: str,
    older: dict[str, Any],
    newer: dict[str, Any],
) -> str:
    """Ask the model how two notes relate (oldest first)."""
    from ..profile_manager import _llm_simple_text

    user_prompt = (
        f"NOTE 1 (saved {_saved_date(older)}, "
        f"pinned: {'yes' if older.get('pinned') else 'no'}):\n"
        f"{older.get('note') or ''}\n\n"
        f"NOTE 2 (saved {_saved_date(newer)}, "
        f"pinned: {'yes' if newer.get('pinned') else 'no'}):\n"
        f"{newer.get('note') or ''}"
    )
    raw_response = _llm_simple_text(
        provider=provider,
        client=client,
        model_name=model_name,
        system_prompt=_JUDGE_PROMPT,
        user_prompt=user_prompt,
        max_tokens=200,
        temperature=0.0,
    )
    return _parse_verdict(raw_response)


def run_dedup_pass(
    provider: Any,
    client: Any,
    model_name: str,
    *,
    now: float | None = None,
    max_pairs: int = MAX_PAIRS_PER_PASS,
) -> list[dict[str, Any]]:
    """Merge duplicate records in the SQLite memory store, once.

    Returns one dict per pair actually merged, with the survivor and
    loser memory ids and the verdict that merged them. ``now`` is
    accepted for symmetry with the expiry pass; the pass itself is
    time-independent (the judge sees the records' own saved dates).
    A pair the model call fails on aborts the pass quietly — merges
    already landed stay landed, and nothing further is marked.
    """
    merged: list[dict[str, Any]] = []
    try:
        if not dedup_enabled() or client is None:
            return []
        from ..tools.long_memory import _sqlite_path, is_sqlite_backend

        if not is_sqlite_backend():
            return []
        from .memory_store import open_memory_store

        store = open_memory_store(_sqlite_path())
        try:
            records = [
                record
                for record in store.records()
                if str(record.get("memory_id") or "")
            ]
            active_ids = {str(record["memory_id"]) for record in records}
            judged = _load_judged_pairs(store, active_ids)
            retired: set[str] = set()
            judged_count = 0
            for _score, pair_key, first, second in _candidate_pairs(records):
                if judged_count >= max_pairs:
                    break
                first_id = str(first.get("memory_id") or "")
                second_id = str(second.get("memory_id") or "")
                if first_id in retired or second_id in retired:
                    # One side was merged away earlier in this pass;
                    # the pair no longer exists as two active records.
                    continue
                first_revision = int(first.get("revision") or 0)
                second_revision = int(second.get("revision") or 0)
                stored = judged.get(pair_key)
                if (
                    stored is not None
                    and stored[0] == first_revision
                    and stored[1] == second_revision
                ):
                    # Judged at these very revisions already: do not
                    # spend another model call on the same pair.
                    continue
                older, newer = (
                    (first, second)
                    if _newness(first) <= _newness(second)
                    else (second, first)
                )
                try:
                    verdict = _judge_pair(provider, client, model_name, older, newer)
                except Exception:
                    # The provider call itself failed: abort the pass
                    # quietly, marking nothing further.
                    break
                judged_count += 1
                judged[pair_key] = [first_revision, second_revision, verdict]
                survivor: dict[str, Any] | None = None
                loser: dict[str, Any] | None = None
                if verdict == "same":
                    if bool(first.get("pinned")) != bool(second.get("pinned")):
                        survivor = first if first.get("pinned") else second
                    else:
                        survivor = newer
                    loser = second if survivor is first else first
                elif verdict == "updated":
                    if not older.get("pinned"):
                        survivor, loser = newer, older
                    # A pinned older record is never auto-superseded
                    # by an update (owner decision, 2027-01-02): the
                    # pair is kept, and the mark above keeps it from
                    # being re-judged until a revision moves.
                if survivor is None or loser is None:
                    continue
                try:
                    landed = store.mark_superseded(
                        str(loser.get("memory_id") or ""),
                        str(survivor.get("memory_id") or ""),
                        expected_loser_revision=int(loser.get("revision") or 0),
                        expected_survivor_revision=int(survivor.get("revision") or 0),
                        expected_loser_pinned=bool(loser.get("pinned")),
                        expected_survivor_pinned=bool(survivor.get("pinned")),
                    )
                except Exception:
                    landed = False
                if not landed:
                    # The records changed under the pass: skip the
                    # pair quietly and drop the judged mark just
                    # set. A revision change reopens the pair on
                    # its own (the mark holds the revisions read
                    # here), but a pin change leaves revisions
                    # untouched — keeping the mark would suppress
                    # the pair forever even though the merge never
                    # landed and the decision may now differ.
                    judged.pop(pair_key, None)
                    continue
                retired.add(str(loser.get("memory_id") or ""))
                merged.append(
                    {
                        "survivor": str(survivor.get("memory_id") or ""),
                        "loser": str(loser.get("memory_id") or ""),
                        "verdict": verdict,
                    }
                )
            try:
                store.set_metadata_text(
                    _JUDGED_PAIRS_KEY,
                    json.dumps(judged, ensure_ascii=False, sort_keys=True),
                )
            except Exception:
                pass
        finally:
            store.close()
    except Exception:
        return merged
    return merged


__all__ = [
    "CONTAINMENT_THRESHOLD",
    "MAX_PAIRS_PER_PASS",
    "dedup_enabled",
    "run_dedup_pass",
]
