"""Attachments on AG-UI runs (``POST /agui/run`` ``attachments``)."""

from __future__ import annotations

import base64
import os
import time

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import agui_attachments as att
from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore

PNG = b"\x89PNG\r\n\x1a\nfake"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


async def _allow_auth():
    return {"subject": "test"}


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(
        self,
        *,
        user_text,
        task_id,
        history=None,
        attachments=None,
        workspace_files=None,
    ):
        self.calls.append(
            {
                "user_text": user_text,
                "history": list(history or []),
                "attachments": attachments,
                "workspace_files": workspace_files,
            }
        )
        return {"role": "assistant", "content": "ok"}, None


@pytest.fixture(autouse=True)
def _workdir(tmp_path, monkeypatch):
    # Attachments are saved under the server's working directory.
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _serve(monkeypatch, store, run_once) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    monkeypatch.setattr(server, "run_once", run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app, headers={"A2A-Version": "1.0"})


def _run(client: TestClient, body: dict):
    response = client.post("/agui/run", json=body)
    return response


# --- validation (unit) -------------------------------------------------


def test_parse_accepts_images_and_files():
    items = att.parse_attachments(
        [
            {"name": "a.png", "mediaType": "image/png", "data": _b64(PNG)},
            {"mediaType": "Text/Plain", "data": _b64(b"hi")},
        ]
    )

    assert [(i.name, i.media_type, i.data) for i in items] == [
        ("a.png", "image/png", PNG),
        ("attachment-2", "text/plain", b"hi"),
    ]


def test_parse_absent_is_empty():
    assert att.parse_attachments(None) == []


@pytest.mark.parametrize(
    "raw",
    [
        "nope",
        ["nope"],
        [{"data": _b64(b"x")}],
        [{"mediaType": "png", "data": _b64(b"x")}],
        [{"mediaType": "image/png"}],
        [{"mediaType": "image/png", "data": "***"}],
        [{"mediaType": "image/png", "data": _b64(b"x"), "url": "http://x"}],
        [{"mediaType": "image/png", "data": _b64(b"x"), "name": 3}],
        [{"mediaType": "image/png", "data": _b64(b"x"), "name": "a\nb"}],
        [{"mediaType": "image/png", "data": _b64(b"x"), "name": "n" * 256}],
        [{"mediaType": "application/x\u4e2d", "data": _b64(b"x")}],
        [{"mediaType": "text/plain", "data": _b64(b"x")}] * (att.MAX_ATTACHMENTS + 1),
    ],
)
def test_parse_rejects_malformed_declarations(raw):
    with pytest.raises(att.AttachmentError):
        att.parse_attachments(raw)


def test_parse_accepts_one_attachment_at_the_exact_cap():
    data = b"x" * att.MAX_TOTAL_BYTES

    (item,) = att.parse_attachments(
        [{"mediaType": "application/octet-stream", "data": _b64(data)}]
    )

    assert len(item.data) == att.MAX_TOTAL_BYTES


def test_parse_rejects_one_attachment_just_over_the_cap():
    data = b"x" * (att.MAX_TOTAL_BYTES + 1)
    with pytest.raises(att.AttachmentError, match="total"):
        att.parse_attachments(
            [{"mediaType": "application/octet-stream", "data": _b64(data)}]
        )


