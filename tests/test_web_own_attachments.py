"""The person sees the files of the own message, live and after a reload."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from uagent.web_impl.helpers import _split_uploads
from uagent.web_impl.rooms import (
    _prepare_display_message,
    _rebuild_history_display_message,
)

ROOM = "0123456789abcdef0123456789abcdef"
LABELS = [("Attached Image", "Image Path"), ("添付画像", "画像パス")]


def _upload(base: Path, name: str) -> Path:
    folder = base / ".uagent_web_uploads" / ROOM
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"20261229_{name}"
    path.write_bytes(b"x")
    return path


def _lines(path: str, name: str, labels=LABELS[0]) -> str:
    return f"[{labels[0]}] {name}\n[{labels[1]}] {path}"


@pytest.mark.parametrize("labels", LABELS)
@pytest.mark.parametrize(
    "show", [_prepare_display_message, _rebuild_history_display_message]
)
def test_the_picture_replaces_the_lines_for_the_model(tmp_path, show, labels) -> None:
    path = _upload(tmp_path, "my photo.png")
    text = "Make it a night view\n\n" + _lines(str(path), "my photo.png", labels)
    message = {
        "role": "user",
        "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,eA=="}},
        ],
        "attachments": [{"name": "my photo.png", "saved_path": str(path)}],
    }

    shown = show(message, str(tmp_path))

    assert shown["content"] == "Make it a night view"
    (picture,) = shown["attachments"]
    assert picture["name"] == "my photo.png" and picture["type"] == "image"
    # An address and not the bytes, and no path of the server.
    assert "data_url" not in picture and str(tmp_path) not in str(picture)
    query = parse_qs(urlsplit(picture["url"]).query)
    assert (tmp_path / query["path"][0]).read_bytes() == b"x"
    assert query["room_id"] == [ROOM]
    # The model still gets the path.
    assert str(path) in message["content"][0]["text"]


def test_several_pictures_after_a_reload(tmp_path) -> None:
    names = ["a.png", "b.png"]
    lines = "\n".join(_lines(str(_upload(tmp_path, n)), n) for n in names)
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,eA=="}}
    message = {
        "role": "user",
        "content": [{"type": "text", "text": "Both\n\n" + lines}, picture, picture],
    }
    shown = _rebuild_history_display_message(message, str(tmp_path))
    assert shown["content"] == "Both"
    assert [item["name"] for item in shown["attachments"]] == names


def test_several_files_without_text(tmp_path) -> None:
    names = ["a.png", "b.txt"]
    text = "\n".join(_lines(str(_upload(tmp_path, n)), n) for n in names)
    typed, uploads = _split_uploads(text, str(tmp_path))
    assert typed == ""
    assert [(u["name"], u["type"]) for u in uploads] == [
        ("a.png", "image"),
        ("b.txt", "file"),
    ]


def test_windows_paths_and_missing_files(tmp_path) -> None:
    path = f"C:\\work\\.uagent_web_uploads\\{ROOM}\\gone.png"
    typed, (upload,) = _split_uploads("x\n\n" + _lines(path, "gone.png"), str(tmp_path))
    assert typed == "x"
    assert upload["name"] == "gone.png" and "url" not in upload


@pytest.mark.parametrize(
    "text",
    [
        "plain text",
        "[a] b\n[c] d",
        "x\n\n" + _lines("/etc/passwd", "passwd"),
        "x\n\n" + _lines("/w/.uagent_web_uploads/../secret", "s"),
        "x\n\n" + _lines(f"/w/.uagent_web_uploads/{ROOM}/a.png", "a") + "\n\nmore",
    ],
)
def test_other_text_is_left_alone(tmp_path, text) -> None:
    assert _split_uploads(text, str(tmp_path)) == (text, [])
