from __future__ import annotations

import asyncio
import json
import threading

from uagent.web_impl import io
from uagent.web_impl.rooms import WebRoom


def test_web_human_ask_broadcast_message_is_plain_question():
    """The dialog renders choices as buttons from the structured list,
    so the broadcast message (and the copy kept for reconnect restore)
    is the plain question; the numbered list must not be duplicated
    above the buttons. It stays only in the chat transcript copy."""
    room = WebRoom("room-choices")
    loop = asyncio.new_event_loop()
    loop_thread = threading.Thread(target=loop.run_forever, daemon=True)
    loop_thread.start()
    room.loop = loop
    room.active_connections.append(object())  # browser present

    payloads: list[dict] = []

    async def fake_broadcast(payload):
        payloads.append(payload)
        if payload.get("type") == "human_ask":
            room.human_ask_result = "yes"
            room.human_ask_sync_event.set()

    room.broadcast = fake_broadcast
    try:
        reply = io.web_human_ask(
            room,
            {"message": "Proceed?", "choices": ["yes", "no"]},
        )
    finally:
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(timeout=5)
        loop.close()

    assert json.loads(reply)["user_reply"] == "yes"
    ask_payloads = [p for p in payloads if p.get("type") == "human_ask"]
    assert ask_payloads, "no human_ask event was broadcast"
    assert ask_payloads[0]["message"] == "Proceed?"
    assert ask_payloads[0]["choices"] == ["yes", "no"]
    # The reconnect restore re-sends human_ask_message with the choices
    # list alongside, so it is the plain question too.
    assert room.human_ask_message == "Proceed?"
    assert room.human_ask_choices == ["yes", "no"]
    # The chat transcript copy keeps the numbered list (no buttons there).
    transcript = [m["content"] for m in room.messages]
    assert any("1. yes" in c and "2. no" in c for c in transcript)
