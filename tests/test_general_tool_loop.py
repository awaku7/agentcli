from __future__ import annotations

import json
from collections import deque

from uagent.i18n import _ as translate, set_thread_lang
from uagent.uagent_llm import (
    _GENERAL_TOOL_LOOP_THRESHOLD,
    _TOOL_CALL_FINGERPRINTS,
    check_consecutive_tool_calls,
    check_repeating_tool_round_cycle,
    clear_consecutive_tool_call_streak,
    check_general_tool_loop,
    check_mgmt_tool_loop,
)


def _tc(tool_name: str, **args) -> dict:
    return {
        "function": {
            "name": tool_name,
            "arguments": json.dumps(args, ensure_ascii=False),
        }
    }


def setup_function() -> None:
    set_thread_lang("en")
    _TOOL_CALL_FINGERPRINTS.clear()
    clear_consecutive_tool_call_streak()


def test_tool_loop_warnings_are_translated_to_japanese() -> None:
    set_thread_lang("ja")
    try:
        same_arguments = translate(
            "[WARN] Tool call '%(name)s' repeated %(n)d times with the same "
            "arguments; aborting to prevent loop.",
            name="local_messaging",
            n=5,
        )
        assert same_arguments == (
            "[警告] ツール 'local_messaging' が同じ引数で 5 回繰り返されたため、"
            "ループ防止のため中断します。"
        )

        management = translate(
            "[WARN] Management tool call '%(name)s' repeated %(n)d times; "
            "aborting to prevent loop.",
            name="tool_load",
            n=3,
        )
        assert "[警告] 管理ツール 'tool_load'" in management
        assert "3 回" in management

        cycle = translate(
            "[WARN] Tool-call cycle %(cycle)s repeated 3 times across %(n)d "
            "rounds; aborting.",
            cycle="search_web -> read_file",
            n=6,
        )
        assert "[警告]" in cycle
        assert "search_web -> read_file" in cycle

        consecutive = translate(
            "[WARN] Tool '%(name)s' appeared in %(n)d consecutive rounds; " "aborting.",
            name="read_file",
            n=50,
        )
        assert "[警告] ツール 'read_file'" in consecutive
        assert "50 ラウンド連続" in consecutive
    finally:
        set_thread_lang("en")


def test_consecutive_tool_rounds_are_scoped_to_one_tool_name() -> None:
    for index in range(1, 4):
        blocked, name, count = check_consecutive_tool_calls(
            [_tc("read_file", filename=f"file-{index}.py")], threshold=4
        )
        assert blocked is False
        assert name == "read_file"
        assert count == index

    blocked, name, count = check_consecutive_tool_calls(
        [_tc("search_web", q="different")], threshold=4
    )
    assert blocked is False
    assert name == "search_web"
    assert count == 1


def test_invalid_consecutive_limit_uses_documented_default(monkeypatch) -> None:
    monkeypatch.setattr("uagent.llm_loop_guards.env_get", lambda *_args: "invalid")

    for _ in range(49):
        blocked, _, _ = check_consecutive_tool_calls([_tc("read_file")])
        assert blocked is False

    blocked, _, count = check_consecutive_tool_calls([_tc("read_file")])
    assert blocked is True
    assert count == 50


def test_consecutive_streaks_are_isolated_per_runtime() -> None:
    first_runtime = {"name": "", "count": 0}
    second_runtime = {"name": "", "count": 0}

    blocked, _, count = check_consecutive_tool_calls(
        [_tc("read_file", filename="one.py")], threshold=3, streak=first_runtime
    )
    assert not blocked and count == 1

    blocked, _, count = check_consecutive_tool_calls(
        [_tc("read_file", filename="other.py")], threshold=3, streak=second_runtime
    )
    assert not blocked and count == 1

    blocked, _, count = check_consecutive_tool_calls(
        [_tc("read_file", filename="two.py")], threshold=3, streak=first_runtime
    )
    assert not blocked and count == 2

    check_consecutive_tool_calls([], threshold=3, streak=first_runtime)
    assert first_runtime == {"name": "", "count": 0}
    assert second_runtime == {"name": "read_file", "count": 1}


