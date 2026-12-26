"""How each attachment reached the model (issue #680, "Report what happened").

``build_user_message`` marks every message attachment with ``delivery``
(native / inlined / path); the engine records the report into the run
scope, the AG-UI run publishes it as an ``attachment_delivery`` CUSTOM
event, and the server keeps it with the turn's stored attachment
metadata. The live AG-UI round trip is in ``test_a2a_agui_schema.py``.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from uagent.a2a import agui_attachments as att
from uagent.runtime.identity_context import (
    RunScope,
    bind_run_scope,
    record_attachment_delivery,
)

PNG = b"\x89PNG\r\n\x1a\nfake"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _validator():
    import jsonschema

    path = Path(att.__file__).with_name("agui-events.schema.json")
    schema = json.loads(path.read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema)


def test_each_attachment_says_how_it_reached_the_model(monkeypatch) -> None:
    from uagent import attachment_routing
    from uagent.runtime.attachment_settings import AttachmentSettings

    settings = AttachmentSettings(inline_max_chars=10)
    monkeypatch.setattr(
        attachment_routing,
        "route_attachment",
        lambda **kw: (
            attachment_routing.NATIVE
            if kw["media_type"] == "application/pdf"
            else attachment_routing.PATH
        ),
    )
    monkeypatch.setattr(attachment_routing, "pdf_page_count", lambda data: 1)
    items = att.parse_attachments(
        [
            {"name": "a.png", "mediaType": "image/png", "data": _b64(PNG)},
            {"name": "short.txt", "mediaType": "text/plain", "data": _b64(b"hi")},
            {"name": "long.txt", "mediaType": "text/plain", "data": _b64(b"x" * 50)},
            {"name": "d.pdf", "mediaType": "application/pdf", "data": _b64(b"%PDF")},
            {"name": "z.zip", "mediaType": "application/zip", "data": _b64(b"PK")},
        ]
    )

    message = att.build_user_message(
        "look", items, provider="claude", model="m", settings=settings
    )

    assert att.delivery_report(message) == [
        {"index": 0, "name": "a.png", "mediaType": "image/png", "delivery": "path"},
        {
            "index": 1,
            "name": "short.txt",
            "mediaType": "text/plain",
            "delivery": "inlined",
        },
        {
            "index": 2,
            "name": "long.txt",
            "mediaType": "text/plain",
            "delivery": "inlined",
            "inlineTruncated": True,
        },
        {
            "index": 3,
            "name": "d.pdf",
            "mediaType": "application/pdf",
            "delivery": "native",
        },
        {
            "index": 4,
            "name": "z.zip",
            "mediaType": "application/zip",
            "delivery": "path",
        },
    ]


def test_an_image_without_routing_goes_natively() -> None:
    items = att.parse_attachments([{"mediaType": "image/png", "data": _b64(PNG)}])

    (entry,) = att.delivery_report(att.build_user_message("", items))

    assert entry["delivery"] == "native"


def test_a_message_without_attachments_reports_nothing() -> None:
    assert att.delivery_report({"role": "user", "content": "hi"}) == []


def test_public_metadata_carries_the_delivery_but_no_path() -> None:
    meta = [
        {
            "name": "a",
            "mediaType": "text/plain",
            "size": 1,
            "path": "attachments/t/01_a",
            "delivery": "inlined",
        }
    ]

    assert att.public_metadata(meta) == [
        {"name": "a", "mediaType": "text/plain", "size": 1, "delivery": "inlined"}
    ]


def test_the_report_goes_into_the_run_scope_and_its_callback() -> None:
    seen: list = []
    scope = RunScope(on_attachment_delivery=seen.append)
    report = [{"index": 0, "name": "a", "mediaType": "x/y", "delivery": "path"}]

    record_attachment_delivery(report)  # no scope bound: nothing happens
    with bind_run_scope(scope):
        record_attachment_delivery(report)

    assert scope.attachment_delivery == report
    assert seen == [report]


def test_a_failing_callback_does_not_fail_the_turn() -> None:
    def boom(_report):
        raise RuntimeError("x")

    scope = RunScope(on_attachment_delivery=boom)
    with bind_run_scope(scope):
        record_attachment_delivery([{"index": 0, "delivery": "path"}])

    assert scope.attachment_delivery == [{"index": 0, "delivery": "path"}]


def test_the_agui_run_publishes_a_conforming_event() -> None:
    from uagent.a2a.agui import AguiRun

    scope = RunScope()
    run = AguiRun(run_id="r", thread_id="t", task_id="task", run_scope=scope)
    run.emit_run_started()
    with bind_run_scope(scope):
        record_attachment_delivery(
            [
                {
                    "index": 0,
                    "name": "d.pdf",
                    "mediaType": "application/pdf",
                    "delivery": "native",
                },
                {
                    "index": 1,
                    "name": "l.txt",
                    "mediaType": "text/plain",
                    "delivery": "inlined",
                    "inlineTruncated": True,
                },
            ]
        )
    run.emit_run_finished(outcome="success", result="ok")

    events = run.buffer.wait_events(0, timeout=1.0)
    custom = [e for e in events if e.get("type") == "CUSTOM"]
    assert [e["name"] for e in custom] == ["attachment_delivery"]
    value = custom[0]["value"]
    assert value["kind"] == "attachment_delivery"
    assert [a["delivery"] for a in value["attachments"]] == ["native", "inlined"]
    validator = _validator()
    for event in events:
        assert not [e.message for e in validator.iter_errors(event)], event


@pytest.mark.parametrize(
    "bad",
    [
        {"index": 0, "name": "a", "mediaType": "x/y", "delivery": "emailed"},
        {"index": -1, "name": "a", "mediaType": "x/y", "delivery": "path"},
        {"name": "a", "mediaType": "x/y", "delivery": "path"},
    ],
)
def test_the_schema_rejects_malformed_reports(bad) -> None:
    event = {
        "type": "CUSTOM",
        "name": "attachment_delivery",
        "value": {"kind": "attachment_delivery", "attachments": [bad]},
        "timestamp": 1,
        "metadata": {"seq": 1},
    }

    assert list(_validator().iter_errors(event))


@pytest.mark.parametrize(
    "provider,expected",
    [
        # Claude sends at most 100 PDF pages per request, newest first:
        # the earlier 60-page PDF stays path-only.
        ("claude", ["path", "native"]),
        # Gemini's budget (1000 pages) takes both.
        ("gemini", ["native", "native"]),
        # Without a provider the report keeps the per-file routing.
        (None, ["native", "native"]),
    ],
)
def test_pdfs_over_the_request_budget_are_reported_as_path(
    monkeypatch, provider, expected
) -> None:
    from uagent import attachment_routing

    monkeypatch.setattr(
        attachment_routing, "route_attachment", lambda **kw: attachment_routing.NATIVE
    )
    monkeypatch.setattr(attachment_routing, "pdf_page_count", lambda data: 60)
    items = att.parse_attachments(
        [
            {"name": "a.pdf", "mediaType": "application/pdf", "data": _b64(b"%PDF-a")},
            {"name": "b.pdf", "mediaType": "application/pdf", "data": _b64(b"%PDF-b")},
        ]
    )
    message = att.build_user_message("read", items, provider="claude", model="m")

    report = att.delivery_report(message, provider=provider)

    assert [entry["delivery"] for entry in report] == expected


def test_the_budget_lookup_matches_the_adapters(monkeypatch) -> None:
    from uagent.attachment_routing import request_pdf_budget
    from uagent.providers import llm_claude, llm_gemini
    from uagent.runtime import provider_context

    monkeypatch.delenv("UAGENT_ATTACHMENT_NATIVE_MAX_PAGES", raising=False)
    # Page budgets: each adapter's default (attachment_routing.pdf_page_limit).
    assert request_pdf_budget("claude") == (100, llm_claude._REQUEST_PDF_BYTE_BUDGET)
    assert request_pdf_budget("gemini") == (1000, llm_gemini._REQUEST_PDF_BYTE_BUDGET)
    assert request_pdf_budget("openai") == (
        1_000_000,
        provider_context._FILE_PART_BYTE_BUDGET,
    )
    assert request_pdf_budget("vertexai") == (1000, 14 * 1024 * 1024)
    assert request_pdf_budget("bedrock") is None


@pytest.mark.parametrize("responses,expected", [(True, "native"), (False, "path")])
def test_openai_documents_are_reported_by_the_transport(
    monkeypatch, responses, expected
) -> None:
    from uagent import attachment_routing

    docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    monkeypatch.setattr(
        attachment_routing, "route_attachment", lambda **kw: attachment_routing.NATIVE
    )
    monkeypatch.setattr(
        attachment_routing, "responses_transport", lambda prov, model: responses
    )
    items = att.parse_attachments(
        [{"name": "plan.docx", "mediaType": docx, "data": _b64(b"PK\x03\x04")}]
    )
    message = att.build_user_message("read", items, provider="openai", model="m")

    (entry,) = att.delivery_report(message, provider="openai", model="m")

    assert entry["delivery"] == expected
