"""Copying a sandboxed Web Room's uploads into its workspace."""

from __future__ import annotations

import os
from types import SimpleNamespace

from uagent.web_impl import upload_staging as staging


class _Manager:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def stage_files(self, scope, files):
        self.calls.append((scope, [(rel, str(src)) for rel, src in files]))
        return self.error


def _room(tmp_path, room_id="room-1"):
    return SimpleNamespace(room_id=room_id, base_dir=str(tmp_path))


def _upload(tmp_path, name, room_id="room-1", data=b"x"):
    folder = tmp_path / staging.WEB_UPLOAD_DIR_NAME / room_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    return str(path)


def test_uploads_are_staged_and_get_a_workspace_path(tmp_path):
    pdf = _upload(tmp_path, "20261211_report.pdf")
    png = _upload(tmp_path, "20261211_a.png")
    manager = _Manager()
    attachments = [
        {"saved_path": pdf, "name": "report.pdf", "mime": "application/pdf"},
        {"saved_path": png, "name": "a.png", "mime": "image/png"},
    ]

    result = staging.stage_room_uploads(
        attachments, room=_room(tmp_path), manager=manager, scope="scope"
    )

    assert manager.calls == [
        (
            "scope",
            [
                ("attachments/20261211_report.pdf", pdf),
                ("attachments/20261211_a.png", png),
            ],
        )
    ]
    assert [item["workspace_path"] for item in result] == [
        "attachments/20261211_report.pdf",
        "attachments/20261211_a.png",
    ]
    # The host path stays for the parts that read the file on the host
    # (image data URLs); the input list itself is not modified.
    assert result[0]["saved_path"] == pdf
    assert "workspace_path" not in attachments[0]


def test_only_this_rooms_uploads_are_copied(tmp_path):
    (tmp_path / "secret.txt").write_text("s")
    other_room = _upload(tmp_path, "f.txt", room_id="room-2")
    mine = _upload(tmp_path, "mine.txt")
    link = os.path.join(os.path.dirname(mine), "link.txt")
    os.symlink(tmp_path / "secret.txt", link)
    manager = _Manager()
    attachments = [
        {"saved_path": str(tmp_path / "secret.txt")},
        {"saved_path": other_room},
        {"saved_path": link},
        {"saved_path": os.path.join(os.path.dirname(mine), "..", "room-1", "mine.txt")},
        {"saved_path": "/etc/passwd"},
        {"saved_path": ""},
        "junk",
        {"saved_path": mine},
    ]

    result = staging.stage_room_uploads(
        attachments, room=_room(tmp_path), manager=manager, scope="s"
    )

    staged = [rel for _scope, files in manager.calls for rel, _src in files]
    # The ../room-1 spelling still names this Room's file, so it may
    # be copied; nothing outside the Room's upload folder is.
    assert set(staged) <= {"attachments/mine.txt"}
    assert "attachments/mine.txt" in staged
    assert all(
        "workspace_path" not in item
        for item in result[:3] + result[4:7]
        if isinstance(item, dict)
    )


def test_a_staging_error_leaves_the_attachments_unchanged(tmp_path):
    path = _upload(tmp_path, "f.txt")
    attachments = [{"saved_path": path}]

    result = staging.stage_room_uploads(
        attachments,
        room=_room(tmp_path),
        manager=_Manager(error="[sandbox error] staging failed"),
        scope="s",
    )

    assert result is attachments


def test_nothing_happens_without_a_staging_manager(tmp_path):
    path = _upload(tmp_path, "f.txt")
    attachments = [{"saved_path": path}]

    for manager in (None, object()):
        assert (
            staging.stage_room_uploads(
                attachments, room=_room(tmp_path), manager=manager, scope="s"
            )
            is attachments
        )
    assert (
        staging.stage_room_uploads(
            attachments, room=_room(tmp_path), manager=_Manager(), scope=None
        )
        is attachments
    )


def test_items_already_staged_by_the_parent_are_kept(tmp_path):
    path = _upload(tmp_path, "f.txt")
    manager = _Manager()
    attachments = [{"saved_path": path, "workspace_path": "attachments/f.txt"}]

    result = staging.stage_room_uploads(
        attachments, room=_room(tmp_path), manager=manager, scope="s"
    )

    assert manager.calls == []
    assert result is attachments


def test_room_upload_dir_matches_the_upload_route(tmp_path):
    room = _room(tmp_path, room_id="a b/c")

    assert staging.room_upload_dir(room) == (
        tmp_path / staging.WEB_UPLOAD_DIR_NAME / "a_b_c"
    )


def test_a_long_saved_name_is_staged_under_a_shorter_name(tmp_path):
    long_name = "20261211_123456_789012_" + "a" * 184 + ".pdf"
    other = "20261211_123456_789012_" + "a" * 183 + "b.pdf"
    path = _upload(tmp_path, long_name)
    path_other = _upload(tmp_path, other)
    manager = _Manager()

    result = staging.stage_room_uploads(
        [{"saved_path": path}, {"saved_path": path_other}],
        room=_room(tmp_path),
        manager=manager,
        scope="s",
    )

    first, second = (item["workspace_path"] for item in result)
    assert first != second
    for rel in (first, second):
        name = rel.split("/", 1)[1]
        assert len(name) <= 150
        assert name.endswith(".pdf")
    assert [src for _rel, src in manager.calls[0][1]] == [path, path_other]


def test_short_names_are_kept_as_they_are():
    assert staging.workspace_name("20261211_a.png") == "20261211_a.png"
