"""Image generation progress on the AG-UI run stream (``image_progress``).

The image tools report streamed partial and final images through the
core ``image_event`` callback.  The A2A server points that callback at
``record_image_event``, which hands each event to the bound run
scope; the AG-UI run republishes it as an ``image_progress`` CUSTOM
event carrying the partial / final flag and the image bytes in the
``{name, mediaType, data}`` attachment shape.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

from uagent.a2a.agui import AguiRun
from uagent.runtime.identity_context import (
    RunScope,
    bind_run_scope,
    record_image_event,
)

PNG = b"\x89PNG\r\n\x1a\nfake-partial"
JPG = b"\xff\xd8\xff\xe0fake-final"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _validator():
    import jsonschema

    path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "uagent"
        / "a2a"
        / "agui-events.schema.json"
    )
    schema = json.loads(path.read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema)


def _partial(**overrides):
    event = {
        "event": "image_generation.partial_image",
        "index": 1,
        "mime": "image/png",
        "data_base64": _b64(PNG),
        "is_final": False,
    }
    event.update(overrides)
    return event


def _final(**overrides):
    event = {
        "event": "image_generation.completed",
        "index": 1,
        "mime": "image/jpeg",
        "data_base64": _b64(JPG),
        "is_final": True,
    }
    event.update(overrides)
    return event


def test_record_image_event_reaches_the_bound_scope_callback() -> None:
    seen: list = []
    scope = RunScope(on_image_event=seen.append)

    record_image_event(_partial())  # no scope bound: nothing happens
    with bind_run_scope(scope):
        record_image_event(_partial())

    assert seen == [_partial()]


def test_record_image_event_without_a_callback_is_a_noop() -> None:
    scope = RunScope()
    with bind_run_scope(scope):
        record_image_event(_partial())  # must not raise


def test_a_failing_callback_does_not_fail_the_turn() -> None:
    def boom(_event):
        raise RuntimeError("x")

    scope = RunScope(on_image_event=boom)
    with bind_run_scope(scope):
        record_image_event(_partial())  # must not raise


def test_the_run_publishes_partial_and_final_events() -> None:
    scope = RunScope()
    run = AguiRun(run_id="r", thread_id="t", task_id="task", run_scope=scope)
    assert scope.on_image_event == run.emit_image_progress

    run.emit_run_started()
    with bind_run_scope(scope):
        record_image_event(_partial())
        record_image_event(_final())
    run.emit_run_finished(outcome="success", result="ok")

    events = run.buffer.wait_events(0, timeout=1.0)
    custom = [e for e in events if e.get("type") == "CUSTOM"]
    assert [e["name"] for e in custom] == ["image_progress", "image_progress"]

    partial_value, final_value = (e["value"] for e in custom)
    assert partial_value == {
        "kind": "image_progress",
        "partial": True,
        "index": 1,
        "image": {"name": "image-1.png", "mediaType": "image/png", "data": _b64(PNG)},
    }
    assert final_value == {
        "kind": "image_progress",
        "partial": False,
        "index": 1,
        "image": {"name": "image-1.jpg", "mediaType": "image/jpeg", "data": _b64(JPG)},
    }

    validator = _validator()
    for event in events:
        assert not [e.message for e in validator.iter_errors(event)], event


def test_a_data_url_is_unwrapped_and_its_mime_wins() -> None:
    run = AguiRun(run_id="r", thread_id="t", task_id="task", run_scope=RunScope())
    run.emit_image_progress(
        _partial(
            mime="image/png",
            data_base64="data:image/webp;base64," + _b64(PNG),
        )
    )

    (event,) = run.buffer.wait_events(0, timeout=1.0)
    image = event["value"]["image"]
    assert image == {
        "name": "image-1.webp",
        "mediaType": "image/webp",
        "data": _b64(PNG),
    }


def test_an_event_without_bytes_publishes_nothing() -> None:
    run = AguiRun(run_id="r", thread_id="t", task_id="task", run_scope=RunScope())
    run.emit_image_progress(_partial(data_base64=""))
    run.emit_image_progress({"event": "image_generation.partial_image"})

    assert run.buffer.wait_events(0, timeout=0.1) == []


def test_a_missing_is_final_is_read_from_the_event_name() -> None:
    run = AguiRun(run_id="r", thread_id="t", task_id="task", run_scope=RunScope())
    partial = _partial()
    del partial["is_final"]
    run.emit_image_progress(partial)
    final = _final()
    del final["is_final"]
    run.emit_image_progress(final)

    events = run.buffer.wait_events(0, timeout=1.0)
    assert [e["value"]["partial"] for e in events] == [True, False]


async def _allow_auth():
    return {"subject": "test"}


def _run_stream(client, thread_id: str) -> list[dict]:
    events: list[dict] = []
    with client.stream(
        "POST",
        "/agui/run",
        json={
            "threadId": thread_id,
            "messages": [{"role": "user", "content": "draw a cat"}],
        },
    ) as response:
        assert response.status_code == 200
        for line in response.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            events.append(event)
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    return events


def test_the_live_stream_carries_image_progress(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from uagent import core as core_mod
    from uagent.a2a import server
    from uagent.a2a.task_store import InMemoryTaskStore

    def fake_run_once(*, user_text, task_id, history=None):
        # What the streaming image tool does, through the callback the
        # server installed on the core at app-build time.
        assert core_mod.image_event is server._dispatch_core_image_event
        core_mod.image_event(_partial())
        core_mod.image_event(_final())
        return {"role": "assistant", "content": "done"}, None

    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(core_mod, "image_event", None, raising=False)
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(server, "run_once", fake_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    client = TestClient(app)

    events = _run_stream(client, "image-progress-thread")
    assert events[-1]["type"] == "RUN_FINISHED"
    custom = [e for e in events if e.get("type") == "CUSTOM"]
    assert [e["name"] for e in custom] == ["image_progress", "image_progress"]
    assert [e["value"]["partial"] for e in custom] == [True, False]
    assert custom[0]["value"]["image"]["data"] == _b64(PNG)
    assert custom[1]["value"]["image"]["data"] == _b64(JPG)

    validator = _validator()
    for event in events:
        assert not [e.message for e in validator.iter_errors(event)], event


def test_a_run_without_image_generation_has_no_image_progress(
    monkeypatch,
) -> None:
    from fastapi.testclient import TestClient

    from uagent.a2a import server
    from uagent.a2a.task_store import InMemoryTaskStore

    def fake_run_once(*, user_text, task_id, history=None):
        return {"role": "assistant", "content": "no image"}, None

    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(server, "run_once", fake_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    client = TestClient(app)

    events = _run_stream(client, "no-image-thread")
    assert events[-1]["type"] == "RUN_FINISHED"
    assert [e for e in events if e.get("name") == "image_progress"] == []
