"""Schema version 2 of structured compaction (memory fidelity design).

Version 2 adds optional fields only. Version 1 records and states stay
readable; new records are written as version 2 and their facts must state
their basis (§4.3). Decisions and constraints may carry the conditions that
would make them change (§4.4).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from uagent.runtime.compaction_record import (
    SCHEMA_VERSION,
    CompactionRecord,
    CompactionValidationError,
    ConstraintRecord,
    DecisionQuote,
    DecisionRecord,
    FactRecord,
    GoalDelta,
    ProvenancedObservation,
    RejectedOption,
    SourceRef,
)
from uagent.runtime.compaction_reducer import (
    STATE_SCHEMA_VERSION,
    reduce_compaction_record,
)
from uagent.runtime.context_retrieval import compaction_checkpoint_record
from uagent.runtime.session_store import SessionStore
from uagent.runtime.structured_compaction import (
    attempt_structured_compaction,
    project_agent_state,
)

_REF = SourceRef(kind="message", ref_id="m1", scope_id="s1", session_seq=1)


def _record(**overrides) -> CompactionRecord:
    values = dict(
        record_id="r1",
        operation_id="op-1",
        application_status="applied",
        session_id="s1",
        actor_kind="runtime",
        actor_id="test",
        source_start_seq=1,
        source_end_seq=1,
        base_revision=0,
    )
    values.update(overrides)
    return CompactionRecord(**values)


def test_new_records_are_version_2():
    assert SCHEMA_VERSION == 2
    assert STATE_SCHEMA_VERSION == 2
    assert _record().schema_version == 2


def test_version_1_payload_decodes_and_round_trips_unchanged():
    record = _record(
        schema_version=1,
        shared_facts=(FactRecord("f1", "SQLite is used", (_REF,)),),
        goal_deltas=(
            GoalDelta(
                goal_delta_id="d1",
                association="new",
                title_hint="Goal",
                decisions=(DecisionRecord("dec", "Use SQLite", source_refs=(_REF,)),),
                source_refs=(_REF,),
            ),
        ),
    )
    payload = record.to_json()

    restored = CompactionRecord.from_json(payload)

    assert restored.schema_version == 1
    assert restored.to_json() == payload
    # No version 2 field appears while it holds its default.
    for name in ("basis", "as_of", "caveats", "is_example", "revisit_when", "quote"):
        assert f'"{name}"' not in payload
    assert '"rejected_options"' not in payload
    assert '"premise"' not in payload


def test_version_2_fact_requires_basis_but_version_1_does_not():
    fact = FactRecord("f1", "About 3 hours", (_REF,))
    with pytest.raises(CompactionValidationError, match="requires basis"):
        _record(shared_facts=(fact,))
    with pytest.raises(CompactionValidationError, match="requires basis"):
        _record(
            goal_deltas=(
                GoalDelta(
                    goal_delta_id="d1",
                    association="new",
                    title_hint="Goal",
                    facts=(fact,),
                    source_refs=(_REF,),
                ),
            )
        )
    assert _record(schema_version=1, shared_facts=(fact,)).schema_version == 1
    with pytest.raises(CompactionValidationError, match="fact basis"):
        FactRecord("f1", "x", (_REF,), basis="guess")


def test_all_version_2_fields_round_trip():
    record = _record(
        shared_facts=(
            FactRecord(
                "f1",
                "Build takes about 3 hours",
                (_REF,),
                basis="estimated",
                as_of="2026-12-12",
                caveats=("not measured on CI",),
                is_example=True,
            ),
        ),
        shared_constraints=(
            ConstraintRecord(
                "c1",
                "Freeze main",
                source_refs=(_REF,),
                caveats=("except hotfixes",),
                revisit_when=("release is cut",),
            ),
        ),
        goal_deltas=(
            GoalDelta(
                goal_delta_id="d1",
                association="new",
                title_hint="Goal",
                decisions=(
                    DecisionRecord(
                        "dec",
                        "Hold the outdoor event",
                        source_refs=(_REF,),
                        revisit_when=("it rains",),
                        quote=DecisionQuote(
                            "I'll do it myself this time",
                            (_REF,),
                            speaker="user",
                            addressee="assistant",
                        ),
                    ),
                ),
                next_action_observations=(
                    ProvenancedObservation(
                        "Run the migration",
                        (_REF,),
                        premise="migration not yet run",
                        check="tail of the session log",
                    ),
                ),
                rejected_options=(
                    RejectedOption(
                        "o1", "Use Postgres", (_REF,), reason="too heavy for local use"
                    ),
                ),
                source_refs=(_REF,),
            ),
        ),
    )

    restored = CompactionRecord.from_json(record.to_json())

    assert restored == record
    decision = restored.goal_deltas[0].decisions[0]
    assert decision.quote.speaker == "user"
    assert restored.goal_deltas[0].rejected_options[0].reason


def test_version_1_state_is_upgraded_on_next_reduction():
    v1_state = {
        "structured_compaction": {
            "schema_version": 1,
            "goals": {"g1": {"title": "Old goal", "decisions": {}, "facts": {}}},
            "goal_delta_assignments": {},
            "shared_constraints": {},
            "shared_facts": {},
            "critical_context": {},
            "unresolved_goal_deltas": {},
            "narrative_continuation": [],
            "deterministic": {
                name: []
                for name in (
                    "read_files",
                    "modified_files",
                    "created_files",
                    "deleted_files",
                    "artifact_refs",
                    "tool_call_refs",
                    "subagent_refs",
                    "executed_checks",
                    "pending_operation_events",
                    "tracking_coverage",
                )
            },
            "applied_operations": [],
        }
    }
    record = _record(
        goal_deltas=(
            GoalDelta(
                goal_delta_id="d1",
                association="new",
                title_hint="New goal",
                rejected_options=(
                    RejectedOption("o1", "Use Postgres", (_REF,), reason="heavy"),
                ),
                source_refs=(_REF,),
            ),
        ),
    )

    reduced = reduce_compaction_record(v1_state, record)["structured_compaction"]

    assert reduced["schema_version"] == 2
    assert reduced["goals"]["g1"]["rejected_options"] == {}
    assert reduced["goals"]["g1"]["completed_next_actions"] == []
    new_goal = next(g for g in reduced["goals"].values() if g["title"] == "New goal")
    assert new_goal["rejected_options"]["o1"]["option"] == "Use Postgres"
    # The input state is not mutated.
    assert v1_state["structured_compaction"]["schema_version"] == 1


def test_projection_marks_basis_time_and_revisit_conditions():
    state = {
        "structured_compaction": {
            "schema_version": 2,
            "shared_facts": {
                "f1": {"fact": "Build takes 3 hours", "basis": "estimated"},
                "f2": {
                    "fact": "Disk is 80% full",
                    "basis": "observed",
                    "as_of": "09:00",
                },
                "f3": {"fact": "Vendor ships Friday", "basis": "unknown"},
            },
            "shared_constraints": {
                "c1": {
                    "constraint": "Hold the event outdoors",
                    "status": "active",
                    "revisit_when": ["it rains", "fewer than 10 sign up"],
                }
            },
            "goals": {
                "g": {
                    "title": "Goal",
                    "decisions": {
                        "d": {
                            "decision": "Ship on Friday " + "x" * 400,
                            "status": "tentative",
                            "revisit_when": ["QA finds a blocker"],
                        }
                    },
                }
            },
        }
    }

    projected = project_agent_state(state)

    assert "- [estimated] Build takes 3 hours" in projected
    assert "- Disk is 80% full (as of 09:00)" in projected
    assert "- [basis unknown] Vendor ships Friday" in projected
    assert (
        "- Hold the event outdoors (revisit if: it rains; fewer than 10 sign up)"
        in projected
    )
    # The marker and the condition survive cutting a long decision text.
    decision_line = next(
        line for line in projected.splitlines() if "Ship on Friday" in line
    )
    assert decision_line.startswith("- [tentative] Ship on Friday")
    assert decision_line.endswith("… (revisit if: QA finds a blocker)")


def test_retrieval_marks_basis_and_revisit_conditions():
    checkpoint = {
        "checkpoint_id": "cp",
        "application_status": "applied",
        "record": {
            "schema_version": 2,
            "operation_id": "op",
            "shared_facts": [
                {"fact": "Build takes 3 hours", "basis": "estimated", "as_of": "noon"}
            ],
            "shared_constraints": [
                {
                    "constraint_id": "c",
                    "constraint": "Outdoors",
                    "status": "active",
                    "revisit_when": ["it rains"],
                }
            ],
        },
    }

    content = compaction_checkpoint_record(checkpoint)["content"]

    assert "Shared fact (estimated): Build takes 3 hours (as of noon)" in content
    assert "Shared constraint: Outdoors (revisit if: it rains)" in content


def _seed(store):
    session = store.create_session(project="v2", entry_point="test")
    text = "The build probably takes about 3 hours"
    store.append_message(
        session.session_id, "user", text, payload={"role": "user", "content": text}
    )
    row = store.list_indexed_messages(session.session_id)[0]
    ref = {
        "kind": "message",
        "ref_id": row["ref_id"],
        "scope_id": session.session_id,
        "session_seq": row["session_seq"],
    }
    return session.session_id, ref, text


def _response(ref, *, basis):
    fact = {"fact_id": "x", "fact": "Build takes about 3 hours", "source_refs": [ref]}
    if basis is not None:
        fact["basis"] = basis
    return json.dumps(
        {
            "goal_deltas": [],
            "shared_constraints": [],
            "shared_facts": [fact],
            "critical_context": [],
            "narrative_continuation": [],
        }
    )


def test_generation_repairs_a_fact_without_basis(tmp_path):
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, ref, text = _seed(store)
        prompts = []

        def generate(prompt):
            prompts.append(prompt)
            return _response(ref, basis=None if len(prompts) == 1 else "estimated")

        outcome = attempt_structured_compaction(
            store=store,
            session_id=session_id,
            source_messages=[{"role": "user", "content": text}],
            provider="openai",
            model="test-model",
            locale="en",
            generate_text=generate,
        )

        assert outcome.status == "applied"
        assert len(prompts) == 2
        assert "basis" in prompts[0][0]["content"]
        assert "fact_basis_required: shared_facts[0]" in prompts[1][1]["content"]
        assert "[estimated] Build takes about 3 hours" in outcome.summary
        stored = store.list_compaction_records(session_id)[0]["record"]
        assert stored["schema_version"] == 2
        assert stored["shared_facts"][0]["basis"] == "estimated"
        state = store.get_agent_state(session_id)["structured_compaction"]
        assert state["schema_version"] == 2


def test_generation_falls_back_when_basis_is_still_missing(tmp_path):
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, ref, text = _seed(store)

        outcome = attempt_structured_compaction(
            store=store,
            session_id=session_id,
            source_messages=[{"role": "user", "content": text}],
            provider="openai",
            model="test-model",
            locale="en",
            generate_text=lambda _prompt: _response(ref, basis=None),
        )

        assert outcome.status == "fallback"
        assert outcome.reason == "repair_failed"
        assert store.list_compaction_records(session_id) == []


def test_prompt_gives_top_level_facts_the_fact_shape():
    # shared_facts and critical_context items are facts too; without this
    # OpenAI models wrote critical_context items without basis every time.
    from uagent.runtime.structured_compaction import _generation_messages

    window = SimpleNamespace(refs=[], messages=[])
    system = _generation_messages(window, None, locale="en")[0]["content"]
    assert "each shared_facts and critical_context item is a fact" in system


def test_missing_basis_names_the_item(tmp_path):
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, ref, text = _seed(store)
        prompts = []
        context = {"fact_id": "c", "fact": "Deploy by hand", "source_refs": [ref]}

        def generate(prompt):
            prompts.append(prompt)
            payload = json.loads(_response(ref, basis="observed"))
            payload["critical_context"] = [context]
            return json.dumps(payload)

        attempt_structured_compaction(
            store=store,
            session_id=session_id,
            source_messages=[{"role": "user", "content": text}],
            provider="openai",
            model="test-model",
            locale="en",
            generate_text=generate,
        )

        assert "fact_basis_required: critical_context[0]" in prompts[1][1]["content"]


def _decision_response(ref, decision):
    return json.dumps(
        {
            "goal_deltas": [
                {
                    "association": "new",
                    "title_hint": "Study session",
                    "decisions": [{"decision_id": "d", **decision}],
                    "source_refs": [ref],
                }
            ],
            "shared_constraints": [
                {
                    "constraint_id": "c",
                    "constraint": "Do not book the venue",
                    "status": None,
                    "source_refs": [ref],
                }
            ],
            "shared_facts": [],
            "critical_context": [],
            "narrative_continuation": [],
        }
    )


def _attempt_once(store, session_id, text, response):
    calls = []

    def generate(prompt):
        calls.append(prompt)
        return response

    outcome = attempt_structured_compaction(
        store=store,
        session_id=session_id,
        source_messages=[{"role": "user", "content": text}],
        provider="openai",
        model="test-model",
        locale="en",
        generate_text=generate,
    )
    return outcome, calls


def test_null_status_and_a_quote_without_refs_need_no_repair(tmp_path):
    # OpenAI models wrote status null and DeepSeek a quote without
    # source_refs; both cost a repair round every time.
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, ref, text = _seed(store)
        decision = {
            "decision": "The user books the venue",
            "status": None,
            "quote": {"text": "I will book it myself this time", "speaker": "user"},
            "source_refs": [ref],
        }

        outcome, calls = _attempt_once(
            store, session_id, text, _decision_response(ref, decision)
        )

        assert outcome.status == "applied"
        assert len(calls) == 1
        stored = store.list_compaction_records(session_id)[0]["record"]
        saved = stored["goal_deltas"][0]["decisions"][0]
        assert saved["status"] == "active"
        assert saved["quote"]["source_refs"] == [ref]
        assert stored["shared_constraints"][0]["status"] == "active"


def test_an_unknown_status_error_lists_the_allowed_values(tmp_path):
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, ref, text = _seed(store)
        decision = {"decision": "Hold it outside", "status": "conditional"}
        decision["source_refs"] = [ref]

        _outcome, calls = _attempt_once(
            store, session_id, text, _decision_response(ref, decision)
        )

        assert "invalid decision status (use one of: active" in calls[1][1]["content"]


def test_prompt_lists_statuses_and_self_assignment_as_a_decision():
    from uagent.runtime.structured_compaction import _generation_messages

    window = SimpleNamespace(refs=[], messages=[])
    system = _generation_messages(window, None, locale="en")[0]["content"]
    assert "active, tentative, superseded or reverted" in system
    assert "A person saying who will do something" in system


def test_an_object_wrapped_in_prose_is_read_without_repair(tmp_path):
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, ref, text = _seed(store)
        reply = (
            "Here is the delta:\n```json\n"
            + _response(ref, basis="estimated")
            + "\n```\nLet me know if you need more."
        )

        outcome, calls = _attempt_once(store, session_id, text, reply)

        assert outcome.status == "applied"
        assert len(calls) == 1


def test_broken_json_error_says_where_it_broke(tmp_path):
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, ref, text = _seed(store)
        broken = _response(ref, basis="estimated").replace('"shared_facts": [', "", 1)

        _outcome, calls = _attempt_once(store, session_id, text, broken)

        error = calls[1][1]["content"].split("Validation error: ")[1]
        assert error.startswith("StructuredCompactionError: invalid_json: ")
        assert " at char " in error.splitlines()[0]


def test_string_caveats_and_a_delta_without_refs_need_no_repair(tmp_path):
    # gpt-5.6-luna sent caveats as a string, and a DeepSeek repair left a
    # goal delta citing nothing although its items cite their sources.
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, ref, text = _seed(store)
        payload = json.loads(
            _decision_response(
                ref,
                {
                    "decision": "Hold it outside",
                    "caveats": "only if it is sunny",
                    "revisit_when": "if it rains",
                    "source_refs": [ref],
                },
            )
        )
        payload["goal_deltas"][0]["source_refs"] = []

        outcome, calls = _attempt_once(store, session_id, text, json.dumps(payload))

        assert outcome.status == "applied"
        assert len(calls) == 1
        delta = store.list_compaction_records(session_id)[0]["record"]["goal_deltas"][0]
        assert delta["source_refs"] == [ref]
        assert delta["decisions"][0]["caveats"] == ["only if it is sunny"]
        assert delta["decisions"][0]["revisit_when"] == ["if it rains"]
