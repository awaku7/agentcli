"""A native video reaches the model from every entry point (OpenAI, Gemini)."""

from __future__ import annotations

import base64
import threading
from types import SimpleNamespace

import pytest

import uagent.core as core_mod
from uagent import attachment_routing
from uagent.providers.openai_video import (
    needs_video_upload,
    prepare_video_references,
)
from uagent.providers.responses_runtime import ResponsesRuntime
from uagent.runtime.attachment_settings import AttachmentSettings
from uagent.uagent_llm import run_llm_rounds

MODEL = "gpt-6.3-astra"


class _Files:
    def __init__(self) -> None:
        self.live: dict[str, object] = {}
        self.uploads = 0

    def create(self, *, file, purpose):
        assert purpose == "user_data"
        self.uploads += 1
        file_id = f"file-{self.uploads}"
        self.live[file_id] = file[1] if isinstance(file, tuple) else file.read()
        return SimpleNamespace(id=file_id)

    def delete(self, file_id):
        del self.live[file_id]


class _Responses:
    """Checks each request while its files still exist, then answers."""

    def __init__(self, files: _Files, outputs: list[list[object]]) -> None:
        self.files = files
        self.outputs = outputs
        self.calls: list[dict] = []
        self.videos: list[list[object]] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        self.videos.append(
            [
                self.files.live[part["file_id"]]
                for item in kwargs["input"]
                if isinstance(item, dict) and isinstance(item.get("content"), list)
                for part in item["content"]
                if part.get("type") == "input_video_reference"
            ]
        )
        return SimpleNamespace(
            id=f"resp_{len(self.calls)}",
            status="completed",
            output=self.outputs[len(self.calls) - 1],
        )


class _Core:
    SYSTEM_PROMPT = "sys"
    _is_web = False
    tools_enabled = True

    def __init__(self, state: dict) -> None:
        self.responses_state = state

    def set_status(self, busy, label):
        return None

    def log_message(self, msg):
        return None

    def sanitize_messages_for_tools(self, messages):
        return messages

    def compress_history_with_llm(self, client, depname, messages, keep_last):
        return messages

    def rewrite_current_log_from_messages(self, messages):
        return None

    def build_tools_system_prompt(self, tool_specs):
        return "tools"


def _answer(text: str) -> list[object]:
    return [
        SimpleNamespace(
            type="message", content=[SimpleNamespace(type="output_text", text=text)]
        )
    ]


def _tool_call() -> list[object]:
    return [
        SimpleNamespace(
            type="function_call",
            id="fc_1",
            call_id="call_1",
            name="get_current_time",
            arguments="{}",
        )
    ]


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"video bytes")
    return path


def _entry(path) -> dict:
    return {
        "type": "file",
        "mime": "video/mp4",
        "name": path.name,
        "saved_path": str(path),
    }