def test_parallel_same_tool_calls_count_as_one_round() -> None:
    calls = [_tc("read_file", filename=f"file-{i}.py") for i in range(5)]

    blocked, name, count = check_consecutive_tool_calls(calls, threshold=3)
    assert blocked is False
    assert name == "read_file"
    assert count == 1

    blocked, _, count = check_consecutive_tool_calls(
        [
            _tc("read_file", filename="next-a.py"),
            _tc("read_file", filename="next-b.py"),
        ],
        threshold=3,
    )
    assert blocked is False
    assert count == 2

    blocked, name, count = check_consecutive_tool_calls(
        [_tc("read_file", filename="third.py")], threshold=3
    )
    assert blocked is True
    assert name == "read_file"
    assert count == 3


def test_mixed_tool_round_resets_name_specific_streak() -> None:
    blocked, name, count = check_consecutive_tool_calls(
        [_tc("read_file", filename="one.py")], threshold=3
    )
    assert blocked is False
    assert name == "read_file"
    assert count == 1

    blocked, _, count = check_consecutive_tool_calls(
        [
            _tc("read_file", filename="two.py"),
            _tc("list_dir", path="."),
        ],
        threshold=3,
    )
    assert blocked is False
    assert count == 0

    blocked, name, count = check_consecutive_tool_calls(
        [_tc("read_file", filename="three.py")], threshold=3
    )
    assert blocked is False
    assert name == "read_file"
    assert count == 1


def test_short_exact_tool_cycles_are_reported_after_three_repeats() -> None:
    tools = ("search_web", "read_file", "list_dir", "fetch_url")
    for cycle_length in range(2, 5):
        history = deque(maxlen=12)
        cycle = [
            [_tc(tool, sample=f"argument-canary-{index}")]
            for index, tool in enumerate(tools[:cycle_length])
        ]
        total_rounds = cycle_length * 3

        for round_index in range(total_rounds):
            blocked, names, period = check_repeating_tool_round_cycle(
                cycle[round_index % cycle_length], history=history
            )
            if round_index < total_rounds - 1:
                assert blocked is False
            else:
                assert blocked is True
                assert names == tuple((tool,) for tool in tools[:cycle_length])
                assert period == cycle_length

            assert "argument-canary" not in repr(history)


def test_empty_tool_round_breaks_cycle_history() -> None:
    history = deque(maxlen=12)
    cycle = [
        [_tc("search_web", q="same query")],
        [_tc("read_file", filename="README.md")],
    ]
    for index in range(4):
        blocked, _, _ = check_repeating_tool_round_cycle(
            cycle[index % len(cycle)], history=history
        )
        assert blocked is False

    blocked, _, _ = check_repeating_tool_round_cycle([], history=history)
    assert blocked is False
    assert not history


def test_tool_cycle_requires_same_arguments() -> None:
    history = deque(maxlen=12)
    for index in range(6):
        calls = (
            [_tc("search_web", q=f"query-{index // 2}")]
            if index % 2 == 0
            else [_tc("read_file", filename=f"README-{index // 2}.md")]
        )
        blocked, _, _ = check_repeating_tool_round_cycle(calls, history=history)
        assert blocked is False


def test_empty_round_resets_consecutive_tool_calls() -> None:
    check_consecutive_tool_calls([_tc("add_long_memory", note="one")], threshold=2)
    check_consecutive_tool_calls([])
    blocked, _, count = check_consecutive_tool_calls(
        [_tc("add_long_memory", note="two")], threshold=2
    )
    assert blocked is False
    assert count == 1


def test_general_tool_same_args_blocked_at_threshold() -> None:
    for _ in range(_GENERAL_TOOL_LOOP_THRESHOLD - 1):
        blocked, _, _ = check_general_tool_loop([_tc("get_current_location")])
        assert blocked is False

    blocked, name, count = check_general_tool_loop([_tc("get_current_location")])
    assert blocked is True
    assert name == "get_current_location"
    assert count == _GENERAL_TOOL_LOOP_THRESHOLD


