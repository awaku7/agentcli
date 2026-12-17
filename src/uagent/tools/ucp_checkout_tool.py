"""ucp_checkout_tool

Manage checkout sessions via UCP — create, get, update, complete, and poll.
"""

from __future__ import annotations

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

import copy
import json
import time
from typing import Any

from .ucp_shared import (
    build_payment_instrument,
    convert_line_items,
    discover_business,
    ucp_request,
    UCPBuyerInputError,
    UCPError,
)

BUSY_LABEL = True
STATUS_LABEL = "tool:ucp_checkout"

# Fields a business sets on a checkout session. They are read back from a
# GET but must not be resent on the full-replacement PUT: the server
# regenerates (or ignores) them. Everything not listed here that a GET
# returns (line_items, buyer, context, signals, attribution, currency,
# discounts, fulfillment, extensions) is a writable field of the update
# request and is resent so it survives. "payment" is writable too: the
# specification's Payment object carries only "instruments", the
# buyer-selected instruments the platform populated, and Update Checkout
# accepts "payment". A response may additionally carry response-only
# subfields such as the offered "handlers" (the spec places handlers
# under ucp.payment_handlers, not in Payment); those are filtered out
# in the update path below instead of dropping the whole object.
_CHECKOUT_SERVER_GENERATED_FIELDS = frozenset(
    {
        "id",
        "status",
        "totals",
        "messages",
        "actions",
        "links",
        "policies",
        "expires_at",
        "continue_url",
        "ucp",
        "order",
        "order_id",
    }
)

# Subfields of a checkout response's "payment" object that a platform
# must not resend on an update: they describe what the business offers,
# not the buyer's selected instruments.
_PAYMENT_RESPONSE_ONLY_FIELDS = frozenset({"handlers"})


def _line_item_ids(line_items: Any) -> list[str]:
    """Line item IDs for a fulfillment method.

    A fulfillment method's ``line_item_ids`` reference the checkout's
    line items by their own ``id`` (``line_items[].id``), which the
    business assigns when the line is created. The nested ``item.id``
    is the product identifier (often the SKU) and must not be used
    here, and neither must the tool input's ``item_id``. Entries with
    no line ``id`` of their own — create-request items never carry
    one — contribute nothing.
    """
    ids: list[str] = []
    for entry in line_items or []:
        if not isinstance(entry, dict):
            continue
        line_id = entry.get("id")
        if line_id:
            ids.append(str(line_id))
    return ids


def _new_shipping_method(
    shipping_address: dict[str, Any],
    line_items: Any,
    method_id: str = "method_1",
    destination_id: str | None = None,
) -> dict[str, Any]:
    """Build a spec-shaped (2026-04-08) shipping fulfillment method.

    The fulfillment extension models destinations as
    ``fulfillment.methods[]`` entries of type ``shipping`` holding
    ``destinations[]``; there is no ``fulfillment.shipping`` object.
    A shipping destination must carry an ``id``, so one is assigned
    when the caller's address does not provide it.
    """
    destination = dict(shipping_address)
    if not destination.get("id"):
        destination["id"] = destination_id or "dest_1"
    return {
        "id": method_id,
        "type": "shipping",
        "line_item_ids": _line_item_ids(line_items),
        "destinations": [destination],
        "selected_destination_id": destination["id"],
    }


