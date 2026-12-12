"""Generation and display of the remaining memory fidelity proposals.

§4.1 rejected options, §4.2 caveats, §4.5 next actions as hypotheses, §4.7
verbatim quotes, §4.8 example marks and §4.9 secrets kept out of records.
"""

from __future__ import annotations

import json

from uagent.runtime.context_retrieval import compaction_checkpoint_record
from uagent.runtime.session_store import SessionStore
from uagent.runtime.structured_compaction import (
    attempt_structured_compaction,
    project_agent_state,
)


def _state(**structured):
    return {"structured_compaction": {"schema_version": 2, **structured}}


def test_caveats_stay_with_their_item_even_when_text_is_cut():
    projected = project_agent_state(
        _state(
            shared_facts={
                "f": {
                    "fact": "The API is stable " + "x" * 400,
                    "basis": "observed",
                    "caveats": ["only verified for v2 endpoints"],
                }
            },
            shared_constraints={
                "c": {
                    "constraint": "Do not deploy",
                    "status": "active",
                    "caveats": ["for now"],
                }
            },
        )
    )

    fact_line = next(line for line in projected.splitlines() if "API" in line)
    assert fact_line.endswith("… (caveat: only verified for v2 endpoints)")
    assert "- Do not deploy (caveat: for now)" in projected


def test_quote_keeps_exact_words_speaker_and_addressee():
    projected = project_agent_state(
        _state(
            goals={
                "g": {
                    "title": "Goal",
                    "decisions": {
                        "d": {
                            "decision": "User handles the release",
                            "status": "active",
                            "quote": {
                                "text": "I'll do it myself this time",
                                "speaker": "user",
                                "addressee": "assistant",
                            },
                        }
                    },
                }
            }
        )
    )

    assert (
        '- User handles the release (quote: "I\'ll do it myself this time"'
        " — user to assistant)" in projected
    )


def test_next_actions_are_shown_as_hypotheses_to_check():
    projected = project_agent_state(
        _state(
            goals={
                "g": {
                    "title": "Goal",
                    "next_action_observations": [
                        {
                            "text": "Run the migration",
                            "premise": "it has not run yet",
                            "check": "the last tool results",
                        }
                    ],
                }
            }
        )
    )

    assert "confirm in the latest messages" in projected
    assert (
        "- Run the migration (assumes: it has not run yet; "
        "check: the last tool results)" in projected
    )


def test_goal_without_next_actions_has_no_check_instruction():
    projected = project_agent_state(
        _state(goals={"g": {"title": "Goal", "progress_events": [{"text": "Done A"}]}})
    )

    assert "confirm in the latest messages" not in projected


def test_rejected_options_are_counted_not_shown():
    projected = project_agent_state(
        _state(
            goals={
                "g": {
                    "title": "Goal",
                    "rejected_options": {
                        "o1": {"option": "Use Postgres", "reason": "too heavy"},
                        "o2": {"option": "Use Redis", "reason": "no persistence"},
                    },
                }
            }
        )
    )

    assert "Use Postgres" not in projected
    assert "Rejected options:\n(2 turned down, kept in history;" in projected


def test_example_facts_are_marked():
    projected = project_agent_state(
        _state(
            shared_facts={
                "f": {
                    "fact": "A title like 'Q3 report — draft'",
                    "basis": "observed",
                    "is_example": True,
                }
            }
        )
    )

    assert "- [example, not a template] A title like" in projected


def test_retrieval_shows_qualifiers():
    checkpoint = {
        "checkpoint_id": "cp",
        "application_status": "applied",
        "record": {
            "schema_version": 2,
            "operation_id": "op",
            "goal_deltas": [
                {
                    "goal_delta_id": "d",
                    "title_hint": "Goal",
                    "next_action_observations": [
                        {"text": "Run it", "premise": "not run", "check": "logs"}
                    ],
                    "decisions": [
                        {
                            "decision_id": "x",
                            "decision": "User releases",
                            "status": "active",
                            "caveats": ["this sprint only"],
                            "quote": {"text": "I'll do it", "speaker": "user"},
                        }
                    ],
                    "rejected_options": [{"option_id": "o", "option": "Use Postgres"}],
                }
            ],
            "shared_facts": [
                {"fact": "Sample name", "basis": "observed", "is_example": True}
            ],
        },
    }

    content = compaction_checkpoint_record(checkpoint)["content"]

    assert "Next action: Run it (assumes: not run; check: logs)" in content
    assert (
        'Decision: User releases (caveat: this sprint only) (quote: "I\'ll do it"'
        " — user)" in content
    )
    assert "Shared fact (example, not a template): Sample name" in content
    assert "Use Postgres" not in content


def _seed(store, text):
    session = store.create_session(project="remaining", entry_point="test")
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
    return session.session_id, ref


