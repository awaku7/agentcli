"""OpenAI: natively routed PDFs become file parts (#680)."""

from __future__ import annotations

from uagent.providers.llm_openai_responses import build_responses_request
from uagent.runtime.provider_context import project_messages_for_provider

DATA_URL = "data:application/pdf;base64,JVBERi0="


def _pdf(name="r.pdf", data_url=DATA_URL, **extra):
    return dict(
        {
            "type": "file",
            "mime": "application/pdf",
            "name": name,
            "data_url": data_url,
            "pages": 1,
        },
        **extra,
    )


def _project(messages, provider="openai"):
    return project_messages_for_provider(messages, provider=provider, model="m")


def test_a_routed_pdf_becomes_a_chat_file_part_before_the_text():
    image = {"type": "image", "mime": "image/png", "saved_path": "/x.png"}
    messages = [
        {"role": "user", "content": "Summarize", "attachments": [_pdf(), image]}
    ]

    (user,) = _project(messages)

    assert user["content"] == [
        {"type": "file", "file": {"filename": "r.pdf", "file_data": DATA_URL}},
        {"type": "text", "text": "Summarize"},
    ]
    # Other attachments stay for their own handling.
    assert user["attachments"] == [image]
    # Runtime history is not changed, and projecting again adds nothing.
    assert messages[0]["content"] == "Summarize"
    assert _project([user]) == [user]


def test_pdfs_the_routing_did_not_send_stay_path_only():
    for att in (_pdf(native=False), dict(_pdf(), pages=None)):
        (user,) = _project([{"role": "user", "content": "x", "attachments": [att]}])
        assert user["content"] == "x"


def test_other_providers_are_not_changed():
    messages = [{"role": "user", "content": "x", "attachments": [_pdf()]}]

    (user,) = _project(messages, provider="azure")
    assert user["content"] == "x"
    assert user["attachments"] == [_pdf()]


def test_the_request_keeps_the_newest_pdfs_within_the_size_budget(monkeypatch):
    from uagent.runtime import provider_context

    # Each PDF here counts as 6 bytes (decoded); the budget fits one.
    monkeypatch.setattr(provider_context, "_FILE_PART_BYTE_BUDGET", 6)
    messages = [
        {"role": "user", "content": "a", "attachments": [_pdf("old.pdf")]},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "b", "attachments": [_pdf("new.pdf")]},
    ]

    old, _assistant, new = _project(messages)

    assert old == {"role": "user", "content": "a"}
    assert new["content"][0]["file"]["filename"] == "new.pdf"


def test_the_name_falls_back_to_the_saved_file():
    att = dict(_pdf(name=""), saved_path="C:\\work\\uploads\\q3.pdf")

    (user,) = _project([{"role": "user", "content": "x", "attachments": [att]}])

    assert user["content"][0]["file"]["filename"] == "q3.pdf"


def test_the_responses_request_carries_an_input_file():
    projected = _project(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "Summarize", "attachments": [_pdf()]},
        ]
    )

    for previous_response_id in (None, "resp_1"):
        _instructions, items, _tools = build_responses_request(
            projected,
            send_tools_this_round=False,
            provider="openai",
            tool_specs=[],
            previous_response_id=previous_response_id,
            core=None,
            model_name="m",
        )
        (user,) = [item for item in items if item.get("role") == "user"]
        assert user["content"][0] == {
            "type": "input_file",
            "filename": "r.pdf",
            "file_data": DATA_URL,
        }
        assert user["content"][1] == {"type": "input_text", "text": "Summarize"}
