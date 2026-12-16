from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest


def _use_jsonl(monkeypatch: pytest.MonkeyPatch, tmp: Path) -> None:
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(tmp / "mem.jsonl"))


def _messages(user_turns: int) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [{"role": "system", "content": "sys"}]
    for index in range(user_turns):
        messages.append({"role": "user", "content": f"質問 {index}"})
        messages.append({"role": "assistant", "content": f"回答 {index}"})
    return messages


def _record_worker(monkeypatch: pytest.MonkeyPatch) -> list[list[dict[str, Any]]]:
    from uagent.runtime import memory_consolidation

    calls: list[list[dict[str, Any]]] = []

    def _fake_worker(messages, core, owner="", project=""):  # noqa: ANN001, ANN202
        calls.append(list(messages))
        return True

    monkeypatch.setattr(memory_consolidation, "_consolidation_worker", _fake_worker)
    return calls


def _wait_for(calls: list, count: int) -> None:
    for _ in range(60):
        if len(calls) >= count:
            return
        time.sleep(0.05)
    raise AssertionError(f"expected {count} worker calls, got {len(calls)}")


def _settle() -> None:
    # Let the tracked worker wrapper release its in-flight slot.
    time.sleep(0.2)


def test_boundary_first_pass_covers_the_whole_conversation(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    calls = _record_worker(monkeypatch)
    messages = _messages(2)

    memory_consolidation.run_boundary_consolidation(
        messages, core=None, session_id="s-boundary"
    )
    _wait_for(calls, 1)
    assert len(calls[0]) == len(messages)


def test_boundary_second_pass_extracts_only_the_new_span(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    calls = _record_worker(monkeypatch)
    messages = _messages(2)

    memory_consolidation.run_boundary_consolidation(
        messages, core=None, session_id="s-span"
    )
    _wait_for(calls, 1)
    _settle()

    grown = messages + [
        {"role": "user", "content": "質問 2"},
        {"role": "assistant", "content": "回答 2"},
    ]
    memory_consolidation.run_boundary_consolidation(
        grown, core=None, session_id="s-span"
    )
    _wait_for(calls, 2)
    # Only the span since the watermark reached the worker.
    assert [m["content"] for m in calls[1]] == ["質問 2", "回答 2"]

    _settle()
    # The watermark advanced over the full list: an unchanged
    # conversation costs no further pass.
    memory_consolidation.run_boundary_consolidation(
        grown, core=None, session_id="s-span"
    )
    _settle()
    assert len(calls) == 2


def test_boundary_span_without_a_user_turn_launches_no_pass(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    calls = _record_worker(monkeypatch)
    messages = _messages(1)

    memory_consolidation.run_boundary_consolidation(
        messages, core=None, session_id="s-assistant-only"
    )
    _wait_for(calls, 1)
    _settle()

    # An assistant-only addition is not extracted on its own...
    grown = messages + [{"role": "assistant", "content": "追記"}]
    memory_consolidation.run_boundary_consolidation(
        grown, core=None, session_id="s-assistant-only"
    )
    _settle()
    assert len(calls) == 1

    # ...but it joins the span once a user turn arrives.
    grown = grown + [
        {"role": "user", "content": "質問 1"},
        {"role": "assistant", "content": "回答 1"},
    ]
    memory_consolidation.run_boundary_consolidation(
        grown, core=None, session_id="s-assistant-only"
    )
    _wait_for(calls, 2)
    assert [m["content"] for m in calls[1]] == ["追記", "質問 1", "回答 1"]


def test_boundary_reshaped_history_falls_back_to_the_full_list(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    calls = _record_worker(monkeypatch)
    messages = _messages(2)

    memory_consolidation.run_boundary_consolidation(
        messages, core=None, session_id="s-reshaped"
    )
    _wait_for(calls, 1)
    _settle()

    # History compression replaced the earlier messages with a
    # summary: the recorded boundary no longer matches, so the pass
    # reads the whole (reshaped) list instead of a wrong slice.
    reshaped = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "[summary of earlier turns]"},
        {"role": "user", "content": "質問 2"},
        {"role": "assistant", "content": "回答 2"},
    ]
    memory_consolidation.run_boundary_consolidation(
        reshaped, core=None, session_id="s-reshaped"
    )
    _wait_for(calls, 2)
    assert len(calls[1]) == len(reshaped)


def test_idle_gap_fires_once_after_the_gap(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    monkeypatch.setenv("UAGENT_MEMORY_IDLE_GAP_MIN", "10")
    calls = _record_worker(monkeypatch)
    messages = _messages(1)
    start = 1_700_000_000.0

    # No recorded activity yet: nothing to measure a gap from.
    assert (
        memory_consolidation.run_idle_gap_consolidation(
            messages, core=None, session_id="s-idle", now=start + 3600
        )
        is False
    )

    memory_consolidation.note_turn_activity("s-idle", now=start)

    # Inside the gap: no pass.
    assert (
        memory_consolidation.run_idle_gap_consolidation(
            messages, core=None, session_id="s-idle", now=start + 599
        )
        is False
    )
    _settle()
    assert calls == []

    # Past the gap with an uncovered span: the boundary pass fires.
    assert (
        memory_consolidation.run_idle_gap_consolidation(
            messages, core=None, session_id="s-idle", now=start + 601
        )
        is True
    )
    _wait_for(calls, 1)
    _settle()

    # The pass covered the conversation: a later resume does not
    # extract the same span again.
    assert (
        memory_consolidation.run_idle_gap_consolidation(
            messages, core=None, session_id="s-idle", now=start + 7200
        )
        is False
    )
    _settle()
    assert len(calls) == 1


def test_idle_gap_ignores_incoming_turn_when_previous_is_covered(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    monkeypatch.setenv("UAGENT_MEMORY_IDLE_GAP_MIN", "10")
    calls = _record_worker(monkeypatch)
    messages = _messages(1)
    start = 1_700_000_000.0

    # The previous conversation is already fully consolidated.
    memory_consolidation.run_boundary_consolidation(
        messages, core=None, session_id="s-idle-covered"
    )
    _wait_for(calls, 1)
    _settle()
    memory_consolidation.note_turn_activity("s-idle-covered", now=start)

    # At turn start the incoming user message is already appended.
    # It must not make the covered previous span look uncovered, and
    # it must not be extracted on its own.
    resumed = messages + [{"role": "user", "content": "質問 1"}]
    assert (
        memory_consolidation.run_idle_gap_consolidation(
            resumed, core=None, session_id="s-idle-covered", now=start + 601
        )
        is False
    )
    _settle()
    assert len(calls) == 1


def test_idle_gap_extracts_previous_span_not_the_incoming_turn(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    monkeypatch.setenv("UAGENT_MEMORY_IDLE_GAP_MIN", "10")
    calls = _record_worker(monkeypatch)
    messages = _messages(1)
    start = 1_700_000_000.0
    memory_consolidation.note_turn_activity("s-idle-span", now=start)

    resumed = messages + [{"role": "user", "content": "質問 1"}]
    assert (
        memory_consolidation.run_idle_gap_consolidation(
            resumed, core=None, session_id="s-idle-span", now=start + 601
        )
        is True
    )
    _wait_for(calls, 1)
    # Only the previous span reached the worker; the watermark covers
    # that span alone, not the incoming turn.
    assert [m["content"] for m in calls[0]] == [m["content"] for m in messages]
    _settle()

    # The incoming exchange is still available to its completion pass.
    completed = resumed + [{"role": "assistant", "content": "回答 1"}]
    memory_consolidation.run_boundary_consolidation(
        completed, core=None, session_id="s-idle-span"
    )
    _wait_for(calls, 2)
    assert [m["content"] for m in calls[1]] == ["質問 1", "回答 1"]


def test_on_turn_completed_skips_an_interrupted_turn(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    calls = _record_worker(monkeypatch)
    messages = _messages(1)

    stopped = SimpleNamespace(
        _last_round_reason="interrupted",
        _session_store_active_id="s-stopped",
        SESSION_ID="",
    )
    memory_consolidation.on_turn_completed(messages, stopped)
    _settle()
    # No extraction over the unfinished span...
    assert calls == []
    # ...but the stopped turn still restarts the idle-gap clock, and
    # its span stays uncovered for a later boundary.
    assert memory_consolidation._last_turn_at("s-stopped") > 0
    assert memory_consolidation._session_is_covered("s-stopped", messages) is False

    finished = SimpleNamespace(
        _last_round_reason="",
        _session_store_active_id="s-finished",
        SESSION_ID="",
    )
    memory_consolidation.on_turn_completed(messages, finished)
    _wait_for(calls, 1)


def test_turn_completed_with_consolidation_disabled_writes_nothing(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    monkeypatch.setenv("UAGENT_MEMORY_CONSOLIDATION", "0")
    calls = _record_worker(monkeypatch)
    core = SimpleNamespace(
        _session_store_active_id="s-optout",
        SESSION_ID="s-optout",
        _last_round_reason="",
    )

    memory_consolidation.on_turn_completed(_messages(1), core)
    _settle()
    assert calls == []
    # Not even the idle-gap clock: the state file must not appear.
    state_path = repo_tmp_path / "memory_consolidation_state.json"
    assert not state_path.exists()


def test_note_turn_activity_does_not_mark_coverage(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    messages = _messages(1)

    memory_consolidation.note_turn_activity("s-clock", now=1_700_000_000.0)
    assert memory_consolidation._last_turn_at("s-clock") == 1_700_000_000.0
    assert memory_consolidation._session_is_covered("s-clock", messages) is False
    assert memory_consolidation._span_start("s-clock", messages) == 0


def test_remote_turn_does_not_write_the_idle_gap_clock(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation
    from uagent.runtime.identity_context import TurnContext, bind_turn_context

    _use_jsonl(monkeypatch, repo_tmp_path)
    web_turn = TurnContext(
        principal_id="alice",
        room_id="room-1",
        project_id="demo",
        session_id="s-web",
        entry_point="web",
        authenticated=True,
        authn_kind="oidc",
        server_bound_project=True,
    )
    with bind_turn_context(web_turn):
        memory_consolidation.note_turn_activity("s-web", now=100.0)
    state_path = repo_tmp_path / "memory_consolidation_state.json"
    assert not state_path.exists()

    # A local turn still records the clock.
    memory_consolidation.note_turn_activity("s-local", now=100.0)
    assert memory_consolidation._last_turn_at("s-local") == 100.0
    assert memory_consolidation._last_turn_at("s-web") == 0.0


def test_state_write_replaces_the_file_and_leaves_no_temp_files(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    memory_consolidation.note_turn_activity("s-a", now=1.0)
    memory_consolidation.note_turn_activity("s-b", now=2.0)
    assert memory_consolidation._last_turn_at("s-a") == 1.0
    assert memory_consolidation._last_turn_at("s-b") == 2.0
    leftovers = [p.name for p in repo_tmp_path.iterdir() if p.suffix == ".tmp"]
    assert leftovers == []


def test_state_write_falls_back_when_replace_keeps_failing(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    monkeypatch.setattr(memory_consolidation, "_REPLACE_RETRY_DELAY", 0.0)

    def _locked(src, dst):  # noqa: ANN001, ANN202
        raise PermissionError("file is open in another process")

    monkeypatch.setattr(memory_consolidation.os, "replace", _locked)
    memory_consolidation.note_turn_activity("s-locked", now=5.0)
    # The update is not lost, and the temporary file is cleaned up.
    assert memory_consolidation._last_turn_at("s-locked") == 5.0
    leftovers = [p.name for p in repo_tmp_path.iterdir() if p.suffix == ".tmp"]
    assert leftovers == []


@pytest.mark.parametrize(
    ("reason", "expect_pass"),
    [("error", False), ("loop_guard", True), ("max_tool_rounds", True)],
)
def test_on_turn_completed_skips_only_provider_errors(
    reason: str,
    expect_pass: bool,
    repo_tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from uagent.runtime import memory_consolidation

    _use_jsonl(monkeypatch, repo_tmp_path)
    calls = _record_worker(monkeypatch)
    messages = _messages(1)
    sid = f"s-{reason}"
    core = SimpleNamespace(
        _last_round_reason=reason,
        _session_store_active_id=sid,
        SESSION_ID="",
    )

    memory_consolidation.on_turn_completed(messages, core)
    if expect_pass:
        _wait_for(calls, 1)
    else:
        _settle()
        assert calls == []
        # The span stays uncovered for a later boundary.
        assert memory_consolidation._session_is_covered(sid, messages) is False
    # Either way the turn ended here, so the idle-gap clock restarts.
    assert memory_consolidation._last_turn_at(sid) > 0
