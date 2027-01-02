"""Duplicate cleanup of long-term memory records (Refs #1007).

Stage 3 of the forgetting design: consolidation passes narrow
candidate pairs deterministically within one scope (normalized text,
shared aliases, token containment), the model judges each pair, and
duplicates merge into a survivor with the loser marked superseded
and its aliases moved over. Judged pairs are remembered by revision
so they are not re-judged on every pass.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest


def _use_sqlite(monkeypatch: pytest.MonkeyPatch, tmp: Path) -> Path:
    db_path = tmp / "memory.sqlite3"
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(db_path))
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(tmp / "mem.jsonl"))
    monkeypatch.delenv("UAGENT_MEMORY", raising=False)
    monkeypatch.delenv("UAGENT_MEMORY_DEDUP", raising=False)
    return db_path


def _access(principal_id: str, *, audiences: tuple = ()):
    from uagent.runtime.memory_access import MemoryAccessContext

    return MemoryAccessContext(
        principal_id=principal_id,
        project_id="demo",
        authenticated=True,
        private_session=True,
        readable_audiences=audiences,
    )


class _Judge:
    """Fake ``_llm_simple_text`` answering with a fixed verdict.

    ``verdict`` may be a callable receiving the user prompt, for
    tests that need different verdicts per pair. Every call's user
    prompt is kept, so tests can count and inspect the judgements.
    """

    def __init__(self, verdict) -> None:
        self.verdict = verdict
        self.prompts: list[str] = []

    def __call__(self, **kwargs) -> str:
        self.prompts.append(str(kwargs.get("user_prompt") or ""))
        verdict = (
            self.verdict(self.prompts[-1]) if callable(self.verdict) else self.verdict
        )
        return json.dumps({"verdict": verdict})


def _install_judge(monkeypatch: pytest.MonkeyPatch, verdict) -> _Judge:
    from uagent import profile_manager

    judge = _Judge(verdict)
    monkeypatch.setattr(profile_manager, "_llm_simple_text", judge)
    return judge


def _run_pass(**kwargs):
    from uagent.runtime.memory_dedup import run_dedup_pass

    return run_dedup_pass("provider", object(), "model", **kwargs)


def _set_created(store, memory_id: str, *, days_ago: float) -> None:
    created = time.time() - days_ago * 86400.0
    store.db.execute(
        "UPDATE memories SET created_at = ?, updated_at = ? WHERE memory_id = ?",
        (created, created, memory_id),
    )
    store.db.commit()


def test_candidate_by_alias_match_merges_with_aliases_moved(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        older = store.append(
            "勤務先は大阪の物流会社",
            aliases=["運送会社勤務", "大阪の運送会社"],
        )
        newer = store.append("趣味は将棋と囲碁", aliases=["運送会社勤務"])
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
    finally:
        store.close()

    # The notes share no wording at all: only the shared alias makes
    # them candidates. Both unpinned, so the newer record survives.
    merged = _run_pass()
    assert merged == [{"survivor": newer_id, "loser": older_id, "verdict": "same"}]
    assert len(judge.prompts) == 1

    store = MemoryStore(db_path)
    try:
        loser = store.get(older_id)
        assert loser["status"] == "superseded"
        survivor = store.get(newer_id)
        assert survivor["status"] == "active"
        # The loser's aliases moved over, in order, without dupes,
        # and its note text follows as an alias so its wording keeps
        # finding the survivor.
        assert survivor["aliases"] == [
            "運送会社勤務",
            "大阪の運送会社",
            "勤務先は大阪の物流会社",
        ]
        assert survivor["supersedes_id"] == older_id
        assert [str(r["memory_id"]) for r in store.records()] == [newer_id]
    finally:
        store.close()


def test_candidate_by_exact_normalized_match(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        store.append("住所は大阪。")
        store.append("住所は大阪")
    finally:
        store.close()

    # Sentence-final punctuation is ignored by the save-time
    # normalization, so these two are exact-match candidates.
    assert len(_run_pass()) == 1
    assert len(judge.prompts) == 1


def test_pair_above_containment_threshold_is_judged(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "different")
    store = MemoryStore(db_path)
    try:
        store.append("user works at acme logistics in osaka")
        store.append("user works at acme logistics in kyoto")
    finally:
        store.close()

    # Six of seven tokens shared: containment 6/7 >= 0.6.
    assert _run_pass() == []
    assert len(judge.prompts) == 1
    store = MemoryStore(db_path)
    try:
        assert len(store.records()) == 2
    finally:
        store.close()


def test_pair_below_containment_threshold_is_not_judged(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        store.append("user likes green tea in the morning")
        store.append("user hates black coffee at night")
    finally:
        store.close()

    # Only the token "user" is shared: containment 1/6 < 0.6, so the
    # pair never reaches the model.
    assert _run_pass() == []
    assert judge.prompts == []


def test_cross_scope_pairs_are_never_formed(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_access import ScopedMemoryStore
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        alice = ScopedMemoryStore(
            store, _access("alice", audiences=(("project", "demo"),))
        )
        alice.append("the shared project rule")
        alice.append_audience("project", "demo", "the shared project rule")
        store.append("the shared project rule")
    finally:
        store.close()

    # The same text on three different shelves (personal, project,
    # legacy) is three different facts: no pair may form across
    # scopes, so the model is never called and nothing merges.
    assert _run_pass() == []
    assert judge.prompts == []
    store = MemoryStore(db_path)
    try:
        assert len(store.records()) == 3
    finally:
        store.close()


def test_cross_project_and_owner_pairs_are_never_formed(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        # Same note, same owner, different projects. The two note
        # texts are token-disjoint, so no cross-pair can form either.
        store.append("alpha bravo charlie", owner="alice", project="project-a")
        store.append("alpha bravo charlie", owner="alice", project="project-b")
        # Same note, same project, different legacy owners.
        store.append("delta echo foxtrot", owner="alice", project="project-a")
        store.append("delta echo foxtrot", owner="bob", project="project-a")
    finally:
        store.close()

    # Retrieval is project-filtered and legacy saves are
    # owner/project-scoped, so neither pair may merge.
    assert _run_pass() == []
    assert judge.prompts == []
    store = MemoryStore(db_path)
    try:
        assert len(store.records()) == 4
    finally:
        store.close()


def test_scoped_personal_cross_project_pairs_are_never_formed(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_access import MemoryAccessContext, ScopedMemoryStore
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        for project_id in ("project-a", "project-b"):
            access = MemoryAccessContext(
                principal_id="alice",
                project_id=project_id,
                authenticated=True,
                private_session=True,
                readable_audiences=(),
            )
            ScopedMemoryStore(store, access).append("the personal rule")
    finally:
        store.close()

    # The same principal's personal record in another project is a
    # different shelf: no pair may form across projects.
    assert _run_pass() == []
    assert judge.prompts == []
    store = MemoryStore(db_path)
    try:
        assert len(store.records()) == 2
    finally:
        store.close()


def test_pin_landing_during_judgement_blocks_the_merge(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent import profile_manager
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    store = MemoryStore(db_path)
    try:
        older = store.append("user works at acme logistics in osaka")
        newer = store.append("user works at acme logistics in kyoto")
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
        _set_created(store, older_id, days_ago=30)
    finally:
        store.close()

    calls: list[str] = []

    def pinning_judge(**kwargs) -> str:
        calls.append(str(kwargs.get("user_prompt") or ""))
        if len(calls) == 1:
            # The user pins the older record while the model call
            # is running; set_pinned leaves revisions unchanged.
            pin_store = MemoryStore(db_path)
            try:
                assert pin_store.set_pinned(older_id, True) is True
            finally:
                pin_store.close()
        return json.dumps({"verdict": "updated"})

    monkeypatch.setattr(profile_manager, "_llm_simple_text", pinning_judge)

    # The merge decision was made from the pre-pin snapshot, so the
    # pin fence in mark_superseded must refuse it.
    assert _run_pass() == []
    store = MemoryStore(db_path)
    try:
        older_after = store.get(older_id)
        assert older_after["status"] == "active"
        assert older_after["pinned"]
        assert store.get(newer_id)["status"] == "active"
    finally:
        store.close()
    # The failed merge must not leave a judged mark behind: the
    # next pass re-judges, now sees the pinned older record, and
    # keeps both — and only then is the pair marked.
    assert _run_pass() == []
    assert len(calls) == 2
    assert _run_pass() == []
    assert len(calls) == 2


def test_same_verdict_pinned_older_survives(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        older = store.append(
            "勤務先は大阪の物流会社", aliases=["運送会社勤務"], pinned=True
        )
        newer = store.append("趣味は将棋と囲碁", aliases=["運送会社勤務"])
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
        _set_created(store, older_id, days_ago=10)
    finally:
        store.close()

    # Exactly one record is pinned: the pin wins over recency.
    merged = _run_pass()
    assert merged == [{"survivor": older_id, "loser": newer_id, "verdict": "same"}]
    store = MemoryStore(db_path)
    try:
        assert store.get(older_id)["status"] == "active"
        assert store.get(newer_id)["status"] == "superseded"
    finally:
        store.close()


def test_updated_verdict_newer_survives(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    _install_judge(monkeypatch, "updated")
    store = MemoryStore(db_path)
    try:
        older = store.append("user works at acme logistics in osaka")
        newer = store.append("user works at acme logistics in kyoto")
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
        _set_created(store, older_id, days_ago=30)
    finally:
        store.close()

    merged = _run_pass()
    assert merged == [{"survivor": newer_id, "loser": older_id, "verdict": "updated"}]
    store = MemoryStore(db_path)
    try:
        assert store.get(older_id)["status"] == "superseded"
        assert store.get(newer_id)["status"] == "active"
    finally:
        store.close()


def test_updated_verdict_with_pinned_older_keeps_both(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "updated")
    store = MemoryStore(db_path)
    try:
        older = store.append("user works at acme logistics in osaka", pinned=True)
        newer = store.append("user works at acme logistics in kyoto")
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
        _set_created(store, older_id, days_ago=30)
    finally:
        store.close()

    # Owner decision (2027-01-02): a pinned record is never
    # auto-superseded by an update, so both records stay.
    assert _run_pass() == []
    store = MemoryStore(db_path)
    try:
        assert store.get(older_id)["status"] == "active"
        assert store.get(newer_id)["status"] == "active"
    finally:
        store.close()
    # The pair was judged, though: the mark keeps the next pass from
    # spending another call on it.
    assert _run_pass() == []
    assert len(judge.prompts) == 1


def test_unpinning_the_older_record_reopens_an_updated_pair(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "updated")
    store = MemoryStore(db_path)
    try:
        older = store.append("user works at acme logistics in osaka", pinned=True)
        newer = store.append("user works at acme logistics in kyoto")
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
        _set_created(store, older_id, days_ago=30)
    finally:
        store.close()

    # The pinned older record is kept, as in the test above.
    assert _run_pass() == []
    assert len(judge.prompts) == 1

    # Unpinning changes neither revision: set_pinned is
    # bookkeeping, not an edit. The judged mark must still reopen,
    # because the only reason the pair was kept — the pin — is
    # gone. A mark keyed on revisions alone would skip the pair
    # forever and the stale wording would never be consolidated.
    store = MemoryStore(db_path)
    try:
        assert store.set_pinned(older_id, False) is True
        assert store.get(older_id)["revision"] == older["revision"]
    finally:
        store.close()
    merged = _run_pass()
    assert merged == [{"survivor": newer_id, "loser": older_id, "verdict": "updated"}]
    assert len(judge.prompts) == 2
    store = MemoryStore(db_path)
    try:
        assert store.get(older_id)["status"] == "superseded"
        assert store.get(newer_id)["status"] == "active"
    finally:
        store.close()


def test_kept_pairs_are_not_rejudged_on_the_next_pass(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(
        monkeypatch, lambda prompt: "unknown" if "shogi" in prompt else "different"
    )
    store = MemoryStore(db_path)
    try:
        store.append("user plays shogi on weekends")
        store.append("user plays shogi on sundays")
        store.append("user works at acme logistics in osaka")
        store.append("user works at acme logistics in kyoto")
    finally:
        store.close()

    # unknown and different both keep both records.
    assert _run_pass() == []
    assert len(judge.prompts) == 2
    store = MemoryStore(db_path)
    try:
        assert len(store.records()) == 4
    finally:
        store.close()
    # The judged marks (keyed by the revisions judged at) suppress
    # any further model call for the same pairs.
    assert _run_pass() == []
    assert len(judge.prompts) == 2


def test_revision_change_reopens_a_judged_pair(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "different")
    store = MemoryStore(db_path)
    try:
        first = store.append("勤務先は大阪の物流会社", aliases=["運送会社勤務"])
        store.append("趣味は将棋と囲碁", aliases=["運送会社勤務"])
        first_id = str(first["memory_id"])
    finally:
        store.close()

    assert _run_pass() == []
    assert len(judge.prompts) == 1

    # Editing one record bumps its revision: the pair was judged at
    # the old revision, so it is judged again.
    store = MemoryStore(db_path)
    try:
        assert store.update_by_id(first_id, "勤務先は京都の物流会社") is not None
    finally:
        store.close()
    assert _run_pass() == []
    assert len(judge.prompts) == 2


def test_max_pairs_cap_defers_the_rest_to_the_next_pass(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "different")
    store = MemoryStore(db_path)
    try:
        # Token-disjoint note texts: only the shared alias inside
        # each pair makes it a candidate, so there are exactly three
        # candidate pairs and no cross-pair candidates.
        for text, link in (
            ("crimson apple orchard", "link-one"),
            ("violet banana harbor", "link-one"),
            ("golden cherry mountain", "link-two"),
            ("silver grape river", "link-two"),
            ("copper lemon forest", "link-three"),
            ("iron peach desert", "link-three"),
        ):
            store.append(text, aliases=[link])
    finally:
        store.close()

    # Three candidate pairs (one per shared alias), two judged now.
    assert _run_pass(max_pairs=2) == []
    assert len(judge.prompts) == 2
    # The deferred pair is judged by the next pass, and then the
    # marks leave nothing further to judge.
    assert _run_pass() == []
    assert len(judge.prompts) == 3
    assert _run_pass() == []
    assert len(judge.prompts) == 3


def test_dedup_opt_out_switch(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_dedup import dedup_enabled
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        store.append("user works at acme logistics in osaka")
        store.append("user works at acme logistics in kyoto")
    finally:
        store.close()

    monkeypatch.setenv("UAGENT_MEMORY_DEDUP", "0")
    assert dedup_enabled() is False
    assert _run_pass() == []
    monkeypatch.delenv("UAGENT_MEMORY_DEDUP")
    monkeypatch.setenv("UAGENT_MEMORY", "0")
    assert dedup_enabled() is False
    assert _run_pass() == []
    monkeypatch.delenv("UAGENT_MEMORY")
    assert dedup_enabled() is True
    assert len(_run_pass()) == 1
    assert len(judge.prompts) == 1


def test_dedup_is_blocked_for_jsonl_backend(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(repo_tmp_path / "mem.jsonl"))
    # The merge is a revision-checked transaction in the SQLite
    # store; the JSONL backend has no equivalent, so the pass does
    # not run there at all.
    assert _run_pass() == []


def test_unparseable_judge_response_is_retried_then_given_up(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent import profile_manager
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    calls: list[str] = []

    def garbage(**kwargs) -> str:
        calls.append(str(kwargs.get("user_prompt") or ""))
        return "the verdict is same, trust me"

    monkeypatch.setattr(profile_manager, "_llm_simple_text", garbage)
    store = MemoryStore(db_path)
    try:
        first = store.append("user works at acme logistics in osaka")
        store.append("user works at acme logistics in kyoto")
        first_id = str(first["memory_id"])
    finally:
        store.close()

    # Not JSON: no verdict came back, so the pair is NOT judged —
    # both records stay, and the next pass asks again instead of
    # the pair being silently disabled forever (a reasoning model
    # that returns an empty answer must not stop the cleanup).
    assert _run_pass() == []
    assert len(calls) == 1
    store = MemoryStore(db_path)
    try:
        assert len(store.records()) == 2
    finally:
        store.close()
    assert _run_pass() == []
    assert len(calls) == 2
    # After a few unanswered attempts the pair is left alone, so a
    # systematically unanswering pair cannot be re-billed forever.
    assert _run_pass() == []
    assert len(calls) == 3
    assert _run_pass() == []
    assert len(calls) == 3
    # A revision change reopens the pair even after giving up.
    store = MemoryStore(db_path)
    try:
        assert store.update_by_id(first_id, "user works at acme logistics in nagoya")
    finally:
        store.close()
    assert _run_pass() == []
    assert len(calls) == 4


def test_judge_call_uses_the_answer_token_budget(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent import profile_manager
    from uagent.profile_manager import _PROFILE_ANSWER_TOKENS
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    seen: list[dict] = []

    def judge(**kwargs) -> str:
        seen.append(kwargs)
        return '{"verdict": "different"}'

    monkeypatch.setattr(profile_manager, "_llm_simple_text", judge)
    store = MemoryStore(db_path)
    try:
        store.append("user works at acme logistics in osaka")
        store.append("user works at acme logistics in kyoto")
    finally:
        store.close()

    # Reasoning models spend tokens thinking before answering; the
    # judge call needs the same margin the profile answers use, or
    # the answer comes back empty.
    assert _run_pass() == []
    assert len(seen) == 1
    assert seen[0]["max_tokens"] == _PROFILE_ANSWER_TOKENS


def test_mark_superseded_conflict_returns_false(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        loser = store.append("the older wording", aliases=["old phrase"])
        survivor = store.append("the newer wording", aliases=["new phrase"])
        loser_id = str(loser["memory_id"])
        survivor_id = str(survivor["memory_id"])

        # A revision the caller never saw: nothing may change.
        assert (
            store.mark_superseded(loser_id, survivor_id, expected_loser_revision=99)
            is False
        )
        assert store.get(loser_id)["status"] == "active"
        assert store.get(survivor_id)["aliases"] == ["new phrase"]

        assert store.mark_superseded(loser_id, survivor_id) is True
        assert store.get(loser_id)["status"] == "superseded"
        merged = store.get(survivor_id)
        assert merged["aliases"] == ["new phrase", "old phrase", "the older wording"]
        assert merged["supersedes_id"] == loser_id

        # The loser is no longer active: a second merge is refused.
        assert store.mark_superseded(loser_id, survivor_id) is False
    finally:
        store.close()


def test_merged_loser_wording_still_finds_the_survivor(tmp_path: Path) -> None:
    from uagent.runtime.memory_retrieval import shadow_retrieve_memories
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        loser = store.append(
            "I work as an otolaryngologist", aliases=["medical career"]
        )
        survivor = store.append(
            "My occupation is an ENT doctor", aliases=["medical career"]
        )
        loser_id = str(loser["memory_id"])
        survivor_id = str(survivor["memory_id"])

        # Before the merge, the loser's own term finds its note.
        before = shadow_retrieve_memories(
            store.records(), query="otolaryngologist", scope="personal"
        )
        assert [candidate.content for candidate in before.candidates] == [
            "I work as an otolaryngologist"
        ]

        assert store.mark_superseded(loser_id, survivor_id) is True

        # The retired wording survives as a survivor alias, so the
        # same query now finds the survivor instead of nothing.
        merged = store.get(survivor_id)
        assert merged["aliases"] == [
            "medical career",
            "I work as an otolaryngologist",
        ]
        after = shadow_retrieve_memories(
            store.records(), query="otolaryngologist", scope="personal"
        )
        assert [candidate.content for candidate in after.candidates] == [
            "My occupation is an ENT doctor"
        ]
    finally:
        store.close()


def test_mark_superseded_pin_conflict_returns_false(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        loser = store.append("the older wording", pinned=True)
        survivor = store.append("the newer wording")
        loser_id = str(loser["memory_id"])
        survivor_id = str(survivor["memory_id"])

        # The caller decided from an unpinned snapshot: the pin
        # fence must refuse, even though revisions still match.
        assert (
            store.mark_superseded(
                loser_id,
                survivor_id,
                expected_loser_revision=int(loser["revision"]),
                expected_survivor_revision=int(survivor["revision"]),
                expected_loser_pinned=False,
                expected_survivor_pinned=False,
            )
            is False
        )
        assert store.get(loser_id)["status"] == "active"
        assert store.get(survivor_id)["aliases"] == []

        # With the pin states the caller actually saw, it lands.
        assert (
            store.mark_superseded(
                loser_id,
                survivor_id,
                expected_loser_pinned=True,
                expected_survivor_pinned=False,
            )
            is True
        )
        assert store.get(loser_id)["status"] == "superseded"
    finally:
        store.close()


def test_mark_superseded_alias_race_is_fenced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uagent.runtime.memory_store as memory_store_module
    from uagent.runtime.memory_store import MemoryStore

    db_path = tmp_path / "memory.sqlite3"
    store = MemoryStore(db_path)
    try:
        loser = store.append("the older wording", aliases=["old phrase"])
        survivor = store.append("the newer wording", aliases=["new phrase"])
        loser_id = str(loser["memory_id"])
        survivor_id = str(survivor["memory_id"])
    finally:
        store.close()

    real_time = memory_store_module.time.time
    injected: list[bool] = []

    class _InjectingTime:
        @staticmethod
        def time() -> float:
            if not injected:
                injected.append(True)
                # A foreground save adds an alias to the survivor
                # after mark_superseded read it but before its
                # updates land. add_aliases leaves the revision
                # unchanged, so only the alias fence can see this.
                other = MemoryStore(db_path)
                try:
                    assert other.add_aliases(survivor_id, ["concurrent phrase"])
                finally:
                    other.close()
            return real_time()

    store = MemoryStore(db_path)
    # Patch only after the store is open: opening a store also
    # reads the clock, and the injection must land inside the
    # mark_superseded call below, not before it.
    monkeypatch.setattr(memory_store_module, "time", _InjectingTime)
    try:
        # The merge must refuse rather than overwrite the alias
        # that landed concurrently, and nothing else may change.
        assert store.mark_superseded(loser_id, survivor_id) is False
        assert store.get(loser_id)["status"] == "active"
        assert store.get(survivor_id)["aliases"] == [
            "new phrase",
            "concurrent phrase",
        ]
        # A fresh attempt reads the new alias list and lands,
        # keeping the concurrent alias alongside the loser's.
        assert store.mark_superseded(loser_id, survivor_id) is True
        assert store.get(loser_id)["status"] == "superseded"
        assert store.get(survivor_id)["aliases"] == [
            "new phrase",
            "concurrent phrase",
            "old phrase",
            "the older wording",
        ]
    finally:
        store.close()


def test_consolidation_worker_runs_dedup_after_extraction(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent import profile_manager
    from uagent.providers import util_providers
    from uagent.runtime import memory_consolidation
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    store = MemoryStore(db_path)
    try:
        older = store.append("user works at acme logistics in osaka")
        newer = store.append("user works at acme logistics in kyoto")
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
    finally:
        store.close()

    monkeypatch.setattr(
        util_providers, "make_client", lambda core: ("provider", object(), "model")
    )

    def fake_llm(**kwargs) -> str:
        if "deduplication judge" in str(kwargs.get("system_prompt") or ""):
            return '{"verdict": "updated"}'
        return '{"notes": []}'

    monkeypatch.setattr(profile_manager, "_llm_simple_text", fake_llm)
    messages = [{"role": "user", "content": "hello"}]
    # The extraction found nothing to save, but the client exists:
    # dedup still runs, and the worker's result is unchanged by it.
    assert memory_consolidation._consolidation_worker(messages, core=None) is True
    store = MemoryStore(db_path)
    try:
        assert store.get(older_id)["status"] == "superseded"
        assert store.get(newer_id)["status"] == "active"
    finally:
        store.close()


def test_scoped_records_are_never_judged(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_access import ScopedMemoryStore
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "updated")
    store = MemoryStore(db_path)
    try:
        alice = ScopedMemoryStore(
            store, _access("alice", audiences=(("project", "demo"),))
        )
        bob = ScopedMemoryStore(store, _access("bob", audiences=(("project", "demo"),)))
        # Two personal records of one author that would pair at
        # once on the legacy shelf.
        alice.append("alice keeps her notes in a red binder")
        alice.append("alice keeps her notes in a red binder daily")
        # Two authors on one shared project shelf, near-identical
        # texts: one member's record must never be merged into
        # another member's.
        alice.append_audience("project", "demo", "the standup is at nine")
        bob.append_audience("project", "demo", "the standup is at nine sharp")
    finally:
        store.close()

    # Scoped records are out of the pass entirely (the expiry
    # condition): they never pair, and their text is never sent to
    # the judge model.
    assert _run_pass() == []
    assert judge.prompts == []
    store = MemoryStore(db_path)
    try:
        assert len(store.records()) == 4
    finally:
        store.close()


def test_updated_verdict_keeps_the_most_recently_edited_record(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "updated")
    store = MemoryStore(db_path)
    try:
        first = store.append("User lives in Osaka city")
        second = store.append("User lives in Tokyo city")
        first_id = str(first["memory_id"])
        second_id = str(second["memory_id"])
        _set_created(store, first_id, days_ago=30)
        _set_created(store, second_id, days_ago=10)
        # The older record is edited afterwards: its content is now
        # the newest of the two, whatever the creation order says.
        assert store.update_by_id(first_id, "User lives in Nagoya city") is not None
    finally:
        store.close()

    merged = _run_pass()
    assert merged == [{"survivor": first_id, "loser": second_id, "verdict": "updated"}]
    # The judge also saw them in freshness order: Tokyo is NOTE 1
    # (the older content), Nagoya NOTE 2.
    assert len(judge.prompts) == 1
    assert "Tokyo" in judge.prompts[0].split("NOTE 2")[0]
    assert "Nagoya" in judge.prompts[0].split("NOTE 2")[1]
    store = MemoryStore(db_path)
    try:
        assert store.get(first_id)["status"] == "active"
        assert store.get(second_id)["status"] == "superseded"
    finally:
        store.close()


def test_japanese_short_and_long_forms_become_candidates(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "different")
    store = MemoryStore(db_path)
    try:
        # The pair recorded on Issue #1007: whitespace tokenization
        # sees one token per sentence and never reaches 0.6, so the
        # narrowing must compare character bigrams for Japanese.
        store.append("好きな色は青")
        store.append("ユーザーの好きな色は青。")
    finally:
        store.close()

    assert _run_pass() == []
    assert len(judge.prompts) == 1


def test_japanese_combined_and_split_notes_become_candidates(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "different")
    store = MemoryStore(db_path)
    try:
        # The other pair from Issue #1007: the combined note packs
        # two facts, the split note holds one of them. Whole-note
        # containment is diluted by the phone half, so the clauses
        # must be compared too.
        store.append("住所は大阪、電話は06-1234")
        store.append("ユーザーの住所は大阪")
    finally:
        store.close()

    assert _run_pass() == []
    assert len(judge.prompts) == 1


def test_japanese_politeness_variants_become_candidates(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "different")
    store = MemoryStore(db_path)
    try:
        store.append("好きな飲み物は緑茶です")
        store.append("好きな飲み物は緑茶")
    finally:
        store.close()

    assert _run_pass() == []
    assert len(judge.prompts) == 1


def test_chinese_notes_become_candidates(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "different")
    store = MemoryStore(db_path)
    try:
        # Chinese has no whitespace word boundaries either: the
        # bigram comparison is script-based, not language-based.
        store.append("我住在仙台")
        store.append("用户住在仙台")
    finally:
        store.close()

    assert _run_pass() == []
    assert len(judge.prompts) == 1


def test_japanese_unrelated_notes_do_not_become_candidates(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        # A shared subject prefix alone (ユーザーの) is not enough:
        # bigram containment stays under the threshold.
        store.append("ユーザーの住所は大阪")
        store.append("ユーザーの電話は京都")
    finally:
        store.close()

    assert _run_pass() == []
    assert judge.prompts == []


def test_restored_merge_is_not_redone_until_a_text_changes(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        older = store.append(
            "user works at acme logistics in osaka", aliases=["link-x"]
        )
        newer = store.append(
            "user works at acme logistics in kyoto", aliases=["link-x"]
        )
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
        _set_created(store, older_id, days_ago=10)
    finally:
        store.close()

    assert _run_pass() == [{"survivor": newer_id, "loser": older_id, "verdict": "same"}]
    assert len(judge.prompts) == 1

    # The user restores the merged record. Restoring moves its
    # revision, which reopens the judged-pair mark — but the merge
    # record protects the pair: no new judge call, no re-merge,
    # while neither note's text has changed.
    store = MemoryStore(db_path)
    try:
        assert store.restore_by_id(older_id) is True
    finally:
        store.close()
    assert _run_pass() == []
    assert len(judge.prompts) == 1
    store = MemoryStore(db_path)
    try:
        assert store.get(older_id)["status"] == "active"
        assert store.get(newer_id)["status"] == "active"
    finally:
        store.close()

    # Once a text changes, the pair is judged again on its merits.
    # The edit also makes the restored record the fresher content,
    # so this time it is the one that stays.
    store = MemoryStore(db_path)
    try:
        assert (
            store.update_by_id(older_id, "user works at acme logistics in nagoya")
            is not None
        )
    finally:
        store.close()
    assert _run_pass() == [{"survivor": older_id, "loser": newer_id, "verdict": "same"}]
    assert len(judge.prompts) == 2


def test_restored_record_stays_protected_across_a_merge_chain(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        first = store.append("user works at acme logistics in osaka")
        second = store.append("user works at acme logistics in osaka")
        first_id = str(first["memory_id"])
        second_id = str(second["memory_id"])
        _set_created(store, first_id, days_ago=30)
        _set_created(store, second_id, days_ago=20)
    finally:
        store.close()

    # Step one of the chain: the first record folds into the second.
    assert _run_pass() == [
        {"survivor": second_id, "loser": first_id, "verdict": "same"}
    ]
    assert len(judge.prompts) == 1

    store = MemoryStore(db_path)
    try:
        third = store.append("user works at acme logistics in osaka")
        third_id = str(third["memory_id"])
        _set_created(store, third_id, days_ago=10)
    finally:
        store.close()

    # Step two: the second record folds into the third. The merge
    # records now hold first->second and second->third, but no
    # direct first->third entry.
    assert _run_pass() == [
        {"survivor": third_id, "loser": second_id, "verdict": "same"}
    ]
    assert len(judge.prompts) == 2

    # Restoring the first record pairs it with the third — a pair
    # that was never merged directly. The chain still protects it:
    # no judge call, no re-merge, while its text is unchanged.
    store = MemoryStore(db_path)
    try:
        assert store.restore_by_id(first_id) is True
    finally:
        store.close()
    assert _run_pass() == []
    assert len(judge.prompts) == 2
    store = MemoryStore(db_path)
    try:
        assert store.get(first_id)["status"] == "active"
        assert store.get(third_id)["status"] == "active"
    finally:
        store.close()

    # A text change on the restored record reopens the pair, as in
    # the direct case: it is judged again and merges on its merits
    # (the edit also makes it the fresher record, so it stays).
    store = MemoryStore(db_path)
    try:
        assert (
            store.update_by_id(first_id, "user works at acme logistics in nagoya")
            is not None
        )
    finally:
        store.close()
    assert _run_pass() == [{"survivor": first_id, "loser": third_id, "verdict": "same"}]
    assert len(judge.prompts) == 3


def test_restored_record_edited_to_the_survivors_text_reopens_the_pair(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        older = store.append(
            "user works at acme logistics in osaka", aliases=["link-x"]
        )
        newer = store.append(
            "user works at acme logistics in kyoto", aliases=["link-x"]
        )
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
        _set_created(store, older_id, days_ago=10)
    finally:
        store.close()

    assert _run_pass() == [{"survivor": newer_id, "loser": older_id, "verdict": "same"}]
    assert len(judge.prompts) == 1

    store = MemoryStore(db_path)
    try:
        assert store.restore_by_id(older_id) is True
        # The restored record is edited to carry the survivor's
        # merge-time text word for word. That text was recorded at
        # the merge — but for the SURVIVOR, not for this record:
        # this record's own text changed since its merge, so the
        # pair must reopen instead of staying protected forever
        # just because both current texts appear somewhere in the
        # merge record.
        assert (
            store.update_by_id(older_id, "user works at acme logistics in kyoto")
            is not None
        )
    finally:
        store.close()
    assert _run_pass() == [{"survivor": older_id, "loser": newer_id, "verdict": "same"}]
    assert len(judge.prompts) == 2


def test_chain_endpoint_edited_to_another_recorded_text_reopens_the_pair(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        first = store.append(
            "user works at acme logistics in osaka", aliases=["link-x"]
        )
        second = store.append(
            "user works at acme logistics in kyoto", aliases=["link-x"]
        )
        first_id = str(first["memory_id"])
        second_id = str(second["memory_id"])
        _set_created(store, first_id, days_ago=30)
        _set_created(store, second_id, days_ago=20)
    finally:
        store.close()

    # Step one of the chain: the first record folds into the second.
    assert _run_pass() == [
        {"survivor": second_id, "loser": first_id, "verdict": "same"}
    ]
    assert len(judge.prompts) == 1

    store = MemoryStore(db_path)
    try:
        third = store.append(
            "user works at acme logistics in nagoya", aliases=["link-x"]
        )
        third_id = str(third["memory_id"])
        _set_created(store, third_id, days_ago=10)
    finally:
        store.close()

    # Step two: the second record folds into the third.
    assert _run_pass() == [
        {"survivor": third_id, "loser": second_id, "verdict": "same"}
    ]
    assert len(judge.prompts) == 2

    # Restoring the first record pairs it with the third. While
    # each endpoint still carries its own recorded text, the chain
    # protects the pair: no judge call, no re-merge.
    store = MemoryStore(db_path)
    try:
        assert store.restore_by_id(first_id) is True
    finally:
        store.close()
    assert _run_pass() == []
    assert len(judge.prompts) == 2

    # Editing the restored record to the third record's text
    # reopens the pair: that text is recorded along the chain, but
    # for the third record — this record's own text changed since
    # its merge. The pair is judged again and merges on its merits
    # (the edit also makes it the fresher record, so it stays).
    store = MemoryStore(db_path)
    try:
        assert (
            store.update_by_id(first_id, "user works at acme logistics in nagoya")
            is not None
        )
    finally:
        store.close()
    assert _run_pass() == [{"survivor": first_id, "loser": third_id, "verdict": "same"}]
    assert len(judge.prompts) == 3


def test_merge_notice_is_queued(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        store.append("user works at acme logistics in osaka")
        store.append("user works at acme logistics in kyoto")
    finally:
        store.close()

    # A merge must not be silent: the notice names the note that
    # was folded in and the note that stays, and drains once.
    assert memory_consolidation.pop_pending_dedup_notices() == ([], 0)
    assert len(_run_pass()) == 1
    pairs, total = memory_consolidation.pop_pending_dedup_notices()
    assert total == 1
    assert pairs == [
        (
            "user works at acme logistics in osaka",
            "user works at acme logistics in kyoto",
        )
    ]
    assert memory_consolidation.pop_pending_dedup_notices() == ([], 0)


def test_interrupted_pass_keeps_the_landed_merges_notice_and_protection(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    calls = {"count": 0}

    def verdict(_prompt: str) -> str:
        calls["count"] += 1
        if calls["count"] == 1:
            return "same"
        # The process ends while the second pair is being judged
        # (the pass runs on a daemon thread, so an exit really does
        # cut it off mid-pair).
        raise SystemExit(3)

    _install_judge(monkeypatch, verdict)
    notes = [
        "alpha bravo charlie delta echo",
        "alpha bravo charlie delta foxtrot",
        "golf hotel india juliet kilo",
        "golf hotel india juliet lima",
    ]
    store = MemoryStore(db_path)
    try:
        ids = [str(store.append(note)["memory_id"]) for note in notes]
    finally:
        store.close()

    assert memory_consolidation.pop_pending_dedup_notices() == ([], 0)
    with pytest.raises(SystemExit):
        _run_pass()
    assert calls["count"] == 2

    # The first pair's merge landed before the interruption, and
    # everything that belongs to a merge landed with it: the merge
    # record (restore protection), the judged mark, and the notice.
    store = MemoryStore(db_path)
    try:
        statuses = {memory_id: store.get(memory_id)["status"] for memory_id in ids}
        loser_id = next(
            mid for mid, status in statuses.items() if status == "superseded"
        )
        merged_pairs = json.loads(store.metadata_text("dedup_merged_pairs") or "{}")
        assert len(merged_pairs) == 1
        pair_key, pair_texts = next(iter(merged_pairs.items()))
        assert set(pair_key.split("|")) == set(pair_texts)
        assert loser_id in pair_texts
        survivor_id = next(mid for mid in pair_texts if mid != loser_id)
        judged = json.loads(store.metadata_text("dedup_judged_pairs") or "{}")
        assert list(judged) == [pair_key]
        loser_note = str(store.get(loser_id)["note"])
        survivor_note = str(store.get(survivor_id)["note"])
        assert store.restore_by_id(loser_id) is True
    finally:
        store.close()
    pairs, total = memory_consolidation.pop_pending_dedup_notices()
    assert total == 1
    assert pairs == [(loser_note, survivor_note)]

    # The restored record is still protected on the next pass: the
    # pair is skipped without a judge call, while the pair that was
    # never judged is judged and merged as usual.
    judge = _install_judge(monkeypatch, "same")
    merged = _run_pass()
    assert len(judge.prompts) == 1
    assert loser_note not in judge.prompts[0]
    assert len(merged) == 1
    assert loser_id not in (merged[0]["survivor"], merged[0]["loser"])
    store = MemoryStore(db_path)
    try:
        assert store.get(loser_id)["status"] == "active"
    finally:
        store.close()


def test_secret_carrying_records_never_reach_the_judge(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    judge = _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        # A secret in the note text: the pair would form through
        # the shared alias if the record were eligible.
        store.append("server login password: hunter2", aliases=["office access"])
        store.append("office door code is on the wiki", aliases=["office access"])
        # A secret in an alias: the pair would form through the
        # notes' containment if the record were eligible.
        store.append(
            "the gym locker code changed",
            aliases=["server login password: hunter2"],
        )
        store.append("the gym locker code changed yesterday")
    finally:
        store.close()

    # The pass runs unattended: credential text must not be sent
    # to the judge model, so neither pair is ever formed.
    assert _run_pass() == []
    assert judge.prompts == []
    store = MemoryStore(db_path)
    try:
        assert len(store.records()) == 4
    finally:
        store.close()


def test_mark_superseded_inherits_the_later_last_use(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        loser = store.append("the wording in daily use")
        survivor = store.append("the stale wording that stays")
        loser_id = str(loser["memory_id"])
        survivor_id = str(survivor["memory_id"])
        store.db.execute(
            "UPDATE memories SET last_used_at = ? WHERE memory_id = ?",
            (5000.0, loser_id),
        )
        store.db.execute(
            "UPDATE memories SET last_used_at = ? WHERE memory_id = ?",
            (100.0, survivor_id),
        )
        store.db.commit()

        # The fact was in daily use under the loser's phrasing: the
        # survivor must not inherit the stale timestamp and expire
        # as if the fact itself had gone unused.
        assert store.mark_superseded(loser_id, survivor_id) is True
        assert float(store.get(survivor_id)["last_used_at"]) == 5000.0

        # And the survivor's own later use is never moved backwards
        # when the record folded into it was used even longer ago.
        third = store.append("a third wording")
        third_id = str(third["memory_id"])
        store.db.execute(
            "UPDATE memories SET last_used_at = ? WHERE memory_id = ?",
            (9000.0, survivor_id),
        )
        store.db.execute(
            "UPDATE memories SET last_used_at = ? WHERE memory_id = ?",
            (50.0, third_id),
        )
        store.db.commit()
        assert store.mark_superseded(third_id, survivor_id) is True
        assert float(store.get(survivor_id)["last_used_at"]) == 9000.0
    finally:
        store.close()


def test_mark_superseded_inherits_a_touch_landing_mid_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uagent.runtime.memory_store as memory_store_module
    from uagent.runtime.memory_store import MemoryStore

    db_path = tmp_path / "memory.sqlite3"
    store = MemoryStore(db_path)
    try:
        loser = store.append("the wording in daily use")
        survivor = store.append("the stale wording that stays")
        loser_id = str(loser["memory_id"])
        survivor_id = str(survivor["memory_id"])
        store.db.execute(
            "UPDATE memories SET last_used_at = ? WHERE memory_id = ?",
            (5000.0, loser_id),
        )
        store.db.execute(
            "UPDATE memories SET last_used_at = ? WHERE memory_id = ?",
            (100.0, survivor_id),
        )
        store.db.commit()
    finally:
        store.close()

    real_time = memory_store_module.time.time
    injected: list[bool] = []

    class _InjectingTime:
        @staticmethod
        def time() -> float:
            if not injected:
                injected.append(True)
                # Projection touches the loser after
                # mark_superseded read it but before its updates
                # land. The touch changes neither the revision nor
                # the aliases, so no fence can see it — the merge
                # must still inherit the touched timestamp, not
                # the stale one read at the start of the call.
                other = MemoryStore(db_path)
                try:
                    assert other.touch_last_used([loser_id], at=9000.0) == 1
                finally:
                    other.close()
            return real_time()

    store = MemoryStore(db_path)
    # Patch only after the store is open: opening a store also
    # reads the clock, and the injection must land inside the
    # mark_superseded call below, not before it.
    monkeypatch.setattr(memory_store_module, "time", _InjectingTime)
    try:
        assert store.mark_superseded(loser_id, survivor_id) is True
        assert store.get(loser_id)["status"] == "superseded"
        assert float(store.get(survivor_id)["last_used_at"]) == 9000.0
    finally:
        store.close()


def _restriction_generation(store) -> int:
    row = store.db.execute(
        "SELECT value FROM memory_metadata " "WHERE key = 'restriction_generation'"
    ).fetchone()
    return int(row["value"])


def test_dedup_merge_does_not_advance_the_restriction_generation(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        loser = store.append("the duplicate wording")
        survivor = store.append("the wording that stays")
        loser_id = str(loser["memory_id"])
        survivor_id = str(survivor["memory_id"])
        before = _restriction_generation(store)
        # A dedup merge is background bookkeeping, not a restriction
        # change: the loser's text survives on the survivor, so the
        # merge must not invalidate an unrelated in-flight projection
        # the way a content or rights change does.
        assert store.mark_superseded(loser_id, survivor_id) is True
        assert _restriction_generation(store) == before
        # The merge marker is transaction-local: nothing of it may
        # stay behind once the merge has committed.
        marker = store.db.execute(
            "SELECT value FROM memory_metadata " "WHERE key = 'dedup_merge_in_progress'"
        ).fetchone()
        assert marker is None
        # A failed merge leaves the generation and the marker alone.
        other = store.append("another duplicate wording")
        other_id = str(other["memory_id"])
        assert (
            store.mark_superseded(other_id, survivor_id, expected_loser_revision=99)
            is False
        )
        assert _restriction_generation(store) == before
        marker = store.db.execute(
            "SELECT value FROM memory_metadata " "WHERE key = 'dedup_merge_in_progress'"
        ).fetchone()
        assert marker is None
        # A foreground supersede is a real replacement, not cleanup:
        # it still advances the generation.
        assert store.supersede_by_id(other_id) is True
        assert _restriction_generation(store) > before
        # And an explicit deletion still advances it too.
        before = _restriction_generation(store)
        assert store.tombstone_by_id(survivor_id) is True
        assert _restriction_generation(store) > before
    finally:
        store.close()


def test_dedup_merge_exemption_reaches_databases_with_the_old_trigger(
    tmp_path: Path,
) -> None:
    import sqlite3

    from uagent.runtime.memory_store import MemoryStore

    db_path = tmp_path / "memory.sqlite3"
    store = MemoryStore(db_path)
    try:
        loser = store.append("the duplicate wording")
        survivor = store.append("the wording that stays")
        loser_id = str(loser["memory_id"])
        survivor_id = str(survivor["memory_id"])
    finally:
        store.close()

    # A database created before the exemption carries the old
    # trigger body, and CREATE TRIGGER IF NOT EXISTS alone would
    # keep it: plant that body, reopen, and the merge must still
    # leave the generation alone.
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TRIGGER IF EXISTS memories_restriction_UPDATE")
    conn.execute(
        "CREATE TRIGGER memories_restriction_UPDATE "
        "AFTER UPDATE OF note, aliases, owner, owner_id, project, "
        "audience_type, audience_id, revision, status ON memories "
        "WHEN NEW.status <> 'expired' BEGIN "
        "UPDATE memory_metadata SET value = "
        "CAST(CAST(value AS INTEGER) + 1 AS TEXT) "
        "WHERE key = 'restriction_generation'; END"
    )
    conn.commit()
    conn.close()

    store = MemoryStore(db_path)
    try:
        before = _restriction_generation(store)
        assert store.mark_superseded(loser_id, survivor_id) is True
        assert _restriction_generation(store) == before
    finally:
        store.close()


def test_mark_superseded_refuses_scoped_records(tmp_path: Path) -> None:
    from uagent.runtime.memory_access import ScopedMemoryStore
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        alice = ScopedMemoryStore(
            store, _access("alice", audiences=(("project", "demo"),))
        )
        first = alice.append("alice keeps her notes in a red binder")
        second = alice.append("alice keeps her notes in a red binder daily")
        first_id = str(first["memory_id"])
        second_id = str(second["memory_id"])
        # The restriction exemption a merge carries is only safe on
        # the legacy shelf: a scoped record must never be merged
        # under it, whatever the caller asks.
        assert store.mark_superseded(first_id, second_id) is False
        assert store.get(first_id)["status"] == "active"
        assert store.get(second_id)["status"] == "active"
    finally:
        store.close()


def test_merge_of_unrelated_records_keeps_an_in_flight_projection_current(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_projection import (
        memory_projection_access_is_current,
        prepare_memory_projection,
    )
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", "proj-a")
    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")

    saved = long_memory.save_long_memory(
        "the user's favourite color is blue", source="tool"
    )
    assert saved["saved"] is True

    core = type("Core", (), {})()
    core.workdir = str(repo_tmp_path)
    core.memory_owner = ""
    messages = [{"role": "user", "content": "what is the user's favourite color"}]
    snapshot = prepare_memory_projection(messages, core)
    assert snapshot is not None
    assert "favourite color is blue" in snapshot.evidence_content
    assert memory_projection_access_is_current(snapshot, core) is True

    # A background merge of two records the in-flight turn never
    # used must not invalidate its snapshot: with the generation
    # advanced, the round loop would break with
    # memory_access_changed and the turn would end mid-task.
    store = MemoryStore(db_path)
    try:
        loser = store.append("green tea is served in the morning")
        survivor = store.append("green tea is served in the morning daily")
        assert (
            store.mark_superseded(str(loser["memory_id"]), str(survivor["memory_id"]))
            is True
        )
    finally:
        store.close()
    assert memory_projection_access_is_current(snapshot, core) is True

    # The save-time replacement of the projected record itself is a
    # real change: the snapshot must go stale.
    store = MemoryStore(db_path)
    try:
        assert store.supersede_by_id(str(saved["memory_id"])) is True
    finally:
        store.close()
    assert memory_projection_access_is_current(snapshot, core) is False


def test_same_merge_keeps_the_fact_off_the_forget_boundary(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        older = store.append("Always write responses in Japanese please")
        newer = store.append("Always write responses in Japanese")
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
        _set_created(store, older_id, days_ago=10)
    finally:
        store.close()

    merged = _run_pass()
    assert merged == [{"survivor": newer_id, "loser": older_id, "verdict": "same"}]

    # A ``same`` merge is duplicate cleanup, not a forget: the
    # loser's wording carries exactly the survivor's still-active
    # fact, so it must not land on the forget boundary that screens
    # past-session excerpts and profile extraction.
    keys = long_memory.forgotten_note_keys_strict()
    assert (
        long_memory.note_key_for("Always write responses in Japanese please")
        not in keys
    )
    assert long_memory.note_key_for("Always write responses in Japanese") not in keys


def test_updated_merge_puts_the_old_fact_on_the_forget_boundary(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    _install_judge(monkeypatch, "updated")
    store = MemoryStore(db_path)
    try:
        older = store.append("Always write responses in Japanese please")
        newer = store.append("Always write responses in Japanese")
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
        _set_created(store, older_id, days_ago=10)
    finally:
        store.close()

    merged = _run_pass()
    assert merged == [{"survivor": newer_id, "loser": older_id, "verdict": "updated"}]

    # An ``updated`` merge is a replacement: the loser's fact is
    # genuinely gone, so its wording stays on the forget boundary
    # like any other retirement.
    keys = long_memory.forgotten_note_keys_strict()
    assert long_memory.note_key_for("Always write responses in Japanese please") in keys
    assert long_memory.note_key_for("Always write responses in Japanese") not in keys


def test_deleting_the_survivor_returns_a_same_merged_fact_to_the_boundary(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    _install_judge(monkeypatch, "same")
    store = MemoryStore(db_path)
    try:
        older = store.append("Always write responses in Japanese please")
        newer = store.append("Always write responses in Japanese")
        older_id = str(older["memory_id"])
        newer_id = str(newer["memory_id"])
        _set_created(store, older_id, days_ago=10)
    finally:
        store.close()

    merged = _run_pass()
    assert merged == [{"survivor": newer_id, "loser": older_id, "verdict": "same"}]
    keys = long_memory.forgotten_note_keys_strict()
    assert (
        long_memory.note_key_for("Always write responses in Japanese please")
        not in keys
    )

    # The user forgets the survivor: the merged loser's wording
    # joins its own on the boundary, so the deleted fact cannot
    # resurface in the older phrasing.
    assert long_memory.delete_long_memory_by_id(newer_id) is True
    keys = long_memory.forgotten_note_keys_strict()
    assert long_memory.note_key_for("Always write responses in Japanese") in keys
    assert long_memory.note_key_for("Always write responses in Japanese please") in keys
