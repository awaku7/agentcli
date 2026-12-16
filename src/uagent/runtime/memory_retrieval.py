"""Read-only shadow retrieval for legacy personal and shared memories.

This module deliberately does not write memory stores or alter model input.  It
adapts existing records into provider-neutral ``ContextCandidate`` instances
and returns diagnostics that can be compared with the current retrieval path.
The references emitted here are temporary snapshot references, not durable
memory IDs.
"""

from __future__ import annotations

from collections import Counter
import json
import math
import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Any, Literal, Sequence

from ..env_utils import env_get
from .active_context import ContextCandidate
from .memory_query import build_memory_retrieval_query

MemoryScope = Literal["personal", "shared"]

_TOKEN_RE = re.compile(r"[\w][\w./:#@+-]*", re.UNICODE)
_SCRIPT_NGRAM_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
    r"\u0e00-\u0e7f\u0e80-\u0eff\u1780-\u17ff\u1000-\u109f]"
)
_RELATIVE_RELEVANCE_RATIO = 0.60
_DISCRIMINATIVE_RELEVANCE_RATIO = 0.75


@dataclass(frozen=True)
class MemoryShadowDiagnostic:
    """A metadata-only explanation for one shadow retrieval decision."""

    index: int
    action: Literal["candidate", "exclude"]
    reason: str
    item_id: str
    scope_status: str
    relevance: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "action": self.action,
            "reason": self.reason,
            "item_id": self.item_id,
            "scope_status": self.scope_status,
            "relevance": self.relevance,
        }


@dataclass(frozen=True)
class MemoryShadowResult:
    """Read-only shadow output; no field contains the memory note body."""

    candidates: list[ContextCandidate]
    diagnostics: list[MemoryShadowDiagnostic]
    total_records: int
    eligible_records: int
    excluded_records: int

    def to_dict(self) -> dict[str, Any]:
        """Return diagnostics without copying memory text into telemetry."""
        return {
            "candidate_ids": [candidate.item_id for candidate in self.candidates],
            "candidate_count": len(self.candidates),
            "total_records": self.total_records,
            "eligible_records": self.eligible_records,
            "excluded_records": self.excluded_records,
            "diagnostics": [item.to_dict() for item in self.diagnostics],
        }


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split()).strip()


def _field(record: dict[str, Any], *names: str) -> str:
    for name in names:
        value = _clean(record.get(name))
        if value:
            return value
    return ""


def _record_aliases(record: dict[str, Any]) -> list[str]:
    """Return the record's stored alternative phrasings, if any.

    Aliases arrive either as a list (SQLite rows are decoded on read,
    JSONL records store the list directly) or as a raw JSON string from
    other producers; anything else means the record has no aliases.
    """
    raw: Any = record.get("aliases")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(raw, (list, tuple)):
        return []
    return [text for item in raw if (text := _clean(item))]


def _normalized_text(value: str) -> str:
    return unicodedata.normalize("NFKC", _clean(value)).casefold()


def _phrase_key(value: str) -> str:
    normalized = _normalized_text(value)
    return "".join(
        char for char in normalized if not unicodedata.category(char).startswith("P")
    )


def _phrase_match(query: str, note: str) -> bool:
    query_parts = [_clean(part) for part in str(query or "").splitlines()]
    query_parts = [part for part in query_parts if part]
    if len(query_parts) > 1:
        return any(_phrase_match(part, note) for part in query_parts)
    query_key = _phrase_key(query)
    note_key = _phrase_key(note)
    return bool(query_key and query_key in note_key)


def _uses_script_ngram(value: str) -> bool:
    return bool(_SCRIPT_NGRAM_RE.search(_normalized_text(value)))


def _tokens(value: str) -> set[str]:
    return {token.casefold() for token in _TOKEN_RE.findall(value)}


def _char_ngrams(value: str, size: int = 2) -> set[str]:
    compact = "".join(_phrase_key(value).split())
    if not compact:
        return set()
    if len(compact) < size:
        return {compact}
    return {compact[pos : pos + size] for pos in range(len(compact) - size + 1)}


