from uagent.runtime.active_context import ContextCandidate
from uagent.runtime.context_retrieval import (
    compaction_checkpoint_record,
    retrieve_candidates,
)


def test_retrieve_candidates_ranks_query_match_and_returns_provider_neutral_items():
    records = [
        {
            "result_id": "unrelated",
            "summary": "weather report",
            "importance": "normal",
        },
        {
            "result_id": "matching",
            "summary": "database migration completed",
            "importance": "high",
            "artifact_preview": "migration details",
        },
    ]

    candidates = retrieve_candidates(records, query="database migration")

    assert [candidate.item_id for candidate in candidates] == [
        "matching",
        "unrelated",
    ]
    assert candidates[0].section == "tool_results"
    assert candidates[0].content == "migration details"


def test_retrieve_candidates_respects_limit():
    records = [{"result_id": str(index), "summary": "item"} for index in range(3)]

    assert len(retrieve_candidates(records, max_candidates=2)) == 2


def test_context_candidate_from_record_normalizes_persisted_shape():
    candidate = ContextCandidate.from_record(
        {
            "result_id": "artifact-1",
            "summary": "summary",
            "artifact_ref": "artifacts/a.txt",
            "section": "artifacts",
        }
    )

    assert candidate.item_id == "artifact-1"
    assert candidate.section == "artifacts"
    assert candidate.content == "summary"
    assert candidate.reference == "artifacts/a.txt"


def test_retrieve_candidates_uses_tool_name_and_artifact_preview_for_matching():
    records = [
        {
            "result_id": "tool-match",
            "tool_name": "database_query",
            "summary": "completed",
            "artifact_preview": "migration output",
        },
        {"result_id": "other", "summary": "unrelated"},
    ]

    candidates = retrieve_candidates(records, query="database migration")

    assert candidates[0].item_id == "tool-match"
    assert candidates[0].relevance == 0.5


def test_retrieve_candidates_supports_medium_importance_and_deterministic_ties():
    records = [
        {"result_id": "b", "summary": "same", "importance": "medium"},
        {"result_id": "a", "summary": "same", "importance": "normal"},
    ]

    candidates = retrieve_candidates(records, query="same")

    assert [candidate.item_id for candidate in candidates] == ["a", "b"]
    assert candidates[0].importance == 0.5


def test_retrieve_candidates_rejects_negative_limit():
    try:
        retrieve_candidates([], max_candidates=-1)
    except ValueError as exc:
        assert "max_candidates" in str(exc)
    else:
        raise AssertionError("negative max_candidates must be rejected")


def test_retrieve_candidates_preserves_non_tool_context_metadata():
    candidates = retrieve_candidates(
        [
            {
                "item_id": "memory-1",
                "source": "memory",
                "section": "memory",
                "title": "deployment decision",
                "content": "use the blue deployment",
                "importance": "high",
                "relevance": 0.8,
                "recency": 0.9,
                "reference": "memory://deployment",
            }
        ],
        query="deployment",
    )

    assert candidates[0].item_id == "memory-1"
    assert candidates[0].source == "memory"
    assert candidates[0].section == "memory"
    assert candidates[0].content == "use the blue deployment"
    assert candidates[0].relevance == 0.8
    assert candidates[0].recency == 0.9
    assert candidates[0].reference == "memory://deployment"


def test_retrieve_candidates_deduplicates_persisted_item_ids_before_limiting():
    candidates = retrieve_candidates(
        [
            {"result_id": "same", "summary": "unrelated"},
            {
                "result_id": "same",
                "summary": "database migration",
                "importance": "high",
            },
            {"result_id": "other", "summary": "other result"},
        ],
        query="database migration",
        max_candidates=2,
    )

    assert [candidate.item_id for candidate in candidates] == ["same", "other"]
    assert candidates[0].content == "database migration"


def _checkpoint(record_extra):
    record = {
        "schema_version": 1,
        "record_id": "rec-1",
        "operation_id": "op-1",
        "application_status": "applied",
        "source_start_seq": 1,
        "source_end_seq": 2,
    }
    record.update(record_extra)
    return {"checkpoint_id": "cp-1", "application_status": "applied", "record": record}


