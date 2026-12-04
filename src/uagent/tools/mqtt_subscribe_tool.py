from __future__ import annotations

import json
import threading
import time
from datetime import timedelta
from typing import Any
from uuid import uuid4

from .mqtt_shared import connect, create_client, disconnect, subscribe
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:mqtt_subscribe"

_SUBSCRIPTIONS: dict[str, dict[str, Any]] = {}
_SUBS_LOCK = threading.Lock()


TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": False,
    "function": {
        "name": "mqtt_subscribe",
        "description": _(
            "tool.description",
            default=(
                "Subscribe to an MQTT topic. Messages are automatically "
                "forwarded to the LLM via SchedulerStore."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "mqtt subscribe",
                "mqtt_subscribe",
                "mqtt",
                "MQTT",
                "topic",
                "messages",
                "automatically",
            ],
        ),
        "x_search_terms_en": [
            "mqtt subscribe",
            "mqtt_subscribe",
            "mqtt",
            "MQTT",
            "topic",
            "messages",
            "automatically",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "host": {
                    "type": "string",
                    "description": _(
                        "param.host.description", default="MQTT broker hostname or IP."
                    ),
                },
                "port": {
                    "type": "integer",
                    "default": 1883,
                    "description": _(
                        "param.port.description", default="MQTT broker port."
                    ),
                },
                "topic": {
                    "type": "string",
                    "description": _(
                        "param.topic.description",
                        default="MQTT topic to subscribe to (wildcards supported).",
                    ),
                },
                "qos": {
                    "type": "integer",
                    "default": 0,
                    "minimum": 0,
                    "maximum": 2,
                    "description": _(
                        "param.qos.description", default="QoS level (0, 1, 2)."
                    ),
                },
                "label": {
                    "type": "string",
                    "description": _(
                        "param.label.description",
                        default="Human-readable label for this subscription.",
                    ),
                },
                "on_message_prompt": {
                    "type": "string",
                    "description": _(
                        "param.on_message_prompt.description",
                        default="Optional LLM prompt when a message arrives.",
                    ),
                },
                "username": {
                    "type": "string",
                    "description": _(
                        "param.username.description",
                        default="MQTT username (optional).",
                    ),
                },
                "password": {
                    "type": "string",
                    "description": _(
                        "param.password.description",
                        default="MQTT password (optional).",
                    ),
                },
                "use_tls": {
                    "type": "boolean",
                    "default": False,
                    "description": _(
                        "param.use_tls.description",
                        default="Enable TLS/SSL (MQTTS). Default port becomes 8883.",
                    ),
                },
                "insecure": {
                    "type": "boolean",
                    "default": False,
                    "description": _(
                        "param.insecure.description",
                        default="Skip TLS certificate verification (insecure).",
                    ),
                },
            },
            "required": ["host", "topic"],
            "additionalProperties": False,
        },
    },
}


def _format_text(payload: dict[str, Any]) -> str:
    sub = payload.get("subscription") or {}
    if not payload.get("ok"):
        return f"Error: {payload.get('error', 'unknown')}"
    return _(
        "msg.subscribed",
        default="MQTT subscribed: {label} [{topic}] @ {host}",
        label=sub.get("label") or sub.get("topic", "?"),
        topic=sub.get("topic", "?"),
        host=sub.get("host", "?"),
    )


def _run_tool_impl(args: dict[str, Any]) -> str:
    host = str(args.get("host") or "").strip()
    port = int(args.get("port", 1883))
    topic = str(args.get("topic") or "").strip()
    qos = int(args.get("qos", 0))
    label = str(args.get("label") or "").strip()
    on_message_prompt = str(args.get("on_message_prompt") or "").strip()
    username = str(args.get("username") or "").strip()
    password = str(args.get("password") or "").strip()
    use_tls = bool(args.get("use_tls", False))
    insecure = bool(args.get("insecure", False))
    if use_tls and args.get("port") is None:
        port = 8883

    if not host or not topic:
        err = "host and topic are required."
        return make_std_response(False, err)

    sub_id = f"mqtt_{host}_{topic}_{int(time.time())}"

    client = create_client()

    def _on_message(mqtt_topic: str, mqtt_payload: str) -> None:
        """Callback: forward message to SchedulerStore."""
        from ..scheduler import (
            SchedulerStore,
            ScheduleItem,
            format_iso_datetime,
            utc_now,
        )

        lbl = label or mqtt_topic
        prompt = on_message_prompt or f"MQTT message on {mqtt_topic}: {mqtt_payload}"
        item = ScheduleItem(
            id=str(uuid4()),
            type="once",
            at=format_iso_datetime(utc_now() + timedelta(seconds=1)),
            message=f"[MQTT] {lbl}: {mqtt_payload[:200]}",
            llm_prompt=prompt,
            interval_sec=0,
            enabled=True,
        )
        SchedulerStore().add_item(item)

    try:
        connect(
            client,
            host,
            port,
            username=username,
            password=password,
            use_tls=use_tls,
            insecure=insecure,
        )
        subscribe(client, topic, qos=qos, callback=_on_message)

        info = {
            "subscription_id": sub_id,
            "host": host,
            "port": port,
            "topic": topic,
            "qos": qos,
            "label": label or topic,
            "on_message_prompt": on_message_prompt,
            "client": client,
            "status": "active",
        }
        with _SUBS_LOCK:
            _SUBSCRIPTIONS[sub_id] = info

        result = {
            "ok": True,
            "subscription_id": sub_id,
            "subscription": {
                "host": host,
                "topic": topic,
                "qos": qos,
                "label": label or topic,
                "status": "active",
            },
        }
        return json.dumps(result, ensure_ascii=False)

    except Exception as exc:
        disconnect(client)
        err = {"ok": False, "error": str(exc)}
        return json.dumps(err, ensure_ascii=False)


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope.

    _run_tool_impl returns the tool's JSON payload (an "ok" flag, an
    optional error, and result fields). The first line of the text
    rendering becomes the envelope summary; a dict error's code
    invalid_argument maps to the args outcome and timeout to tout.
    """
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # A validation return already in envelope form passes through.
        return raw
    data = {key: value for key, value in payload.items() if key not in ("ok", "error")}
    if payload.get("ok"):
        return make_std_response(True, _format_text(payload).splitlines()[0], data)
    error = payload.get("error")
    message = ""
    code = ""
    if isinstance(error, dict):
        message = str(error.get("message") or "")
        code = str(error.get("code") or "")
    elif error is not None:
        message = str(error)
    if isinstance(error, dict):
        # Keep the detailed error object in the payload; the envelope
        # status carries only the outcome class.
        data["error"] = error
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, message or "error", data, status=status)
