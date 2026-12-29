"""Who may read which file through /local-file."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from uagent.web_impl import routes_pages
from uagent.web_impl.app import app


@pytest.fixture
def site(tmp_path, monkeypatch):
    """Two Rooms that share a workdir; returns (client, workdir, get)."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "settings.txt").write_text("private", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("private", encoding="utf-8")
    manager = routes_pages.web_manager
    monkeypatch.setattr(routes_pages, "_authorize_room_request", lambda *_: None)
    monkeypatch.setattr(manager, "execution_profile", "remote", raising=False)
    for room_id in ("file-room-a", "file-room-b"):
        manager.get_room(room_id).base_dir = str(work)
    client = TestClient(app, headers={"Origin": "http://127.0.0.1:8000"})

    def get(path, room_id="file-room-a"):
        return client.get("/local-file", params={"path": str(path), "room_id": room_id})

    yield client, work, get
    for room_id in ("file-room-a", "file-room-b"):
        manager.rooms.pop(room_id, None)


def _upload(client, room_id: str, name: str = "a.png", body: bytes = b"x") -> str:
    response = client.post(
        "/upload",
        data={"room": room_id},
        files={"files": (name, body, "image/png")},
    )
    (saved,) = response.json()["files"]
    return saved["saved_path"]


def test_a_remote_reader_gets_only_the_uploads_of_the_room(site, tmp_path) -> None:
    client, work, get = site
    mine = _upload(client, "file-room-a")
    other = _upload(client, "file-room-b", body=b"private")

    assert get(mine).content == b"x"
    assert get(Path(mine).relative_to(work).as_posix()).content == b"x"
    for path in (
        other,
        "settings.txt",
        work / "settings.txt",
        tmp_path / "outside.txt",
        "../outside.txt",
        Path(mine).parent / ".." / "file-room-b" / Path(other).name,
        ".uagent_web_uploads",
    ):
        response = get(path)
        assert response.status_code == 403, path
        assert b"private" not in response.content


def test_the_local_user_still_reads_the_workdir(site, tmp_path, monkeypatch) -> None:
    _client, work, get = site
    monkeypatch.setattr(routes_pages.web_manager, "execution_profile", "local_trusted")
    assert get("settings.txt").text == "private"
    assert get(work / "settings.txt").status_code == 200
    assert get(tmp_path / "outside.txt").status_code == 403
    assert get("missing.txt").status_code == 404


@pytest.mark.skipif(os.name == "nt", reason="links need a privilege on Windows")
@pytest.mark.parametrize("profile", ["remote", "local_trusted"])
def test_a_link_does_not_lead_out(site, tmp_path, monkeypatch, profile) -> None:
    client, work, get = site
    monkeypatch.setattr(routes_pages.web_manager, "execution_profile", profile)
    link = Path(_upload(client, "file-room-a")).with_name("link.png")
    link.symlink_to(tmp_path / "outside.txt")
    assert get(link).status_code == 403


def test_an_upload_stays_readable_after_a_folder_change(site, tmp_path) -> None:
    client, _work, get = site
    mine = _upload(client, "file-room-a")
    routes_pages.web_manager.get_room("file-room-a").base_dir = str(tmp_path)
    assert get(mine).content == b"x"


def test_an_uploaded_page_cannot_run_scripts_here(site) -> None:
    client, _work, get = site
    page = get(_upload(client, "file-room-a", "a.html", b"<script>x()</script>"))
    assert page.headers["content-security-policy"] == "sandbox"
    assert page.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("path", ["a\0b", "x" * 5000])
def test_a_path_that_no_file_can_have(site, path) -> None:
    _client, _work, get = site
    assert get(path).status_code in (403, 404)


def test_the_preview_names_the_room() -> None:
    root = Path(__file__).resolve().parents[1]
    source = (root / "frontend/src/lib/components/Attachments.svelte").read_text(
        encoding="utf-8"
    )
    assert "/local-file?path=${path}&room_id=" in source
