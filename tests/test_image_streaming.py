from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent.image_stream import read_image_stream
from uagent.tools import img2img_tool
from uagent.tools.context import ToolCallbacks

PARTIAL = b"partial-bytes"
FINAL = b"final-bytes"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _edit_events() -> list[dict]:
    return [
        {"type": "image_edit.partial_image", "b64_json": _b64(PARTIAL)},
        {
            "type": "image_edit.completed",
            "b64_json": _b64(FINAL),
            "usage": {"input_tokens": 7, "output_tokens": 19},
        },
    ]


@pytest.fixture
def edit(monkeypatch, tmp_path):
    from uagent import llmcapa_util

    state = SimpleNamespace(
        calls=[], events=[], usage=[], response=None, provider="openai"
    )

    def images_edit(**kwargs):
        state.calls.append(kwargs)
        return state.response

    client = SimpleNamespace(images=SimpleNamespace(edit=images_edit))
    monkeypatch.setattr(img2img_tool, "_make_client", lambda provider: client)
    monkeypatch.setattr(img2img_tool, "_provider", lambda: state.provider)
    monkeypatch.setattr(img2img_tool, "_get_model", lambda provider: "gpt-image-test")
    monkeypatch.setattr(
        img2img_tool,
        "get_callbacks",
        lambda: ToolCallbacks(image_event=state.events.append),
    )
    monkeypatch.setattr(
        img2img_tool,
        "_record_response_usage",
        lambda response, **kwargs: state.usage.append(
            response.get("usage")
            if isinstance(response, dict)
            else getattr(response, "usage", None)
        ),
    )
    monkeypatch.setattr(
        llmcapa_util,
        "get_capability",
        lambda model_id, provider: SimpleNamespace(image=None),
    )
    monkeypatch.setattr(
        "uagent.runtime.artifact_helpers.register_artifacts",
        lambda paths, **kwargs: [{"count": len(paths)}],
    )

    src = tmp_path / "src.png"
    src.write_bytes(b"source")

    def run(**extra):
        result = img2img_tool.run_tool(
            {
                "img": str(src),
                "prompt": "edit",
                "output_dir": str(tmp_path / "out"),
                "output_format": "webp",
                **extra,
            }
        )
        return json.loads(result)

    state.run = run
    return state


def test_img2img_stream_forwards_parameters_and_separates_partials(edit) -> None:
    edit.response = iter(_edit_events())

    payload = edit.run(stream=True, partial_images=2)

    assert payload["ok"] is True
    assert edit.calls[0]["stream"] is True
    assert edit.calls[0]["partial_images"] == 2
    data = payload["d"]
    assert [Path(p).read_bytes() for p in data["saved_files"]] == [FINAL]
    assert [Path(p).read_bytes() for p in data["partial_files"]] == [PARTIAL]
    assert Path(data["partial_files"][0]).parent.name == "partials"
    assert [a["path"] for a in data["attachments"]] == data["saved_files"]
    assert "warnings" not in data
    assert edit.usage == [{"input_tokens": 7, "output_tokens": 19}]
    assert edit.events == [
        {
            "event": "image_edit.partial_image",
            "index": 1,
            "mime": "image/webp",
            "data_base64": _b64(PARTIAL),
            "is_final": False,
        },
        {
            "event": "image_edit.completed",
            "index": 1,
            "mime": "image/webp",
            "data_base64": _b64(FINAL),
            "is_final": True,
        },
    ]


def test_img2img_stream_with_mask_forwards_parameters(edit, tmp_path) -> None:
    mask = tmp_path / "mask.png"
    mask.write_bytes(b"mask")
    edit.response = iter(_edit_events())

    payload = edit.run(stream=True, mask_path=str(mask))

    assert payload["ok"] is True
    assert edit.calls[0]["stream"] is True
    assert "partial_images" not in edit.calls[0]
    assert "mask" in edit.calls[0]


def test_img2img_stream_without_final_image_fails(edit) -> None:
    edit.response = iter(_edit_events()[:1])

    assert edit.run(stream=True)["ok"] is False