def _relevance(query: str, note: str) -> float:
    """Return deterministic lexical relevance without an importance fallback."""
    query_parts = [_clean(part) for part in str(query or "").splitlines()]
    query_parts = [part for part in query_parts if part]
    if len(query_parts) > 1:
        return max(_relevance(part, note) for part in query_parts)
    normalized_query = _normalized_text(query)
    normalized_note = _normalized_text(note)
    if not normalized_query:
        return 0.5
    if _phrase_match(normalized_query, normalized_note):
        return 1.0

    query_tokens = _tokens(normalized_query)
    note_tokens = _tokens(normalized_note)
    token_score = (
        len(query_tokens & note_tokens) / len(query_tokens) if query_tokens else 0.0
    )
    if token_score > 0.0 and not _uses_script_ngram(normalized_query):
        return token_score
    # Character n-grams are a language-independent fallback for scripts where
    # whitespace is not a reliable word boundary. Incidental English bigrams
    # must not make an unrelated record a candidate.
    if not _uses_script_ngram(normalized_query):
        return 0.0

    query_ngrams = _char_ngrams(normalized_query)
    note_ngrams = _char_ngrams(normalized_note)
    ngram_score = (
        len(query_ngrams & note_ngrams) / len(query_ngrams) if query_ngrams else 0.0
    )
    return max(token_score, ngram_score)


_QueryPrefilterPart = tuple[str, str, set[str], set[str], bool]


def _build_query_prefilter(query: str) -> tuple[_QueryPrefilterPart, ...]:
    """Precompute a conservative lexical superset test for one query."""
    parts = [_clean(part) for part in str(query or "").splitlines()]
    parts = [part for part in parts if part]
    if not parts:
        # Empty queries retain the existing neutral relevance fallback.
        return (("", "", set(), set(), False),)
    prepared: list[_QueryPrefilterPart] = []
    for part in parts:
        normalized = _normalized_text(part)
        uses_script_ngram = _uses_script_ngram(normalized)
        prepared.append(
            (
                normalized,
                _phrase_key(part),
                _tokens(normalized),
                _char_ngrams(normalized) if uses_script_ngram else set(),
                uses_script_ngram,
            )
        )
    return tuple(prepared)


def _may_match_query_prefilter(
    note: str, query_parts: tuple[_QueryPrefilterPart, ...]
) -> bool:
    """Return a no-false-negative lexical superset before full scoring.

    A false result guarantees that phrase, token, and script n-gram matching
    cannot give the note positive relevance. False positives are passed to the
    normal scorer, which remains authoritative for candidate decisions.
    """
    normalized_note = _normalized_text(note)
    phrase_note = "".join(
        char
        for char in normalized_note
        if not unicodedata.category(char).startswith("P")
    )
    compact_note = (
        "".join(phrase_note.split()) if any(part[4] for part in query_parts) else ""
    )
    for (
        normalized_query,
        phrase_query,
        tokens,
        ngrams,
        uses_script_ngram,
    ) in query_parts:
        if not normalized_query:
            return True
        if phrase_query and phrase_query in phrase_note:
            return True
        if any(token in normalized_note for token in tokens):
            return True
        if uses_script_ngram and any(ngram in compact_note for ngram in ngrams):
            return True
    return False


def _discriminative_relevance(
    query: str, note: str, candidate_notes: Sequence[str]
) -> float:
    corpus_ngrams = [_char_ngrams(item) for item in candidate_notes]
    document_frequency = Counter(
        ngram for item_ngrams in corpus_ngrams for ngram in item_ngrams
    )
    return _discriminative_relevance_from_stats(
        query, _char_ngrams(note), document_frequency, len(corpus_ngrams)
    )


def _discriminative_relevance_from_stats(
    query: str,
    note_ngrams: set[str],
    document_frequency: dict[str, int] | Counter[str],
    corpus_size: int,
) -> float:
    query_parts = [_clean(part) for part in str(query or "").splitlines()]
    query_parts = [part for part in query_parts if part]
    if len(query_parts) > 1:
        return max(
            _discriminative_relevance_from_stats(
                part, note_ngrams, document_frequency, corpus_size
            )
            for part in query_parts
        )

    query_ngrams = _char_ngrams(query)
    if not query_ngrams:
        return 0.0
    weights: dict[str, float] = {}
    for ngram in query_ngrams:
        frequency = document_frequency.get(ngram, 0)
        weights[ngram] = math.log((corpus_size + 1) / (frequency + 1)) + 1.0
    denominator = sum(weights.values())
    if denominator <= 0.0:
        return 0.0
    numerator = sum(weight for ngram, weight in weights.items() if ngram in note_ngrams)
    return numerator / denominator


