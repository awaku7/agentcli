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
        # The loser's aliases moved over, in order, without dupes.
        assert survivor["aliases"] == ["運送会社勤務", "大阪の運送会社"]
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


def test_unparseable_judge_response_counts_as_unknown(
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
        store.append("user works at acme logistics in osaka")
        store.append("user works at acme logistics in kyoto")
    finally:
        store.close()

    # Not JSON: the pair counts as unknown, both records stay, and
    # the pair is still marked judged.
    assert _run_pass() == []
    assert len(calls) == 1
    store = MemoryStore(db_path)
    try:
        assert len(store.records()) == 2
    finally:
        store.close()
    assert _run_pass() == []
    assert len(calls) == 1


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
        assert merged["aliases"] == ["new phrase", "old phrase"]
        assert merged["supersedes_id"] == loser_id

        # The loser is no longer active: a second merge is refused.
        assert store.mark_superseded(loser_id, survivor_id) is False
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
