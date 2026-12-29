"""The bytes of an uploaded file are not sent back over the chat socket."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_message_names_the_upload_instead_of_repeating_it() -> None:
    source = (ROOT / "frontend/src/lib/stores.svelte.js").read_text("utf-8")
    send = source.split("export function sendUserInput(", 1)[1]
    wire = send.split("ws.send(", 1)[1].split("}));", 1)[0]

    assert "attachments: safeAttachments.map(withoutUploadedBytes)" in wire