def _mark_excluded_candidates(
    diagnostics: list[MemoryShadowDiagnostic],
    item_ids: set[str],
    reason: str,
) -> list[MemoryShadowDiagnostic]:
    if not item_ids:
        return diagnostics
    return [
        (
            MemoryShadowDiagnostic(
                index=item.index,
                action="exclude",
                reason=reason,
                item_id=item.item_id,
                scope_status=item.scope_status,
                relevance=item.relevance,
            )
            if item.action == "candidate" and item.item_id in item_ids
            else item
        )
        for item in diagnostics
    ]


def _snapshot_id(scope: MemoryScope, index: int, revision: str) -> str:
    revision_part = _clean(revision) or "unknown"
    # This is intentionally position/revision based.  It must not be treated
    # as a durable source ID because legacy SQLite replace can reindex records.
    return f"memory-shadow:{revision_part}:{scope}:{index}"


def shadow_retrieve_memories(
    records: Sequence[dict[str, Any]],
    *,
    query: str = "",
    scope: MemoryScope,
    owner: str = "",
    project: str = "",
    backend_revision: str = "",
    max_candidates: int = 20,
    allow_legacy_unknown: bool = True,
    project_ranked: bool = False,
) -> MemoryShadowResult:
    """Retrieve eligible memory candidates without changing runtime input.

    ``scope`` is required so personal and shared records cannot be silently
    promoted into one another.  Missing owner/project metadata is retained as
    ``legacy_unknown`` for shadow visibility, but is never inferred or changed.
    Set ``allow_legacy_unknown=False`` for an actual projection that must not
    use records whose owner or project boundary cannot be verified.

    With ``project_ranked=True`` the project stops being a boundary: a
    record tagged with another project stays eligible, a record with no
    project is not rejected for that reason alone, and candidates are
    ordered current-project first, project-unknown next, other projects
    last (relevance and recency order within each tier).  The owner
    boundary is unaffected.
    """
    if scope not in ("personal", "shared"):
        raise ValueError("scope must be personal or shared")
    if max_candidates < 0:
        raise ValueError("max_candidates must be non-negative")

    requested_owner = _clean(owner).casefold()
    requested_project = _clean(project).casefold()
    query_prefilter = _build_query_prefilter(query)
    diagnostics: list[MemoryShadowDiagnostic] = []
    scored: list[tuple[float, float, int, ContextCandidate, str, int]] = []
    # Maps a normalized note to (order key, scored position, diagnostic
    # position) of the copy currently kept for it.  Deduplication follows
    # the candidate ordering, so a later copy that outranks the kept one
    # (e.g. the current project's copy in project-ranked mode) replaces
    # it instead of being discarded on arrival order.  Whichever copy is
    # kept, it carries the strongest matching evidence (relevance and
    # phrase-match status) seen across all copies of the note.
    seen_notes: dict[str, tuple[tuple[float, ...], int, int]] = {}
    phrase_match_ids: set[str] = set()
    # Char-ngram evidence (note plus aliases) per note, collected only
    # from records that pass the scope/owner/project eligibility checks
    # below.  The discriminative fallback uses this union so duplicate
    # copies contribute their aliases, while an excluded copy (e.g. an
    # owner mismatch) cannot influence which eligible notes survive.
    # The fallback only runs for script-ngram queries, so skip the
    # per-record bigram work entirely for other queries: building these
    # sets for every eligible note and alias would otherwise dominate
    # latency and peak memory on large stores for no benefit.
    query_uses_script_ngram = _uses_script_ngram(query)
    eligible_ngrams_by_note: dict[str, set[str]] = {}

    for index, record in enumerate(records):
        if not isinstance(record, dict):
            diagnostics.append(
                MemoryShadowDiagnostic(
                    index=index,
                    action="exclude",
                    reason="invalid_record",
                    item_id=_snapshot_id(scope, index, backend_revision),
                    scope_status="unknown",
                )
            )
            continue

        item_id = _snapshot_id(scope, index, backend_revision)
        record_scope = _field(record, "scope")
        if record_scope and record_scope.casefold() != scope:
            diagnostics.append(
                MemoryShadowDiagnostic(
                    index=index,
                    action="exclude",
                    reason="scope_mismatch",
                    item_id=item_id,
                    scope_status="mismatch",
                )
            )
            continue

        record_owner = _field(record, "owner", "owner_id", "user", "user_id")
        record_project = _field(record, "project", "project_id")
        owner_known = bool(record_owner)
        project_known = bool(record_project)
        scope_status = (
            "legacy_unknown" if not owner_known or not project_known else "scoped"
        )
        if not allow_legacy_unknown and (
            not owner_known or (not project_known and not project_ranked)
        ):
            diagnostics.append(
                MemoryShadowDiagnostic(
                    index=index,
                    action="exclude",
                    reason="scope_unknown",
                    item_id=item_id,
                    scope_status=scope_status,
                )
            )
            continue
        if (
            requested_owner
            and owner_known
            and record_owner.casefold() != requested_owner
        ):
            diagnostics.append(
                MemoryShadowDiagnostic(
                    index=index,
                    action="exclude",
                    reason="owner_mismatch",
                    item_id=item_id,
                    scope_status="scoped",
                )
            )
            continue
        if (
            requested_project
            and project_known
            and record_project.casefold() != requested_project
            and not project_ranked
        ):
            diagnostics.append(
                MemoryShadowDiagnostic(
                    index=index,
                    action="exclude",
                    reason="project_mismatch",
                    item_id=item_id,
                    scope_status="scoped",
                )
            )
            continue

        note = _field(record, "note")
        if not note:
            diagnostics.append(
                MemoryShadowDiagnostic(
                    index=index,
                    action="exclude",
                    reason="empty_note",
                    item_id=item_id,
                    scope_status=(
                        "legacy_unknown"
                        if not owner_known or not project_known
                        else "scoped"
                    ),
                )
            )
            continue

        # Aliases widen matching only: the candidate text stays the
        # note itself, so evidence never shows a phrasing the user did
        # not actually have recorded as the fact.
        match_texts = [note, *_record_aliases(record)]
        # This record passed every eligibility check above, so its
        # evidence may join the note's discriminative-fallback union.
        if query_uses_script_ngram:
            eligible_union = eligible_ngrams_by_note.setdefault(note.casefold(), set())
            for text in match_texts:
                eligible_union |= _char_ngrams(text)
        if not any(
            _may_match_query_prefilter(text, query_prefilter) for text in match_texts
        ):
            diagnostics.append(
                MemoryShadowDiagnostic(
                    index=index,
                    action="exclude",
                    reason="no_query_match",
                    item_id=item_id,
                    scope_status=scope_status,
                    relevance=0.0,
                )
            )
            continue

        normalized_note = note.casefold()
        relevance = max(_relevance(query, text) for text in match_texts)
        if relevance <= 0.0:
            diagnostics.append(
                MemoryShadowDiagnostic(
                    index=index,
                    action="exclude",
                    reason="no_query_match",
                    item_id=item_id,
                    scope_status=scope_status,
                    relevance=relevance,
                )
            )
            continue
        candidate = ContextCandidate(
            item_id=item_id,
            source="memory",
            section="memory",
            content=note,
            importance=None,
            relevance=relevance,
            recency=None,
            original_chars=len(note),
            reference=f"memory-shadow://{scope}/{index}?revision={_clean(backend_revision) or 'unknown'}",
        )
        timestamp = record.get("ts", record.get("created_at", 0))
        try:
            timestamp_score = float(timestamp)
        except (TypeError, ValueError):
            timestamp_score = 0.0
        if not requested_project or (
            project_known and record_project.casefold() == requested_project
        ):
            project_tier = 0
        elif not project_known:
            project_tier = 1
        else:
            project_tier = 2
        # The same key the final sort below uses, so the copy that would
        # sort first is the copy deduplication keeps.
        if project_ranked:
            order_key = (
                float(project_tier),
                -relevance,
                -timestamp_score,
                float(-index),
            )
        else:
            order_key = (-relevance, -timestamp_score, float(-index))
        is_phrase_match = any(_phrase_match(query, text) for text in match_texts)
        kept = seen_notes.get(normalized_note)
        if kept is not None:
            kept_key, kept_scored_pos, kept_diag_pos = kept
            if order_key >= kept_key:
                # This copy does not become the representative, but its
                # matching evidence still belongs to the note: a stronger
                # match (e.g. an alias phrase match) on a discarded copy
                # must not be lost, or the kept copy can be filtered out
                # as a weaker match even though the note itself matched.
                kept_entry = scored[kept_scored_pos]
                if relevance > kept_entry[0]:
                    scored[kept_scored_pos] = (
                        relevance,
                        kept_entry[1],
                        kept_entry[2],
                        replace(kept_entry[3], relevance=relevance),
                        kept_entry[4],
                        kept_entry[5],
                    )
                    diagnostics[kept_diag_pos] = replace(
                        diagnostics[kept_diag_pos], relevance=relevance
                    )
                if is_phrase_match:
                    phrase_match_ids.add(kept_entry[3].item_id)
                diagnostics.append(
                    MemoryShadowDiagnostic(
                        index=index,
                        action="exclude",
                        reason="duplicate_note",
                        item_id=item_id,
                        scope_status=scope_status,
                        relevance=relevance,
                    )
                )
                continue
            # This copy outranks the kept one: demote the kept copy to a
            # duplicate and take its place in ``scored``, carrying over
            # the strongest matching evidence from the demoted copy.
            kept_entry = scored[kept_scored_pos]
            diagnostics[kept_diag_pos] = MemoryShadowDiagnostic(
                index=kept_entry[2],
                action="exclude",
                reason="duplicate_note",
                item_id=kept_entry[3].item_id,
                scope_status=kept_entry[4],
                relevance=kept_entry[0],
            )
            was_phrase_match = kept_entry[3].item_id in phrase_match_ids
            phrase_match_ids.discard(kept_entry[3].item_id)
            merged_relevance = max(relevance, kept_entry[0])
            scored[kept_scored_pos] = (
                merged_relevance,
                timestamp_score,
                index,
                (
                    candidate
                    if merged_relevance == relevance
                    else replace(candidate, relevance=merged_relevance)
                ),
                scope_status,
                project_tier,
            )
            if is_phrase_match or was_phrase_match:
                phrase_match_ids.add(item_id)
            diagnostics.append(
                MemoryShadowDiagnostic(
                    index=index,
                    action="candidate",
                    reason="query_match",
                    item_id=item_id,
                    scope_status=scope_status,
                    relevance=merged_relevance,
                )
            )
            seen_notes[normalized_note] = (
                order_key,
                kept_scored_pos,
                len(diagnostics) - 1,
            )
            continue
        if is_phrase_match:
            phrase_match_ids.add(item_id)
        scored.append(
            (relevance, timestamp_score, index, candidate, scope_status, project_tier)
        )
        diagnostics.append(
            MemoryShadowDiagnostic(
                index=index,
                action="candidate",
                reason="query_match",
                item_id=item_id,
                scope_status=scope_status,
                relevance=relevance,
            )
        )
        seen_notes[normalized_note] = (
            order_key,
            len(scored) - 1,
            len(diagnostics) - 1,
        )

    if project_ranked:
        scored.sort(key=lambda item: (item[5], -item[0], -item[1], -item[2]))
    else:
        scored.sort(key=lambda item: (-item[0], -item[1], -item[2]))
    if scored and phrase_match_ids:
        weaker_tier_ids = {
            item[3].item_id
            for item in scored
            if item[3].item_id not in phrase_match_ids
        }
        diagnostics = _mark_excluded_candidates(
            diagnostics, weaker_tier_ids, "weaker_match_tier"
        )
        scored = [item for item in scored if item[3].item_id not in weaker_tier_ids]
    elif len(scored) > 1 and query_uses_script_ngram:
        # Score each candidate on the same texts that matched it (the
        # note plus its aliases); scoring the note alone would drop the
        # strongest alias match as a weak discriminative match.  Duplicate
        # copies of a note contribute their aliases too, matching the
        # evidence deduplication preserved above — but only copies that
        # passed the eligibility checks: an excluded record's aliases
        # must not change which eligible notes survive.
        candidate_ngrams = [
            set(
                eligible_ngrams_by_note.get(
                    item[3].content.casefold(), _char_ngrams(item[3].content)
                )
            )
            for item in scored
        ]
        document_frequency = Counter(
            ngram for note_ngrams in candidate_ngrams for ngram in note_ngrams
        )
        corpus_size = len(candidate_ngrams)
        discriminative_scores = {
            item[3].item_id: _discriminative_relevance_from_stats(
                query, note_ngrams, document_frequency, corpus_size
            )
            for item, note_ngrams in zip(scored, candidate_ngrams)
        }
        best_discriminative = max(discriminative_scores.values(), default=0.0)
        discriminative_floor = best_discriminative * _DISCRIMINATIVE_RELEVANCE_RATIO
        weak_discriminative_ids = {
            item_id
            for item_id, score in discriminative_scores.items()
            if score < discriminative_floor
        }
        diagnostics = _mark_excluded_candidates(
            diagnostics, weak_discriminative_ids, "weak_discriminative_match"
        )
        scored = [
            item for item in scored if item[3].item_id not in weak_discriminative_ids
        ]

    if scored:
        # The cutoff is anchored on the strongest relevance overall, not on
        # scored[0]: project-ranked ordering puts the current project first
        # even when its best match is weaker than a cross-project one.
        best_relevance = max(item[0] for item in scored)
        relevance_floor = best_relevance * _RELATIVE_RELEVANCE_RATIO
        weak_item_ids = {
            item[3].item_id for item in scored if item[0] < relevance_floor
        }
        diagnostics = _mark_excluded_candidates(
            diagnostics, weak_item_ids, "weak_query_match"
        )
        scored = [item for item in scored if item[3].item_id not in weak_item_ids]
    candidates = [item[3] for item in scored[:max_candidates]]
    eligible_records = len(scored)
    excluded_records = len(records) - eligible_records
    return MemoryShadowResult(
        candidates=candidates,
        diagnostics=diagnostics,
        total_records=len(records),
        eligible_records=eligible_records,
        excluded_records=excluded_records,
    )


