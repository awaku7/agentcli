"""ucp_cart_tool

Create, retrieve, and update shopping carts via UCP.
"""

from __future__ import annotations

from .i18n_helper import make_tool_translator, safe_display_url

_ = make_tool_translator(__file__)

import json
from typing import Any
from .response_util import make_std_response

from .ucp_shared import (
    convert_line_items,
    discover_business,
    preserve_line_ids,
    resolve_business_profile,
    ucp_request,
    UCPError,
)

BUSY_LABEL = True
STATUS_LABEL = "tool:ucp_cart"

# Fields a business sets on a cart. Read back from a GET but not resent
# on the full-replacement PUT; the server regenerates them. The cart
# schemas mark them "ucp_request": "omit" in both supported versions;
# "links" is already omit in 2026-04-08 and "policies" joins it in
# 2026-08-25. The remaining GET fields (line_items, context, signals,
# attribution, buyer, currency, discounts) are writable
# CartUpdateRequest fields and are resent so they survive the
# replacement. "id" is handled separately in the update path: the
# 2026-04-08 CartUpdateRequest requires it in the body, while
# 2026-08-25 marks it omit.
_CART_SERVER_GENERATED_FIELDS = frozenset(
    {
        "totals",
        "messages",
        "actions",
        "ucp",
        "status",
        "continue_url",
        "expires_at",
        "policies",
        "links",
    }
)

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "ucp_cart",
        "description": _(
            "tool.description",
            default=(
                "Create, retrieve, or update a shopping cart via UCP. "
                "Use mode='create' to create a new cart, mode='get' to retrieve, "
                "or mode='update' to modify line items."
            ),
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["create", "get", "update"],
                    "description": _(
                        "param.mode.description",
                        default="'create' to create cart, 'get' to retrieve, 'update' to modify.",
                    ),
                },
                "business_url": {
                    "type": "string",
                    "description": _(
                        "param.business_url.description",
                        default="Base URL of the business.",
                    ),
                },
                "cart_id": {
                    "type": "string",
                    "description": _(
                        "param.cart_id.description",
                        default="Cart ID (required for mode='get' and mode='update').",
                    ),
                },
                "line_items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "item_id": {"type": "string"},
                            "quantity": {"type": "integer"},
                            "variant_id": {"type": "string"},
                        },
                    },
                    "description": _(
                        "param.line_items.description",
                        default="Line items for the cart. "
                        "Each item has item_id (str) and quantity (int). "
                        "Required for mode='create' and mode='update'.",
                    ),
                },
                "currency": {
                    "type": "string",
                    "description": _(
                        "param.currency.description",
                        default="ISO 4217 currency code (e.g. 'USD', 'JPY'). Optional.",
                    ),
                },
            },
            "required": ["mode", "business_url"],
            "additionalProperties": False,
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    mode = str(args.get("mode") or "create").strip()
    business_url = str(args.get("business_url") or "").strip()
    cart_id = str(args.get("cart_id") or "").strip()
    line_items = args.get("line_items")
    currency = str(args.get("currency") or "").strip() or None

    if not business_url:
        return json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "invalid_argument",
                    "message": "business_url is required.",
                },
            },
            ensure_ascii=False,
        )

    if mode in ("get", "update") and not cart_id:
        return json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "invalid_argument",
                    "message": "cart_id is required for mode='{mode}'.".format(
                        mode=mode
                    ),
                },
            },
            ensure_ascii=False,
        )

    if mode in ("create", "update") and not line_items:
        return json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "invalid_argument",
                    "message": "line_items is required for mode='{mode}'.".format(
                        mode=mode
                    ),
                },
            },
            ensure_ascii=False,
        )

    try:
        root_profile = discover_business(business_url)
        # Requests go to the version-selected profile's endpoint, and
        # the update body shape depends on the selected version.
        profile, version = resolve_business_profile(business_url, root_profile)
    except Exception as exc:
        return json.dumps(
            {
                "ok": False,
                "error": {"code": "discovery_failed", "message": str(exc)},
            },
            ensure_ascii=False,
        )

    try:
        if mode == "create":
            body = {"line_items": convert_line_items(line_items)}
            if currency:
                body["currency"] = currency
            resp = ucp_request(
                business_url,
                "carts",
                method="POST",
                body=body,
                profile=profile,
                idempotent=True,
            )

        elif mode == "get":
            resp = ucp_request(
                business_url,
                "carts/{id}".format(id=cart_id),
                method="GET",
                profile=profile,
            )

        elif mode == "update":
            # PUT is a full replacement, like checkout: fields omitted
            # from the request are cleared on the server. Retrieve the
            # current cart first and resend its writable fields so data
            # this call does not mention (e.g. currency) survives.
            # The cart id in the body is version-dependent: the
            # 2026-04-08 CartUpdateRequest requires it in the body as
            # well as in the path, while 2026-08-25 marks it omit, so
            # it is sent only when negotiating 2026-04-08.
            current = ucp_request(
                business_url,
                "carts/{id}".format(id=cart_id),
                method="GET",
                profile=profile,
            )
            body: dict[str, Any] = {}
            if isinstance(current, dict):
                for key, value in current.items():
                    if key != "id" and key not in _CART_SERVER_GENERATED_FIELDS:
                        body[key] = value
            if version == "2026-04-08":
                body["id"] = cart_id
            # Without its ID, the business makes a new line of a retained one.
            body["line_items"] = preserve_line_ids(
                body.get("line_items"), convert_line_items(line_items)
            )
            if currency:
                body["currency"] = currency
            resp = ucp_request(
                business_url,
                "carts/{id}".format(id=cart_id),
                method="PUT",
                body=body,
                profile=profile,
                idempotent=True,
            )
        else:
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_mode",
                        "message": "Unknown mode: {mode}".format(mode=mode),
                    },
                },
                ensure_ascii=False,
            )

    except UCPError as exc:
        return json.dumps(
            {
                "ok": False,
                "error": {"code": "ucp_error", "message": str(exc)},
            },
            ensure_ascii=False,
        )
    except Exception as exc:
        return json.dumps(
            {
                "ok": False,
                "error": {"code": "request_failed", "message": str(exc)},
            },
            ensure_ascii=False,
        )

    return json.dumps(
        {
            "ok": True,
            "mode": mode,
            "business_url": business_url,
            "cart_id": cart_id or (resp.get("id") if isinstance(resp, dict) else None),
            "result": resp,
        },
        ensure_ascii=False,
        indent=2,
    )