def test_general_tool_different_args_not_shared() -> None:
    for _ in range(_GENERAL_TOOL_LOOP_THRESHOLD - 1):
        blocked, _, _ = check_general_tool_loop([_tc("get_weather_wttr", city="Tokyo")])
        assert blocked is False

    # Different args are a different fingerprint and reset the previous streak.
    blocked, _, _ = check_general_tool_loop([_tc("get_weather_wttr", city="Osaka")])
    assert blocked is False
    assert not any("Tokyo" in k for k in _TOOL_CALL_FINGERPRINTS)
    assert any("Osaka" in k for k in _TOOL_CALL_FINGERPRINTS)

    # Tokyo starts over from zero after the fingerprint change.
    for _ in range(_GENERAL_TOOL_LOOP_THRESHOLD - 1):
        blocked, _, _ = check_general_tool_loop([_tc("get_weather_wttr", city="Tokyo")])
        assert blocked is False
    blocked, name, count = check_general_tool_loop(
        [_tc("get_weather_wttr", city="Tokyo")]
    )
    assert blocked is True
    assert name == "get_weather_wttr"
    assert count == _GENERAL_TOOL_LOOP_THRESHOLD


def test_mgmt_tools_ignored_by_general_detector() -> None:
    for _ in range(_GENERAL_TOOL_LOOP_THRESHOLD + 2):
        blocked, _, _ = check_general_tool_loop([_tc("tool_load", name="search_web")])
        assert blocked is False
    assert _TOOL_CALL_FINGERPRINTS == {}


def test_mgmt_and_general_detectors_coexist() -> None:
    for _ in range(3):
        check_mgmt_tool_loop([_tc("tool_load", name="search_web")])
    for _ in range(_GENERAL_TOOL_LOOP_THRESHOLD - 1):
        blocked, _, _ = check_general_tool_loop([_tc("get_current_location")])
        assert blocked is False
    blocked, name, count = check_general_tool_loop([_tc("get_current_location")])
    assert blocked is True
    assert name == "get_current_location"
    assert count == _GENERAL_TOOL_LOOP_THRESHOLD


def test_different_fingerprint_resets_other_counters() -> None:
    for _ in range(_GENERAL_TOOL_LOOP_THRESHOLD - 1):
        blocked, _, _ = check_general_tool_loop([_tc("get_current_location")])
        assert blocked is False
    assert any(
        k.startswith("tool:get_current_location:") for k in _TOOL_CALL_FINGERPRINTS
    )

    # Different fingerprint should drop the previous streak.
    blocked, _, _ = check_general_tool_loop(
        [_tc("get_weather_wttr", city="", lat=1.0, lon=2.0)]
    )
    assert blocked is False
    assert not any(
        k.startswith("tool:get_current_location:") for k in _TOOL_CALL_FINGERPRINTS
    )
    assert any(k.startswith("tool:get_weather_wttr:") for k in _TOOL_CALL_FINGERPRINTS)

    # Previous GPS streak must not carry over.
    for _ in range(_GENERAL_TOOL_LOOP_THRESHOLD - 1):
        blocked, _, _ = check_general_tool_loop([_tc("get_current_location")])
        assert blocked is False
    blocked, name, count = check_general_tool_loop([_tc("get_current_location")])
    assert blocked is True
    assert name == "get_current_location"
    assert count == _GENERAL_TOOL_LOOP_THRESHOLD


def test_tool_round_limit_clears_incomplete_responses_continuation() -> None:
    from types import SimpleNamespace

    from uagent.uagent_llm import _clear_responses_after_tool_loop

    reasons: list[str] = []
    state = {
        "previous_response_id": "resp_incomplete",
        "active_response_id": "resp_incomplete",
    }
    core = SimpleNamespace(
        responses_runtime=SimpleNamespace(
            clear_continuation=lambda reason: reasons.append(reason)
        ),
        responses_state=state,
        clear_responses_continuation=lambda: (
            state.pop("previous_response_id", None),
            state.pop("active_response_id", None),
        ),
    )

    _clear_responses_after_tool_loop(core, reason="tool_round_limit")

    assert reasons == ["tool_round_limit"]
    assert "previous_response_id" not in state
    assert "active_response_id" not in state


