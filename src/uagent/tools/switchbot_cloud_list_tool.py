from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:switchbot_cloud_list"

_API_BASE = "https://api.switch-bot.com/v1.1"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "switchbot_cloud_list",
        "description": _(
            "tool.description",
            default=("List SwitchBot Cloud devices for the configured account."),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "switchbot cloud list",
                "switchbot_cloud_list",
                "switchbot",
                "cloud",
                "devices",
                "configured",
                "account",
            ],
        ),
        "x_search_terms_en": [
            "switchbot cloud list",
            "switchbot_cloud_list",
            "switchbot",
            "cloud",
            "devices",
            "configured",
            "account",
        ],
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _get_credentials() -> tuple[str | None, str | None]:
    token = os.getenv("UAGENT_SWITCHBOT_TOKEN")
    secret = os.getenv("UAGENT_SWITCHBOT_SECRET")
    return token, secret


def _build_auth_headers(token: str, secret: str, body_text: str = "") -> dict[str, str]:
    timestamp = str(int(time.time() * 1000))
    nonce = uuid.uuid4().hex
    payload = f"{token}{timestamp}{nonce}{body_text}"
    sign = base64.b64encode(
        hmac.new(
            secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
        ).digest()
    ).decode("utf-8")
    return {
        "Authorization": token,
        "Content-Type": "application/json; charset=utf-8",
        "t": timestamp,
        "nonce": nonce,
        "sign": sign,
    }


def _request_json(path: str) -> dict[str, Any]:
    token, secret = _get_credentials()
    if not token or not secret:
        return {
            "ok": False,
            "error": {
                "code": "config_missing",
                "message": (
                    "SwitchBot Cloud credentials are missing. Set UAGENT_SWITCHBOT_TOKEN and UAGENT_SWITCHBOT_SECRET."
                ),
            },
        }

    url = f"{_API_BASE}{path}"
    headers = _build_auth_headers(token, secret)
    request = Request(url, headers=headers, method="GET")
    try:
        with urlopen(request, timeout=15) as response:
            raw = response.read().decode("utf-8", errors="replace")
            data = json.loads(raw or "{}")
    except HTTPError as exc:
        body = (
            exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else ""
        )
        try:
            detail = json.loads(body) if body else {}
        except Exception:
            detail = {"message": body or str(exc)}
        return {
            "ok": False,
            "error": {
                "code": f"http_{exc.code}",
                "message": detail.get("message") or str(exc),
                "detail": detail,
            },
        }
    except URLError as exc:
        return {
            "ok": False,
            "error": {
                "code": "network_error",
                "message": str(exc.reason if hasattr(exc, "reason") else exc),
            },
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": {
                "code": "request_failed",
                "message": str(exc),
            },
        }

    if not isinstance(data, dict):
        return {
            "ok": False,
            "error": {
                "code": "invalid_response",
                "message": "SwitchBot Cloud returned an unexpected payload.",
            },
        }
    return {"ok": True, "data": data}


def _device_sections(body: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    sections: list[tuple[str, list[dict[str, Any]]]] = []
    for key in (
        "deviceList",
        "infraredRemoteList",
        "blindTiltList",
        "meterList",
        "curtainList",
    ):
        value = body.get(key)
        if isinstance(value, list):
            cleaned = [item for item in value if isinstance(item, dict)]
            if cleaned:
                sections.append((key, cleaned))
    if sections:
        return sections
    for key, value in body.items():
        if isinstance(value, list):
            cleaned = [item for item in value if isinstance(item, dict)]
            if cleaned:
                sections.append((key, cleaned))
    return sections


def _normalize_device_item(item: dict[str, Any], source: str) -> dict[str, Any]:
    return {
        "dev": item.get("deviceId") or item.get("dev"),
        "devname": item.get("deviceName") or item.get("devname"),
        "device_type": item.get("deviceType") or item.get("device_type") or source,
        "hub_id": item.get("hubDeviceId") or item.get("hub_id"),
        "room_id": item.get("roomId") or item.get("room_id"),
        "model": item.get("model"),
        "firmware": item.get("firmware"),
        "online": item.get("online"),
        "battery": item.get("battery"),
        "last_updated": item.get("lastUpdated") or item.get("last_updated"),
        "source": source,
        "raw": item,
    }


def _format_text(result: dict[str, Any]) -> str:
    if not result.get("ok"):
        error = result.get("error", {})
        return _("msg.error_fmt", default="Error: {msg}").format(
            msg=error.get("message", _("msg.unknown_error", default="unknown error"))
        )

    lines = [
        _("msg.device_count", default="SwitchBot Cloud devices: {count}").format(
            count=result.get("count", 0)
        ),
        _("msg.fetched_at", default="Fetched at: {ts}").format(
            ts=result.get("fetched_at", "")
        ),
    ]
    for item in result.get("items", []):
        lines.append(
            "- {name} [{dtype}] id={did} hub={hub} online={online}".format(
                name=item.get("devname") or "(unknown)",
                dtype=item.get("device_type") or "(unknown)",
                did=item.get("dev") or "(unknown)",
                hub=item.get("hub_id") or "-",
                online=item.get("online"),
            )
        )
    return "\n".join(lines)


def _run_tool_impl(args: dict[str, Any]) -> str:
    response = _request_json("/devices")
    if not response.get("ok"):
        payload = response
        return json.dumps(payload, ensure_ascii=False)

    data = response["data"]
    body = data.get("body") if isinstance(data.get("body"), dict) else {}
    sections = _device_sections(body)
    items: list[dict[str, Any]] = []
    for source, devices in sections:
        for item in devices:
            items.append(_normalize_device_item(item, source))

    result = {
        "ok": True,
        "count": len(items),
        "items": items,
        "account": {
            "source": "env:UAGENT_SWITCHBOT_TOKEN/UAGENT_SWITCHBOT_SECRET",
            "authenticated": True,
        },
        "fetched_at": _now_iso(),
        "raw": {
            "statusCode": data.get("statusCode"),
            "message": data.get("message"),
        },
    }
    return json.dumps(result, ensure_ascii=False)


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
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    if isinstance(error, dict):
        # Keep the structured error (code, detail) in the payload; only
        # its message is promoted to the envelope summary.
        data = {**data, "error": error}
    return make_std_response(False, message or "error", data, status=status)