_CART_MODE_LABELS_EN = [
    "Create a cart",
    "Retrieve a cart",
    "Update cart items",
]
_CART_MODES = ["create", "get", "update"]


def describe(args: dict[str, Any]) -> str:
    """Summarize the cart operation and the requested item IDs and quantities."""

    args = args or {}
    mode = str(args.get("mode") or "create")
    labels = _("describe.mode_labels", default=_CART_MODE_LABELS_EN)
    if not isinstance(labels, list) or len(labels) != len(_CART_MODES):
        labels = _CART_MODE_LABELS_EN
    action = dict(zip(_CART_MODES, labels)).get(mode, mode)
    item_texts = []
    line_items = args.get("line_items")
    if isinstance(line_items, list):
        for item in line_items[:4]:
            if not isinstance(item, dict):
                continue
            item_texts.append(
                str(
                    _(
                        "describe.line_item",
                        default="%(item_id)s x %(quantity)s%(variant)s",
                        item_id=str(item.get("item_id") or "<unknown item>"),
                        quantity=item.get("quantity", "?"),
                        variant=(
                            str(
                                _(
                                    "describe.variant",
                                    default=" (variant: %(variant_id)s)",
                                    variant_id=item["variant_id"],
                                )
                            )
                            if item.get("variant_id")
                            else ""
                        ),
                    )
                )
            )
    if isinstance(line_items, list) and len(line_items) > 4:
        item_texts.append("...")
    items = "; ".join(item_texts) or str(
        _("describe.no_items", default="no line items specified")
    )
    cart_id = str(args.get("cart_id") or "")
    currency = str(args.get("currency") or "")
    return str(
        _(
            "describe.summary",
            default="%(action)s.",
            action=action,
            business_url=safe_display_url(args.get("business_url"))
            or "<unknown business>",
            cart_id=cart_id or "<new or unspecified>",
            items=items,
            currency=currency or "<default>",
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
