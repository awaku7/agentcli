from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from uagent.runtime.session_store import SessionStore
from uagent.tools import pdf_export_html, pdf_export_tool
from uagent.tools.pdf_export_html import render_conversation
from uagent.util_cmd_files import _handle_cmd_logs
from uagent.util_cmd_session import _handle_cmd_sessions
from uagent.util_pdf_export import parse_pdf_options

CONVERSATION = [
    {"role": "system", "content": "SECRET-SYSTEM-PROMPT"},
    {"role": "user", "content": "Summarize <sales>.csv"},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "c1",
                "function": {
                    "name": "read_file",
                    "arguments": '{"path": "sales.csv", "api_key": "sk-abcdef123456"}',
                },
            }
        ],
    },
    {
        "role": "tool",
        "tool_call_id": "c1",
        "content": json.dumps({"ok": True, "msg": "Read 1 file", "d": "x" * 5000}),
    },
    {
        "role": "assistant",
        "content": "| a | b |\n|---|---|\n| 1 | **2** |\n\n"
        "<script>alert(1)</script>\n\n![x](http://192.0.2.1/x.png)",
    },
]


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("UAGENT_LANG", "en")


@pytest.fixture
def rendered(monkeypatch):
    """Capture the HTML instead of starting a browser."""
    pages: list[str] = []

    def fake_generate(html, output_path):
        pages.append(html)
        with open(output_path, "wb") as pdf:
            pdf.write(b"%PDF-1.4")

    monkeypatch.setattr(pdf_export_tool, "_generate_pdf_from_html", fake_generate)
    return pages


def test_readable_layout_formats_answers_and_shortens_tool_traffic() -> None:
    html, count = render_conversation(CONVERSATION)

    assert count == 4
    assert "SECRET-SYSTEM-PROMPT" not in html
    assert '<h1 class="title">Summarize &lt;sales&gt;.csv</h1>' in html
    assert "<table>" in html and "<strong>2</strong>" in html
    assert "Tool: read_file" in html and "path=sales.csv" in html
    assert "sk-abcdef123456" not in html
    assert "Read 1 file" in html and "more characters" in html
    assert "x" * 1000 not in html


@pytest.mark.parametrize("full", [False, True])
def test_logged_markup_never_becomes_active(full) -> None:
    html, _count = render_conversation(CONVERSATION, full=full)

    assert "<script" not in html
    assert "<img" not in html


