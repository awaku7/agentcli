"""Duplicate cleanup of long-term memory records (forgetting design, stage 3).

The background consolidation pass runs this alongside its extraction
work: records that state the same fact in different words — or an old
wording of a fact that has since changed — are merged, so the store
does not accumulate one row per phrasing. Cleanup never happens at
save time (that would slow every conversation turn and widen the
save failure surface); until the next consolidation pass, duplicates
simply stay.

The pass works in two stages, per the forgetting design. First a
deterministic narrowing picks candidate pairs. For now the pass
covers legacy (unscoped) records only, under the same condition as
expiry: a scoped record's text belongs to its author and its
audience, and until scoped authors have a notice and restore
surface of their own, scoped records are left out entirely — they
never pair, and their text is never sent to the judge. Within the
legacy shelf, pairs form only inside one owner/project scope (the
boundary ``long_memory._same_scope`` enforces for saves), and a
record whose note or aliases carry a likely secret never becomes
a candidate either: the pass runs unattended, so credential text
must not reach the judge model. A pair is a candidate when the
normalized note texts are equal (the save-time duplicate
normalization), when the records share a normalized alias, or when
the notes' containment reaches 0.6 — word tokens, or character
bigrams for scripts where whitespace is not a word boundary, with
clauses compared as well as whole notes so a combined note still
matches the split note holding one of its facts. Only then does
the model judge each pair: ``same`` fact, ``different`` facts,
``updated`` (the newer note replaces the older one's fact), or
``unknown``. ``different`` and ``unknown`` keep both records — the
pass must never fall on the side of deleting something it could
not tell apart. An empty or unparseable judge answer is not a
verdict at all: the pair stays unmarked and is retried on a later
pass (a pair that keeps coming back unanswered is given up on
after a few attempts, until a revision moves).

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
``dedup_judged_pairs``) with the revisions and pin states they
were judged at, so the same pair is not re-judged — and re-billed
— on every pass. A record whose revision moves (an edit, a
restore) reopens its pairs, and so does a pin change:
``set_pinned`` leaves revisions untouched, but the judge sees the
pins and the rules after a verdict depend on them (an ``updated``
pair with a pinned older record is kept, a ``same`` pair's
survivor is the pinned record), so a pair judged while a record
was pinned must be reconsidered once that pin is lifted — and
the other way round.
At most ``max_pairs`` pairs are judged per pass; the rest wait for
the next one.

Merged pairs are remembered separately (key
``dedup_merged_pairs``), each record's own normalized text at
merge time kept under its id: the judged-pair marks are pruned
when a record leaves the active set, so they cannot protect a
merge the user undid. When a merged record is restored, the pair
forms again — but as long as neither note's text has changed
since the merge, the pair is skipped without a judge call, so an
automatic pass never reverses a restore the user chose. The
protection follows merge chains: when three records merged
A -> B -> C in steps, restoring A pairs it with C, a pair that
was never merged directly, so the check walks the merge graph —
A and C stay protected while each note still carries the text
recorded for that record along the chain, and a text change on
either side reopens the pair. Merges are also announced like
expiries are, one line per merge through the pending notices, so
a wrong merge can be noticed and restored in the first place.

The verdict each merge landed under is recorded with it (key
``dedup_merge_verdicts``, keyed by loser id and fenced by the
loser's post-merge revision). A merge is duplicate cleanup, not
a deliberate forget: a loser retired under ``same`` carries
exactly the survivor's fact, so the forget-boundary readers
(past-session screening, profile extraction) must not treat its
text as forgotten while the survivor end of the merge chain is
still kept — deleting that survivor puts the loser's wording
back on the boundary with it. A loser retired under ``updated``
is a replacement: its fact was superseded, so it stays on the
boundary like a foreground supersede. Genuine forgets
(``deleted``) are never exempted.

A merge is recorded in full at the moment it lands, not at the
end of the pass: the merge record is written inside the merge
transaction itself, the judged-pair mark is saved pair by pair,
and the notice is queued per merge. The pass runs on a daemon
thread and a judge call can take a while, so the process ending
mid-pass is a realistic case — a merge that already landed must
not be left without its restore protection and its notice, and
pairs already judged must not be billed again on the next pass.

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
import re
import time
from typing import Any

from ..env_utils import env_get

#: Token containment at or above which two notes become candidates.
CONTAINMENT_THRESHOLD = 0.6

#: Default cap on pairs judged (one model call each) per pass.
MAX_PAIRS_PER_PASS = 10

_JUDGED_PAIRS_KEY = "dedup_judged_pairs"

_MERGED_PAIRS_KEY = "dedup_merged_pairs"

#: Metadata key for the verdict each merge landed under, as
#: ``{loser id: [loser revision after the merge, verdict, survivor
#: id]}``. The forget-boundary readers consult it: a loser retired
#: by a ``same`` merge was not forgotten — its fact still lives on
#: the survivor — so it must not suppress past-session excerpts or
#: profile items carrying that fact, while an ``updated`` loser's
#: fact was replaced and stays suppressed like any other
#: retirement. The exemption lasts only while the survivor end of
#: the chain is still kept: the reader follows the recorded
#: survivor links through later ``same`` merges, and a survivor
#: the user deleted (or replaced by an ``updated`` merge) puts the
#: loser's text back on the boundary, so a deleted fact cannot
#: resurface in its older wording. The revision fences the verdict
#: to that one retirement: a record restored and later retired
#: again (or deleted) has moved past the recorded revision, so a
#: stale verdict can never exempt a genuine forget. Written inside
#: the merge transaction, like the merge record itself, so it can
#: never be lost behind the merge.
_MERGE_VERDICTS_KEY = "dedup_merge_verdicts"

#: Marker stored in place of a verdict for a pair the judge call
#: answered with nothing parseable. Such a pair is not judged — it
#: is retried on later passes, up to the attempt cap.
_UNANSWERED = "unanswered"

#: How many passes may return no verdict for one pair before the
#: pair is left alone until a revision moves. Without a cap, a
#: pair the model systematically fails to answer would be re-billed
#: on every pass forever.
_MAX_UNANSWERED_ATTEMPTS = 3

_DISABLED = ("0", "false", "no", "off")

_VERDICTS = ("same", "different", "updated", "unknown")

_JUDGE_PROMPT = (
    "You are a memory deduplication judge. You are given two notes "
    "from a user's long-term memory, oldest first, each with the "
    "date its content last changed and whether the user pinned it "
    "as important. Decide how the two notes relate:\n"
    '- "same": the two notes carry exactly the same information, '
    'in different words. Answer "same" only when discarding '
    "either note loses nothing: every fact in both notes must be "
    "present in the note that stays. If either note holds a fact "
    "the other lacks — including when one note packs two facts "
    'and the other holds only one of them — that is not "same".\n'
    '- "updated": the newer note replaces or changes the fact in '
    "the older note (a move, a new job, a corrected detail). "
    'Answer "updated" only when every fact in the older note is '
    "either replaced by the newer note or still present in it. "
    "If the older note holds a fact that is still valid and the "
    'newer note lacks it, that is "different", not "updated".\n'
    '- "different": the notes state different facts, even if they '
    "are about the same topic — including whenever one note holds "
    "a fact the other lacks, without replacing it.\n"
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


def _newness(record: dict[str, Any]) -> tuple[float, float, int, int]:
    """Ordering key for "the newer one": content freshness first.

    ``updated_at`` advances on edits and restores — the changes
    that make a note's content newer — and stays put for pins,
    alias additions and projection touches, so it is the timestamp
    that says which wording is current. An older record edited
    most recently is the newer one; ordering by creation alone
    would retire its fresh content in favour of a stale record
    that merely happens to have been saved later. ``created_at``
    only breaks the tie between records whose content never moved
    after saving, then revision and row id.
    """
    created = float(record.get("created_at") or 0.0)
    updated = float(record.get("updated_at") or 0.0) or created
    return (
        updated,
        created,
        int(record.get("revision") or 0),
        int(record.get("id") or 0),
    )


#: Sentence punctuation a note's clauses are split on for the
#: clause-level containment comparison.
_CLAUSE_SPLIT_RE = re.compile(r"[、。・.!?！？;；\n]+")

#: One prepared text: (word tokens, character bigrams, uses-ngram).
_Grams = tuple[set[str], set[str], bool]

#: One prepared record: (record, normalized note key, normalized
#: alias keys, whole-note grams, per-clause grams).
_Prepared = tuple[dict[str, Any], str, set[str], _Grams, tuple[_Grams, ...]]


def _grams(text: str) -> _Grams:
    """The comparison sets for one text, mirroring memory_retrieval.

    Retrieval scores word tokens, except for scripts where
    whitespace is not a reliable word boundary (Japanese, Chinese,
    Korean, ...), where it falls back to character bigrams. The
    narrowing needs the same split: tokenizing a Japanese note on
    whitespace yields one giant token per sentence, so two wordings
    of the same fact would never reach the containment threshold.
    """
    from .memory_retrieval import _char_ngrams, _tokens, _uses_script_ngram

    return _tokens(text), _char_ngrams(text), _uses_script_ngram(text)


def _pick_grams(first: _Grams, second: _Grams) -> tuple[set[str], set[str]]:
    """Choose one comparable set per side for a pair of texts.

    If either side needs the bigram treatment, both sides use
    bigrams, so the sets stay comparable — the same rule retrieval
    applies when the query is in such a script.
    """
    if first[2] or second[2]:
        return first[1], second[1]
    return first[0], second[0]


def _containment(first: set[str], second: set[str]) -> float:
    if not first or not second:
        return 0.0
    return len(first & second) / min(len(first), len(second))


def _pair_score(first: _Prepared, second: _Prepared) -> float:
    """Best containment between two notes, whole and per clause.

    Whole-note containment alone misses the combined/split shape —
    one note packing two facts, another holding just one of them —
    because the packed note's extra words dilute the ratio (the
    address half of an address-and-phone note scores under the
    threshold against the address-only note). So the notes'
    clauses, split on sentence punctuation, are also compared
    pairwise and the best score wins: one strongly matching clause
    is enough to ask the judge, which sees both full notes and
    makes the actual call. Clause pairs whose smaller side has
    fewer than two grams are ignored — a two-character clause
    matching is too weak to spend a model call on.
    """
    first_set, second_set = _pick_grams(first[3], second[3])
    best = _containment(first_set, second_set)
    if len(first[4]) > 1 or len(second[4]) > 1:
        for first_clause in first[4]:
            for second_clause in second[4]:
                clause_first, clause_second = _pick_grams(first_clause, second_clause)
                if min(len(clause_first), len(clause_second)) < 2:
                    continue
                best = max(best, _containment(clause_first, clause_second))
    return best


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

    prepared: dict[tuple[str, str, str], list[_Prepared]] = {}
    for record in records:
        note = str(record.get("note") or "")
        alias_keys = {
            key
            for alias in record.get("aliases") or []
            if (key := note_key_for(str(alias)))
        }
        clauses = tuple(
            _grams(part) for part in _CLAUSE_SPLIT_RE.split(note) if part.strip()
        )
        prepared.setdefault(_scope_key(record), []).append(
            (record, note_key_for(note), alias_keys, _grams(note), clauses)
        )
    pairs: list[tuple[float, str, dict[str, Any], dict[str, Any]]] = []
    for group in prepared.values():
        for index, first in enumerate(group):
            for second in group[index + 1 :]:
                score: float | None = None
                if first[1] and first[1] == second[1]:
                    score = 1.0
                elif first[2] & second[2]:
                    score = 1.0
                else:
                    containment = _pair_score(first, second)
                    if containment >= CONTAINMENT_THRESHOLD:
                        score = containment
                if score is None:
                    continue
                low, high = sorted(
                    (first[0], second[0]),
                    key=lambda record: str(record.get("memory_id") or ""),
                )
                pair_key = f"{low.get('memory_id') or ''}|{high.get('memory_id') or ''}"
                pairs.append((score, pair_key, low, high))
    pairs.sort(key=lambda item: (-item[0], item[1]))
    return pairs


def _load_judged_pairs(store: Any, active_ids: set[str]) -> dict[str, list[Any]]:
    """Read the judged-pair marks, dropping pairs no longer active.

    The map is ``"idA|idB"`` (ids sorted) -> ``[revision_a,
    revision_b, verdict, pinned_a, pinned_b]``, or
    ``[revision_a, revision_b, "unanswered", attempts]`` for a
    pair whose judge calls have so far returned nothing parseable.
    The pin states ride in the verdict marks because a pin change
    leaves both revisions untouched yet can change the outcome:
    a verdict mark written before pin states were recorded (the
    old three-element form) carries no pins, so the caller treats
    it as stale and re-judges the pair once. A pair whose records
    left the active set can never form again, so its mark is
    pruned instead of letting the map grow with the store's
    history.
    """
    try:
        payload = json.loads(store.metadata_text(_JUDGED_PAIRS_KEY) or "{}")
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    judged: dict[str, list[Any]] = {}
    for pair_key, entry in payload.items():
        if not isinstance(entry, (list, tuple)) or len(entry) not in (3, 4, 5):
            continue
        ids = str(pair_key).split("|")
        if len(ids) != 2 or not all(part in active_ids for part in ids):
            continue
        try:
            mark: list[Any] = [int(entry[0]), int(entry[1]), str(entry[2])]
            if len(entry) in (4, 5):
                mark.append(int(entry[3]))
            if len(entry) == 5:
                mark.append(int(entry[4]))
        except Exception:
            continue
        judged[str(pair_key)] = mark
    return judged


def _load_merged_pairs(store: Any, known_ids: set[str]) -> dict[str, dict[str, str]]:
    """Read the merge records, dropping pairs whose records are gone.

    The map is ``"idA|idB"`` (ids sorted) -> ``{record id: that
    record's normalized note text at merge time}``. The text stays
    attached to its own record: a component-wide set of texts
    cannot tell which note a text belonged to, so a record edited
    to match its partner's merge-time text would look unchanged.
    Unlike the judged-pair marks this map is keyed on records in
    ANY state and pruned only when a record no longer exists at
    all: a merged record the user restored must stay protected,
    and a superseded record is by definition not active, so
    pruning by the active set would drop exactly the entries that
    matter.
    """
    try:
        payload = json.loads(store.metadata_text(_MERGED_PAIRS_KEY) or "{}")
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    merged: dict[str, dict[str, str]] = {}
    for pair_key, entry in payload.items():
        if not isinstance(entry, dict):
            continue
        ids = str(pair_key).split("|")
        if len(ids) != 2 or not all(part in known_ids for part in ids):
            continue
        if set(entry) != set(ids):
            continue
        merged[str(pair_key)] = {
            str(ids[0]): str(entry[ids[0]]),
            str(ids[1]): str(entry[ids[1]]),
        }
    return merged


def _merge_protects_restore(
    merged_pairs: dict[str, dict[str, str]],
    first_id: str,
    second_id: str,
    first_key: str,
    second_key: str,
) -> bool:
    """Whether a past merge protects this pair from being re-merged.

    The direct case is the pair that was itself merged, with both
    notes unchanged since. The chain case is a restored record
    pairing with the final survivor of a stepwise merge (A merged
    into B, B later into C, then A is restored and pairs with C):
    the pair itself was never merged, so the merge records are
    walked as a graph, and the pair is protected while each note
    still carries a text recorded for that very record along the
    chain that connects them. The texts stay attached to their
    records: a note edited to match its partner's merge-time text
    HAS changed since its own merge, so the pair reopens — the
    same rule the direct case applies.
    """
    pair_key = f"{first_id}|{second_id}"
    direct = merged_pairs.get(pair_key)
    if (
        direct is not None
        and direct.get(first_id) == first_key
        and direct.get(second_id) == second_key
    ):
        return True
    neighbours: dict[str, set[str]] = {}
    for merged_key in merged_pairs:
        ids = merged_key.split("|")
        if len(ids) != 2:
            continue
        neighbours.setdefault(ids[0], set()).add(ids[1])
        neighbours.setdefault(ids[1], set()).add(ids[0])
    connected: set[str] = set()
    frontier = [first_id]
    while frontier:
        current = frontier.pop()
        if current in connected:
            continue
        connected.add(current)
        frontier.extend(neighbours.get(current, ()))
    if second_id not in connected:
        return False
    recorded_by_id: dict[str, set[str]] = {}
    for merged_key, texts in merged_pairs.items():
        ids = merged_key.split("|")
        if len(ids) == 2 and ids[0] in connected and ids[1] in connected:
            for record_id, text in texts.items():
                recorded_by_id.setdefault(record_id, set()).add(text)
    return first_key in recorded_by_id.get(
        first_id, set()
    ) and second_key in recorded_by_id.get(second_id, set())


def _parse_verdict(raw_response: str) -> str | None:
    """Parse the judge response; None when there is no verdict in it.

    An empty or unparseable answer is not the model saying
    "unknown" — it is the model not answering at all (a reasoning
    model that spent its whole budget thinking, a truncated call).
    The caller keeps the two apart: a parsed ``unknown`` is a
    judgement and is marked, while no verdict leaves the pair
    unmarked so a later pass can ask again.
    """
    cleaned = str(raw_response or "").strip()
    if not cleaned:
        return None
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
        return None
    if isinstance(payload, dict):
        verdict = str(payload.get("verdict") or "").strip().lower()
        if verdict in _VERDICTS:
            return verdict
    return None


def _last_changed_date(record: dict[str, Any]) -> str:
    """The date the note's content last changed (the _newness date)."""
    stamp = float(record.get("updated_at") or 0.0) or float(
        record.get("created_at") or 0.0
    )
    try:
        return time.strftime("%Y-%m-%d", time.gmtime(stamp))
    except Exception:
        return "unknown date"


def _judge_pair(
    provider: Any,
    client: Any,
    model_name: str,
    older: dict[str, Any],
    newer: dict[str, Any],
) -> str | None:
    """Ask the model how two notes relate (oldest first).

    Returns the verdict, or None when the response held no usable
    verdict. The token budget is the profile manager's answer
    margin: reasoning models spend tokens thinking before they
    answer, and a tight budget comes back empty — which must not
    be mistaken for a judgement.
    """
    from ..profile_manager import _PROFILE_ANSWER_TOKENS, _llm_simple_text

    user_prompt = (
        f"NOTE 1 (last changed {_last_changed_date(older)}, "
        f"pinned: {'yes' if older.get('pinned') else 'no'}):\n"
        f"{older.get('note') or ''}\n\n"
        f"NOTE 2 (last changed {_last_changed_date(newer)}, "
        f"pinned: {'yes' if newer.get('pinned') else 'no'}):\n"
        f"{newer.get('note') or ''}"
    )
    raw_response = _llm_simple_text(
        provider=provider,
        client=client,
        model_name=model_name,
        system_prompt=_JUDGE_PROMPT,
        user_prompt=user_prompt,
        max_tokens=_PROFILE_ANSWER_TOKENS,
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
    time-independent (the judge sees the records' own dates). A pair
    the model call fails on aborts the pass quietly — merges
    already landed stay landed, and nothing further is marked.
    """
    merged: list[dict[str, Any]] = []
    try:
        if not dedup_enabled() or client is None:
            return []
        from ..tools.long_memory import _sqlite_path, is_sqlite_backend, note_key_for
        from ..utils.secret_mask import contains_secret
        from .memory_expiry import _is_legacy_record

        if not is_sqlite_backend():
            return []
        from .memory_store import open_memory_store

        def _carries_secret(record: dict[str, Any]) -> bool:
            # A record holding a likely credential (saved before
            # the save paths learned to refuse them, say) must never
            # be sent to the judge model by an unattended pass.
            if contains_secret(str(record.get("note") or "")):
                return True
            return any(
                contains_secret(str(alias)) for alias in record.get("aliases") or []
            )

        store = open_memory_store(_sqlite_path())
        try:

            def _persist_judged() -> None:
                # Save the judged-pair marks after every pair, not
                # at the end of the pass: if the process ends
                # mid-pass, the pairs already judged keep their
                # marks and are not billed again on the next pass.
                # The stored map is re-read and merged into rather
                # than overwritten from the snapshot this pass
                # started with, so marks another process wrote in
                # the meantime survive; the only stored entries
                # dropped are pairs that can no longer form — a
                # side this pass retired, or a record that is no
                # longer active.
                try:
                    try:
                        stored = json.loads(
                            store.metadata_text(_JUDGED_PAIRS_KEY) or "{}"
                        )
                    except Exception:
                        stored = {}
                    if not isinstance(stored, dict):
                        stored = {}
                    merged_marks: dict[str, Any] = {}
                    for stored_key, stored_value in stored.items():
                        stored_ids = str(stored_key).split("|")
                        if len(stored_ids) != 2:
                            continue
                        if any(
                            part in retired or part not in active_ids
                            for part in stored_ids
                        ):
                            continue
                        merged_marks[str(stored_key)] = stored_value
                    merged_marks.update(judged)
                    store.set_metadata_text(
                        _JUDGED_PAIRS_KEY,
                        json.dumps(merged_marks, ensure_ascii=False, sort_keys=True),
                    )
                except Exception:
                    pass

            def _record_notice(loser: dict[str, Any], survivor: dict[str, Any]) -> None:
                # Queue the merge's notice the moment the merge
                # lands, not at the end of the pass: a merge the
                # process ends after must not stay silent. Only
                # legacy records are announced — the same filter
                # expiry applies; scoped records never reach this
                # pass at all, but the check keeps the invariant
                # local.
                try:
                    from .memory_consolidation import record_pending_dedup_notice

                    if _is_legacy_record(loser):
                        record_pending_dedup_notice(
                            [
                                (
                                    str(loser.get("note") or ""),
                                    str(survivor.get("note") or ""),
                                )
                            ]
                        )
                except Exception:
                    pass

            records = [
                record
                for record in store.records()
                if str(record.get("memory_id") or "")
                and _is_legacy_record(record)
                and not _carries_secret(record)
            ]
            active_ids = {str(record["memory_id"]) for record in records}
            known_ids = {
                str(record["memory_id"])
                for record in store.records(include_inactive=True)
                if str(record.get("memory_id") or "")
            }
            judged = _load_judged_pairs(store, active_ids)
            merged_pairs = _load_merged_pairs(store, known_ids)
            retired: set[str] = set()
            judged_count = 0
            unanswered_count = 0
            for _score, pair_key, first, second in _candidate_pairs(records):
                if judged_count >= max_pairs or unanswered_count >= max_pairs:
                    break
                first_id = str(first.get("memory_id") or "")
                second_id = str(second.get("memory_id") or "")
                if first_id in retired or second_id in retired:
                    # One side was merged away earlier in this pass;
                    # the pair no longer exists as two active records.
                    continue
                if _merge_protects_restore(
                    merged_pairs,
                    first_id,
                    second_id,
                    note_key_for(str(first.get("note") or "")),
                    note_key_for(str(second.get("note") or "")),
                ):
                    # This pair was merged once — directly, or as
                    # the ends of a merge chain — and the loser was
                    # restored, with neither note's text changed
                    # since: the user chose to keep both, so the
                    # pair is skipped without spending a judge call.
                    # A text change on either side reopens it.
                    continue
                first_revision = int(first.get("revision") or 0)
                second_revision = int(second.get("revision") or 0)
                first_pinned = bool(first.get("pinned"))
                second_pinned = bool(second.get("pinned"))
                unanswered_attempts = 0
                stored = judged.get(pair_key)
                if (
                    stored is not None
                    and stored[0] == first_revision
                    and stored[1] == second_revision
                ):
                    if stored[2] == _UNANSWERED:
                        unanswered_attempts = int(stored[3]) if len(stored) > 3 else 1
                        if unanswered_attempts >= _MAX_UNANSWERED_ATTEMPTS:
                            # The judge kept returning nothing usable
                            # for this pair: leave it alone until a
                            # revision moves.
                            continue
                    elif (
                        len(stored) >= 5
                        and int(stored[3]) == int(first_pinned)
                        and int(stored[4]) == int(second_pinned)
                    ):
                        # Judged at these very revisions and pin
                        # states already: do not spend another model
                        # call on the pair. A pin change leaves the
                        # revisions untouched, so it is checked
                        # separately — an ``updated`` pair kept only
                        # because its older record was pinned must
                        # be reconsidered once the pin is lifted.
                        # A mark without pin states (written before
                        # they were recorded) cannot prove the pins
                        # still match, so it falls through and the
                        # pair is re-judged once.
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
                if verdict is None:
                    # No verdict came back: the pair is NOT judged.
                    # Count the attempt so a later pass retries it,
                    # up to the attempt cap, and keep it out of the
                    # judged budget so one unanswering pair cannot
                    # starve the pairs behind it.
                    unanswered_count += 1
                    judged[pair_key] = [
                        first_revision,
                        second_revision,
                        _UNANSWERED,
                        unanswered_attempts + 1,
                    ]
                    _persist_judged()
                    continue
                judged_count += 1
                judged[pair_key] = [
                    first_revision,
                    second_revision,
                    verdict,
                    int(first_pinned),
                    int(second_pinned),
                ]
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
                    # being re-judged until a revision or a pin
                    # moves — unpinning the older record reopens it.
                if survivor is None or loser is None:
                    _persist_judged()
                    continue
                merged_texts = {
                    str(loser.get("memory_id") or ""): note_key_for(
                        str(loser.get("note") or "")
                    ),
                    str(survivor.get("memory_id") or ""): note_key_for(
                        str(survivor.get("note") or "")
                    ),
                }
                try:
                    landed = store.mark_superseded(
                        str(loser.get("memory_id") or ""),
                        str(survivor.get("memory_id") or ""),
                        expected_loser_revision=int(loser.get("revision") or 0),
                        expected_survivor_revision=int(survivor.get("revision") or 0),
                        expected_loser_pinned=bool(loser.get("pinned")),
                        expected_survivor_pinned=bool(survivor.get("pinned")),
                        metadata_entry=(_MERGED_PAIRS_KEY, pair_key, merged_texts),
                        metadata_entries=(
                            (
                                _MERGE_VERDICTS_KEY,
                                str(loser.get("memory_id") or ""),
                                [
                                    int(loser.get("revision") or 0) + 1,
                                    verdict,
                                    str(survivor.get("memory_id") or ""),
                                ],
                            ),
                        ),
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
                # The merge record itself was already written by
                # mark_superseded, inside the merge transaction;
                # this in-memory copy only serves the restore
                # protection checks of the pairs still to come in
                # this pass.
                merged_pairs[pair_key] = merged_texts
                merged.append(
                    {
                        "survivor": str(survivor.get("memory_id") or ""),
                        "loser": str(loser.get("memory_id") or ""),
                        "verdict": verdict,
                    }
                )
                _persist_judged()
                _record_notice(loser, survivor)
            # The judged marks were saved pair by pair above; this
            # final write catches any mark set since the last save
            # and drops stored marks for pairs this pass retired.
            # The merged pairs are NOT written here: each merge
            # record already landed inside its merge transaction,
            # and overwriting the whole map from the snapshot read
            # at the start of the pass could erase a merge another
            # process recorded in the meantime.
            _persist_judged()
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
