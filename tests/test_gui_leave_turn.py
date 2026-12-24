"""Switching sessions while a turn waits for an answer."""

from __future__ import annotations

import queue
import threading
from types import SimpleNamespace

import pytest

from uagent.scheckgui_impl import leave_turn


@pytest.fixture
def core(monkeypatch):
    monkeypatch.setattr(leave_turn, "_leaving", False)
    return SimpleNamespace(
        human_ask_lock=threading.RLock(),
        human_ask_active=True,
        human_ask_queue=queue.Queue(),
        interrupt_lock=threading.Lock(),
        interrupt_requested=False,
        auto_pilot_exit_lock=threading.Lock(),
        auto_pilot_exit_requested=False,
        auto_pilot_active=False,
    )


def test_the_question_is_cancelled_and_its_turn_stopped(core) -> None:
    core.auto_pilot_active = True
    assert leave_turn.leave_turn_if_asking(core)
    assert core.human_ask_queue.get_nowait() == "cancel"
    assert core.interrupt_requested and core.auto_pilot_exit_requested


def test_a_second_question_of_the_same_turn_is_cancelled_too(core) -> None:
    leave_turn.leave_turn_if_asking(core)
    core.human_ask_queue = queue.Queue()
    core.interrupt_requested = False  # Computer Use drops it after a confirmation
    leave_turn.keep_leaving(core)
    assert core.human_ask_queue.get_nowait() == "cancel"
    assert core.interrupt_requested


def test_the_next_event_is_left_alone(core) -> None:
    leave_turn.leave_turn_if_asking(core)
    leave_turn.turn_left(core)
    assert not core.interrupt_requested and not core.auto_pilot_exit_requested
    core.human_ask_queue = queue.Queue()
    leave_turn.keep_leaving(core)
    assert core.human_ask_queue.empty()
    assert not core.interrupt_requested


def test_without_a_question_nothing_is_stopped(core) -> None:
    core.human_ask_active = False
    assert not leave_turn.leave_turn_if_asking(core)
    leave_turn.keep_leaving(core)
    assert not core.interrupt_requested

    # A stop the user asked for is not lost when the next event is taken.
    core.interrupt_requested = True
    leave_turn.turn_left(core)
    assert core.interrupt_requested