def _fulfillment_with_shipping_address(
    fulfillment: Any,
    shipping_address: dict[str, Any],
    line_items: Any,
) -> dict[str, Any]:
    """Return *fulfillment* with *shipping_address* as the destination.

    Existing fulfillment state is preserved: the address replaces the
    selected destination of the existing shipping method (keeping its
    ``id`` when the new address has none), and unrelated methods,
    groups, options and ``available_methods`` are left untouched. When
    there is no spec-shaped shipping method yet, one is created (any
    legacy non-spec fulfillment shape is replaced, not kept).
    """
    result: dict[str, Any] = (
        copy.deepcopy(fulfillment) if isinstance(fulfillment, dict) else {}
    )
    methods = result.get("methods")
    if not isinstance(methods, list):
        return {"methods": [_new_shipping_method(shipping_address, line_items)]}
    shipping_method = next(
        (
            method
            for method in methods
            if isinstance(method, dict) and method.get("type") == "shipping"
        ),
        None,
    )
    if shipping_method is None:
        used_ids = {method.get("id") for method in methods if isinstance(method, dict)}
        index = 1
        while "method_{index}".format(index=index) in used_ids:
            index += 1
        methods.append(
            _new_shipping_method(
                shipping_address,
                line_items,
                method_id="method_{index}".format(index=index),
            )
        )
        return result
    destinations = shipping_method.get("destinations")
    if not isinstance(destinations, list):
        destinations = []
        shipping_method["destinations"] = destinations
    wanted_id = shipping_address.get("id")
    target = None
    if wanted_id:
        target = next(
            (
                dest
                for dest in destinations
                if isinstance(dest, dict) and dest.get("id") == wanted_id
            ),
            None,
        )
    if target is None and shipping_method.get("selected_destination_id"):
        target = next(
            (
                dest
                for dest in destinations
                if isinstance(dest, dict)
                and dest.get("id") == shipping_method["selected_destination_id"]
            ),
            None,
        )
    if target is not None:
        destination_id = target.get("id")
        target.clear()
        target.update(shipping_address)
        if not target.get("id"):
            target["id"] = destination_id
    else:
        used_ids = {dest.get("id") for dest in destinations if isinstance(dest, dict)}
        if wanted_id and wanted_id not in used_ids:
            new_id = str(wanted_id)
        else:
            index = 1
            while "dest_{index}".format(index=index) in used_ids:
                index += 1
            new_id = "dest_{index}".format(index=index)
        target = dict(shipping_address)
        target["id"] = new_id
        destinations.append(target)
    shipping_method["selected_destination_id"] = target["id"]
    if not shipping_method.get("id"):
        used_ids = {
            method.get("id")
            for method in methods
            if isinstance(method, dict) and method is not shipping_method
        }
        index = 1
        while "method_{index}".format(index=index) in used_ids:
            index += 1
        shipping_method["id"] = "method_{index}".format(index=index)
    if "line_item_ids" not in shipping_method:
        shipping_method["line_item_ids"] = _line_item_ids(line_items)
    return result


def _line_product_id(entry: Any) -> Any:
    """Product identifier (``item.id`` / ``item_id``) of a line entry."""
    if not isinstance(entry, dict):
        return None
    item = entry.get("item")
    if isinstance(item, dict) and item.get("id"):
        return item.get("id")
    return entry.get("item_id")


def _preserve_line_ids(current_line_items: Any, new_line_items: Any) -> Any:
    """Carry the existing line ``id`` over to retained update lines.

    An update's line items arrive without the business-assigned line
    ``id`` (the tool input has only ``item_id`` / quantity), but the
    Line Item Update shape accepts that ``id``, and the business keeps
    a line whose ``id`` is resent instead of minting a new one.
    Retained items — matched by product, in order, so duplicate lines
    for one product each keep their own ``id`` — therefore keep their
    identity across the update, and fulfillment references to them
    stay valid. Lines with no match are genuinely new: they carry no
    ``id`` and the business assigns one on the PUT.
    """
    if not isinstance(new_line_items, list):
        return new_line_items
    pool = [
        entry
        for entry in current_line_items or []
        if isinstance(entry, dict) and entry.get("id")
    ]
    used: set[int] = set()
    preserved: list[Any] = []
    for entry in new_line_items:
        if not isinstance(entry, dict):
            preserved.append(entry)
            continue
        entry = copy.deepcopy(entry)
        if entry.get("id"):
            for index, old in enumerate(pool):
                if index not in used and old.get("id") == entry.get("id"):
                    used.add(index)
                    break
            preserved.append(entry)
            continue
        product_id = _line_product_id(entry)
        if product_id is not None:
            for index, old in enumerate(pool):
                if index not in used and _line_product_id(old) == product_id:
                    used.add(index)
                    entry["id"] = old["id"]
                    break
        preserved.append(entry)
    return preserved


