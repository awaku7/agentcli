"""An OpenAI video turn over HTTP, against a server that applies OpenAI's rules.

The rules come from the ``video_read`` description in the official SDK
(``ResponseVideoReadToolParam``): a hosted read needs the tool, an uploaded
file that still exists, and no tool that hands control back to the client.
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import openai
import pytest

import uagent.core as core_mod
from uagent import llm_errors, tools, uagent_llm
from uagent.providers.responses_runtime import ResponsesRuntime
from uagent.uagent_llm import run_llm_rounds
from tests.test_round_integration_regressions import (
    DeterministicTestWorkspaceKeyProvider,
)

MODEL = "gpt-6.3-astra"
SERVER_SIDE_TOOLS = {"video_read", "web_search", "file_search", "code_interpreter"}
LOCAL_TOOL = {
    "type": "function",
    "function": {
        "name": "save_note",
        "description": "Save a note.",
        "parameters": {"type": "object", "properties": {}},
    },
}


class _OpenAI:
    """The parts of the Files and Responses APIs that a video turn uses."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.uploads = 0
        self.requests: list[dict] = []
        self.refused: list[str] = []
        # HTTP statuses to answer the next calls of an endpoint with.
        self.failures: dict[str, list[int]] = {"files": [], "responses": []}

    def refusal(self, body: dict) -> str | None:
        tools = body.get("tools") or []
        parts = [
            part
            for item in body["input"]
            if isinstance(item.get("content"), list)
            for part in item["content"]
        ]
        videos = [part for part in parts if part["type"] == "input_video_reference"]
        replayed = [
            item
            for item in body["input"]
            if str(item.get("type") or "").startswith("video_")
        ]
        hosted = [tool for tool in tools if tool["type"] == "video_read"]
        if (videos or replayed) and not hosted:
            return "Video input requires the video tool in `tools`."
        if hosted and any(tool["type"] not in SERVER_SIDE_TOOLS for tool in tools):
            return (
                "Hosted video preview cannot be combined with tools that require "
                "a client handoff"
            )
        for part in videos:
            if part["execution"] != "server" or part["file_id"] not in self.files:
                return f"No such File object: {part['file_id']}"
        return None

    def output(self, body: dict) -> list[dict]:
        message = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [
                {"type": "output_text", "text": "A red square.", "annotations": []}
            ],
        }
        if not any(tool["type"] == "video_read" for tool in body.get("tools") or []):
            return [message]
        read = {"call_id": "vr_1", "execution": "server", "status": "completed"}
        return [
            {
                **read,
                "id": "vrc_1",
                "type": "video_read_call",
                "file_id": "file-1",
                "start_seconds": 0.0,
                "end_seconds": 1.0,
                "modalities": ["frames"],
            },
            {**read, "id": "vro_1", "type": "video_read_call_output", "output": "4"},
            message,
        ]


def _handler(api: _OpenAI):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return None

        def _send(self, status: int, payload: bytes, kind="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _json(self, status: int, payload: dict):
            self._send(status, json.dumps(payload).encode())

        def do_DELETE(self):
            file_id = self.path.rsplit("/", 1)[-1]
            del api.files[file_id]
            self._json(200, {"id": file_id, "object": "file", "deleted": True})

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            failures = api.failures[self.path.rsplit("/", 1)[-1]]
            if failures:
                self._json(failures.pop(0), {"error": {"message": "failed"}})
                return
            if self.path.endswith("/files"):
                assert b'name="purpose"' in raw and b"user_data" in raw
                name = re.search(rb'name="file"; filename="([^"]+)"', raw)
                assert name is not None and name.group(1).endswith(b".mp4")
                api.uploads += 1
                file_id = f"file-{api.uploads}"
                api.files[file_id] = raw
                self._json(
                    200,
                    {
                        "id": file_id,
                        "object": "file",
                        "bytes": len(raw),
                        "created_at": 0,
                        "filename": name.group(1).decode(),
                        "purpose": "user_data",
                        "status": "processed",
                    },
                )
                return
            body = json.loads(raw)
            api.requests.append(body)
            refusal = api.refusal(body)
            if refusal:
                api.refused.append(refusal)
                error = {"message": refusal, "type": "invalid_request_error"}
                self._json(400, {"error": {**error, "code": None, "param": "tools"}})
                return
            response = {
                "id": f"resp_{len(api.requests)}",
                "object": "response",
                "created_at": 0,
                "status": "completed",
                "model": MODEL,
                "output": api.output(body),
                "parallel_tool_calls": True,
                "tool_choice": "auto",
                "tools": [],
            }
            if not body.get("stream"):
                self._json(200, response)
                return
            events = [
                {
                    "type": "response.output_text.delta",
                    "sequence_number": 1,
                    "item_id": "msg_1",
                    "output_index": 0,
                    "content_index": 0,
                    "delta": "A red square.",
                    "logprobs": [],
                },
                {
                    "type": "response.completed",
                    "sequence_number": 2,
                    "response": response,
                },
            ]
            stream = "".join(
                f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                for event in events
            )
            self._send(200, stream.encode(), "text/event-stream")

    return Handler


@pytest.fixture
def api():
    state = _OpenAI()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_port}/v1"
    yield state
    server.shutdown()
    server.server_close()


