"""Preflight network dependencies and privilege state without running scans."""

from __future__ import annotations

import importlib.util
import json
import os
import platform
from shutil import which
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


def _python_is_admin() -> bool:
    if os.name == "nt":
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


def _executable_status(name: str) -> dict[str, Any]:
    path = which(name)
    return {"status": "available" if path else "missing", "path": path}


def _npcap_status() -> dict[str, Any]:
    if os.name != "nt":
        return {"status": "not_applicable", "path": None}
    windir = os.environ.get("WINDIR", r"C:\Windows")
    candidates = [
        os.path.join(windir, "System32", "Npcap", "wpcap.dll"),
        os.path.join(windir, "System32", "wpcap.dll"),
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return {"status": "available", "path": candidate}
    return {"status": "missing", "path": None}


def _run_tool_impl(args: dict[str, Any]) -> str:
    del args
    packages = {}
    for package in ("scapy", "psutil", "httpx", "dnspython", "pyroute2"):
        import_name = "dns" if package == "dnspython" else package
        packages[package] = {
            "status": (
                "available" if importlib.util.find_spec(import_name) else "missing"
            ),
            "import_name": import_name,
        }
    executables = {
        name: _executable_status(name)
        for name in ("nmap", "tshark", "wireshark", "zeek", "suricata")
    }
    elevated = _python_is_admin()
    return json.dumps(
        {
            "ok": True,
            "platform": platform.system().lower(),
            "python": platform.python_version(),
            "packages": packages,
            "executables": executables,
            "drivers": {"npcap": _npcap_status()},
            "privilege": {
                "elevated": elevated,
                "raw_packet_possible": elevated,
                "uac_available": os.name == "nt" and not elevated,
            },
        },
        ensure_ascii=False,
    )


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "network_capabilities",
        "description": _(
            "tool.description",
            default="Check network tool dependencies, external commands, and privilege state.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "network capabilities",
                "preflight",
                "nmap installed",
                "tshark installed",
                "privilege check",
            ],
        ),
        "x_search_terms_en": [
            "network capabilities",
            "preflight",
            "nmap installed",
            "tshark installed",
            "privilege check",
        ],
        "parameters": {"type": "object", "properties": {}},
    },
}


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope."""
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # Already an envelope (an early validation return).
        return raw
    message = payload.get("message")
    data = {
        key: value
        for key, value in payload.items()
        if key not in ("ok", "error")
        and not (key == "message" and isinstance(message, str))
    }
    if payload.get("ok", True):
        summary = message if isinstance(message, str) and message else "ok"
        return make_std_response(True, summary, data)
    error = payload.get("error")
    code = ""
    if isinstance(error, dict):
        summary = str(error.get("message") or "")
        code = str(error.get("code") or "")
        data["error"] = error
    elif error is not None:
        summary = message if isinstance(message, str) and message else str(error)
    else:
        summary = message if isinstance(message, str) else ""
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, summary or "error", data, status=status)
