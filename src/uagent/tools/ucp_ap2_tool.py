"""ucp_ap2_tool

AP2 (Agent Payments Protocol) — autonomous payment management.

Enables the agent to create, list, and execute AP2 payment mandates.
The executed tokens are UAG-proprietary: they are not sent to
ucp_checkout completion (the UCP 2026-04-08 spec's AP2 checkout
mandate is not supported yet).

Mandates are persisted to ~/.uag/ucp_mandates.json.
"""

from __future__ import annotations

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

import json
import time
from pathlib import Path
from typing import Any

from .ucp_shared import (
    ap2_create_payment_mandate,
    ap2_execute_token,
    ap2_verify_payment_token,
)

BUSY_LABEL = True
STATUS_LABEL = "tool:ucp_ap2"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "ucp_ap2",
        "description": _(
            "tool.description",
            default=(
                "Manage payment mandates and tokens for AP2: create/list mandates, execute payments, or verify tokens. Creation requires user approval; execution returns a UAG-proprietary signed token that ucp_checkout does NOT accept — checkout completion uses payment_handler_id/payment_token instead."
            ),
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["mandate_create", "mandate_list", "execute", "verify"],
                    "description": _(
                        "param.mode.description",
                        default="Operation mode.",
                    ),
                },
                "business_url": {
                    "type": "string",
                    "description": _(
                        "param.business_url.description",
                        default="Base URL of the business (required for mandate_create and execute).",
                    ),
                },
                "merchant_name": {
                    "type": "string",
                    "description": _(
                        "param.merchant_name.description",
                        default="Merchant name for the mandate (mode='mandate_create').",
                    ),
                },
                "max_amount": {
                    "type": "integer",
                    "description": _(
                        "param.max_amount.description",
                        default="Maximum payment amount in minor units (cents). "
                        "e.g. 50000 = $500.00 (mode='mandate_create').",
                    ),
                },
                "currency": {
                    "type": "string",
                    "description": _(
                        "param.currency.description",
                        default="ISO 4217 currency code (default 'USD').",
                    ),
                },
                "mandate_id": {
                    "type": "string",
                    "description": _(
                        "param.mandate_id.description",
                        default="Mandate ID from a previous mandate_create (for execute).",
                    ),
                },
                "checkout_id": {
                    "type": "string",
                    "description": _(
                        "param.checkout_id.description",
                        default="Checkout session ID to execute payment for (mode='execute').",
                    ),
                },
                "amount": {
                    "type": "integer",
                    "description": _(
                        "param.amount.description",
                        default="Payment amount in minor units (mode='execute').",
                    ),
                },
                "ap2_token": {
                    "type": "string",
                    "description": _(
                        "param.ap2_token.description",
                        default="Signed AP2 token JWT to verify (mode='verify').",
                    ),
                },
            },
            "required": ["mode"],
            "additionalProperties": False,
        },
    },
}


# ---------------------------------------------------------------------------
# File persistence (plain JSON)
# ---------------------------------------------------------------------------

_MANDATES_PATH: Path | None = None


def _get_mandates_path() -> Path:
    """Get the full path to the mandates file (~/.uag/ucp_mandates.json)."""
    global _MANDATES_PATH
    if _MANDATES_PATH is not None:
        return _MANDATES_PATH
    from uagent.utils.paths import get_state_dir

    _MANDATES_PATH = get_state_dir() / "ucp_mandates.json"
    return _MANDATES_PATH