def _env_enabled(name: str) -> bool:
    return (env_get(name, "0") or "0").strip().casefold() in {
        "1",
        "true",
        "yes",
        "on",
    }


def observe_memory_shadow_retrieval(
    messages: Sequence[dict[str, Any]],
    core: Any,
    *,
    max_candidates: int = 20,
) -> dict[str, Any] | None:
    """Observe shadow retrieval during a real turn without changing its input.

    The feature is opt-in via ``UAGENT_MEMORY_SHADOW_RETRIEVAL``.  Only counts,
    temporary candidate IDs, scope decisions, and query length are retained in
    the runtime observation; memory note bodies are never logged.
    """
    if not _env_enabled("UAGENT_MEMORY_SHADOW_RETRIEVAL"):
        return None

    from .memory_scope import resolve_memory_owner, resolve_memory_project

    owner = resolve_memory_owner(getattr(core, "memory_owner", ""))
    project = resolve_memory_project()
    query_plan = build_memory_retrieval_query(messages, core, project=project)
    query = query_plan.text
    try:
        from ..tools import long_memory

        personal = shadow_retrieve_memories(
            long_memory.load_long_memory_records(),
            query=query,
            scope="personal",
            owner=owner,
            project=project,
            max_candidates=max_candidates,
        )
        observation: dict[str, Any] = {
            "type": "memory_shadow_retrieval",
            "schema_version": 1,
            "query_chars": len(query),
            "query_sources": list(query_plan.sources),
            "query_context_enriched": query_plan.context_enriched,
            "owner": owner or "unknown",
            "project": project,
            "personal": personal.to_dict(),
        }
    except Exception as exc:
        observation = {
            "type": "memory_shadow_retrieval",
            "schema_version": 1,
            "query_chars": len(query),
            "query_sources": list(query_plan.sources),
            "query_context_enriched": query_plan.context_enriched,
            "error": type(exc).__name__,
        }

    try:
        core.memory_shadow_last_observation = observation
        history = list(getattr(core, "memory_shadow_observations", []) or [])
        history.append(observation)
        core.memory_shadow_observations = history[-20:]
    except Exception:
        pass

    # A non-role event is ignored by the SQLite session-message callback, while
    # JSONL logging and host-specific observers can still inspect the counts.
    try:
        logger = getattr(core, "log_message", None)
        if callable(logger):
            logger(observation)
    except Exception:
        pass
    return observation


__all__ = [
    "MemoryShadowDiagnostic",
    "MemoryShadowResult",
    "MemoryScope",
    "shadow_retrieve_memories",
    "observe_memory_shadow_retrieval",
]
