"""An image with a Japanese name reaches the model, and a refusal is shown."""

from __future__ import annotations

import asyncio
import io
import re
import threading
from types import SimpleNamespace

import pytest

from tests.test_web_image_path import PNG
from uagent import attachment_routing
from uagent.runtime.llm_error_log import record_llm_error
from uagent.util_image import image_file_to_data_url
from uagent.utils.paths import safe_file_name
from uagent.web_impl import agent_worker, routes_pages
from uagent.web_impl.rooms import WebRoom

REFUSED = "Error code: 400 - You have uploaded an unsupported image."


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("ダウンロード.png", "upload.png"),
        ("ダウンロード (4).png", "4.png"),
        ("photo.final.JPG", "photo.final.JPG"),
        (".env", "upload.env"),
        ("README", "README"),
        ("会議メモ", "upload"),
        ("a.日本語", "a"),
        ("../../x.txt", "x.txt"),
    ],
)
def test_a_saved_name_keeps_its_extension(name, expected) -> None:
    assert safe_file_name(name, default="upload") == expected


@pytest.mark.parametrize(
    ("name", "data", "media_type"),
    [
        ("20261230_png", PNG, "image/png"),
        ("photo.png", b"\xff\xd8\xff\xe0" + b"0" * 20, "image/jpeg"),
        ("picture.jpg", b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        ("drawing.bmp", b"BM" + b"0" * 20, "image/bmp"),
    ],
)
def test_the_content_decides_the_image_type(tmp_path, name, data, media_type) -> None:
    path = tmp_path / name
    path.write_bytes(data)
    start = image_file_to_data_url(str(path)).split(";", 1)[0]
    assert re.fullmatch(r"data:image/(x-ms-)?[a-z]+", start)
    assert start.replace("x-ms-", "") == f"data:{media_type}"


def test_an_uploaded_japanese_name_is_a_png(monkeypatch, tmp_path) -> None:
    room = SimpleNamespace(base_dir=str(tmp_path), room_id="r")
    monkeypatch.setattr(routes_pages, "_authorize_room_request", lambda *a: None)
    monkeypatch.setattr(routes_pages.web_manager, "get_room", lambda _id: room)
    upload = SimpleNamespace(
        filename="ダウンロード.png", content_type="image/png", file=io.BytesIO(PNG)
    )
    result = asyncio.run(routes_pages.upload_files(None, room="r", files=[upload]))
    (item,) = result["files"]
    assert item["name"] == "ダウンロード.png"
    assert item["saved_path"].endswith("_upload.png")
    assert item["data_url"].startswith("data:image/png;base64,")


def _run(monkeypatch, tmp_path, error, *, reason="error"):
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    monkeypatch.setattr(agent_worker, "resolve_identity_mode", lambda: "local")
    manager = agent_worker.web_manager
    monkeypatch.setattr(manager, "execution_profile", "local_trusted", raising=False)
    monkeypatch.setattr(manager, "sandbox_enabled", False, raising=False)
    core = SimpleNamespace(
        log_message=lambda message: None,
        auto_pilot_active=False,
        interrupt_lock=threading.Lock(),
        interrupt_requested=False,
        status_busy=False,
        status_label="IDLE",
        _last_round_outcome={},
        _last_round_reason="",
    )
    monkeypatch.setattr(agent_worker, "core", core)
    monkeypatch.setattr(
        agent_worker.providers, "make_client", lambda _core: ("openai", object(), "m")
    )
    monkeypatch.setattr(attachment_routing, "_model_supports", lambda *a: True)

    def refuse(_provider, _client, _model, history, *, core, **_kw):
        core._last_round_reason = reason
        if error:
            record_llm_error(
                core=None,
                provider="openai",
                model="m",
                error=RuntimeError(error),
                messages=[],
            )

    monkeypatch.setattr(agent_worker.llm_util, "run_llm_rounds", refuse)
    room = WebRoom("image-refused")
    room.base_dir = str(tmp_path)
    room.history_initialized = True
    picture = tmp_path / "20261230_upload.png"
    picture.write_bytes(PNG)
    agent_worker.run_agent_worker(
        room,
        "analyze",
        [{"saved_path": str(picture), "name": "a.png", "mime": "image/png"}],
    )
    shown = [
        str(message.get("content"))
        for message in room.messages
        if message.get("role") == "assistant"
    ]
    sent = [m for m in room.history if m.get("role") == "user"][-1]["content"]
    return shown, sent, str(picture)


def test_a_refused_image_is_reported_and_does_not_block_the_room(
    monkeypatch, tmp_path
) -> None:
    shown, sent, picture = _run(monkeypatch, tmp_path, REFUSED)
    assert shown == [f"[LLM Error] {REFUSED}"]
    ((part),) = sent
    assert part["type"] == "text"
    assert picture in part["text"]


def test_another_failure_keeps_the_image(monkeypatch, tmp_path) -> None:
    shown, sent, _picture = _run(monkeypatch, tmp_path, "Connection error")
    assert shown == ["[LLM Error] Connection error"]
    assert [part["type"] for part in sent] == ["text", "image_url"]


def test_a_failure_without_a_recorded_text_is_reported(monkeypatch, tmp_path) -> None:
    shown, _sent, _picture = _run(monkeypatch, tmp_path, "")
    assert len(shown) == 1 and shown[0].startswith("[LLM Error] ")


def test_an_error_that_was_overcome_is_not_shown(monkeypatch, tmp_path) -> None:
    shown, _sent, _picture = _run(monkeypatch, tmp_path, REFUSED, reason="")
    assert shown == []


@pytest.mark.parametrize(
    ("name", "ending"),
    [("a" * 200 + ".png", ".png"), ("a." + "x" * 121, "x"), ("a." + "x" * 250, "x")],
)
def test_a_long_attachment_name_is_shortened(tmp_path, name, ending) -> None:
    from uagent.a2a.agui_attachments import Attachment, save_attachments

    item = Attachment(name=name, media_type="image/png", data=PNG)
    (saved,) = save_attachments([item], tmp_path, "task-1")
    file_name = saved.path.rsplit("/", 1)[1]
    assert len(file_name) == len("01_") + 120
    assert file_name.endswith(ending)