class _Core:
    SYSTEM_PROMPT = "sys"
    _is_web = False
    tools_enabled = True

    def __init__(self, state: dict) -> None:
        self.responses_state = state

    def __getattr__(self, name):
        if name in {"set_status", "log_message", "print_stream_delta"}:
            return lambda *_args, **_kwargs: None
        raise AttributeError(name)

    def sanitize_messages_for_tools(self, messages):
        return messages

    def compress_history_with_llm(self, client, depname, messages, keep_last):
        return messages

    def rewrite_current_log_from_messages(self, messages):
        return None

    def build_tools_system_prompt(self, tool_specs):
        return "tools"


@pytest.fixture
def chat(monkeypatch, tmp_path, api):
    """A conversation whose first message brings a video."""
    monkeypatch.delenv("UAGENT_PROVIDER_REGISTRY", raising=False)
    monkeypatch.setenv("UAGENT_STREAMING", "0")
    monkeypatch.setenv("UAGENT_RESPONSES", "1")
    monkeypatch.setattr(core_mod, "tools_enabled", True)
    # A started app has every tool registered when the server searches them; the
    # bare test process has only the management tools, which are not sent then.
    monkeypatch.setattr(tools, "get_tool_specs", lambda: [dict(LOCAL_TOOL)])
    monkeypatch.setattr(llm_errors.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )
    state = {"provider": "openai", "model": MODEL}
    core = _Core(state)
    core.responses_runtime = ResponsesRuntime(provider="openai", model=MODEL)
    monkeypatch.setattr(core_mod, "responses_state", state)
    client = openai.OpenAI(api_key="test", base_url=api.url, max_retries=0)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42 video data")
    messages = [
        {
            "role": "user",
            "content": f"What is in {video}?",
            "attachments": [
                {
                    "type": "file",
                    "mime": "video/mp4",
                    "name": "clip.mp4",
                    "saved_path": str(video),
                }
            ],
        }
    ]

    def run():
        run_llm_rounds(
            "openai",
            client,
            MODEL,
            messages,
            core=core,
            make_client_fn=lambda _core: ("openai", client, MODEL),
            append_result_to_outfile_fn=lambda _text: None,
            try_open_images_from_text_fn=lambda _text: None,
        )

    run.messages = messages
    run.state = state
    return run


@pytest.fixture
def registry_only(monkeypatch):
    def older_round(**_kwargs):
        pytest.fail("the request was sent through the older round")

    monkeypatch.setattr(
        uagent_llm, "call_legacy_openai_compatible_outcome", older_round
    )


@pytest.mark.parametrize("streaming", ["0", "1"])
def test_a_video_turn_follows_the_rules_of_the_api(
    monkeypatch, api, chat, registry_only, streaming
):
    monkeypatch.setenv("UAGENT_STREAMING", streaming)

    chat()

    assert api.refused == []
    assert chat.messages[-1]["content"] == "A red square."
    assert "_responses_output_items" not in chat.messages[-1]
    assert api.requests[0]["tools"] == [{"type": "video_read", "execution": "server"}]
    assert "input_video_reference" in json.dumps(api.requests[0]["input"])
    assert "video_read is the only tool" in api.requests[0]["instructions"]
    assert (api.uploads, api.files) == (1, {})
    assert "previous_response_id" not in chat.state

    # The next question gets the local tools back: the video is not sent again,
    # and nothing refers to the deleted file.
    chat.messages.append({"role": "user", "content": "Save that to a file."})
    chat()

    assert api.refused == []
    assert chat.messages[-1]["content"] == "A red square."
    names = [tool.get("name") for tool in api.requests[-1]["tools"]]
    assert "save_note" in names
    assert "file-1" not in json.dumps(api.requests[-1])
    assert "previous_response_id" not in api.requests[-1]
    assert api.uploads == 1


def test_a_repeated_request_uses_the_same_upload(api, chat, registry_only):
    api.failures["responses"] = [429, 503]

    chat()

    assert chat.messages[-1]["content"] == "A red square."
    assert (api.uploads, api.files) == (1, {})


def test_a_failed_request_deletes_the_upload(api, chat, registry_only):
    api.failures["responses"] = [400]

    chat()

    assert api.requests == []
    assert chat.messages[-1]["role"] == "user"
    assert (api.uploads, api.files) == (1, {})


def test_a_rate_limited_upload_is_repeated(api, chat, registry_only):
    api.failures["files"] = [429]

    chat()

    assert chat.messages[-1]["content"] == "A red square."
    assert (api.uploads, api.files) == (1, {})


def test_a_refused_upload_ends_the_round_without_a_request(api, chat, registry_only):
    api.failures["files"] = [403]

    chat()

    # The question is not sent without its video.
    assert api.requests == []
    assert chat.messages[-1]["role"] == "user"


def test_the_opt_out_still_uploads_through_the_older_round(monkeypatch, api, chat):
    monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY", "off")

    chat()

    assert api.refused == []
    assert chat.messages[-1]["content"] == "A red square."
    assert (api.uploads, api.files) == (1, {})
