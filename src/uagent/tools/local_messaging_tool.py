from __future__ import annotations

import json
from typing import Any

from ..runtime.local_messaging import (
    MESSAGE_KIND_REPLY,
    MESSAGE_KIND_REQUEST,
    MESSAGE_KIND_STATUS,
    MESSAGE_KIND_STATUS_REQUEST,
    answer_status_request,
    external_message_text,
    local_endpoint_is_active,
)
from .arg_util import get_str
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


def _json_ok(**values: Any) -> str:
    return json.dumps({"ok": True, **values}, ensure_ascii=False)


def _json_error(code: str, message: str, **values: Any) -> str:
    return json.dumps(
        {"ok": False, "error": {"code": code, "message": message}, **values},
        ensure_ascii=False,
    )


def _store_for_active_endpoint() -> tuple[Any | None, Any | None, str]:
    """Resolve the host's participating endpoint and its mailbox."""
    callbacks = get_callbacks()
    runtime_ref = callbacks.local_messaging_runtime_ref
    runtime = runtime_ref() if callable(runtime_ref) else None
    endpoint_id = str(getattr(runtime, "endpoint_id", "") or "")
    store = getattr(runtime, "store", None)
    if not endpoint_id or store is None or not local_endpoint_is_active(endpoint_id):
        return None, None, endpoint_id
    if store.active_endpoint(endpoint_id) is None:
        return None, None, endpoint_id
    return runtime, store, endpoint_id