def test_img2img_without_stream_is_unchanged(edit) -> None:
    edit.response = SimpleNamespace(
        data=[SimpleNamespace(b64_json=_b64(FINAL), url=None, revised_prompt=None)],
        usage={"input_tokens": 1, "output_tokens": 2},
    )

    payload = edit.run(partial_images=2)

    assert payload["ok"] is True
    assert "stream" not in edit.calls[0]
    assert "partial_images" not in edit.calls[0]
    assert edit.events == []
    assert "partial_files" not in payload["d"]
    assert "partial_artifacts" not in payload["d"]
    assert "warnings" not in payload["d"]


@pytest.mark.parametrize("provider", ["meta", "gemini", "vertexai"])
@pytest.mark.parametrize("stream", [True, False])
def test_img2img_reports_unsupported_streaming(
    monkeypatch, edit, provider, stream
) -> None:
    edit.provider = provider
    monkeypatch.setattr(
        img2img_tool, "_run_meta_img2img", lambda **kwargs: [_b64(FINAL)]
    )
    monkeypatch.setattr(
        img2img_tool, "_run_gemini_img2img", lambda *args: [_b64(FINAL)]
    )

    payload = edit.run(stream=stream)

    assert payload["ok"] is True
    warnings = payload["d"].get("warnings", [])
    assert len(warnings) == (1 if stream else 0)
    if stream:
        assert provider in warnings[0]
    assert edit.calls == []


def test_read_image_stream_accepts_sdk_events_and_survives_callback_errors() -> None:
    def broken_callback(event) -> None:
        raise RuntimeError("display failed")

    events = [SimpleNamespace(model_dump=lambda e=e: e) for e in _edit_events()]
    events.append({"type": "image_edit.completed", "data": [{"b64_json": _b64(FINAL)}]})

    result = read_image_stream(
        events,
        event_prefix="image_edit",
        mime="image/png",
        image_event=broken_callback,
    )

    assert result["partial_b64_list"] == [_b64(PARTIAL)]
    assert result["b64_list"] == [_b64(FINAL), _b64(FINAL)]
    assert result["usage"] == {"input_tokens": 7, "output_tokens": 19}


def test_generate_image_stream_keeps_its_event_names(monkeypatch) -> None:
    from uagent.providers import util_providers
    from uagent.tools import generate_image_tool

    seen: list[dict] = []
    usage: list[object] = []
    client = SimpleNamespace(
        images=SimpleNamespace(
            generate=lambda **kwargs: iter(
                [
                    {
                        "type": "image_generation.partial_image",
                        "b64_json": _b64(PARTIAL),
                    },
                    {
                        "type": "image_generation.completed",
                        "b64_json": _b64(FINAL),
                        "usage": {"input_tokens": 3, "output_tokens": 4},
                    },
                ]
            )
        )
    )
    monkeypatch.setitem(
        sys.modules,
        "openai",
        SimpleNamespace(
            OpenAI=lambda **kwargs: client, AzureOpenAI=lambda **kwargs: client
        ),
    )
    monkeypatch.setattr(util_providers, "make_httpx_client", lambda **kwargs: object())
    monkeypatch.setattr(
        generate_image_tool, "_img_env", lambda *args, **kwargs: "https://example.com"
    )
    monkeypatch.setattr(
        generate_image_tool,
        "get_callbacks",
        lambda: ToolCallbacks(image_event=seen.append),
    )
    monkeypatch.setattr(generate_image_tool, "record_image_usage", usage.append)

    result = generate_image_tool._run_openai_images(
        "openai", "gpt-image-test", "draw", "1024x1024", 1, stream=True
    )

    assert result["b64_list"] == [_b64(FINAL)]
    assert result["partial_b64_list"] == [_b64(PARTIAL)]
    assert [(e["event"], e["is_final"]) for e in seen] == [
        ("image_generation.partial_image", False),
        ("image_generation.completed", True),
    ]
    assert usage == [{"input_tokens": 3, "output_tokens": 4}]