def test_loop_guard_clears_incomplete_responses_continuation() -> None:
    from types import SimpleNamespace

    from uagent.uagent_llm import _clear_responses_after_tool_loop

    calls: list[str] = []

    class Runtime:
        def clear_continuation(self, reason: str) -> None:
            calls.append(reason)

    state = {
        "previous_response_id": "resp_incomplete",
        "active_response_id": "resp_incomplete",
    }
    core = SimpleNamespace(
        responses_runtime=Runtime(),
        responses_state=state,
        clear_responses_continuation=lambda: (
            state.pop("previous_response_id", None),
            state.pop("active_response_id", None),
        ),
    )

    _clear_responses_after_tool_loop(core)

    assert calls == ["tool_loop_guard"]
    assert "previous_response_id" not in state
    assert "active_response_id" not in state


def test_loop_guard_break_returns_round_outcome(monkeypatch) -> None:
    # Regression: the loop-guard paths in _execute_round_tools returned a
    # plain tuple instead of _RoundOutcome, so run_llm_rounds crashed with
    # "'tuple' object has no attribute 'status'" right after a guard fired.
    from types import SimpleNamespace

    from uagent import uagent_llm as llm

    monkeypatch.setattr(
        llm,
        "execute_tool_continuation",
        lambda **kwargs: (False, kwargs["tool_calls_list"]),
    )
    core = SimpleNamespace(
        set_status=lambda *args, **kwargs: None,
        clear_responses_continuation=lambda: None,
        _last_round_reason="",
    )
    tool_call = _tc("read_file", path="notes.txt")
    ctx = llm._RoundContext(
        provider="openai",
        client=None,
        depname="",
        messages=[],
        core=core,
        make_client_fn=None,
        append_result_to_outfile_fn=None,
        try_open_images_from_text_fn=None,
        round_count=1,
        max_tool_rounds=0,
        empty_no_tool_rounds=0,
        empty_no_tool_max=0,
        cache_mgr=None,
        gemini_cache_name=None,
        use_llm_thread=False,
        tool_calls_list=[tool_call],
        tool_round_history=deque(),
        consecutive_tool_streak={},
    )

    outcome = None
    for _ in range(_GENERAL_TOOL_LOOP_THRESHOLD):
        outcome = llm._execute_round_tools(ctx)

    assert isinstance(outcome, llm._RoundOutcome)
    assert outcome.status == llm._RS_BREAK
    assert core._last_round_reason == "loop_guard"


def test_exec_poll_same_args_is_not_a_loop() -> None:
    # exec_poll waits on a background command: repeating it with the same
    # exec_id is the designed flow, not a loop. It must never trip the
    # same-arguments guard no matter how long the command runs.
    poll = _tc("exec_poll", exec_id="exec-123", wait_ms=30000)
    for _ in range(_GENERAL_TOOL_LOOP_THRESHOLD + 3):
        blocked, name, count = check_general_tool_loop([poll])
        assert not blocked
        assert name == ""
        assert count == 0


def test_exec_poll_rounds_do_not_form_a_cycle() -> None:
    # The cycle guard must not treat repeated exec_poll rounds as a
    # two-round cycle either: six or more identical polls are a long
    # background wait, not a loop.
    history: deque = deque(maxlen=12)
    poll = _tc("exec_poll", exec_id="exec-123", wait_ms=30000)
    for _ in range(8):
        blocked, _cycle, _period = check_repeating_tool_round_cycle(
            [poll], history=history
        )
        assert not blocked
    assert len(history) == 0


def test_cycle_still_detected_around_exec_poll_rounds() -> None:
    # Exempt rounds are ignored, not history-clearing: a genuine cycle
    # interleaved with polls is still detected.
    history: deque = deque(maxlen=12)
    poll = _tc("exec_poll", exec_id="exec-123", wait_ms=30000)
    round_a = _tc("read_file", path="a.txt")
    round_b = _tc("read_file", path="b.txt")
    blocked = False
    for _ in range(3):
        for round_calls in ([round_a], [poll], [round_b], [poll]):
            round_blocked, _cycle, _period = check_repeating_tool_round_cycle(
                round_calls, history=history
            )
            blocked = blocked or round_blocked
    assert blocked


