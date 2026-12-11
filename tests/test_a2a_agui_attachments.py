"""Attachments on AG-UI runs (``POST /agui/run`` ``attachments``)."""

from __future__ import annotations

import base64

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

    def __call__(self, *, user_text, task_id, history=None, attachments=None):
        self.calls.append(
            {
                "user_text": user_text,
                "history": list(history or []),
                "attachments": attachments,
            }
        )
        return {"role": "assistant", "content": "ok"}, None


def _serve(monkeypatch, store, run_once) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    monkeypatch.setattr(server, "run_once", run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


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
        {"type": "image", "mime": "image/png", "name": "a.png", "data_url": data_url}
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
    assert content.startswith("read these\n\n[Attached File] n.md (text/markdown)")
    assert "```\n# hi\n```" in content
    assert "[Attached File] b.bin (application/octet-stream, 2 bytes;" in content
    assert [a["type"] for a in message["attachments"]] == ["file", "file"]
    assert all("data_url" not in a for a in message["attachments"])


def test_text_file_that_is_not_utf8_is_treated_as_binary():
    items = att.parse_attachments(
        [{"name": "x.txt", "mediaType": "text/plain", "data": _b64(b"\xff\xfe")}]
    )

    content = att.build_user_message("", items)["content"]

    assert "binary content is not readable here" in content


def test_long_text_file_is_truncated():
    body = "a" * (att.INLINE_TEXT_MAX_CHARS + 5)
    items = att.parse_attachments(
        [{"name": "l.txt", "mediaType": "text/plain", "data": _b64(body.encode())}]
    )

    content = att.build_user_message("", items)["content"]

    assert "[truncated to" in content
    assert "a" * (att.INLINE_TEXT_MAX_CHARS + 1) not in content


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
    assert rec.input_message["metadata"] == {
        "aguiAttachments": [
            {"name": "a.png", "mediaType": "image/png", "size": len(PNG)}
        ]
    }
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
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"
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

    assert recorder.calls[1]["history"] == [
        {"role": "user", "content": "see this\n\n[Attached: a.png (image/png)]"},
        {"role": "assistant", "content": "ok"},
    ]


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
