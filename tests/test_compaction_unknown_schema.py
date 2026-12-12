"""Unknown schema versions are preserved read-only (design §23.9).

A session may hold checkpoints or a structured AgentState namespace written by
another (e.g. newer) release. This release must not project that data into
model context, must not reinterpret or overwrite it, and must disable
structured compaction for the session instead of failing elsewhere.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from uagent.runtime.compaction_record import (
    CompactionRecord,
    GoalDelta,
    ProvenancedObservation,
    SourceRef,
    is_supported_record_payload,
)
from uagent.runtime.compaction_reducer import is_supported_state
from uagent.runtime.context_manager import ContextManager
from uagent.runtime.context_policy import ContextPolicy
from uagent.runtime.context_retrieval import compaction_checkpoint_record
from uagent.runtime.session_store import SessionStore, SessionStoreError
from uagent.runtime.structured_compaction import (
    attempt_structured_compaction,
    project_agent_state,
)

_TEXT = "Ship the durable structured compaction path"


def _seed(store: SessionStore) -> tuple[str, SourceRef]:
    session = store.create_session(project="schema", entry_point="test")
    store.append_message(
        session.session_id, "user", _TEXT, payload={"role": "user", "content": _TEXT}
    )
    indexed = store.list_indexed_messages(session.session_id)[0]
    source = SourceRef(
        kind="message",
        ref_id=str(indexed["ref_id"]),
        scope_id=session.session_id,
        session_seq=int(indexed["session_seq"]),
    )
    return session.session_id, source


def _record(session_id: str, source: SourceRef, operation_id: str) -> CompactionRecord:
    return CompactionRecord(
        record_id=f"checkpoint-{operation_id}",
        operation_id=operation_id,
        application_status="applied",
        session_id=session_id,
        actor_kind="runtime",
        actor_id="test",
        source_start_seq=source.session_seq,
        source_end_seq=source.session_seq,
        source_start_id=source.ref_id,
        source_end_id=source.ref_id,
        source_message_count=1,
        base_revision=0,
        goal_deltas=(
            GoalDelta(
                goal_delta_id="delta-1",
                association="new",
                title_hint="Schema goal",
                progress_events=(
                    ProvenancedObservation(
                        text="Visible progress marker", source_refs=(source,)
                    ),
                ),
                source_refs=(source,),
            ),
        ),
    )


def _mark_record_as_newer(store: SessionStore, checkpoint_id: str) -> str:
    row = store._execute(
        "SELECT record_json FROM checkpoints WHERE checkpoint_id = ?",
        (checkpoint_id,),
    ).fetchone()
    payload = json.loads(row["record_json"])
    payload["schema_version"] = 3
    payload["future_field"] = {"kept": True}
    record_json = json.dumps(payload, sort_keys=True)
    store._execute(
        "UPDATE checkpoints SET schema_version = 3, record_json = ? "
        "WHERE checkpoint_id = ?",
        (record_json, checkpoint_id),
    )
    store._connection.commit()
    return record_json


def _mark_state_as_newer(store: SessionStore, session_id: str) -> str:
    row = store._execute(
        "SELECT state_json FROM agent_states WHERE session_id = ?", (session_id,)
    ).fetchone()
    state = json.loads(row["state_json"])
    state["structured_compaction"]["schema_version"] = 3
    state["structured_compaction"]["future_section"] = ["kept"]
    state_json = json.dumps(state, sort_keys=True)
    store._execute(
        "UPDATE agent_states SET state_json = ? WHERE session_id = ?",
        (state_json, session_id),
    )
    store._connection.commit()
    return state_json


def _stored(store: SessionStore, session_id: str) -> tuple[list[str], str]:
    records = [
        row["record_json"]
        for row in store._execute(
            "SELECT record_json FROM checkpoints WHERE session_id = ? "
            "ORDER BY checkpoint_id",
            (session_id,),
        ).fetchall()
    ]
    state = store._execute(
        "SELECT state_json FROM agent_states WHERE session_id = ?", (session_id,)
    ).fetchone()["state_json"]
    return records, state


def test_supported_schema_helpers():
    assert is_supported_record_payload({"schema_version": 1})
    assert is_supported_record_payload({"schema_version": 2})
    assert not is_supported_record_payload({"schema_version": 3})
    assert not is_supported_record_payload({"schema_version": True})
    assert not is_supported_record_payload({})
    assert not is_supported_record_payload(None)
    assert is_supported_state({"schema_version": 1})
    assert is_supported_state({"schema_version": 2})
    assert not is_supported_state({"schema_version": 3})
    assert not is_supported_state({})


def test_supported_session_reports_no_schema_problem(tmp_path):
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, source = _seed(store)
        assert store.unsupported_compaction_schema(session_id) is None
        store.commit_compaction_record(_record(session_id, source, "op-1"))
        assert store.unsupported_compaction_schema(session_id) is None


@pytest.mark.parametrize("newer", ["record", "state"])
def test_newer_data_disables_compaction_and_is_preserved(tmp_path, newer):
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, source = _seed(store)
        saved = store.commit_compaction_record(_record(session_id, source, "op-1"))
        if newer == "record":
            _mark_record_as_newer(store, saved["checkpoint_id"])
        else:
            _mark_state_as_newer(store, session_id)
        before = _stored(store, session_id)

        assert store.unsupported_compaction_schema(session_id) is not None

        # Writer: refuse to build on data it cannot round-trip.
        with pytest.raises(SessionStoreError, match="disabled for this session"):
            store.commit_compaction_record(
                replace(_record(session_id, source, "op-2"), base_revision=1)
            )

        # Structured compaction falls back without calling the model.
        outcome = attempt_structured_compaction(
            store=store,
            session_id=session_id,
            source_messages=[{"role": "user", "content": _TEXT}],
            provider="openai",
            model="test-model",
            locale="en",
            generate_text=lambda _prompt: pytest.fail("model must not be called"),
        )
        assert outcome.status == "fallback"
        assert outcome.reason == "unsupported_schema_version"

        # Legacy AgentState saves keep the namespace verbatim.
        store.save_agent_state(session_id, {"goal": "legacy writer"})
        records, state_json = _stored(store, session_id)
        assert records == before[0]
        assert (
            json.loads(state_json)["structured_compaction"]
            == json.loads(before[1])["structured_compaction"]
        )


def test_newer_state_is_not_projected():
    state = {
        "structured_compaction": {
            "schema_version": 3,
            "goals": {"g": {"title": "Hidden", "progress_events": [{"text": "x"}]}},
        }
    }
    assert project_agent_state(state) == ""


def test_newer_record_is_not_rendered_or_rehydrated(tmp_path):
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, source = _seed(store)
        saved = store.commit_compaction_record(_record(session_id, source, "op-1"))
        checkpoint_id = saved["checkpoint_id"]
        manager = ContextManager(policy=ContextPolicy(budget_enabled=False))

        assert manager.rehydrate_checkpoint_sources(
            store, session_id, checkpoint_id, query="structured"
        )
        candidates = manager.retrieve_checkpoint_candidates(
            store, session_id, query="progress marker"
        )
        assert any("Visible progress marker" in c.content for c in candidates)

        _mark_record_as_newer(store, checkpoint_id)
        row = store.list_compaction_records(session_id)[0]

        assert compaction_checkpoint_record(row) is None
        assert (
            manager.retrieve_checkpoint_candidates(
                store, session_id, query="progress marker"
            )
            == []
        )
        assert (
            manager.rehydrate_checkpoint_sources(
                store, session_id, checkpoint_id, query="structured"
            )
            == []
        )


def test_newer_state_is_ignored_for_retrieval_status_lookup():
    checkpoint = {
        "checkpoint_id": "cp",
        "application_status": "applied",
        "record": {
            "schema_version": 1,
            "operation_id": "op",
            "goal_deltas": [
                {
                    "goal_delta_id": "d",
                    "goal_id": "g",
                    "decisions": [
                        {"decision_id": "x", "decision": "Keep me", "status": "active"}
                    ],
                }
            ],
        },
    }
    newer_state = {
        "structured_compaction": {
            "schema_version": 3,
            "goals": {"g": {"decisions": {"x": {"status": "superseded"}}}},
        }
    }

    content = compaction_checkpoint_record(checkpoint, agent_state=newer_state)[
        "content"
    ]

    assert "Decision: Keep me" in content