def test_mgmt_load_unload_cycle_still_detected() -> None:
    # Management tools are exempt from the general guard but must stay in
    # the cycle signature: alternating tool_load/unload_tool on the same
    # name is a cycle only this guard can catch (the mgmt guard resets
    # its load counter on unload).
    history: deque = deque(maxlen=12)
    load = _tc("tool_load", name="read_file")
    unload = _tc("unload_tool", name="read_file")
    blocked = False
    for _ in range(3):
        for round_calls in ([load], [unload]):
            round_blocked, _cycle, _period = check_repeating_tool_round_cycle(
                round_calls, history=history
            )
            blocked = blocked or round_blocked
    assert blocked


def test_mgmt_load_unload_cycle_detected_with_rotating_arg_shapes() -> None:
    # The same load/unload cycle spelled with different argument shapes
    # (name= / names=[...] / tool=) must still trip the cycle guard: the
    # signature keys load/unload by target tool name, not argument shape.
    history: deque = deque(maxlen=12)
    shapes = (
        {"name": "read_file"},
        {"names": ["read_file"]},
        {"tool": "read_file"},
    )
    blocked = False
    names: tuple = ()
    period = 0
    for shape in shapes:
        for round_calls in (
            [_tc("tool_load", **shape)],
            [_tc("unload_tool", **shape)],
        ):
            round_blocked, names, period = check_repeating_tool_round_cycle(
                round_calls, history=history
            )
            blocked = blocked or round_blocked
    assert blocked
    assert names == (("tool_load",), ("unload_tool",))
    assert period == 2


def test_batched_loads_sharing_only_first_target_are_not_a_cycle() -> None:
    # Batched loads that share only their first target load different tool
    # sets each time: the fingerprint must cover every batch target, or
    # these six rounds collapse into a repeating load/unload cycle.
    history: deque = deque(maxlen=12)
    batches = (
        ["read_file", "search_web"],
        ["read_file", "list_dir"],
        ["read_file", "fetch_url"],
    )
    for batch in batches:
        for round_calls in (
            [_tc("tool_load", names=batch)],
            [_tc("unload_tool", name="read_file")],
        ):
            blocked, _cycle, _period = check_repeating_tool_round_cycle(
                round_calls, history=history
            )
            assert not blocked


def test_batched_load_unload_cycle_detected_when_batch_repeats() -> None:
    # The same batch repeated is still a cycle, whatever order or shape
    # the batch is spelled in: the target set is canonicalized (sorted).
    history: deque = deque(maxlen=12)
    shapes = (
        {"names": ["read_file", "search_web"]},
        {"names": ["search_web", "read_file"]},
        {"name": "read_file, search_web"},
    )
    blocked = False
    names: tuple = ()
    period = 0
    for shape in shapes:
        for round_calls in (
            [_tc("tool_load", **shape)],
            [_tc("unload_tool", **shape)],
        ):
            round_blocked, names, period = check_repeating_tool_round_cycle(
                round_calls, history=history
            )
            blocked = blocked or round_blocked
    assert blocked
    assert names == (("tool_load",), ("unload_tool",))
    assert period == 2


def test_load_unload_of_different_tools_is_not_a_cycle() -> None:
    # Loading and unloading *different* tools in turn is legitimate use:
    # targets differ, so no round signature repeats and nothing is blocked.
    history: deque = deque(maxlen=12)
    targets = ("read_file", "search_web", "list_dir", "fetch_url", "get_weather")
    for target in targets:
        for round_calls in (
            [_tc("tool_load", name=target)],
            [_tc("unload_tool", name=target)],
        ):
            blocked, _cycle, _period = check_repeating_tool_round_cycle(
                round_calls, history=history
            )
            assert not blocked
