from __future__ import annotations

from types import SimpleNamespace

from uagent.providers.llm_openai_responses import build_responses_request
from uagent.providers.openai_video import (
    delete_uploaded_video_files,
    prepare_video_references,
)
from uagent.providers.responses_common import attachment_to_content_item


class _Files:
    def __init__(self):
        self.uploads: list[bytes] = []
        self.deleted: list[str] = []

    def create(self, *, file, purpose):
        assert purpose == "user_data"
        self.uploads.append(file.read())
        return SimpleNamespace(id=f"file-{len(self.uploads)}")

    def delete(self, file_id):
        self.deleted.append(file_id)


class _Client:
    def __init__(self):
        self.files = _Files()


def test_openai_video_attachment_upload_is_request_scoped(tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video bytes")
    original = [
        {
            "role": "user",
            "content": "Describe the clip",
            "attachments": [
                {
                    "type": "file",
                    "mime": "video/mp4",
                    "saved_path": str(video),
                }
            ],
        }
    ]
    client = _Client()

    prepared, file_ids = prepare_video_references(
        client, original, model="gpt-6.3-astra"
    )

    assert client.files.uploads == [b"video bytes"]
    assert file_ids == ["file-1"]
    assert original[0]["attachments"][0].get("file_id") is None
    reference = attachment_to_content_item(prepared[0]["attachments"][0])
    assert reference == {
        "type": "input_video_reference",
        "execution": "server",
        "file_id": "file-1",
    }
    assert (
        attachment_to_content_item(dict(prepared[0]["attachments"][0], native=False))
        is None
    )

    delete_uploaded_video_files(client, file_ids)
    assert client.files.deleted == ["file-1"]


def test_openai_video_read_tool_and_reference_are_added_to_responses_request():
    messages = [
        {
            "role": "user",
            "content": "Describe this video",
            "attachments": [
                {
                    "type": "file",
                    "mime": "video/mp4",
                    "file_id": "file-123",
                }
            ],
        }
    ]

    _instructions, input_items, request_tools = build_responses_request(
        messages,
        send_tools_this_round=False,
        provider="openai",
        tool_specs=[],
        model_name="gpt-6.3-astra",
    )

    assert input_items[0]["content"][-1] == {
        "type": "input_video_reference",
        "execution": "server",
        "file_id": "file-123",
    }
    assert request_tools == [{"type": "video_read", "execution": "server"}]


def test_other_openai_models_do_not_upload_or_add_video_tool(tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video bytes")
    messages = [
        {
            "role": "user",
            "content": "Describe the clip",
            "attachments": [
                {
                    "type": "file",
                    "mime": "video/mp4",
                    "saved_path": str(video),
                }
            ],
        }
    ]
    client = _Client()

    prepared, file_ids = prepare_video_references(client, messages, model="gpt-6-luna")
    _instructions, _input_items, request_tools = build_responses_request(
        prepared,
        send_tools_this_round=False,
        provider="openai",
        tool_specs=[],
        model_name="gpt-6-luna",
    )

    assert file_ids == []
    assert client.files.uploads == []
    assert not request_tools
