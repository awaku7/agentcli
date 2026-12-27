"""Attachment inlining must respect the room file boundary.

Attachment metadata is not a trusted producer: a crafted chat
message must not be able to inline arbitrary server-readable files
into a display payload (the /local-file endpoint enforces the same
resolved-workdir boundary).  Only tool messages may carry the
{"d": {"attachments": [...]}} envelope, and a local file is read
only when its resolved path stays inside the room's base dir.
"""

import base64
import json

from uagent.web_impl.helpers import _enrich_message_attachments


def _envelope(path: str) -> str:
    return json.dumps(
        {"ok": True, "d": {"attachments": [{"path": path, "mime": "text/plain"}]}}
    )


def test_user_message_envelope_is_not_extracted(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret")
    msg = {"role": "user", "content": _envelope(str(secret))}
    out = _enrich_message_attachments(msg, str(tmp_path))
    assert "attachments" not in out


def test_tool_message_outside_base_dir_is_not_inlined(tmp_path):
    room = tmp_path / "room"
    room.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    msg = {"role": "tool", "content": _envelope(str(outside))}
    out = _enrich_message_attachments(msg, str(room))
    (att,) = out["attachments"]
    assert "data_url" not in att
    assert "path" not in att


def test_tool_message_inside_base_dir_is_inlined(tmp_path):
    inside = tmp_path / "inside.txt"
    inside.write_text("hello")
    msg = {"role": "tool", "content": _envelope(str(inside))}
    out = _enrich_message_attachments(msg, str(tmp_path))
    (att,) = out["attachments"]
    expected = "data:text/plain;base64," + base64.b64encode(b"hello").decode("ascii")
    assert att["data_url"] == expected
    assert "path" not in att


def test_tool_message_relative_escape_is_not_inlined(tmp_path):
    room = tmp_path / "room"
    room.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    msg = {"role": "tool", "content": _envelope("../outside.txt")}
    out = _enrich_message_attachments(msg, str(room))
    (att,) = out["attachments"]
    assert "data_url" not in att
    assert "path" not in att


def test_direct_attachments_outside_base_dir_are_not_inlined(tmp_path):
    room = tmp_path / "room"
    room.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    msg = {
        "role": "user",
        "content": "hi",
        "attachments": [{"path": str(outside), "mime": "text/plain"}],
    }
    out = _enrich_message_attachments(msg, str(room))
    (att,) = out["attachments"]
    assert "data_url" not in att
    assert "path" not in att


def test_no_base_dir_never_reads_local_files(tmp_path):
    inside = tmp_path / "inside.txt"
    inside.write_text("hello")
    msg = {"role": "tool", "content": _envelope(str(inside))}
    out = _enrich_message_attachments(msg)
    (att,) = out["attachments"]
    assert "data_url" not in att
