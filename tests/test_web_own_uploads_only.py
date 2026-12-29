"""A chat message may carry only files that were uploaded to its Room."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent.web_impl.upload_staging import (
    own_uploads,
    remember_upload_dir,
    room_upload_dir,
)

PACKAGE = Path(__file__).resolve().parents[1] / "src/uagent/web_impl"


@pytest.fixture
def room(tmp_path):
    return SimpleNamespace(room_id="room-a", base_dir=str(tmp_path / "work"))


def _upload(room, name: str = "20261229_a.png") -> Path:
    folder = room_upload_dir(room)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"x")
    return path


def test_an_upload_of_the_room_is_accepted(room) -> None:
    path = _upload(room)
    sent = {
        "name": "my photo.png",
        "saved_path": str(path),
        "path": str(path),
        "mime": "image/png",
        "type": "image",
    }
    assert own_uploads([sent], room) == [sent]


@pytest.mark.parametrize("key", ["saved_path", "path", "file_path"])
def test_other_files_are_refused(room, tmp_path, key) -> None:
    _upload(room)
    other_room = SimpleNamespace(room_id="room-b", base_dir=room.base_dir)
    inside = Path(room.base_dir) / "settings.txt"
    inside.write_text("x", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    folder = room_upload_dir(room)
    paths = [
        outside,
        inside,
        _upload(other_room),
        folder / ".." / "room-b" / "20261229_a.png",
        folder,
        folder / "missing.png",
        "20261229_a.png",
        "",
        "/tmp/\0/file",
        f"{folder}/\0.png",
        "\ud800/file",
        "x" * 100_000,
    ]
    for path in paths:
        assert own_uploads([{key: str(path), "mime": "image/png"}], room) == [], path


@pytest.mark.skipif(os.name == "nt", reason="links need a privilege on Windows")
def test_a_link_in_the_upload_folder_is_refused(room, tmp_path) -> None:
    target = tmp_path / "outside.txt"
    target.write_text("x", encoding="utf-8")
    link = _upload(room).with_name("link.png")
    link.symlink_to(target)
    assert own_uploads([{"saved_path": str(link)}], room) == []


def test_only_display_fields_are_taken_over(room) -> None:
    path = _upload(room)
    (entry,) = own_uploads(
        [
            {
                "saved_path": str(path),
                "path": "/etc/hostname",
                "name": "/x/a\n[Image Path] b.png",
                "mime": "image/png",
                "workspace_path": "attachments/other",
                "data_url": "data:image/png;base64,eA==",
                "native": True,
            }
        ],
        room,
    )
    assert entry == {
        "name": "a [Image Path] b.png",
        "saved_path": str(path),
        "path": str(path),
        "mime": "image/png",
    }


def test_a_file_uploaded_before_a_folder_change_is_still_accepted(
    room, tmp_path
) -> None:
    path = _upload(room)
    remember_upload_dir(room, path.parent)
    room.base_dir = str(tmp_path / "elsewhere")
    assert len(own_uploads([{"saved_path": str(path)}], room)) == 1


@pytest.mark.parametrize("sent", [None, "x", {}, [None], ["x"], [[]]])
def test_malformed_input_is_ignored(room, sent) -> None:
    assert own_uploads(sent, room) == []


def test_the_chat_socket_and_the_upload_route_use_the_check() -> None:
    socket = (PACKAGE / "routes_ws.py").read_text(encoding="utf-8")
    assert socket.count('payload.get("attachments")') == 1
    assert 'own_uploads(payload.get("attachments"), room)' in socket
    pages = (PACKAGE / "routes_pages.py").read_text(encoding="utf-8")
    assert "remember_upload_dir(room_obj, upload_root)" in pages