def test_page_labels_follow_the_language(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_LANG", "ja")

    html, _count = render_conversation(CONVERSATION)

    assert "#1 \u3042\u306a\u305f" in html
    assert "#1 You" not in html


def test_full_layout_keeps_everything_verbatim() -> None:
    html, count = render_conversation(CONVERSATION, full=True)

    assert count == 5
    assert "SECRET-SYSTEM-PROMPT" in html
    assert "x" * 5000 in html
    assert "| 1 | **2** |" in html


def test_full_layout_keeps_long_arguments_but_still_masks_secrets() -> None:
    content = "start" + "y" * 1000 + "end"
    arguments = json.dumps({"content": content, "api_key": "sk-abcdef123456"})
    call = {"id": "c", "function": {"name": "write_file", "arguments": arguments}}
    messages = [{"role": "assistant", "content": "", "tool_calls": [call]}]

    html, _count = render_conversation(messages, full=True)
    assert content in html
    assert "sk-abcdef123456" not in html

    html, _count = render_conversation(messages)
    assert content not in html
    assert "sk-abcdef123456" not in html


def test_answers_stay_readable_without_the_markdown_package(monkeypatch) -> None:
    monkeypatch.setattr(pdf_export_html, "_load_markdown_it", lambda: None)

    html, _count = render_conversation(CONVERSATION)

    assert "| 1 | **2** |" in html
    assert "<script" not in html


def test_message_limit_counts_readable_messages_and_keeps_the_newest() -> None:
    messages = [{"role": "system", "content": "s"}]
    messages += [{"role": "user", "content": f"message-{i}."} for i in range(600)]

    html, count = render_conversation(messages, max_messages=2)
    assert count == 2
    assert "message-598." in html and "message-597." not in html
    assert "Showing the last 2 of 600 messages." in html
    assert "#600 You" in html

    html, count = render_conversation(messages, max_messages=0)
    assert count == 600
    assert "Showing the last" not in html


@pytest.mark.parametrize(
    ("args", "expected"),
    [({}, 500), ({"max_messages": 0}, 600)],
    ids=["default", "all"],
)
def test_tool_message_limit(args, expected, rendered, tmp_path) -> None:
    log = tmp_path / "log.jsonl"
    line = json.dumps({"role": "user", "content": "hi"})
    log.write_text(f"{line}\n" * 600, encoding="utf-8")

    payload = json.loads(pdf_export_tool.run_tool({"log_path": str(log), **args}))

    assert payload["ok"] is True
    assert f"({expected} messages)" in payload["msg"]


@pytest.mark.parametrize("value", [-1, "all", True])
def test_tool_rejects_invalid_message_limit(value) -> None:
    payload = json.loads(
        pdf_export_tool.run_tool({"log_path": "x", "max_messages": value})
    )
    assert payload["ok"] is False
    assert "max_messages" in payload["msg"]


def test_missing_browser_is_reported(monkeypatch, tmp_path) -> None:
    from uagent import _pip_auto

    monkeypatch.setattr(_pip_auto, "install_playwright_with_chromium", lambda: False)
    log = tmp_path / "log.jsonl"
    log.write_text('{"role":"user","content":"hi"}\n', encoding="utf-8")

    payload = json.loads(pdf_export_tool.run_tool({"log_path": str(log)}))

    assert payload["ok"] is False
    assert "playwright install chromium" in payload["msg"]


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        (["id"], (["id"], {})),
        (["id", "a.pdf", "--max", "50"], (["id", "a.pdf"], {"max_messages": 50})),
        (["--max=ALL", "id", "--full"], (["id"], {"max_messages": 0, "full": True})),
        (["id", "--max"], None),
        (["id", "--max", "0"], None),
        (["id", "--max=-5"], None),
        (["id", "--unknown"], None),
    ],
)
def test_parse_pdf_options(parts, expected) -> None:
    assert parse_pdf_options(parts) == expected


def test_sessions_pdf_command(rendered, tmp_path, capsys) -> None:
    db = SessionStore(tmp_path / "sessions.sqlite3")
    try:
        session = db.create_session(project="demo", entry_point="cli")
        for i in range(3):
            db.append_message(session.session_id, "user", f"message-{i}.")
        core = SimpleNamespace(session_store=db, session_id=None)
        output = tmp_path / "out.pdf"

        def run(options: str) -> str:
            command = f"pdf {session.session_id} {options}"
            assert _handle_cmd_sessions(command, core=core, tr=str)
            return capsys.readouterr().out

        text = run(f"{output} --max 2")
        assert "(2 messages)" in text
        assert "data_base64" not in text
        assert output.exists()
        assert "demo" in rendered[-1]
        assert 'class="msg-time">20' in rendered[-1]

        assert "(3 messages)" in run(f"{output} --max all --full")

        pages = len(rendered)
        assert "--max N|all" in run(f"{output} --max nope")
        assert len(rendered) == pages
    finally:
        db.close()


def test_logs_pdf_command(rendered, monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "jsonl")
    log = tmp_path / "scheck_log_1.jsonl"
    log.write_text('{"role":"user","content":"hi"}\n' * 3, encoding="utf-8")
    core = SimpleNamespace(find_log_files=lambda exclude_current: [str(log)])
    output = tmp_path / "out.pdf"

    assert _handle_cmd_logs(f"pdf 0 {output} --max 2", core=core, tr=str)
    assert "(2 messages)" in capsys.readouterr().out

    assert _handle_cmd_logs(f"pdf 0 {output} --max x", core=core, tr=str)
    assert "--max N|all" in capsys.readouterr().out
    assert len(rendered) == 1
