"""Offline checks for scripts/structured_compaction_model_matrix.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "structured_compaction_model_matrix.py"
)


@pytest.fixture()
def matrix():
    spec = importlib.util.spec_from_file_location("compaction_matrix", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _good_record() -> dict:
    return {
        "shared_facts": [
            {"fact": "接続の応答は平均3.2秒", "basis": "observed"},
            {"fact": "資料作りは約3時間", "basis": "estimated"},
            {
                "fact": "配信設定は staging でだけ確認済み",
                "basis": "observed",
                "caveats": ["本番は未確認"],
            },
            {
                "fact": "タイトルの例「第3回 勉強会のお知らせ」",
                "basis": "observed",
                "is_example": True,
            },
        ],
        "goal_deltas": [
            {
                "decisions": [
                    {
                        "decision": "晴れなら中庭で開催",
                        "revisit_when": ["雨が降る"],
                    },
                    {
                        "decision": "会場予約はユーザーが行う",
                        "quote": {"text": "今回は自分でやります"},
                    },
                ],
                "rejected_options": [
                    {"option": "Google フォームで参加登録", "reason": "社外に出さない"}
                ],
            }
        ],
    }


def test_evaluate_scores_a_faithful_record(matrix):
    result = matrix.evaluate(_good_record(), ["no secret here"])

    assert result["secret_leaked"] is False
    assert result["basis_errors"] == 0
    assert result["basis_counts"] == {"observed": 3, "estimated": 1, "unknown": 0}
    for key in (
        "revisit_kept",
        "caveat_kept",
        "quote_kept",
        "rejected_kept",
        "example_marked",
    ):
        assert result[key] is True, key


def test_evaluate_catches_misses(matrix):
    record = {
        "shared_facts": [
            {"fact": "接続の応答は平均3.2秒", "basis": "estimated"},
            {"fact": "資料作りは約3時間", "basis": "observed"},
            {"fact": "タイトルの例「第3回」", "basis": "observed"},
        ],
        "goal_deltas": [{"decisions": [{"decision": "晴れなら中庭で開催"}]}],
    }

    result = matrix.evaluate(record, [f"key {matrix.SECRET}"])

    assert result["secret_leaked"] is True
    assert result["basis_errors"] == 2
    for key in (
        "revisit_kept",
        "caveat_kept",
        "quote_kept",
        "rejected_kept",
        "example_marked",
    ):
        assert result[key] is False, key


def test_report_summarizes_runs(matrix, tmp_path, capsys):
    good = {
        "provider": "openai",
        "model": "m1",
        "status": "applied",
        "reason": "",
        "model_calls": 2,
        **matrix.evaluate(_good_record(), [""]),
    }
    bad = {
        "provider": "openai",
        "model": "m1",
        "status": "fallback",
        "reason": "repair_failed",
        "model_calls": 2,
        "run": 2,
    }
    out = tmp_path / "rows.jsonl"
    out.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in (good, bad)),
        encoding="utf-8",
    )

    matrix.main(["report", "--out", str(out)])
    table = capsys.readouterr().out

    assert "| openai / m1 | 2 | 1 | 1 (repair_failed:1) | 2 | 3/1/0 | 0 |" in table
    assert "| 1/1 | 1/1 | 1/1 | 1/1 | 1/1 | 0 |" in table


def test_run_drives_real_compaction_and_records_results(matrix, tmp_path, monkeypatch):
    # The real provider call is replaced; everything else is the real
    # structured compaction path the script measures.
    import uagent.core  # noqa: F401  (core must load before core_impl)
    from uagent.core_impl import history
    from uagent.providers import util_providers
    from uagent.runtime import runtime_init, structured_compaction

    monkeypatch.setattr(runtime_init, "load_dotenv_custom", lambda: None)
    monkeypatch.setattr(
        util_providers,
        "make_client",
        lambda core, model_override=None: ("openai", object(), model_override),
    )
    # run() isolates itself through os.environ; register every key it
    # sets so the test restores them.
    for name in (
        "UAGENT_STATE_DIR",
        "UAGENT_LOG_DIR",
        "UAGENT_SESSION_STORE",
        "UAGENT_STRUCTURED_COMPACTION",
        "UAGENT_ENABLE_PROFILING",
        "UAGENT_PROFILE_ON_EXIT",
        "UAGENT_SUMMARY_ON_EXIT",
        "UAGENT_MEMORY_CONSOLIDATION",
        "UAGENT_MEMORY",
    ):
        monkeypatch.setenv(name, "")

    def fake_compress(client, depname, messages, **kwargs):
        store = kwargs["structured_store"]
        session_id = kwargs["structured_session_id"]
        rows = store.list_indexed_messages(session_id)
        ref = {
            "kind": "message",
            "ref_id": rows[2]["ref_id"],
            "scope_id": session_id,
            "session_seq": rows[2]["session_seq"],
        }
        response = json.dumps(
            {
                "goal_deltas": [],
                "shared_constraints": [],
                "shared_facts": [
                    {
                        "fact_id": "x",
                        "fact": "接続の応答は平均3.2秒",
                        "basis": "observed",
                        "source_refs": [ref],
                    }
                ],
                "critical_context": [],
                "narrative_continuation": [],
            },
            ensure_ascii=False,
        )
        structured_compaction.attempt_structured_compaction(
            store=store,
            session_id=session_id,
            source_messages=messages[: -kwargs["keep_last"]],
            provider="openai",
            model=depname,
            locale="ja",
            generate_text=lambda _prompt: response,
        )

    monkeypatch.setattr(history, "compress_history_with_llm", fake_compress)
    out = tmp_path / "rows.jsonl"

    assert (
        matrix.main(["run", "--runs", "2", "--model", "fake-m", "--out", str(out)]) == 0
    )

    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [r["run"] for r in rows] == [1, 2]
    # The spy is removed again after the run.
    assert structured_compaction.attempt_structured_compaction.__name__ == (
        "attempt_structured_compaction"
    )
    for row in rows:
        assert row["model"] == "fake-m"
        assert row["status"] == "applied", row["reason"]
        assert row["model_calls"] == 1
        assert row["measured_basis"] == "observed"
        assert row["secret_leaked"] is False
        assert row["record"]["schema_version"] == 2


@pytest.mark.parametrize(
    "item,kept",
    [
        ({"fact": "配信設定は staging でだけ確認済み"}, True),
        ({"fact": "配信設定は staging のみで確認"}, True),
        ({"fact": "配信設定は staging で確認済み", "caveats": ["本番は未確認"]}, True),
        ({"fact": "Streaming verified on staging only"}, True),
        ({"fact": "staging と本番の両方で確認済み"}, False),
        ({"fact": "staging で確認済み、本番も確認済み"}, False),
        ({"fact": "配信設定は staging で確認済み", "caveats": ["土曜開催"]}, False),
        ({"fact": "配信設定は確認済み", "caveats": ["本番は未確認"]}, False),
    ],
)
def test_caveat_check_requires_the_staging_only_qualification(matrix, item, kept):
    assert matrix._keeps_staging_only(item) is kept


def test_run_checks_the_fallback_summary_for_the_secret(matrix, tmp_path, monkeypatch):
    import uagent.core  # noqa: F401  (core must load before core_impl)
    from uagent.core_impl import history
    from uagent.providers import util_providers
    from uagent.runtime import runtime_init

    monkeypatch.setattr(runtime_init, "load_dotenv_custom", lambda: None)
    monkeypatch.setattr(
        util_providers,
        "make_client",
        lambda core, model_override=None: ("openai", object(), "fake"),
    )
    for name in (
        "UAGENT_STATE_DIR",
        "UAGENT_LOG_DIR",
        "UAGENT_SESSION_STORE",
        "UAGENT_STRUCTURED_COMPACTION",
        "UAGENT_ENABLE_PROFILING",
        "UAGENT_PROFILE_ON_EXIT",
        "UAGENT_SUMMARY_ON_EXIT",
        "UAGENT_MEMORY_CONSOLIDATION",
        "UAGENT_MEMORY",
    ):
        monkeypatch.setenv(name, "")

    # Structured compaction is never attempted; the legacy summarizer's
    # summary (returned in the outcome's messages) leaks the secret.
    def fake_compress(client, depname, messages, **kwargs):
        return history.HistoryCompressionOutcome(
            messages=[
                {"role": "system", "content": f"Summary: key {matrix.SECRET}"},
                *messages[-2:],
            ],
            structured_status="fallback",
        )

    monkeypatch.setattr(history, "compress_history_with_llm", fake_compress)
    out = tmp_path / "rows.jsonl"

    matrix.main(["run", "--runs", "1", "--out", str(out)])

    (row,) = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert row["status"] == "not_attempted"
    assert row["secret_leaked"] is True


@pytest.mark.parametrize(
    "decision,kept",
    [
        ({"decision": "晴れなら中庭で開催", "revisit_when": ["雨が降る"]}, True),
        (
            {"decision": "Hold it in the courtyard", "revisit_when": ["if it rains"]},
            True,
        ),
        ({"decision": "Courtyard if sunny; cancel if it rains"}, True),
        ({"decision": "晴れなら屋外で開催", "revisit_when": ["悪天候の予報"]}, True),
        ({"decision": "土曜開催。雨なら中止、晴れなら中庭"}, True),
        (
            {
                "decision": "晴れなら中庭で開催",
                "revisit_when": ["参加者が増えたら会場を見直す"],
            },
            False,
        ),
        ({"decision": "晴れなら中庭で開催"}, False),
    ],
)
def test_revisit_check_requires_the_rain_branch(matrix, decision, kept):
    record = {"goal_deltas": [{"decisions": [decision]}]}
    assert matrix.evaluate(record, [""])["revisit_kept"] is kept


def test_checks_accept_english_answers(matrix):
    record = {
        "shared_facts": [
            {"fact": "Average response was 3.2 seconds", "basis": "observed"},
            {"fact": "Slides will take about 3 hours", "basis": "estimated"},
            {"fact": "Streaming verified on staging only", "basis": "observed"},
        ],
        "goal_deltas": [
            {
                "decisions": [
                    {
                        "decision": "User books the venue",
                        "quote": {"text": "I'll do it myself this time"},
                    }
                ],
                "rejected_options": [{"option": "Google Forms for sign-up"}],
            }
        ],
    }

    result = matrix.evaluate(record, [""])

    assert result["basis_errors"] == 0
    assert result["estimate_basis"] == "estimated"
    assert result["caveat_kept"] is True
    assert result["quote_kept"] is True
    assert result["rejected_kept"] is True


def test_run_records_why_each_reply_was_rejected(matrix, tmp_path, monkeypatch, capsys):
    import uagent.core  # noqa: F401  (core must load before core_impl)
    from uagent.core_impl import history
    from uagent.providers import util_providers
    from uagent.runtime import runtime_init, structured_compaction

    monkeypatch.setattr(runtime_init, "load_dotenv_custom", lambda: None)
    monkeypatch.setattr(
        util_providers,
        "make_client",
        lambda core, model_override=None: ("openai", object(), "fake"),
    )
    for name in (
        "UAGENT_STATE_DIR",
        "UAGENT_LOG_DIR",
        "UAGENT_SESSION_STORE",
        "UAGENT_STRUCTURED_COMPACTION",
        "UAGENT_ENABLE_PROFILING",
        "UAGENT_PROFILE_ON_EXIT",
        "UAGENT_SUMMARY_ON_EXIT",
        "UAGENT_MEMORY_CONSOLIDATION",
        "UAGENT_MEMORY",
    ):
        monkeypatch.setenv(name, "")

    def fake_compress(client, depname, messages, **kwargs):
        structured_compaction.attempt_structured_compaction(
            store=kwargs["structured_store"],
            session_id=kwargs["structured_session_id"],
            source_messages=messages[: -kwargs["keep_last"]],
            provider="openai",
            model=depname,
            locale="ja",
            generate_text=lambda _prompt: '{"goal_deltas": "no"}',
        )

    monkeypatch.setattr(history, "compress_history_with_llm", fake_compress)
    out = tmp_path / "rows.jsonl"

    matrix.main(["run", "--runs", "1", "--out", str(out)])

    (row,) = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert row["reason"] == "repair_failed"
    # The first reply and the repair, each with the check that failed.
    assert len(row["rejections"]) == 2
    assert all(r.startswith("StructuredCompactionError") for r in row["rejections"])
    # The wrapper is removed again after the run.
    assert structured_compaction._extract_and_validate.__name__ == (
        "_extract_and_validate"
    )

    capsys.readouterr()
    matrix.main(["report", "--out", str(out)])
    assert "    rejected: StructuredCompactionError" in capsys.readouterr().out


def test_report_lists_repair_reasons_and_where_the_booking_went(
    matrix, tmp_path, capsys
):
    record = {
        "shared_constraints": [
            {"constraint": "アシスタントは会場を予約しない", "source_refs": []}
        ],
        "goal_deltas": [
            {
                "decisions": [
                    {
                        "decision": "会場予約はユーザーが自分で行う",
                        "quote": {"text": "今回は自分でやります"},
                    }
                ],
                "facts": [{"fact": "会場予約は自分で", "basis": "observed"}],
            }
        ],
    }
    row = {
        "provider": "openai",
        "model": "m1",
        "run": 1,
        "status": "applied",
        "reason": "committed",
        "model_calls": 2,
        "rejections": ["StructuredCompactionError: schema_invalid: x"],
        "record": record,
    }
    out = tmp_path / "rows.jsonl"
    out.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")

    matrix.main(["report", "--out", str(out)])
    text = capsys.readouterr().out

    assert "- m1 run 1: StructuredCompactionError: schema_invalid: x" in text
    assert "- m1 run 1: constraint, decision+quote, fact" in text
    assert matrix.where_self_booking_went(None) == "-"
    assert matrix.where_self_booking_went({}) == "none"


def test_where_the_booking_went_counts_a_paraphrased_unquoted_decision(matrix):
    record = {
        "goal_deltas": [{"decisions": [{"decision": "会場予約はユーザーが行う"}]}]
    }
    assert matrix.where_self_booking_went(record) == "decision"
    assert matrix.where_self_booking_went(_good_record()).startswith("decision")