def _load_mandates() -> dict[str, dict[str, Any]]:
    """Load mandates from ~/.uag/ucp_mandates.json."""
    path = _get_mandates_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_mandates(mandates: dict[str, dict[str, Any]]) -> None:
    """Save mandates to ~/.uag/ucp_mandates.json (atomic write)."""
    path = _get_mandates_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(mandates, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def _delete_expired_mandates(
    mandates: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Remove expired mandates."""
    now = time.time()
    return {k: v for k, v in mandates.items() if v.get("expires_at", now) > now}


# ---------------------------------------------------------------------------
# Tool entry point
# ---------------------------------------------------------------------------


def _run_tool_impl(args: dict[str, Any]) -> str:
    mode = str(args.get("mode") or "mandate_list").strip()
    business_url = str(args.get("business_url") or "").strip()
    merchant_name = str(args.get("merchant_name") or "").strip()
    max_amount = args.get("max_amount")
    currency = str(args.get("currency") or "USD").strip()
    mandate_id = str(args.get("mandate_id") or "").strip()
    checkout_id = str(args.get("checkout_id") or "").strip()
    amount = args.get("amount")
    ap2_token = str(args.get("ap2_token") or "").strip()

    # Load mandates from file, purge expired
    mandates = _load_mandates()
    cleaned = _delete_expired_mandates(mandates)
    if len(cleaned) != len(mandates):
        _save_mandates(cleaned)
        mandates = cleaned

    if mode == "mandate_list":
        result_list = []
        for mid, m in mandates.items():
            result_list.append(
                {
                    "id": mid,
                    "status": m.get("status"),
                    "merchant": m.get("merchant", {}).get("name"),
                    "max_amount": m.get("max_amount"),
                    "currency": m.get("currency"),
                    "created_at": m.get("created_at"),
                    "expires_at": m.get("expires_at"),
                }
            )
        return json.dumps(
            {
                "ok": True,
                "mode": mode,
                "mandates": result_list,
            },
            ensure_ascii=False,
            indent=2,
        )

    if mode == "mandate_create":
        if not merchant_name:
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_argument",
                        "message": "merchant_name is required for mandate_create.",
                    },
                },
                ensure_ascii=False,
            )
        if max_amount is None:
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_argument",
                        "message": "max_amount is required for mandate_create.",
                    },
                },
                ensure_ascii=False,
            )

        mandate = ap2_create_payment_mandate(
            merchant_name=merchant_name,
            merchant_url=business_url or "https://unknown.merchant",
            max_amount=int(max_amount),
            currency=currency,
        )
        mandate["created_at"] = int(time.time())
        mandates[mandate["id"]] = mandate
        _save_mandates(mandates)

        result = {
            "ok": True,
            "mode": mode,
            "mandate": {
                "id": mandate["id"],
                "status": mandate["status"],
                "type": mandate["type"],
                "vct": mandate["vct"],
                "merchant": mandate["merchant"],
                "max_amount": mandate["max_amount"],
                "currency": mandate["currency"],
                "expires_at": mandate["expires_at"],
                "signed_jwt": mandate["signed_jwt"],
            },
            "user_action_required": True,
            "authorization_url": f"{business_url.rstrip('/')}/ap2/authorize/{mandate['id']}",
            "user_action_message": (
                "Open the authorization_url in your browser to approve "
                "the payment mandate. After approval, ucp_ap2 mode='execute' "
                "can issue a UAG-proprietary token from this mandate; that "
                "token is not accepted by ucp_checkout completion."
            ),
        }
        return json.dumps(result, ensure_ascii=False, indent=2)

    if mode == "execute":
        if not mandate_id or not checkout_id or amount is None:
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_argument",
                        "message": "mandate_id, checkout_id, and amount are required for execute.",
                    },
                },
                ensure_ascii=False,
            )

        mandate = mandates.get(mandate_id)
        if not mandate:
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "mandate_not_found",
                        "message": f"Mandate {mandate_id} not found.",
                    },
                },
                ensure_ascii=False,
            )

        if mandate.get("status") != "active":
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "mandate_not_active",
                        "message": f"Mandate {mandate_id} status is '{mandate.get('status')}', expected 'active'.",
                    },
                },
                ensure_ascii=False,
            )

        signed_jwt = mandate.get("signed_jwt", "")
        if not signed_jwt:
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "mandate_no_jwt",
                        "message": "Mandate has no signed JWT.",
                    },
                },
                ensure_ascii=False,
            )

        token_result = ap2_execute_token(
            mandate_signed_jwt=signed_jwt,
            checkout_id=checkout_id,
            amount=int(amount),
            currency=currency,
            merchant_url=business_url,
        )

        if token_result.get("status") == "error":
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "token_execution_failed",
                        "message": token_result.get("message"),
                    },
                },
                ensure_ascii=False,
            )

        result = {
            "ok": True,
            "mode": mode,
            "mandate_id": mandate_id,
            "checkout_id": checkout_id,
            "amount": amount,
            "currency": currency,
            "token": {
                "token_id": token_result.get("token_id"),
                "signed_token": token_result.get("signed_token"),
                "status": token_result.get("status"),
                "expires_at": token_result.get("expires_at"),
            },
            "usage_tip": (
                "This signed_token is a UAG-proprietary mandate token and is "
                "NOT accepted by ucp_checkout mode='complete' (there is no "
                "ap2_token argument). Complete a checkout with "
                "payment_handler_id and payment_token / "
                "UCP_PAYMENT_CREDENTIAL_TOKEN instead."
            ),
        }
        return json.dumps(result, ensure_ascii=False, indent=2)

    if mode == "verify":
        if not ap2_token:
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_argument",
                        "message": "ap2_token is required for verify.",
                    },
                },
                ensure_ascii=False,
            )

        payload = ap2_verify_payment_token(ap2_token)
        if not payload:
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_token",
                        "message": "AP2 token verification failed.",
                    },
                },
                ensure_ascii=False,
            )

        return json.dumps(
            {
                "ok": True,
                "mode": mode,
                "payload": {
                    "vct": payload.get("vct"),
                    "token_id": payload.get("token_id"),
                    "checkout_id": payload.get("checkout_id"),
                    "mandate_id": payload.get("mandate_id"),
                    "amount": payload.get("amount"),
                    "currency": payload.get("currency"),
                    "iat": payload.get("iat"),
                    "exp": payload.get("exp"),
                },
            },
            ensure_ascii=False,
            indent=2,
        )

    return json.dumps(
        {
            "ok": False,
            "error": {"code": "invalid_mode", "message": f"Unknown mode: {mode}"},
        },
        ensure_ascii=False,
    )


_AP2_MODES = ["mandate_create", "mandate_list", "execute", "verify"]
_AP2_MODE_LABELS_EN = [
    "Create a spending mandate (user approval required)",
    "List active spending mandates",
    "Generate a payment token for a checkout",
    "Verify a payment token",
]


def describe(args: dict[str, Any]) -> str:
    """Summarize AP2 authorization intent without exposing signed tokens."""

    args = args or {}
    mode = str(args.get("mode") or "")
    labels = _("describe.mode_labels", default=_AP2_MODE_LABELS_EN)
    if not isinstance(labels, list) or len(labels) != len(_AP2_MODES):
        labels = _AP2_MODE_LABELS_EN
    action = dict(zip(_AP2_MODES, labels)).get(
        mode, mode or "Manage payment authorization"
    )

    return str(
        _(
            "describe.summary",
            default="%(action)s.",
            action=action,
        )
    )


TOOL_DESCRIBER = describe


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