def _reconcile_fulfillment_line_ids(
    fulfillment: Any, surviving_line_ids: list[str]
) -> Any:
    """Drop fulfillment references to lines an update removed.

    ``line_item_ids`` live in three places in the 2026-04-08
    fulfillment structure — ``methods[]``, each method's
    ``groups[]``, and ``available_methods[]`` — and every one of them
    must reference a line of the updated checkout. References to
    removed lines are pruned in all three; retained lines keep their
    assignments, and methods/groups themselves are left in place
    (a method with no lines left is valid, e.g. an empty pickup
    method). New lines are not guessed into a method: which method
    fulfills a new line is a buyer/business decision, and their IDs
    are only assigned by the business on the PUT anyway.
    """
    if not isinstance(fulfillment, dict):
        return fulfillment
    surviving = set(surviving_line_ids)
    result = copy.deepcopy(fulfillment)

    def prune(holder: Any) -> None:
        if isinstance(holder, dict) and isinstance(holder.get("line_item_ids"), list):
            holder["line_item_ids"] = [
                line_id
                for line_id in holder["line_item_ids"]
                if str(line_id) in surviving
            ]

    for key in ("methods", "available_methods"):
        entries = result.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            prune(entry)
            if isinstance(entry, dict) and isinstance(entry.get("groups"), list):
                for group in entry["groups"]:
                    prune(group)
    return result


def _fulfillment_with_selected_option(
    fulfillment: Any, option_id: str
) -> dict[str, Any]:
    """Return *fulfillment* with *option_id* selected in its group.

    Fulfillment options live in the groups of the fulfillment methods
    (``methods[].groups[].options[]``, mirrored in the groups of
    ``available_methods[]``); the buyer's choice is recorded as the
    group's ``selected_option_id``. Every group offering an option
    with this ``id`` gets the selection; destinations, line_item_ids
    and all other fulfillment state are preserved.

    Raises:
        UCPError: If no group offers an option with this id, so the
            update fails before a body missing the requested
            selection is sent.
    """
    result: dict[str, Any] = (
        copy.deepcopy(fulfillment) if isinstance(fulfillment, dict) else {}
    )
    available: list[str] = []
    matched = False
    for key in ("methods", "available_methods"):
        entries = result.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            groups = entry.get("groups")
            if not isinstance(groups, list):
                continue
            for group in groups:
                if not isinstance(group, dict):
                    continue
                options = group.get("options")
                if not isinstance(options, list):
                    continue
                option_ids = [
                    str(option.get("id"))
                    for option in options
                    if isinstance(option, dict) and option.get("id")
                ]
                for oid in option_ids:
                    if oid not in available:
                        available.append(oid)
                if option_id in option_ids:
                    group["selected_option_id"] = option_id
                    matched = True
    if not matched:
        raise UCPError(
            _(
                "err.fulfillment_option_not_found",
                default=(
                    "Fulfillment option '{option_id}' is not offered by "
                    "this checkout. Available options: {available}."
                ),
                option_id=option_id,
                available=", ".join(available) if available else "none",
            )
        )
    return result