TOOL_SPEC: dict[str, Any] = {
    "load_order": 9000,
    # Keep peer messaging discoverable through the internal catalog without
    # adding it to every round's initial tool surface.
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": False,
    "function": {
        "name": "local_messaging",
        "description": _(
            "tool.description",
            default=(
                "List participating local UAG peers and their published status, "
                "optionally publishing this endpoint's short current task purpose "
                "(max 500 characters), or send a message to a peer. With "
                "action='send', mode='status' (default) only asks for the peer's "
                "published status; mode='request' delivers the message to the "
                "peer as a new input, fenced as untrusted data, and the peer "
                "runs it as a new turn. The current endpoint must be "
                "participating. A2A tasks may explicitly retrieve status replies."
            ),
        )
        + " "
        + _(
            "tool.status_sharing_description",
            default=(
                "For work-status sharing, action='list' also publishes this endpoint's "
                "current workdir and optional purpose as metadata; no human_ask is used."
            ),
        )
        + " "
        + _(
            "tool.reply_description",
            default=(
                "The answer to a mode='request' message arrives by itself as a new "
                "turn, also when the peer fails or exits. Do not poll for it; "
                "finish the current turn."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "local UAG peers",
                "local agent messaging",
                "send message to another UAG",
                "send a work request to another UAG",
                "list local agents",
            ],
        ),
        "x_search_terms_en": [
            "local UAG peers",
            "local agent messaging",
            "send message to another UAG",
            "send a work request to another UAG",
            "list local agents",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "send", "inbox"],
                    "description": _(
                        "param.action.description",
                        default=(
                            "Action: %(action_list)s participating peers, %(action_send)s "
                            "a message to a peer (see mode), or (A2A only) %(action_inbox)s "
                            "to explicitly retrieve status replies."
                        ),
                        action_list="list",
                        action_send="send",
                        action_inbox="inbox",
                    ),
                },
                "purpose": {
                    "type": "string",
                    "maxLength": 500,
                    "description": _(
                        "param.purpose.description",
                        default=(
                            "Optional brief summary of the current task to publish to "
                            "same-scope local UAG peers when action='list'. Do not include "
                            "the full prompt or unrelated/private details."
                        ),
                    ),
                },
                "recipient": {
                    "type": "string",
                    "description": _(
                        "param.recipient.description",
                        default=(
                            "Recipient endpoint_id from the peer list; required for "
                            "%(action_send)s."
                        ),
                        action_send="send",
                    ),
                },
                "message": {
                    "type": "string",
                    "description": _(
                        "param.message.description",
                        default=(
                            "Text sent to the selected peer. With mode='status' it is "
                            "only an inquiry: the peer replies with its published "
                            "status and the text is not added to its conversation. "
                            "With mode='request' the text is delivered to the peer "
                            "as a new input, fenced as untrusted data, and run as "
                            "a new turn."
                        ),
                    ),
                },
                "mode": {
                    "type": "string",
                    "enum": ["status", "request"],
                    "description": _(
                        "param.mode.description",
                        default=(
                            "Send mode for action='send': 'status' (default) asks "
                            "the peer for its published status; 'request' delivers "
                            "the message to the peer as a work request that runs "
                            "as a new turn on the peer."
                        ),
                    ),
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    callbacks = get_callbacks()
    if callbacks.set_status:
        callbacks.set_status(True, "tool:local_messaging")
    try:
        runtime, store, endpoint_id = _store_for_active_endpoint()
        if store is None:
            return _json_error(
                "LOCAL_MESSAGING_DISABLED",
                _(
                    "err.disabled",
                    default=(
                        "This endpoint is not participating. Check the "
                        "UAGENT_LOCAL_MESSAGING setting and restart the process."
                    ),
                ),
            )
        try:
            action = get_str(args, "action", "").strip().lower()
            if action == "list":
                publish_status = getattr(runtime, "publish_status", None)
                if callable(publish_status):
                    own_status = (
                        publish_status(get_str(args, "purpose", ""))
                        if "purpose" in args
                        else publish_status()
                    )
                else:
                    own_status = {
                        "workdir": str(getattr(runtime, "workdir", "") or ""),
                        "purpose": str(getattr(runtime, "purpose", "") or ""),
                    }
                peers = runtime.list_peers()
                return _json_ok(
                    work_status=own_status,
                    peers=[
                        {
                            "endpoint_id": str(peer["endpoint_id"]),
                            "entrypoint": str(peer["entrypoint"]),
                            # False only when the endpoint explicitly
                            # published that it never receives work
                            # requests (e.g. the A2A endpoint); records
                            # without the value count as accepting.
                            "accepts_requests": peer.get("accepts_requests") != 0,
                            "pid": int(peer["pid"]),
                            "started_at": float(peer["create_time"]),
                            "workdir": external_message_text(
                                str(peer["endpoint_id"]),
                                str(peer.get("workdir") or ""),
                            ),
                            "purpose": external_message_text(
                                str(peer["endpoint_id"]),
                                str(peer.get("purpose") or ""),
                            ),
                        }
                        for peer in peers
                    ],
                )
            if action == "send":
                recipient = get_str(args, "recipient", "").strip()
                if not recipient:
                    return _json_error(
                        "MISSING_RECIPIENT",
                        _(
                            "err.missing_recipient",
                            default="Select a peer endpoint_id from the list.",
                        ),
                    )
                mode = get_str(args, "mode", "").strip().lower() or "status"
                if mode not in ("status", "request"):
                    return _json_error(
                        "INVALID_MODE",
                        _(
                            "err.invalid_mode",
                            default="Mode must be 'status' or 'request'.",
                        ),
                    )
                if mode == "request":
                    request_text = get_str(args, "message", "").strip()
                    if not request_text:
                        return _json_error(
                            "MISSING_MESSAGE",
                            _(
                                "err.missing_message",
                                default=(
                                    "A message is required when mode is 'request'."
                                ),
                            ),
                        )
                    message_id = store.send_message(
                        endpoint_id,
                        recipient,
                        request_text,
                        message_kind=MESSAGE_KIND_REQUEST,
                        reply_expected=True,
                    )
                    return _json_ok(
                        status="request_sent",
                        message_id=message_id,
                        recipient=recipient,
                    )
                message = (
                    get_str(args, "message", "").strip()
                    or "Please share your current task status."
                )
                message_id = store.send_message(
                    endpoint_id,
                    recipient,
                    message,
                    message_kind=MESSAGE_KIND_STATUS_REQUEST,
                )
                return _json_ok(
                    status="status_request_pending",
                    message_id=message_id,
                    recipient=recipient,
                )
            if action == "inbox":
                if str(getattr(runtime, "entrypoint", "")) != "a2a":
                    return _json_error(
                        "INBOX_UNAVAILABLE",
                        _(
                            "err.inbox_unavailable",
                            default=(
                                "Inbox retrieval is available only to explicitly enabled A2A tasks."
                            ),
                        ),
                    )
                from ..runtime.identity_context import get_current_turn_context

                turn = get_current_turn_context()
                if turn is None or str(getattr(turn, "entry_point", "")) != "a2a":
                    return _json_error(
                        "A2A_TASK_REQUIRED",
                        _(
                            "err.a2a_task_required",
                            default=(
                                "Inbox retrieval requires an authenticated A2A task context."
                            ),
                        ),
                    )
                # A genuine work request is not consumed here: the A2A
                # host has no conversation delivery path, so work requests
                # are excluded from the claim itself and stay pending in
                # the mailbox instead of being swallowed or answered with
                # a status they never asked for. Excluding them before the
                # claim limit also keeps queued requests from blocking
                # status replies behind them.
                messages = store.claim_messages(
                    endpoint_id, exclude_message_kinds={MESSAGE_KIND_REQUEST}
                )
                items = []
                for message in messages:
                    message_id = str(message.get("message_id") or "")
                    if not message_id:
                        continue
                    message_kind = str(
                        message.get("message_kind") or MESSAGE_KIND_REQUEST
                    )
                    if message_kind == MESSAGE_KIND_REQUEST:
                        continue
                    if message_kind not in (MESSAGE_KIND_STATUS, MESSAGE_KIND_REPLY):
                        current_status = getattr(runtime, "current_status", None)
                        status_text = (
                            str(current_status() or "")
                            if callable(current_status)
                            else str(getattr(runtime, "purpose", "") or "")
                        )
                        answer_status_request(
                            store,
                            endpoint_id,
                            status_text,
                            message,
                        )
                        continue
                    if not store.decide_message(endpoint_id, message_id, accepted=True):
                        continue
                    sender = str(message.get("sender_endpoint_id") or "")
                    item = {
                        "message_id": message_id,
                        "sender_endpoint_id": sender,
                        "created_at": float(message.get("created_at") or 0),
                        "status": external_message_text(
                            sender, str(message.get("body") or "")
                        ),
                    }
                    if message_kind == MESSAGE_KIND_REPLY:
                        item["in_reply_to"] = str(message.get("in_reply_to") or "")
                        item["outcome"] = str(message.get("outcome") or "")
                    items.append(item)
                return _json_ok(messages=items)
            return _json_error(
                "INVALID_ACTION",
                _(
                    "err.invalid_action",
                    default=(
                        "Action must be %(action_list)s, %(action_send)s, or "
                        "%(action_inbox)s (A2A only)."
                    ),
                    action_list="list",
                    action_send="send",
                    action_inbox="inbox",
                ),
            )
        finally:
            store.close()
    except ValueError as exc:
        return _json_error("INVALID_REQUEST", str(exc))
    except Exception as exc:
        return _json_error(
            "LOCAL_MESSAGING_FAILED",
            _("err.failed", default="Local message operation failed."),
            exception=type(exc).__name__,
        )
    finally:
        if callbacks.set_status:
            callbacks.set_status(False, "tool:local_messaging")


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    return str(_("describe.action", default="Use the local UAG messaging endpoint."))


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
