from __future__ import annotations

import json
import time
from typing import Any

from .mqtt_shared import connect, create_client, disconnect, publish
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:mqtt_publish"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "mqtt_publish",
        "description": _(
            "tool.description",
            default="Publish a message to an MQTT topic. Connects, publishes, and disconnects.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "mqtt publish",
                "mqtt_publish",
                "mqtt",
                "MQTT",
                "message",
                "topic",
                "connects",
            ],
        ),
        "x_search_terms_en": [
            "mqtt publish",
            "mqtt_publish",
            "mqtt",
            "MQTT",
            "message",
            "topic",
            "connects",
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
                        "param.port.description",
                        default="MQTT broker port (default: 1883).",
                    ),
                },
                "topic": {
                    "type": "string",
                    "description": _(
                        "param.topic.description", default="MQTT topic to publish to."
                    ),
                },
                "payload": {
                    "type": "string",
                    "description": _(
                        "param.payload.description", default="Message payload."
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
                "retain": {
                    "type": "boolean",
                    "default": False,
                    "description": _(
                        "param.retain.description", default="Retain message on broker."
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
            "required": ["host", "topic", "payload"],
            "additionalProperties": False,
        },
    },
}


def _format_text(payload: dict[str, Any]) -> str:
    if not payload.get("ok"):
        return f"Error: {payload.get('error', 'unknown')}"
    return _(
        "msg.sent",
        default="MQTT published: {topic} = {payload} [{qos}]",
        topic=payload.get("topic", "?"),
        payload=payload.get("payload", ""),
        qos=payload.get("qos", 0),
    )


def _run_tool_impl(args: dict[str, Any]) -> str:
    host = str(args.get("host") or "").strip()
    port = int(args.get("port", 1883))
    topic = str(args.get("topic") or "").strip()
    payload = str(args.get("payload") or "").strip()
    qos = int(args.get("qos", 0))
    retain = bool(args.get("retain", False))
    username = str(args.get("username") or "").strip()
    password = str(args.get("password") or "").strip()
    use_tls = bool(args.get("use_tls", False))
    insecure = bool(args.get("insecure", False))
    if use_tls and args.get("port") is None:
        port = 8883

    if not host or not topic or not payload:
        return make_std_response(False, "host, topic, payload are required.")

    start = time.monotonic()
    client = None
    try:
        client = create_client()
        connect(
            client,
            host,
            port,
            username=username,
            password=password,
            use_tls=use_tls,
            insecure=insecure,
        )
        result = publish(client, topic, payload, qos=qos, retain=retain)
        result["elapsed_ms"] = int((time.monotonic() - start) * 1000)
        return json.dumps(result, ensure_ascii=False)
    except Exception as exc:
        err = {
            "ok": False,
            "error": str(exc),
            "elapsed_ms": int((time.monotonic() - start) * 1000),
        }
        return json.dumps(err, ensure_ascii=False)
    finally:
        if client:
            disconnect(client)


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    return str(_("describe.action", default="Publish an MQTT message."))


TOOL_DESCRIBER = describe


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