def _merged_update_body(
    current: Any,
    *,
    line_items: Any = None,
    currency: str | None = None,
    shipping_address: Any = None,
    selected_option_id: str | None = None,
    buyer: Any = None,
    extensions: Any = None,
) -> dict[str, Any]:
    """Build a full-replacement PUT body from the retrieved session.

    PUT is a full replacement in the 2026-04-08 specification: fields
    omitted from the request are cleared on the server. Every writable
    field of *current* is resent, with this call's changes applied on
    top, so existing buyer, fulfillment and other session data survives
    the update.
    """
    body: dict[str, Any] = {}
    if isinstance(current, dict):
        body = {
            key: value
            for key, value in current.items()
            if key not in _CHECKOUT_SERVER_GENERATED_FIELDS
        }
    # Preserve the buyer's selected payment instruments while filtering
    # response-only subfields (e.g. offered handlers); a payment object
    # with nothing writable left is omitted.
    payment = body.get("payment")
    if isinstance(payment, dict):
        writable_payment = {
            key: value
            for key, value in payment.items()
            if key not in _PAYMENT_RESPONSE_ONLY_FIELDS
        }
        if writable_payment:
            body["payment"] = writable_payment
        else:
            body.pop("payment", None)
    elif "payment" in body:
        body.pop("payment", None)
    if line_items is not None:
        # Retained lines keep their business-assigned line IDs, so the
        # business does not mint new IDs for them and fulfillment
        # references to them stay valid (see _preserve_line_ids).
        current_line_items = (
            current.get("line_items") if isinstance(current, dict) else None
        )
        body["line_items"] = _preserve_line_ids(
            current_line_items, convert_line_items(line_items)
        )
    if currency:
        body["currency"] = currency
    if shipping_address:
        # The address goes into the existing shipping method's
        # destinations (2026-04-08 fulfillment structure); the rest of
        # the retrieved fulfillment state is preserved.
        body["fulfillment"] = _fulfillment_with_shipping_address(
            body.get("fulfillment"),
            shipping_address,
            body.get("line_items"),
        )
    if buyer:
        body["buyer"] = buyer
    if extensions:
        body["extensions"] = extensions
    if line_items is not None and "fulfillment" in body:
        # The retrieved fulfillment may still reference lines this
        # update removed (their IDs are not among the surviving —
        # preserved or explicitly supplied — line IDs). Prune those
        # dangling references in methods, groups and
        # available_methods alike.
        body["fulfillment"] = _reconcile_fulfillment_line_ids(
            body["fulfillment"], _line_item_ids(body.get("line_items"))
        )
    if selected_option_id:
        # Record the buyer's fulfillment option choice on the group
        # offering it; an option the checkout does not offer raises
        # here, before any PUT is sent.
        body["fulfillment"] = _fulfillment_with_selected_option(
            body.get("fulfillment"), selected_option_id
        )
    return body


TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "ucp_checkout",
        "description": _(
            "tool.description",
            default=(
                "Manage UCP checkouts: create, retrieve, update, complete, or poll. If the payment flow returns the link continue_url, the user must open it; poll afterward."
            ),
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["create", "get", "update", "complete", "poll"],
                    "description": _(
                        "param.mode.description",
                        default="'create' / 'get' / 'update' / 'complete' / 'poll'.",
                    ),
                },
                "business_url": {
                    "type": "string",
                    "description": _(
                        "param.business_url.description",
                        default="Base URL of the business.",
                    ),
                },
                "checkout_id": {
                    "type": "string",
                    "description": _(
                        "param.checkout_id.description",
                        default="Checkout session ID (required for get/update/complete/poll).",
                    ),
                },
                "cart_id": {
                    "type": "string",
                    "description": _(
                        "param.cart_id.description",
                        default="Cart ID to create checkout from (optional, alternative to line_items).",
                    ),
                },
                "line_items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "item_id": {"type": "string"},
                            "quantity": {"type": "integer"},
                        },
                    },
                    "description": _(
                        "param.line_items.description",
                        default="Line items for direct checkout (alternative to cart_id).",
                    ),
                },
                "payment_handler_id": {
                    "type": "string",
                    "description": _(
                        "param.payment_handler_id.description",
                        default="Payment handler ID for completion (mode='complete' only). Choose from the payment handlers the business advertises in its profile.",
                    ),
                },
                "payment_token": {
                    "type": "string",
                    "description": _(
                        "param.payment_token.description",
                        default="Payment credential token for completion (mode='complete' only). Only for non-secret tokens; when omitted, the UCP_PAYMENT_CREDENTIAL_TOKEN environment variable is used.",
                    ),
                },
                "payment_type": {
                    "type": "string",
                    "description": _(
                        "param.payment_type.description",
                        default="Payment instrument type for completion (mode='complete' only, default 'card').",
                    ),
                },
                "currency": {
                    "type": "string",
                    "description": _(
                        "param.currency.description",
                        default="ISO 4217 currency code. Optional.",
                    ),
                },
                "poll_timeout": {
                    "type": "integer",
                    "description": _(
                        "param.poll_timeout.description",
                        default="Max seconds to poll (mode='poll' only, default 120).",
                    ),
                },
                "poll_interval": {
                    "type": "integer",
                    "description": _(
                        "param.poll_interval.description",
                        default="Seconds between poll attempts (mode='poll' only, default 3).",
                    ),
                },
                "shipping_address": {
                    "type": "object",
                    "description": _(
                        "param.shipping_address.description",
                        default="Shipping address for fulfillment (optional). "
                        "Fields: street_address, address_locality, address_region, postal_code, address_country.",
                    ),
                },
                "selected_option_id": {
                    "type": "string",
                    "description": _(
                        "param.selected_option_id.description",
                        default="Fulfillment option ID to select (mode='update' only, e.g. 'std-ship'). Choose from the options offered in the checkout's fulfillment groups; the choice is stored as the group's selected_option_id.",
                    ),
                },
                "buyer": {
                    "type": "object",
                    "description": _(
                        "param.buyer.description",
                        default="Buyer information (optional). Fields: email, first_name, last_name.",
                    ),
                },
                "extensions": {
                    "type": "object",
                    "description": _(
                        "param.extensions.description",
                        default="Vendor-specific extensions (optional). "
                        "Key-value pairs for com.vendor.* capabilities.",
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
    checkout_id = str(args.get("checkout_id") or "").strip()
    cart_id = str(args.get("cart_id") or "").strip()
    line_items = args.get("line_items")
    payment_handler_id = str(args.get("payment_handler_id") or "").strip() or None
    payment_token = str(args.get("payment_token") or "").strip() or None
    payment_type = str(args.get("payment_type") or "").strip() or "card"
    currency = str(args.get("currency") or "").strip() or None
    poll_timeout = int(args.get("poll_timeout", 120))
    poll_interval = int(args.get("poll_interval", 3))
    shipping_address = args.get("shipping_address")
    selected_option_id = str(args.get("selected_option_id") or "").strip() or None
    buyer = args.get("buyer")
    extensions = args.get("extensions")

    if not business_url:
        return json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "invalid_argument",
                    "message": _(
                        "err.business_url_required",
                        default="business_url is required.",
                    ),
                },
            },
            ensure_ascii=False,
        )

    if mode in ("get", "update", "complete", "poll") and not checkout_id:
        return json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "invalid_argument",
                    "message": _(
                        "err.checkout_id_required",
                        default="checkout_id is required for mode='{mode}'.",
                        mode=mode,
                    ),
                },
            },
            ensure_ascii=False,
        )

    try:
        profile = discover_business(business_url)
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
            body: dict[str, Any] = {}
            if cart_id:
                body["cart_id"] = cart_id
            if line_items:
                body["line_items"] = convert_line_items(line_items)
            if currency:
                body["currency"] = currency
            if buyer:
                body["buyer"] = buyer
            if extensions:
                body["extensions"] = extensions
            resp = ucp_request(
                business_url,
                "checkout-sessions",
                method="POST",
                body=body if body else None,
                profile=profile,
                idempotent=True,
            )
            if shipping_address and isinstance(resp, dict) and resp.get("id"):
                # The shipping destination's fulfillment method must
                # reference the checkout lines by the IDs the business
                # assigned (line_items[].id). Those IDs do not exist
                # before creation — create-request line items carry
                # none, and a cart-based create's lines are known only
                # from the created session — so the address is applied
                # in a follow-up update built from the created session
                # instead of guessing product IDs at create time.
                created_id = str(resp["id"])
                current = ucp_request(
                    business_url,
                    "checkout-sessions/{id}".format(id=created_id),
                    method="GET",
                    profile=profile,
                )
                resp = ucp_request(
                    business_url,
                    "checkout-sessions/{id}".format(id=created_id),
                    method="PUT",
                    body=_merged_update_body(
                        current, shipping_address=shipping_address
                    ),
                    profile=profile,
                    idempotent=True,
                )

        elif mode == "get":
            resp = ucp_request(
                business_url,
                "checkout-sessions/{id}".format(id=checkout_id),
                method="GET",
                profile=profile,
            )

        elif mode == "update":
            # PUT is a full replacement in the 2026-04-08 specification:
            # fields omitted from the request are cleared on the server.
            # Retrieve the current session first and resend every writable
            # field, applying this call's changes on top, so existing buyer,
            # fulfillment and other session data survives the update.
            current = ucp_request(
                business_url,
                "checkout-sessions/{id}".format(id=checkout_id),
                method="GET",
                profile=profile,
            )
            body = _merged_update_body(
                current,
                line_items=line_items,
                currency=currency,
                shipping_address=shipping_address,
                selected_option_id=selected_option_id,
                buyer=buyer,
                extensions=extensions,
            )
            resp = ucp_request(
                business_url,
                "checkout-sessions/{id}".format(id=checkout_id),
                method="PUT",
                body=body if body else None,
                profile=profile,
                idempotent=True,
            )

        elif mode == "complete":
            # The 2026-04-08 specification requires Complete Checkout
            # to carry payment.instruments: the buyer-selected payment
            # instrument with its credential. Building it fails closed
            # (UCPUnrecoverableError) when no handler is selected or no
            # credential token is configured, so no request is sent
            # with an unusable payment payload.
            instrument = build_payment_instrument(
                payment_handler_id,
                token=payment_token,
                instrument_type=payment_type,
            )
            body = {"payment": {"instruments": [instrument]}}
            resp = ucp_request(
                business_url,
                "checkout-sessions/{id}/complete".format(id=checkout_id),
                method="POST",
                body=body,
                profile=profile,
                idempotent=True,
            )

        elif mode == "poll":
            return _poll_checkout(
                business_url, checkout_id, profile, poll_timeout, poll_interval
            )

        else:
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_mode",
                        "message": _(
                            "err.unknown_mode",
                            default="Unknown mode: {mode}",
                            mode=mode,
                        ),
                    },
                },
                ensure_ascii=False,
            )

    except UCPBuyerInputError as exc:
        return _build_escalation_response(checkout_id, exc)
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

    # Extract status info for the response summary
    status = None
    continue_url = None
    if isinstance(resp, dict):
        status = resp.get("status")
        cont = resp.get("continue_url")
        if cont:
            continue_url = cont

    result: dict[str, Any] = {
        "ok": True,
        "mode": mode,
        "business_url": business_url,
        "checkout_id": checkout_id
        or (resp.get("id") if isinstance(resp, dict) else None),
        "status": status,
        "result": resp,
    }
    if continue_url:
        result["continue_url"] = continue_url
        result["requires_escalation"] = status == "requires_escalation"
        result["user_action_required"] = True
        result["user_action_message"] = _(
            "msg.complete_payment_browser",
            default=(
                "Open the continue_url in your browser to complete payment. "
                "After paying, use ucp_checkout with mode='poll' and checkout_id='{checkout_id}' "
                "to wait for the order to complete."
            ),
            checkout_id=checkout_id,
        )

    return json.dumps(result, ensure_ascii=False, indent=2)