def test_checkpoint_record_hides_inactive_items_and_marks_tentative():
    checkpoint = _checkpoint(
        {
            "goal_deltas": [
                {
                    "goal_delta_id": "d1",
                    "goal_id": "g1",
                    "decisions": [
                        {
                            "decision_id": "dec-a",
                            "decision": "Use plan A",
                            "status": "active",
                        },
                        {
                            "decision_id": "dec-b",
                            "decision": "Use plan B",
                            "status": "superseded",
                        },
                        {
                            "decision_id": "dec-c",
                            "decision": "Maybe plan C",
                            "status": "tentative",
                        },
                    ],
                    "constraints": [
                        {
                            "constraint_id": "con-a",
                            "constraint": "Old rule",
                            "status": "revoked",
                        },
                    ],
                }
            ],
            "shared_constraints": [
                {
                    "constraint_id": "sc-1",
                    "constraint": "Shared live rule",
                    "status": "active",
                },
                {
                    "constraint_id": "sc-2",
                    "constraint": "Shared dead rule",
                    "status": "superseded",
                },
            ],
        }
    )

    content = compaction_checkpoint_record(checkpoint)["content"]

    assert "Decision: Use plan A" in content
    assert "Use plan B" not in content
    assert "Decision (tentative): Maybe plan C" in content
    assert "Old rule" not in content
    assert "Shared constraint: Shared live rule" in content
    assert "Shared dead rule" not in content


def test_checkpoint_record_uses_agent_state_for_later_supersession():
    # The checkpoint recorded these items as active; later checkpoints
    # replaced them, which only the materialized AgentState knows.
    checkpoint = _checkpoint(
        {
            "goal_deltas": [
                {
                    "goal_delta_id": "d1",
                    "association": "new",
                    "decisions": [
                        {
                            "decision_id": "dec-a",
                            "decision": "Ship on Friday",
                            "status": "active",
                        },
                        {
                            "decision_id": "dec-b",
                            "decision": "Keep the cache",
                            "status": "active",
                        },
                    ],
                    "constraints": [
                        {
                            "constraint_id": "con-a",
                            "constraint": "No schema change",
                            "status": "active",
                        },
                    ],
                }
            ],
            "shared_constraints": [
                {
                    "constraint_id": "sc-1",
                    "constraint": "Freeze main",
                    "status": "active",
                },
            ],
        }
    )
    agent_state = {
        "structured_compaction": {
            "schema_version": 1,
            "goal_delta_assignments": {"op-1:d1": "g-new"},
            "goals": {
                "g-new": {
                    "decisions": {
                        "dec-a": {"decision": "Ship on Friday", "status": "superseded"},
                        "dec-b": {"decision": "Keep the cache", "status": "active"},
                    },
                    "constraints": {
                        "con-a": {
                            "constraint": "No schema change",
                            "status": "revoked",
                        },
                    },
                }
            },
            "shared_constraints": {
                "sc-1": {"constraint": "Freeze main", "status": "revoked"},
            },
        }
    }

    without_state = compaction_checkpoint_record(checkpoint)["content"]
    with_state = compaction_checkpoint_record(checkpoint, agent_state=agent_state)[
        "content"
    ]

    assert "Ship on Friday" in without_state
    assert "Ship on Friday" not in with_state
    assert "Decision: Keep the cache" in with_state
    assert "No schema change" not in with_state
    assert "Freeze main" not in with_state


def test_checkpoint_record_falls_back_to_record_status_for_unknown_items():
    checkpoint = _checkpoint(
        {
            "goal_deltas": [
                {
                    "goal_delta_id": "d1",
                    "goal_id": "g-missing",
                    "decisions": [
                        {
                            "decision_id": "dec-x",
                            "decision": "Unknown to state",
                            "status": "active",
                        },
                    ],
                }
            ]
        }
    )

    content = compaction_checkpoint_record(
        checkpoint,
        agent_state={"structured_compaction": {"schema_version": 1, "goals": {}}},
    )["content"]

    assert "Decision: Unknown to state" in content
