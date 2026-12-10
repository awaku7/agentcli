from __future__ import annotations

import asyncio
import json
import threading

from uagent.web_impl import io
from uagent.web_impl.rooms import WebRoom


def test_web_human_ask_broadcast_message_includes_choices():
    """The confirmation dialog shows only the event's message, so the
    broadcast message (and the copy kept for reconnect restore) must
    carry the formatted choices, not just the raw question."""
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
    message = ask_payloads[0]["message"]
    assert "Proceed?" in message
    assert "1. yes" in message
    assert "2. no" in message
    # The reconnect restore re-sends human_ask_message, so it must carry
    # the choices too.
    assert "1. yes" in room.human_ask_message
    assert "2. no" in room.human_ask_message