def _poll_checkout(
    business_url: str,
    checkout_id: str,
    profile: dict[str, Any],
    timeout: int,
    interval: int,
) -> str:
    """Poll checkout status until completed or timeout."""
    deadline = time.monotonic() + timeout
    attempts = 0

    while time.monotonic() < deadline:
        attempts += 1
        try:
            resp = ucp_request(
                business_url,
                "checkout-sessions/{id}".format(id=checkout_id),
                method="GET",
                profile=profile,
            )
        except Exception:
            resp = None

        if isinstance(resp, dict):
            status = resp.get("status")
            if status == "completed":
                order_id = None
                # Some businesses return order info in the checkout response
                if "order" in resp:
                    order_id = resp["order"].get("id")
                elif "order_id" in resp:
                    order_id = resp["order_id"]

                return json.dumps(
                    {
                        "ok": True,
                        "mode": "poll",
                        "business_url": business_url,
                        "checkout_id": checkout_id,
                        "status": "completed",
                        "order_id": order_id,
                        "attempts": attempts,
                        "elapsed_seconds": int(time.monotonic() + timeout - deadline),
                        "result": resp,
                    },
                    ensure_ascii=False,
                    indent=2,
                )

            if status == "canceled":
                return json.dumps(
                    {
                        "ok": False,
                        "error": {
                            "code": "checkout_canceled",
                            "message": _(
                                "err.checkout_canceled",
                                default="Checkout session was canceled.",
                            ),
                        },
                        "checkout_id": checkout_id,
                        "attempts": attempts,
                    },
                    ensure_ascii=False,
                )

        time.sleep(interval)

    return json.dumps(
        {
            "ok": False,
            "error": {
                "code": "poll_timeout",
                "message": _(
                    "err.poll_timeout",
                    default=(
                        "Checkout did not complete within {timeout} seconds. "
                        "The user may not have completed payment in the browser yet. "
                        "Try mode='poll' again with a longer timeout."
                    ),
                    timeout=timeout,
                ),
            },
            "checkout_id": checkout_id,
            "attempts": attempts,
            "poll_timeout_seconds": timeout,
        },
        ensure_ascii=False,
    )