def test_parse_caps_the_total_size():
    half = b"x" * (att.MAX_TOTAL_BYTES // 2 + 1)
    with pytest.raises(att.AttachmentError, match="total"):
        att.parse_attachments(
            [
                {"mediaType": "application/octet-stream", "data": _b64(half)},
                {"mediaType": "application/octet-stream", "data": _b64(half)},
            ]
        )


# --- engine message (unit) --------------------------------------------


def test_image_becomes_an_image_part_and_an_attachment():
    items = att.parse_attachments(
        [{"name": "a.png", "mediaType": "image/png", "data": _b64(PNG)}]
    )

    message = att.build_user_message("look", items)

    data_url = "data:image/png;base64," + _b64(PNG)
    assert message["content"] == [
        {"type": "text", "text": "look"},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]
    assert message["attachments"] == [
        {
            "type": "image",
            "mime": "image/png",
            "name": "a.png",
            "data_url": data_url,
            "delivery": "native",
        }
    ]


def test_text_file_is_inlined_and_binary_file_is_named():
    items = att.parse_attachments(
        [
            {"name": "n.md", "mediaType": "text/markdown", "data": _b64(b"# hi")},
            {
                "name": "b.bin",
                "mediaType": "application/octet-stream",
                "data": _b64(b"\x00\x01"),
            },
        ]
    )

    message = att.build_user_message("read these", items)

    content = message["content"]
    assert isinstance(content, str)
    assert content.startswith(
        "read these\n\n[Attached File] n.md (text/markdown, 4 bytes)"
    )
    assert "```\n# hi\n```" in content
    assert "[Attached File] b.bin (application/octet-stream, 2 bytes)" in content
    assert [a["type"] for a in message["attachments"]] == ["file", "file"]
    assert all("data_url" not in a for a in message["attachments"])


def test_text_file_that_is_not_utf8_is_treated_as_binary():
    items = att.parse_attachments(
        [{"name": "x.txt", "mediaType": "text/plain", "data": _b64(b"\xff\xfe")}]
    )

    content = att.build_user_message("", items)["content"]

    assert "```" not in content
    assert "[Content not available here]" in content


def test_long_text_file_is_truncated():
    body = "a" * (att.INLINE_TEXT_MAX_CHARS + 5)
    items = att.parse_attachments(
        [{"name": "l.txt", "mediaType": "text/plain", "data": _b64(body.encode())}]
    )

    content = att.build_user_message("", items)["content"]

    assert "[Inline copy truncated to" in content
    assert "a" * (att.INLINE_TEXT_MAX_CHARS + 1) not in content


# --- saved files (unit) -----------------------------------------------


def test_save_writes_each_file_and_sets_its_path(tmp_path):
    items = att.parse_attachments(
        [
            {
                "name": "../evil name.pdf",
                "mediaType": "application/pdf",
                "data": _b64(b"%PDF"),
            },
            {"name": "a.png", "mediaType": "image/png", "data": _b64(PNG)},
        ]
    )

    saved = att.save_attachments(items, tmp_path, "task-1")

    task_dir = tmp_path / "task-1"
    assert [i.path for i in saved] == [
        "attachments/task-1/01_evil_name.pdf",
        "attachments/task-1/02_a.png",
    ]
    assert (task_dir / "01_evil_name.pdf").read_bytes() == b"%PDF"
    assert saved[0].metadata()["path"] == saved[0].path
    assert att.workspace_files([i.metadata() for i in saved], tmp_path) == [
        ("attachments/task-1/01_evil_name.pdf", str(task_dir / "01_evil_name.pdf")),
        ("attachments/task-1/02_a.png", str(task_dir / "02_a.png")),
    ]


def test_save_refuses_an_unsafe_task_id(tmp_path):
    items = att.parse_attachments([{"mediaType": "text/plain", "data": _b64(b"x")}])

    with pytest.raises(ValueError):
        att.save_attachments(items, tmp_path, "../x")


def test_message_points_to_the_saved_file(tmp_path):
    items = att.save_attachments(
        att.parse_attachments(
            [{"name": "r.pdf", "mediaType": "application/pdf", "data": _b64(b"%PDF")}]
        ),
        tmp_path,
        "t",
    )

    message = att.build_user_message("summarize", items)

    assert f"[File Path] {items[0].path}" in message["content"]
    assert "document_extract on the path above" in message["content"]
    assert message["attachments"][0]["saved_path"] == items[0].path


def test_workspace_files_accepts_only_saved_upload_paths(tmp_path):
    (tmp_path / "secret.txt").write_text("s")
    task_dir = tmp_path / "base" / "t1"
    task_dir.mkdir(parents=True)
    (task_dir / "01_a.txt").write_text("a")
    os.symlink(tmp_path / "secret.txt", task_dir / "02_link.txt")
    meta = [
        {"path": "attachments/t1/01_a.txt"},
        {"path": "attachments/t1/01_a.txt"},  # duplicate
        {"path": "attachments/t1/02_link.txt"},  # symlink
        {"path": "attachments/t1/03_missing.txt"},
        {"path": "attachments/../secret.txt"},
        {"path": "/etc/passwd"},
        {"path": "attachments/t1/x.txt"},
        "junk",
    ]

    assert att.workspace_files(meta, tmp_path / "base") == [
        ("attachments/t1/01_a.txt", str(task_dir / "01_a.txt"))
    ]


def test_sweep_removes_only_old_directories_of_missing_tasks(tmp_path):
    root = tmp_path
    for name in ("kept", "gone", "young"):
        (root / name).mkdir(parents=True)
    old = time.time() - 3600
    os.utime(root / "kept", (old, old))
    os.utime(root / "gone", (old, old))
    (root / "not a task").mkdir()
    os.utime(root / "not a task", (old, old))

    removed = att.sweep_orphan_uploads(tmp_path, lambda task_id: task_id == "kept")

    assert removed == 1
    assert sorted(p.name for p in root.iterdir()) == ["kept", "not a task", "young"]


def test_upload_namespaces_separate_stores(tmp_path):
    from uagent.a2a.task_store import SQLiteTaskStore

    first = SQLiteTaskStore(str(tmp_path / "a.sqlite3"))
    again = SQLiteTaskStore(str(tmp_path / "a.sqlite3"))
    other = SQLiteTaskStore(str(tmp_path / "b.sqlite3"))
    memory = InMemoryTaskStore()

    assert att.upload_namespace(first) == att.upload_namespace(again)
    assert att.upload_namespace(first) != att.upload_namespace(other)
    assert att.upload_namespace(first).startswith("db-")
    assert att.upload_namespace(memory).startswith("mem-")
    assert att.upload_namespace(memory) == att.upload_namespace(memory)
    assert att.upload_namespace(memory) != att.upload_namespace(InMemoryTaskStore())


def test_a_sweep_stays_inside_its_own_store_namespace(tmp_path):
    from uagent.a2a.task_store import SQLiteTaskStore

    mine = SQLiteTaskStore(str(tmp_path / "a.sqlite3"))
    theirs = SQLiteTaskStore(str(tmp_path / "b.sqlite3"))
    old = time.time() - 3600
    for store in (mine, theirs):
        task_dir = att.upload_base(tmp_path, store) / "task-x"
        task_dir.mkdir(parents=True)
        os.utime(task_dir, (old, old))

    att.sweep_orphan_uploads(att.upload_base(tmp_path, mine), lambda _id: False)

    assert not (att.upload_base(tmp_path, mine) / "task-x").exists()
    assert (att.upload_base(tmp_path, theirs) / "task-x").exists()


def test_discard_namespace_removes_only_file_less_stores(tmp_path):
    from uagent.a2a.task_store import SQLiteTaskStore

    memory = InMemoryTaskStore()
    sqlite = SQLiteTaskStore(str(tmp_path / "a.sqlite3"))
    for store in (memory, sqlite):
        (att.upload_base(tmp_path, store) / "t").mkdir(parents=True)

    att.discard_namespace(tmp_path, memory)
    att.discard_namespace(tmp_path, sqlite)

    assert not att.upload_base(tmp_path, memory).exists()
    assert att.upload_base(tmp_path, sqlite).exists()


def test_sweep_without_an_upload_root_is_a_no_op(tmp_path):
    assert att.sweep_orphan_uploads(tmp_path / "missing", lambda _id: False) == 0


# --- route -------------------------------------------------------------


def test_run_passes_attachments_and_stores_only_metadata(monkeypatch):
    store = InMemoryTaskStore()
    recorder = _Recorder()
    client = _serve(monkeypatch, store, recorder)

    response = _run(
        client,
        {
            "threadId": "T",
            "messages": [{"role": "user", "content": "describe"}],
            "attachments": [
                {"name": "a.png", "mediaType": "image/png", "data": _b64(PNG)}
            ],
        },
    )

    assert response.status_code == 200
    (call,) = recorder.calls
    assert call["user_text"] == "describe"
    assert [(a.name, a.media_type, a.data) for a in call["attachments"]] == [
        ("a.png", "image/png", PNG)
    ]
    (rec,) = store.list()
    (meta,) = rec.input_message["metadata"]["aguiAttachments"]
    assert {k: meta[k] for k in ("name", "mediaType", "size")} == {
        "name": "a.png",
        "mediaType": "image/png",
        "size": len(PNG),
    }
    assert meta["path"] == call["attachments"][0].path
    assert meta["path"].startswith(f"attachments/{rec.id}/")
    ((rel, host),) = call["workspace_files"]
    assert rel == meta["path"]
    with open(host, "rb") as handle:
        assert handle.read() == PNG
    assert _b64(PNG) not in str(rec.input_message)


def test_run_without_attachments_keeps_the_old_call(monkeypatch):
    calls: list = []

    def legacy_run_once(*, user_text, task_id, history=None):
        calls.append(user_text)
        return {"role": "assistant", "content": "ok"}, None

    client = _serve(monkeypatch, InMemoryTaskStore(), legacy_run_once)

    response = _run(client, {"messages": [{"role": "user", "content": "hi"}]})

    assert response.status_code == 200
    assert calls == ["hi"]


def test_run_with_only_attachments_is_accepted(monkeypatch):
    recorder = _Recorder()
    client = _serve(monkeypatch, InMemoryTaskStore(), recorder)

    response = _run(
        client,
        {
            "messages": [],
            "attachments": [{"mediaType": "image/png", "data": _b64(PNG)}],
        },
    )

    assert response.status_code == 200
    assert recorder.calls[0]["user_text"] == ""


@pytest.mark.parametrize(
    "attachments",
    [
        {"mediaType": "image/png", "data": _b64(PNG)},
        [{"mediaType": "image/png", "data": "not base64!"}],
        [{"mediaType": "image", "data": _b64(PNG)}],
    ],
)
def test_run_rejects_malformed_attachments(monkeypatch, attachments):
    recorder = _Recorder()
    store = InMemoryTaskStore()
    client = _serve(monkeypatch, store, recorder)

    response = _run(
        client,
        {
            "messages": [{"role": "user", "content": "hi"}],
            "attachments": attachments,
        },
    )

    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"
    assert recorder.calls == []
    assert store.count() == 0


def test_follow_up_run_replays_the_attachment_note(monkeypatch):
    recorder = _Recorder()
    client = _serve(monkeypatch, InMemoryTaskStore(), recorder)
    _run(
        client,
        {
            "threadId": "T",
            "messages": [{"role": "user", "content": "see this"}],
            "attachments": [
                {"name": "a.png", "mediaType": "image/png", "data": _b64(PNG)}
            ],
        },
    )

    _run(
        client,
        {
            "threadId": "T",
            "messages": [{"role": "user", "content": "and now?"}],
        },
    )

    history = recorder.calls[1]["history"]
    path = recorder.calls[0]["attachments"][0].path
    assert history == [
        {
            "role": "user",
            "content": f"see this\n\n[Attached: a.png (image/png) at {path}]",
        },
        {"role": "assistant", "content": "ok"},
    ]
    # The later turn gets the earlier turn's file in its workspace too.
    assert [rel for rel, _host in recorder.calls[1]["workspace_files"]] == [path]


def test_session_messages_list_the_attachment_metadata(monkeypatch):
    client = _serve(monkeypatch, InMemoryTaskStore(), _Recorder())
    _run(
        client,
        {
            "threadId": "T",
            "messages": [{"role": "user", "content": "see this"}],
            "attachments": [
                {"name": "a.png", "mediaType": "image/png", "data": _b64(PNG)}
            ],
        },
    )
    _run(client, {"threadId": "T", "messages": [{"role": "user", "content": "x"}]})

    turns = client.get("/agui/sessions/T/messages").json()["turns"]

    assert turns[0]["attachments"] == [
        {"name": "a.png", "mediaType": "image/png", "size": len(PNG)}
    ]
    assert "attachments" not in turns[1]


def test_plain_a2a_message_metadata_is_not_read_as_attachments(monkeypatch):
    recorder = _Recorder()
    client = _serve(monkeypatch, InMemoryTaskStore(), recorder)
    client.post(
        "/message:send",
        json={
            "message": {
                "role": "ROLE_USER",
                "parts": [{"text": "first"}],
                "contextId": "C",
                "metadata": {"attachments": [{"name": "x", "mediaType": "a/b"}]},
            }
        },
    )
    client.post(
        "/message:send",
        json={
            "message": {
                "role": "ROLE_USER",
                "parts": [{"text": "second"}],
                "contextId": "C",
            }
        },
    )

    assert recorder.calls[1]["history"][0] == {"role": "user", "content": "first"}


def test_deleting_the_session_removes_its_saved_files(monkeypatch, _workdir):
    store = InMemoryTaskStore()
    recorder = _Recorder()
    client = _serve(monkeypatch, store, recorder)
    _run(
        client,
        {
            "threadId": "T",
            "messages": [{"role": "user", "content": "x"}],
            "attachments": [{"mediaType": "text/plain", "data": _b64(b"x")}],
        },
    )
    ((_rel, host),) = recorder.calls[0]["workspace_files"]
    task_dir = os.path.dirname(host)
    old = time.time() - 3600
    os.utime(task_dir, (old, old))

    assert client.delete("/agui/sessions/T").status_code == 204

    assert not os.path.exists(task_dir)


def test_a_failed_save_rejects_the_run(monkeypatch, _workdir):
    (_workdir / att.UPLOAD_DIR_NAME).write_text("not a directory")
    recorder = _Recorder()
    store = InMemoryTaskStore()
    client = _serve(monkeypatch, store, recorder)

    response = _run(
        client,
        {
            "messages": [{"role": "user", "content": "x"}],
            "attachments": [{"mediaType": "text/plain", "data": _b64(b"x")}],
        },
    )

    assert response.status_code == 500
    assert recorder.calls == []
    assert store.count() == 0


def test_a_run_id_taken_during_the_save_is_refused(monkeypatch, _workdir):
    from uagent.a2a import agui

    real_save = server._agui_save_attachments
    rival = agui.AguiRun(run_id="shared", thread_id="other", task_id="rival")

    def save_while_another_request_registers(items, workdir, task_id):
        # Another request with the same runId gets in while this one
        # is saving its files (the save yields to the event loop).
        agui.register_run(rival)
        return real_save(items, workdir, task_id)

    monkeypatch.setattr(
        server, "_agui_save_attachments", save_while_another_request_registers
    )
    recorder = _Recorder()
    store = InMemoryTaskStore()
    client = _serve(monkeypatch, store, recorder)
    try:
        response = _run(
            client,
            {
                "runId": "shared",
                "messages": [{"role": "user", "content": "x"}],
                "attachments": [{"mediaType": "text/plain", "data": _b64(b"x")}],
            },
        )

        assert response.status_code == 409
        assert agui.get_run("shared") is rival
        assert recorder.calls == []
        assert store.count() == 0
        root = _workdir / att.UPLOAD_DIR_NAME
        assert not [p for p in root.rglob("*") if p.is_file()]
    finally:
        rival.emit_run_finished(outcome="cancelled")


@pytest.mark.parametrize("days", [0, 30])
def test_every_retention_sweep_removes_orphan_uploads(_workdir, days):
    store = InMemoryTaskStore()
    orphan = att.upload_base(_workdir, store) / "gone-task"
    orphan.mkdir(parents=True)
    old = time.time() - 3600
    os.utime(orphan, (old, old))

    server._sweep_task_store(store, days, trigger="test")

    assert not orphan.exists()


def test_a_dry_run_sweep_keeps_orphan_uploads(_workdir):
    store = InMemoryTaskStore()
    orphan = att.upload_base(_workdir, store) / "gone-task"
    orphan.mkdir(parents=True)
    old = time.time() - 3600
    os.utime(orphan, (old, old))

    server._sweep_task_store(store, 30, trigger="test", dry_run=True)

    assert orphan.exists()


def test_engine_stages_files_through_the_manager_and_survives_errors():
    from uagent.a2a import engine

    calls = []

    class Manager:
        def stage_files(self, scope, files, **kwargs):
            calls.append((scope, files, kwargs))
            return "[sandbox error] staging failed"

    engine._stage_workspace_files(Manager(), "scope", [("attachments/t/01_a", "/h/a")])

    ((scope, files, kwargs),) = calls
    assert scope == "scope"
    # Files already in the workspace (a resumed task's edits) are kept.
    assert kwargs == {"replace_existing": False}
    assert [(rel, str(src)) for rel, src in files] == [("attachments/t/01_a", "/h/a")]


@pytest.mark.parametrize(
    "name,media_type,hint",
    [
        ("r.PDF", "application/pdf", "document_extract"),
        (
            "s.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "document_extract",
        ),
        ("a.zip", "application/zip", "archive_ops"),
        ("b.bin", "application/octet-stream", "with tools"),
    ],
)
def test_the_message_names_the_tool_that_reads_the_file(
    tmp_path, name, media_type, hint
):
    items = att.save_attachments(
        att.parse_attachments(
            [{"name": name, "mediaType": media_type, "data": _b64(b"\x00\x01")}]
        ),
        tmp_path,
        "t",
    )

    content = att.build_user_message("", items)["content"]

    assert "[Not inlined: " in content
    assert hint in content


# --- download: GET /agui/sessions/{threadId}/messages/{taskId}/attachments/{n}


def _run_with_files(client, thread="T"):
    _run(
        client,
        {
            "threadId": thread,
            "messages": [{"role": "user", "content": "x"}],
            "attachments": [
                {"name": "notes.txt", "mediaType": "text/plain", "data": _b64(b"hi")},
                {"name": "a b é.png", "mediaType": "image/png", "data": _b64(PNG)},
            ],
        },
    )
    (turn,) = client.get(f"/agui/sessions/{thread}/messages").json()["turns"]
    return turn["taskId"]


def test_download_returns_the_saved_bytes(monkeypatch):
    client = _serve(monkeypatch, InMemoryTaskStore(), _Recorder())
    task_id = _run_with_files(client)

    first = client.get(f"/agui/sessions/T/messages/{task_id}/attachments/0")
    second = client.get(f"/agui/sessions/T/messages/{task_id}/attachments/1")

    assert first.status_code == 200
    assert first.content == b"hi"
    assert first.headers["content-type"].startswith("text/plain")
    assert first.headers["x-content-type-options"] == "nosniff"
    assert first.headers["content-disposition"].startswith(
        'attachment; filename="notes.txt"'
    )
    assert second.content == PNG
    assert second.headers["content-type"] == "image/png"
    assert (
        "filename*=UTF-8''a%20b%20%C3%A9.png" in second.headers["content-disposition"]
    )


def test_download_of_another_sessions_turn_is_404(monkeypatch):
    client = _serve(monkeypatch, InMemoryTaskStore(), _Recorder())
    task_id = _run_with_files(client, thread="T")
    _run(client, {"threadId": "U", "messages": [{"role": "user", "content": "y"}]})

    response = client.get(f"/agui/sessions/U/messages/{task_id}/attachments/0")

    assert response.status_code == 404


@pytest.mark.parametrize(
    "index,status",
    [("2", 404), ("-1", 400), ("x", 400), ("\u00b2", 400), ("\u0661", 400)],
)
def test_download_rejects_a_bad_index(monkeypatch, index, status):
    client = _serve(monkeypatch, InMemoryTaskStore(), _Recorder())
    task_id = _run_with_files(client)

    response = client.get(f"/agui/sessions/T/messages/{task_id}/attachments/{index}")

    assert response.status_code == status


def test_download_after_the_file_is_gone_is_404(monkeypatch, _workdir):
    import shutil

    store = InMemoryTaskStore()
    client = _serve(monkeypatch, store, _Recorder())
    task_id = _run_with_files(client)
    shutil.rmtree(att.upload_base(_workdir, store) / task_id)

    response = client.get(f"/agui/sessions/T/messages/{task_id}/attachments/0")

    assert response.status_code == 404
    assert "no longer available" in response.json()["error"]["message"]


def test_a_forked_turn_downloads_the_source_file(monkeypatch):
    client = _serve(monkeypatch, InMemoryTaskStore(), _Recorder())
    _run_with_files(client)
    fork = client.post("/agui/sessions/T/fork", json={}).json()["threadId"]
    (turn,) = client.get(f"/agui/sessions/{fork}/messages").json()["turns"]

    response = client.get(
        f"/agui/sessions/{fork}/messages/{turn['taskId']}/attachments/0"
    )

    assert response.status_code == 200
    assert response.content == b"hi"


def test_download_works_with_a_slash_in_the_thread_id(monkeypatch):
    client = _serve(monkeypatch, InMemoryTaskStore(), _Recorder())
    task_id = _run_with_files(client, thread="team/T")

    response = client.get(f"/agui/sessions/team/T/messages/{task_id}/attachments/1")

    assert response.status_code == 200
    assert response.content == PNG


def test_download_falls_back_for_a_stored_non_ascii_media_type(monkeypatch, _workdir):
    store = InMemoryTaskStore()
    client = _serve(monkeypatch, store, _Recorder())
    task_id = _run_with_files(client)
    # A record written before media types were restricted to ASCII.
    rec = store.get(task_id)
    rec.input_message["metadata"]["aguiAttachments"][0][
        "mediaType"
    ] = "application/x\u4e2d"

    response = client.get(f"/agui/sessions/T/messages/{task_id}/attachments/0")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.content == b"hi"


# --- configurable caps and shared routing (#680 step 1) -----------------


def test_parse_uses_the_configured_caps():
    from uagent.runtime.attachment_settings import AttachmentSettings

    tight = AttachmentSettings(max_count=1, max_total_bytes=3)
    one = {"mediaType": "text/plain", "data": _b64(b"abc")}

    assert att.parse_attachments([one], tight)
    with pytest.raises(att.AttachmentError, match="at most 1 attachments"):
        att.parse_attachments([one, one], tight)
    with pytest.raises(att.AttachmentError, match="at most 3 bytes"):
        att.parse_attachments(
            [{"mediaType": "text/plain", "data": _b64(b"abcd")}], tight
        )


def test_an_image_the_model_cannot_take_goes_by_path(monkeypatch, tmp_path):
    from uagent import attachment_routing

    seen = []

    def route(**kw):
        seen.append((kw["provider"], kw["model"]))
        return attachment_routing.PATH

    monkeypatch.setattr(attachment_routing, "route_attachment", route)
    items = att.save_attachments(
        att.parse_attachments(
            [{"name": "a.png", "mediaType": "image/png", "data": _b64(PNG)}]
        ),
        tmp_path,
        "t",
    )

    message = att.build_user_message(
        "look", items, provider="deepseek", model="deepseek-chat"
    )

    assert seen == [("deepseek", "deepseek-chat")]
    assert isinstance(message["content"], str)
    assert f"[Image Path] {items[0].path}" in message["content"]
    assert "Not sent as an image" in message["content"]
    assert message["attachments"][0]["type"] == "file"
    assert "data_url" not in message["attachments"][0]


def test_an_image_the_model_takes_still_goes_as_an_image(monkeypatch):
    from uagent import attachment_routing

    monkeypatch.setattr(
        attachment_routing, "route_attachment", lambda **kw: attachment_routing.NATIVE
    )
    items = att.parse_attachments([{"mediaType": "image/png", "data": _b64(PNG)}])

    message = att.build_user_message("look", items, provider="claude")

    assert message["content"][1]["type"] == "image_url"


def test_inlining_can_be_turned_off(tmp_path):
    from uagent.runtime.attachment_settings import AttachmentSettings

    items = att.save_attachments(
        att.parse_attachments(
            [{"name": "n.md", "mediaType": "text/markdown", "data": _b64(b"# hi")}]
        ),
        tmp_path,
        "t",
    )

    content = att.build_user_message(
        "", items, settings=AttachmentSettings(inline_max_chars=0)
    )["content"]

    assert "```" not in content
    assert "read_file on the path above" in content


def test_capabilities_report_the_configured_limits(monkeypatch):
    monkeypatch.setenv("UAGENT_ATTACHMENT_MAX_COUNT", "3")
    monkeypatch.setenv("UAGENT_ATTACHMENT_MAX_TOTAL_BYTES", "4096")
    client = _serve(monkeypatch, InMemoryTaskStore(), _Recorder())

    body = client.get("/agui/capabilities").json()

    assert body == {
        "attachments": {
            "maxCount": 3,
            "maxTotalBytes": 4096,
            "inlineTextMaxChars": 100000,
            "nameMaxChars": 255,
            "mediaTypeMaxChars": 127,
        }
    }
    too_many = _run(
        client,
        {
            "messages": [{"role": "user", "content": "x"}],
            "attachments": [{"mediaType": "text/plain", "data": _b64(b"x")}] * 4,
        },
    )
    assert too_many.status_code == 400
    assert "at most 3" in too_many.json()["error"]["message"]


def test_files_routed_to_the_path_are_marked_not_native(tmp_path):
    items = att.save_attachments(
        att.parse_attachments(
            [{"name": "v.wav", "mediaType": "audio/wav", "data": _b64(b"RIFF")}]
        ),
        tmp_path,
        "t",
    )

    (entry,) = att.build_user_message("", items)["attachments"]

    assert entry["native"] is False
    assert "data_url" not in entry


def test_a_file_routed_native_carries_its_bytes(monkeypatch):
    from uagent import attachment_routing

    monkeypatch.setattr(
        attachment_routing, "route_attachment", lambda **kw: attachment_routing.NATIVE
    )
    items = att.parse_attachments([{"mediaType": "audio/wav", "data": _b64(b"RIFF")}])

    (entry,) = att.build_user_message("", items, provider="gemini")["attachments"]

    assert "native" not in entry
    assert entry["data_url"] == "data:audio/wav;base64," + _b64(b"RIFF")


def test_a_path_only_image_is_marked_not_native(monkeypatch):
    from uagent import attachment_routing

    monkeypatch.setattr(
        attachment_routing, "route_attachment", lambda **kw: attachment_routing.PATH
    )
    items = att.parse_attachments([{"mediaType": "image/png", "data": _b64(PNG)}])

    (entry,) = att.build_user_message("", items, provider="gemini")["attachments"]

    assert entry["native"] is False


def test_three_digit_positions_map_back_to_their_files(tmp_path):
    from uagent.runtime.attachment_settings import AttachmentSettings

    many = [{"mediaType": "text/plain", "data": _b64(b"x")}] * 101
    items = att.parse_attachments(many, AttachmentSettings(max_count=101))
    saved = att.save_attachments(items, tmp_path, "t")

    mapped = att.workspace_files([i.metadata() for i in saved], tmp_path)

    assert len(mapped) == 101
    assert mapped[-1][0] == "attachments/t/101_attachment-101"


def test_an_audio_file_names_the_transcription_tool(tmp_path):
    items = att.save_attachments(
        att.parse_attachments(
            [{"name": "v.wav", "mediaType": "audio/wav", "data": _b64(b"RIFF")}]
        ),
        tmp_path,
        "t",
    )

    content = att.build_user_message("", items)["content"]

    assert "audio_transcribe on the path above" in content


def test_a_pdf_for_claude_is_routed_with_its_page_count(monkeypatch):
    import io

    pypdf = pytest.importorskip("pypdf")
    from uagent import attachment_routing

    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=72, height=72)
    buffer = io.BytesIO()
    writer.write(buffer)
    pdf = buffer.getvalue()
    monkeypatch.setattr(attachment_routing, "_model_supports", lambda *a: True)
    items = att.parse_attachments(
        [{"name": "r.pdf", "mediaType": "application/pdf", "data": _b64(pdf)}]
    )

    (entry,) = att.build_user_message(
        "summarize", items, provider="claude", model="claude-opus-5-5"
    )["attachments"]

    assert entry["data_url"] == "data:application/pdf;base64," + _b64(pdf)
    assert "native" not in entry
    assert entry["pages"] == 1