def test_the_default_round_loop_uploads_the_video(monkeypatch, video):
    # No UAGENT_PROVIDER_REGISTRY setting: the registry would take this round,
    # and it cannot upload.
    monkeypatch.delenv("UAGENT_PROVIDER_REGISTRY", raising=False)
    monkeypatch.setenv("UAGENT_STREAMING", "0")
    monkeypatch.setenv("UAGENT_RESPONSES", "1")
    state = {"previous_response_id": "resp_old", "provider": "openai", "model": MODEL}
    core = _Core(state)
    core.responses_runtime = ResponsesRuntime(provider="openai", model=MODEL)
    monkeypatch.setattr(core_mod, "responses_state", state)
    files = _Files()
    responses = _Responses(files, [_tool_call(), _answer("a cat"), _answer("again")])
    client = SimpleNamespace(files=files, responses=responses)
    messages = [
        {"role": "user", "content": "Describe it", "attachments": [_entry(video)]}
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

    run()

    # Both rounds of the turn (the tool call and the answer) see the video.
    assert responses.videos == [[b"video bytes"], [b"video bytes"]]
    for call in responses.calls:
        assert {"type": "video_read", "execution": "server"} in call["tools"]
        assert "previous_response_id" not in call
    # Without a stored response, the tool result is replayed as text.
    replayed = responses.calls[1]["input"][-1]["content"][0]["text"]
    assert replayed.startswith("[System: Tool 'get_current_time' returned result]")
    # Nothing stays on the server, and no later turn continues a response
    # whose file is gone.
    assert files.live == {}
    assert "previous_response_id" not in state
    assert core.responses_runtime.state == "Fresh"
    assert "file_id" not in messages[0]["attachments"][0]

    # A later turn without the attachment (the Web UI drops it) replays the
    # local history instead of continuing the video response.
    messages[0].pop("attachments")
    messages.append({"role": "user", "content": "And now?"})
    run()

    assert responses.videos[2] == []
    assert "previous_response_id" not in responses.calls[2]
    assert files.uploads == 2


def test_only_an_openai_responses_video_round_needs_the_upload(video):
    messages = [{"role": "user", "content": "x", "attachments": [_entry(video)]}]
    args = {"provider": "openai", "model": MODEL, "use_responses_api": True}

    assert needs_video_upload(messages, **args)
    assert not needs_video_upload(messages, **{**args, "use_responses_api": False})
    assert not needs_video_upload(messages, **{**args, "provider": "azure"})
    assert not needs_video_upload(messages, **{**args, "model": "gpt-6-luna"})
    assert not needs_video_upload([{"role": "user", "content": "x"}], **args)
    messages[0]["attachments"][0]["native"] = False
    assert not needs_video_upload(messages, **args)


def test_the_attachment_bytes_are_uploaded_when_its_path_is_not_local():
    # AG-UI: ``saved_path`` is relative to the task's sandbox workspace.
    entry = {
        "type": "file",
        "mime": "video/mp4",
        "name": "clip.mp4",
        "saved_path": "attachments/task/01_clip.mp4",
        "data_url": "data:video/mp4;base64," + base64.b64encode(b"video").decode(),
    }
    files = _Files()

    prepared, file_ids = prepare_video_references(
        SimpleNamespace(files=files),
        [{"role": "user", "content": "x", "attachments": [entry]}],
        model=MODEL,
    )

    assert files.live == {"file-1": b"video"}
    assert file_ids == ["file-1"]
    assert prepared[0]["attachments"][0]["file_id"] == "file-1"


@pytest.mark.parametrize("automatic", [True, False])
def test_the_cli_predicts_the_responses_transport(monkeypatch, video, automatic):
    from uagent.cli_impl import main as cli_main

    monkeypatch.setattr(
        attachment_routing, "responses_transport", lambda *_args: automatic
    )
    asked: list[str] = []

    def run_tool(name, _args):
        asked.append(name)
        return '{"user_reply": "y"}'

    message = cli_main._build_cli_user_message(
        f"Describe {video}",
        prov="openai",
        depname=MODEL,
        # UAGENT_RESPONSES is unset: only an explicit setting makes this True.
        use_responses_api=False,
        allow_multimodal=True,
        run_tool=run_tool,
    )

    assert asked == (["human_ask"] if automatic else [])
    assert message.get("attachments") == ([_entry(video)] if automatic else None)


@pytest.mark.parametrize("automatic", [True, False])
def test_the_gui_predicts_the_responses_transport(monkeypatch, video, automatic):
    from tests.test_scheckgui_attachment_logging import _load_worker

    worker = _load_worker(monkeypatch)
    monkeypatch.setattr(
        attachment_routing, "responses_transport", lambda *_args: automatic
    )

    paths = worker._native_video_paths(
        [str(video)], provider="openai", model=MODEL, settings=AttachmentSettings()
    )

    assert paths == ([str(video)] if automatic else [])


@pytest.mark.parametrize(
    ("provider", "model", "kept"),
    [
        ("openai", MODEL, True),
        ("gemini", "gemini-4-hydrogen", True),
        ("azure", MODEL, False),
    ],
)
def test_the_web_ui_keeps_the_video_for_its_turn_only(
    monkeypatch, tmp_path, video, provider, model, kept
):
    from uagent.web_impl import agent_worker
    from uagent.web_impl.rooms import WebRoom

    monkeypatch.setenv("UAGENT_PROVIDER", provider)
    monkeypatch.setattr(agent_worker, "resolve_identity_mode", lambda: "local")
    monkeypatch.setattr(
        agent_worker.web_manager, "execution_profile", "local_trusted", raising=False
    )
    monkeypatch.setattr(
        agent_worker.web_manager, "sandbox_enabled", False, raising=False
    )
    core = SimpleNamespace(
        log_message=lambda message: None,
        auto_pilot_active=False,
        interrupt_lock=threading.Lock(),
        interrupt_requested=False,
        status_busy=False,
        status_label="IDLE",
        _last_round_outcome={},
    )
    monkeypatch.setattr(agent_worker, "core", core)
    monkeypatch.setattr(
        agent_worker.providers, "make_client", lambda _core: (provider, object(), model)
    )
    monkeypatch.setattr(attachment_routing, "_model_supports", lambda *a: True)
    monkeypatch.setattr(attachment_routing, "responses_transport", lambda *a: True)
    seen: list[object] = []

    def fake_run_llm_rounds(_provider, _client, _model, history, *, core, **_kw):
        user = [m for m in history if m.get("role") == "user"][-1]
        seen.append([dict(att) for att in user.get("attachments") or []])
        history.append({"role": "assistant", "content": "done"})

    monkeypatch.setattr(agent_worker.llm_util, "run_llm_rounds", fake_run_llm_rounds)
    room = WebRoom("native-video")
    room.base_dir = str(tmp_path)
    room.history_initialized = True

    agent_worker.run_agent_worker(
        room,
        "Describe it",
        [{"saved_path": str(video), "name": "clip.mp4", "mime": "video/mp4"}],
    )

    # The path is enough for the adapters; the bytes stay out of the history.
    assert seen == [[_entry(video)] if kept else []]
    user = [m for m in room.history if m.get("role") == "user"][-1]
    assert "attachments" not in user