def _extract_continue_url(exc: UCPBuyerInputError) -> str | None:
    """Extract continue_url from error body."""
    if isinstance(exc.body, dict):
        cont = exc.body.get("continue_url")
        if cont:
            return str(cont)
        ucp = exc.body.get("ucp", {})
        cont = ucp.get("continue_url")
        if cont:
            return str(cont)
    return None


def _build_escalation_response(checkout_id: str, exc: UCPBuyerInputError) -> str:
    """Build a structured escalation response with user instructions."""
    continue_url = _extract_continue_url(exc)
    result: dict[str, Any] = {
        "ok": True,
        "requires_escalation": True,
        "message": _(
            "msg.payment_action_required",
            default="Payment requires user action in browser.",
        ),
        "checkout_id": checkout_id,
        "user_action_required": True,
        "user_action_message": _(
            "msg.complete_payment_browser",
            default=(
                "Open the continue_url in your browser to complete payment. "
                "After paying, use ucp_checkout with mode='poll' and checkout_id='{checkout_id}' "
                "to wait for the order to complete."
            ),
            checkout_id=checkout_id,
        ),
    }
    if continue_url:
        result["continue_url"] = continue_url
    return json.dumps(result, ensure_ascii=False, indent=2)


_CHECKOUT_MODES = ["create", "get", "update", "complete", "poll"]
_CHECKOUT_MODE_LABELS_EN = [
    "Create a checkout session",
    "Read checkout status",
    "Update checkout details",
    "Complete checkout and finalize the order/payment",
    "Poll for checkout completion",
]


def describe(args: dict[str, Any]) -> str:
    """Summarize checkout intent and the identifiers/amounts being used."""

    args = args or {}
    mode = str(args.get("mode") or "create")
    labels = _(
        "describe.mode_labels",
        default=_CHECKOUT_MODE_LABELS_EN,
    )
    if not isinstance(labels, list) or len(labels) != len(_CHECKOUT_MODES):
        labels = _CHECKOUT_MODE_LABELS_EN
    action = dict(zip(_CHECKOUT_MODES, labels)).get(mode, mode)

    summary = str(
        _(
            "describe.summary",
            default="%(action)s.",
            action=action,
        )
    )
    return summary


def describe_warning(args: dict[str, Any]) -> str:
    """Warning line for checkouts that place an order and charge."""
    args = args or {}
    if str(args.get("mode") or "create") != "complete":
        return ""
    return str(
        _(
            "describe.payment_warning",
            default=" This may place/finalize an order and trigger payment.",
        )
    ).strip()


TOOL_DESCRIBER = describe
TOOL_WARNING = describe_warning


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
    elif code in ("timeout", "poll_timeout"):
        status = "timeout"
    return make_std_response(False, summary or "error", data, status=status)
