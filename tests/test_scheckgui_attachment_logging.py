from __future__ import annotations

import importlib
import sys
import types

from uagent import core
from uagent.runtime.observability.content_runtime import capture_logged_message


def _load_worker(monkeypatch):
    qtcore = types.ModuleType("PySide6.QtCore")

    class QObject:
        pass

    class Signal:
        def __init__(self, *_args, **_kwargs):
            pass

        def emit(self, *_args, **_kwargs):
            return None

    def Slot(*_args, **_kwargs):
        def decorator(fn):
            return fn

        return decorator

    qtcore.QObject = QObject
    qtcore.Signal = Signal
    qtcore.Slot = Slot
    pyside6 = types.ModuleType("PySide6")
    pyside6.QtCore = qtcore
    monkeypatch.setitem(sys.modules, "PySide6", pyside6)
    monkeypatch.setitem(sys.modules, "PySide6.QtCore", qtcore)
    sys.modules.pop("uagent.scheckgui_impl.worker", None)
    return importlib.import_module("uagent.scheckgui_impl.worker")


def test_gui_attachment_log_envelope_preserves_capture_denial(monkeypatch) -> None:
    worker = _load_worker(monkeypatch)
    logged: list[dict[str, object]] = []
    monkeypatch.setattr(core, "log_message", logged.append)

    message = {
        "role": "user",
        "content": "[Attached File] report.txt (C:/private/report.txt)",
    }
    worker._log_gui_user_message(message, attachment_derived=True)

    assert logged == [
        {
            "role": "user",
            "content": "[Attached File] report.txt (C:/private/report.txt)",
            "attachments": True,
        }
    ]
    assert capture_logged_message(logged[0]) is False
    assert "attachments" not in message


def test_gui_plain_log_envelope_is_unchanged(monkeypatch) -> None:
    worker = _load_worker(monkeypatch)
    logged: list[dict[str, object]] = []
    monkeypatch.setattr(core, "log_message", logged.append)
    message = {"role": "user", "content": "plain text"}

    worker._log_gui_user_message(message, attachment_derived=False)

    assert logged == [message]
    assert logged[0] is message


def test_only_the_window_users_own_turns_take_messages(monkeypatch) -> None:
    worker = _load_worker(monkeypatch)
    monkeypatch.setattr(worker, "is_chat_mode", lambda: "off")
    gui = worker.ScheckWorker(None)
    own = gui._run_steerable_rounds

    assert gui._rounds_for({"kind": "gui_user"}) == own
    for event in (
        {"kind": "timer", "run_id": "r1"},
        {"kind": "user", "src": "bitchat"},
        {"kind": "user", "src": "local_messaging"},
    ):
        assert gui._rounds_for(event) is worker.util_run_llm_rounds
    monkeypatch.setattr(worker, "is_chat_mode", lambda: "on")
    assert gui._rounds_for({"kind": "gui_user"}) is worker.util_run_llm_rounds


def test_a_message_sent_during_the_rounds_joins_them(monkeypatch) -> None:
    from uagent.runtime.steering import add_steering_messages

    worker = _load_worker(monkeypatch)
    monkeypatch.setattr(worker, "is_chat_mode", lambda: "off")
    monkeypatch.setattr(core, "log_message", lambda _message: None)
    inbox = worker.pending_messages.PENDING.inbox
    history: list[dict[str, object]] = []

    def rounds(messages):
        assert inbox.offer("write tests too") is not None
        add_steering_messages(messages, core)
        return "done"

    monkeypatch.setattr(worker, "util_run_llm_rounds", rounds)
    assert worker.ScheckWorker(None)._run_steerable_rounds(history) == "done"
    assert [(m["role"], m["content"]) for m in history] == [("user", "write tests too")]
    assert inbox.offer("late") is None