def test_generation_keeps_proposal_fields_and_masks_secrets(tmp_path):
    text = "Use api_key=sk-live1234567890abcdef. Not Postgres: too heavy. I'll deploy."
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, ref = _seed(store, text)
        prompts = []

        def generate(prompt):
            prompts.append(prompt)
            return json.dumps(
                {
                    "goal_deltas": [
                        {
                            "goal_delta_id": "x",
                            "association": "new",
                            "title_hint": "Deploy",
                            "decisions": [
                                {
                                    "decision_id": "x",
                                    "decision": "User deploys",
                                    "caveats": ["this time"],
                                    "quote": {
                                        "text": "I'll deploy.",
                                        "speaker": "user",
                                        "source_refs": [ref],
                                    },
                                    "source_refs": [ref],
                                }
                            ],
                            "next_action_observations": [
                                {
                                    "text": "Verify the deploy",
                                    "premise": "deploy finished",
                                    "check": "CI status",
                                    "source_refs": [ref],
                                }
                            ],
                            "rejected_options": [
                                {
                                    "option_id": "x",
                                    "option": "Use Postgres",
                                    "reason": "too heavy",
                                    "source_refs": [ref],
                                }
                            ],
                            "source_refs": [ref],
                        }
                    ],
                    "shared_constraints": [],
                    "shared_facts": [
                        {
                            "fact_id": "x",
                            "fact": "The key is api_key=sk-live1234567890abcdef",
                            "basis": "observed",
                            "source_refs": [ref],
                        }
                    ],
                    "critical_context": [],
                    "narrative_continuation": [],
                }
            )

        outcome = attempt_structured_compaction(
            store=store,
            session_id=session_id,
            # The store already masks secrets in the raw history; the fake
            # model below still returns the secret, which must not be kept.
            source_messages=store.list_messages(session_id),
            provider="openai",
            model="test-model",
            locale="en",
            generate_text=generate,
        )

        assert outcome.status == "applied", outcome.reason
        system_prompt = prompts[0][0]["content"]
        for word in ("caveats", "rejected_options", "premise", "quote", "secret"):
            assert word in system_prompt
        stored = store.list_compaction_records(session_id)[0]["record"]
        serialized = json.dumps(stored)
        assert "sk-live1234567890abcdef" not in serialized
        assert "sk-live1234567890abcdef" not in json.dumps(
            store.get_agent_state(session_id)
        )
        assert "sk-live1234567890abcdef" not in outcome.summary
        delta = stored["goal_deltas"][0]
        assert delta["rejected_options"][0]["reason"] == "too heavy"
        assert delta["decisions"][0]["quote"]["text"] == "I'll deploy."
        assert delta["next_action_observations"][0]["check"] == "CI status"
        assert "(caveat: this time)" in outcome.summary
        assert "Use Postgres" not in outcome.summary
        assert "1 turned down" in outcome.summary


def test_schema_error_in_extracted_items_goes_through_repair(tmp_path):
    # A quote on a constraint is not in the schema. The error must reach the
    # repair round instead of discarding the whole result after it.
    text = "Do not deploy this time"
    with SessionStore(tmp_path / "s.sqlite3") as store:
        session_id, ref = _seed(store, text)
        prompts = []

        def generate(prompt):
            prompts.append(prompt)
            constraint = {
                "constraint_id": "x",
                "constraint": "Do not deploy this time",
                "source_refs": [ref],
            }
            if len(prompts) == 1:
                constraint["quote"] = {"text": text, "source_refs": [ref]}
            return json.dumps(
                {
                    "goal_deltas": [],
                    "shared_constraints": [constraint],
                    "shared_facts": [],
                    "critical_context": [],
                    "narrative_continuation": [],
                }
            )

        outcome = attempt_structured_compaction(
            store=store,
            session_id=session_id,
            source_messages=store.list_messages(session_id),
            provider="openai",
            model="test-model",
            locale="en",
            generate_text=generate,
        )

        assert outcome.status == "applied", outcome.reason
        assert len(prompts) == 2
        assert "schema_invalid: shared_constraints[0]" in prompts[1][1]["content"]
        assert "quote" in prompts[1][1]["content"]
        assert "Only decisions take a quote" in prompts[0][0]["content"]
        assert "- Do not deploy this time" in outcome.summary


def test_prompt_only_asks_for_fields_each_item_type_accepts():
    from uagent.runtime.structured_compaction import _generation_messages

    window = type("W", (), {"refs": (), "messages": ()})()
    system = _generation_messages(window, {}, locale="en")[0]["content"]

    assert "on a decision, constraint or fact put it in caveats" in system
    assert "observations, next actions and narrative items have no caveats" in system
    assert "Only decisions take a quote" in system
