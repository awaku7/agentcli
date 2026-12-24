"""The CLI asks before sending a document named in the input to the LLM."""

from __future__ import annotations

import json

import pytest

from uagent import attachment_routing
from uagent.cli_impl import main as cli_main
from uagent.util_image import extract_file_paths


def _pdf_entry(path):
    return {
        "type": "file",
        "mime": "application/pdf",
        "name": path.name,
        "saved_path": str(path),
        "pages": 1,
        "data_url": "data:application/pdf;base64,JVBERg==",
    }


@pytest.fixture
def pdf(tmp_path, monkeypatch):
    path = tmp_path / "report.pdf"
    path.write_bytes(b"%PDF-1.4\n%%EOF\n")
    seen = {}

    def native(paths, **kwargs):
        seen.update(paths=list(paths), **kwargs)
        return [_pdf_entry(path)] if str(path) in paths else []

    monkeypatch.setattr(attachment_routing, "native_file_attachments", native)
    return path, seen


def _ask(answer, asked):
    def run_tool(name, args):
        asked.append((name, args["message"]))
        return json.dumps({"user_reply": answer})

    return run_tool


def _build(text, run_tool):
    return cli_main._build_cli_user_message(
        text,
        prov="claude",
        depname="claude-test",
        use_responses_api=False,
        allow_multimodal=False,
        run_tool=run_tool,
    )


def test_yes_sends_the_document_natively(pdf):
    path, seen = pdf
    asked: list = []

    message = _build(f"summarize {path}", _ask("y", asked))

    assert [name for name, _ in asked] == ["human_ask"]
    assert str(path) in asked[0][1]
    assert message["content"] == f"summarize {path}"
    assert message["attachments"] == [_pdf_entry(path)]
    # The transport is predicted (an Office file counts on OpenAI only
    # when the round uses the Responses API).
    assert seen["use_responses_api"] is None
    assert seen["provider"] == "claude"


def test_no_sends_only_the_path_for_the_tools(pdf):
    path, _seen = pdf

    message = _build(f"summarize {path}", _ask("n", []))

    assert message == {"role": "user", "content": f"summarize {path}"}


@pytest.mark.parametrize(
    ("provider", "model"),
    [("gemini", "gemini-4-hydrogen"), ("openai", "gpt-6.3-astra")],
)
def test_yes_sends_a_video_as_a_native_attachment(
    tmp_path, monkeypatch, provider, model
):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    entry = {
        "type": "file",
        "mime": "video/mp4",
        "name": video.name,
        "saved_path": str(video),
    }
    calls = []

    def native(paths, **kwargs):
        calls.append((list(paths), kwargs))
        return [entry] if str(video) in paths else []

    monkeypatch.setattr(attachment_routing, "native_file_attachments", native)
    asked: list = []
    message = cli_main._build_cli_user_message(
        f"Summarize {video}",
        prov=provider,
        depname=model,
        use_responses_api=True,
        allow_multimodal=True,
        run_tool=_ask("y", asked),
    )

    assert [name for name, _ in asked] == ["human_ask"]
    assert str(video) in asked[0][1]
    assert message["content"] == f"Summarize {video}"
    assert message["attachments"] == [entry]
    assert calls[0][1]["provider"] == provider
    assert calls[0][1]["model"] == model


def test_nothing_is_asked_when_no_file_goes_natively(tmp_path, monkeypatch):
    other = tmp_path / "notes.zip"
    other.write_bytes(b"PK")
    monkeypatch.setattr(
        attachment_routing, "native_file_attachments", lambda paths, **kw: []
    )
    asked: list = []

    message = _build(f"look at {other}", _ask("y", asked))

    assert asked == []
    assert message == {"role": "user", "content": f"look at {other}"}


def test_a_failed_confirmation_sends_only_the_text(pdf):
    path, _seen = pdf

    def broken(name, args):
        raise RuntimeError("no terminal")

    message = _build(f"summarize {path}", broken)

    assert message == {"role": "user", "content": f"summarize {path}"}


def test_extract_file_paths_reads_quoted_and_bare_paths(tmp_path):
    spaced = tmp_path / "my report.pdf"
    spaced.write_bytes(b"x")
    plain = tmp_path / "data.xlsx"
    plain.write_bytes(b"x")

    text = f'compare "{spaced}" with {plain}, then {plain}. and missing.pdf'

    assert extract_file_paths(text) == [str(spaced), str(plain)]
    assert extract_file_paths("") == []


def test_extract_video_paths_reads_quoted_paths_with_spaces(tmp_path):
    from uagent.util_image import extract_video_paths

    video = tmp_path / "my clip.mp4"
    video.write_bytes(b"video")

    assert extract_video_paths(f'Please inspect "{video}"') == [str(video)]


def test_apostrophes_in_words_are_not_quotes(tmp_path):
    # "don't ... what's" used to read as one quoted span hiding the path.
    path = tmp_path / "report.pdf"
    path.write_bytes(b"x")

    text = f"I don't understand {path}, can you explain what's in it?"

    assert extract_file_paths(text) == [str(path)]


def test_paths_in_brackets_and_single_quotes(tmp_path):
    spaced = tmp_path / "my report.pdf"
    spaced.write_bytes(b"x")
    plain = tmp_path / "data.pdf"
    plain.write_bytes(b"x")

    assert extract_file_paths(f"see '{spaced}' ({plain})") == [str(spaced), str(plain)]
