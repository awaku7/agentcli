"""UCP MCP binding transport.

Executes UCP shopping operations against businesses that advertise
the MCP transport instead of (or in addition to) REST. Each UCP
operation maps to one MCP tool; the request metadata (the platform
profile URL, and the idempotency key for mutations) travels in the
call arguments' ``meta`` object, and the operation payload is wrapped
in the capability's container object (``catalog`` / ``cart`` /
``checkout``), with resource identifiers as top-level arguments:
the identifier pattern the MCP binding specifies.

The client is a minimal synchronous streamable-HTTP JSON-RPC client.
The shared MCP client wrapper (``tools/mcp/client.py``) is async-only
and cannot inject per-call UCP metadata, so it does not fit the
synchronous UCP tools; this module speaks just enough MCP (initialize
handshake, tools/call, JSON or SSE responses) over the same urllib
stack as the REST path and raises the same typed UCP errors.
"""

from __future__ import annotations

import http.client
import json
import time
import uuid
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .i18n_helper import make_tool_translator
from .ucp_shared import (
    UCPBuyerInputError,
    UCPError,
    UCPRecoverableError,
    UCPUnrecoverableError,
    _format_messages,
    _raise_for_error,
    require_agent_profile_url,
)

_ = make_tool_translator(__file__)

# MCP protocol version offered in the initialize handshake. Businesses
# running the UCP MCP binding accept the standard MCP handshake; the
# version mirrors what mainstream UCP MCP servers advertise.
_MCP_PROTOCOL_VERSION = "2025-03-26"
# From MCP 2025-06-18 on, the streamable-HTTP transport requires the
# client to send the negotiated version in the MCP-Protocol-Version
# header of every subsequent request. Negotiated versions are ISO
# dates, so the threshold compares correctly as a string.
_MCP_PROTOCOL_HEADER_MIN_VERSION = "2025-06-18"
_MCP_CLIENT_INFO = {"name": "uag-ucp", "version": "0.6.0"}


# ---------------------------------------------------------------------------
# Operation mapping (REST method + path -> MCP tool + arguments)
# ---------------------------------------------------------------------------


def _payload_without_id(body: Any) -> Any:
    """Strip the resource id from a request payload.

    The MCP binding separates identification from payload data: the
    id is a top-level argument and the wrapped resource object MUST
    NOT repeat it (the REST update bodies carry it in 2026-04-08).
    """
    if isinstance(body, dict):
        return {key: value for key, value in body.items() if key != "id"}
    return body


def map_mcp_operation(
    method: str,
    path: str,
    body: Any = None,
) -> tuple[str, dict[str, Any]] | None:
    """Map a UCP REST operation to its MCP tool call.

    Args:
        method: HTTP method of the REST operation.
        path: API path the REST operation would use (ids substituted).
        body: REST request body, if any.

    Returns:
        ``(tool_name, arguments)`` without the ``meta`` entry, or
        None when the operation has no MCP binding mapping.
    """
    # Strip only the outer slashes: an id may contain "//" itself
    # (gid://shopify/...), whose empty segment must survive the join
    # below that rebuilds the id.
    stripped = path.strip("/")
    parts = stripped.split("/") if stripped else []
    method = method.upper()
    payload = body if isinstance(body, dict) else {}

    if parts == ["catalog", "search"] and method == "POST":
        return "search_catalog", {"catalog": payload}
    if parts == ["catalog", "lookup"] and method == "POST":
        return "lookup_catalog", {"catalog": payload}
    if parts == ["carts"] and method == "POST":
        return "create_cart", {"cart": payload}
    if parts == ["checkout-sessions"] and method == "POST":
        return "create_checkout", {"checkout": payload}
    # Resource ids may themselves contain slashes (Shopify's
    # gid://shopify/... identifiers do), so everything between the
    # collection segment and an optional trailing action segment is
    # the id. Only POST claims a trailing "complete" segment as the
    # complete action: a checkout id may itself end in such a
    # segment, and its GET/PUT must reach the resource mapping below.
    if (
        len(parts) >= 3
        and parts[0] == "checkout-sessions"
        and parts[-1] == "complete"
        and method == "POST"
    ):
        return "complete_checkout", {
            "id": "/".join(parts[1:-1]),
            "checkout": _payload_without_id(body) or {},
        }
    if len(parts) >= 2 and parts[0] == "carts":
        resource_id = "/".join(parts[1:])
        if method == "GET":
            return "get_cart", {"id": resource_id}
        if method == "PUT":
            return "update_cart", {
                "id": resource_id,
                "cart": _payload_without_id(body) or {},
            }
    if len(parts) >= 2 and parts[0] == "checkout-sessions":
        resource_id = "/".join(parts[1:])
        if method == "GET":
            return "get_checkout", {"id": resource_id}
        if method == "PUT":
            return "update_checkout", {
                "id": resource_id,
                "checkout": _payload_without_id(body) or {},
            }
    if len(parts) >= 2 and parts[0] == "orders" and method == "GET":
        return "get_order", {"id": "/".join(parts[1:])}
    return None


def build_mcp_meta(idempotent: bool = False) -> dict[str, Any]:
    """Build the request metadata every MCP binding call must carry.

    The ``ucp-agent.profile`` entry identifies the platform profile
    for version checks and capability negotiation; mutations also
    carry the idempotency key, the MCP counterpart of the REST
    ``Idempotency-Key`` header.

    Raises:
        UCPUnrecoverableError: If ``UCP_AGENT_PROFILE_URL`` is not
            set (via require_agent_profile_url), so no call is sent
            advertising an unresolvable profile.
    """
    meta: dict[str, Any] = {"ucp-agent": {"profile": require_agent_profile_url()}}
    if idempotent:
        meta["idempotency-key"] = str(uuid.uuid4())
    return meta


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


def _messages_of(payload: Any) -> list[dict[str, Any]]:
    """Extract UCP messages from an error payload, if it carries any."""
    if not isinstance(payload, dict):
        return []
    msgs = payload.get("messages")
    if isinstance(msgs, list):
        return [m for m in msgs if isinstance(m, dict)]
    ucp = payload.get("ucp")
    if isinstance(ucp, dict):
        msgs = ucp.get("messages")
        if isinstance(msgs, list):
            return [m for m in msgs if isinstance(m, dict)]
    return []


def _raise_for_messages(messages: list[dict[str, Any]], body: Any) -> None:
    """Raise the typed UCP error a message list's severity implies.

    Mirrors the severity mapping the REST path applies to error
    responses (see ucp_shared._raise_for_error).
    """
    severities = {m.get("severity") for m in messages if m.get("severity")}
    if "unrecoverable" in severities:
        raise UCPUnrecoverableError(_format_messages(messages), body=body)
    if "requires_buyer_input" in severities or "requires_buyer_review" in severities:
        raise UCPBuyerInputError(_format_messages(messages), body=body)
    if "recoverable" in severities:
        raise UCPRecoverableError(_format_messages(messages), body=body)
    raise UCPError(_format_messages(messages), body=body)


def _raise_for_error_envelope(payload: Any) -> None:
    """Raise for a UCP error envelope carried in a successful result.

    The MCP binding returns business errors as a normal result whose
    payload is an error response instead of the requested resource:
    ``ucp.status`` is the shape discriminator, and ``"error"`` means
    the payload carries error information (its ``messages``), not the
    resource. This happens without any MCP ``isError`` flag — e.g. the
    order binding's documented not-found / not-authorized responses —
    so it must be checked before the payload is treated as a success.
    Ordinary responses are untouched: a ``"success"`` (or absent)
    status keeps its payload even when it carries warning or
    informational messages, as checkout responses legitimately do.
    """
    if not isinstance(payload, dict):
        return
    candidates: list[Any] = [payload]
    candidates.extend(value for value in payload.values() if isinstance(value, dict))
    for candidate in candidates:
        ucp = candidate.get("ucp")
        if not isinstance(ucp, dict) or ucp.get("status") != "error":
            continue
        messages = _messages_of(candidate)
        if messages:
            _raise_for_messages(messages, candidate)
        raise UCPError(
            _(
                "ucp.mcp_ucp_error_response",
                default="MCP tool call returned a UCP error response",
            ),
            body=candidate,
        )


def _raise_rpc_error(error: Any) -> None:
    """Raise a typed UCP error for a JSON-RPC error object."""
    if isinstance(error, dict):
        data = error.get("data")
        messages = _messages_of(data)
        if messages:
            _raise_for_messages(messages, data)
        code = error.get("code")
        message = error.get("message") or "unknown error"
        raise UCPError(
            _("ucp.mcp_rpc_error", default=f"MCP error {code}: {message}"),
            body=error,
        )
    raise UCPError(
        _("ucp.mcp_rpc_error", default=f"MCP error: {error}"),
        body=error,
    )


# ---------------------------------------------------------------------------
# Minimal streamable-HTTP MCP client
# ---------------------------------------------------------------------------


def _decode_sse_event(event_data: list[str]) -> dict[str, Any] | None:
    """Decode one SSE event's ``data:`` lines as a JSON-RPC message."""
    if not event_data:
        return None
    chunk = "\n".join(event_data)
    if not chunk.strip():
        return None
    try:
        parsed = json.loads(chunk)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_rpc_message(raw: bytes, request_id: int) -> dict[str, Any] | None:
    """Parse one JSON-RPC message out of a response body.

    Streamable HTTP answers either a single JSON document or an SSE
    stream of ``data:`` events; in a stream, the message answering
    this request is the one whose id matches.
    """
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return None
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    fallback: dict[str, Any] | None = None
    # SSE events are separated by a blank line, and one event may
    # carry its JSON payload split across several ``data:`` lines.
    # The lines of an event must be joined (with newlines, per the
    # SSE spec) and decoded as a whole; parsing each line on its own
    # discards a valid message whose JSON spans lines.
    event_data: list[str] = []

    def _flush_event() -> dict[str, Any] | None:
        parsed = _decode_sse_event(event_data)
        event_data.clear()
        return parsed

    for line in text.splitlines():
        if not line:
            parsed = _flush_event()
            if parsed is None:
                continue
            if parsed.get("id") == request_id:
                return parsed
            if "result" in parsed or "error" in parsed:
                fallback = parsed
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data = line[len("data:") :]
            if data.startswith(" "):
                data = data[1:]
            event_data.append(data)
    parsed = _flush_event()
    if parsed is not None:
        if parsed.get("id") == request_id:
            return parsed
        if "result" in parsed or "error" in parsed:
            fallback = parsed
    return fallback


def _read_sse_message(
    resp: Any, request_id: int, timeout: int
) -> dict[str, Any] | None:
    """Read SSE events incrementally until the matching reply arrives.

    The MCP transport spec recommends, but does not require, closing
    the stream after the response, so waiting for EOF (``resp.read()``)
    can block until the socket timeout — or indefinitely behind
    heartbeats — even though the answer already arrived. Consume
    complete events one at a time and close the response as soon as
    the message answering this request is found.
    """
    fallback: dict[str, Any] | None = None
    event_data: list[str] = []
    deadline = time.monotonic() + timeout
    while True:
        if time.monotonic() > deadline:
            raise TimeoutError(
                _(
                    "ucp.mcp_sse_timeout",
                    default="timed out waiting for the MCP SSE response",
                )
            )
        raw_line = resp.readline()
        if not raw_line:
            break
        line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
        if line:
            if line.startswith(":"):
                continue
            if line.startswith("data:"):
                data = line[len("data:") :]
                if data.startswith(" "):
                    data = data[1:]
                event_data.append(data)
            continue
        parsed = _decode_sse_event(event_data)
        event_data.clear()
        if parsed is None:
            continue
        if parsed.get("id") == request_id:
            try:
                resp.close()
            except Exception:
                pass
            return parsed
        if "result" in parsed or "error" in parsed:
            fallback = parsed
    parsed = _decode_sse_event(event_data)
    if parsed is not None:
        if parsed.get("id") == request_id:
            return parsed
        if "result" in parsed or "error" in parsed:
            fallback = parsed
    return fallback


class _McpSession:
    """One short-lived MCP session: handshake plus tool calls.

    A fresh session is opened per UCP operation (initialize, the
    initialized notification, then the call), which stateless UCP
    MCP servers accept and stateful ones scope to the call.
    """

    def __init__(
        self,
        endpoint: str,
        headers: dict[str, str] | None = None,
        timeout: int = 15,
    ) -> None:
        self.endpoint = endpoint
        self.headers = dict(headers or {})
        self.timeout = timeout
        self.session_id: str | None = None
        self.protocol_version: str | None = None
        self._next_id = 0

    def _post(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        headers = {
            "User-Agent": "uag-ucp/0.6.0",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        headers.update(self.headers)
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if (
            self.protocol_version
            and self.protocol_version >= _MCP_PROTOCOL_HEADER_MIN_VERSION
        ):
            # The negotiated version wins over any caller-supplied
            # header: servers enforcing the transport spec compare it
            # against the handshake they answered.
            headers["MCP-Protocol-Version"] = self.protocol_version
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = Request(self.endpoint, data=data, headers=headers, method="POST")
        try:
            resp = urlopen(req, timeout=self.timeout)
            status = resp.status
            session_id = resp.headers.get("Mcp-Session-Id")
            content_type = resp.headers.get("Content-Type") or ""
            request_id = payload.get("id")
            if "text/event-stream" in content_type and isinstance(request_id, int):
                if session_id:
                    self.session_id = session_id
                if status == 202:
                    return None
                return _read_sse_message(resp, request_id, self.timeout)
            raw = resp.read()
        except HTTPError as e:
            # HTTPError subclasses URLError, so it must be caught
            # before the generic transport failure below.
            status = e.code
            session_id = e.headers.get("Mcp-Session-Id") if e.headers else None
            raw = e.read()
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else None
            except (json.JSONDecodeError, UnicodeDecodeError):
                parsed = None
            headers_dict = dict(e.headers.items()) if e.headers else {}
            if status == 429:
                # Rate limiting keeps its REST-path classification
                # (recoverable, with the Retry-After guidance) even
                # when the body is a JSON-RPC error envelope.
                _raise_for_error(status, parsed, headers_dict)
            if isinstance(parsed, dict) and parsed.get("error") is not None:
                # A JSON-RPC error envelope delivered with an HTTP
                # error status carries the same error object an
                # in-band (HTTP 200) error response does; raise for
                # it the same way, so callers (e.g. the initialize
                # method-not-found tolerance) see one shape.
                _raise_rpc_error(parsed["error"])
            _raise_for_error(status, parsed, headers_dict)
            return None  # unreachable: _raise_for_error raises on HTTP errors
        except (URLError, http.client.HTTPException, OSError) as exc:
            raise UCPError(
                _(
                    "ucp.mcp_transport_failed",
                    default=f"MCP request to {self.endpoint} failed: {exc}",
                )
            ) from exc
        if session_id:
            self.session_id = session_id
        if status == 202 or not raw:
            return None
        return _parse_rpc_message(raw, payload.get("id") or 0)

    def rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """Send a JSON-RPC request and return its result."""
        self._next_id += 1
        request_id = self._next_id
        message = self._post(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params or {},
            }
        )
        if message is None:
            raise UCPError(
                _(
                    "ucp.mcp_empty_response",
                    default=f"MCP server at {self.endpoint} returned no response to {method}",
                )
            )
        error = message.get("error")
        if error:
            _raise_rpc_error(error)
        return message.get("result")

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        """Send a JSON-RPC notification (no response expected)."""
        try:
            self._post({"jsonrpc": "2.0", "method": method, "params": params or {}})
        except UCPError:
            # Notifications are fire-and-forget; a transport-level
            # rejection of the notification must not mask the call
            # that follows it.
            pass

    def initialize(self) -> None:
        """Run the MCP initialize handshake.

        Stateless UCP endpoints that implement only the tools/call
        subset may not know ``initialize``; a method-not-found answer
        is tolerated and the tool call is attempted directly.
        """
        try:
            result = self.rpc(
                "initialize",
                {
                    "protocolVersion": _MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": _MCP_CLIENT_INFO,
                },
            )
        except UCPError as exc:
            if isinstance(exc.body, dict) and exc.body.get("code") == -32601:
                return
            raise
        # Retain the version the server actually negotiated (it may
        # be newer than the offered one); _post sends it as the
        # MCP-Protocol-Version header on the requests that follow,
        # starting with the initialized notification below.
        if isinstance(result, dict):
            negotiated = result.get("protocolVersion")
            if isinstance(negotiated, str) and negotiated.strip():
                self.protocol_version = negotiated.strip()
        self.notify("notifications/initialized", {})


# ---------------------------------------------------------------------------
# Result unwrapping
# ---------------------------------------------------------------------------


def _unwrap_tool_result(result: Any) -> Any:
    """Return the UCP payload of an MCP tools/call result.

    Prefers ``structuredContent`` (the binding's response envelope);
    falls back to a JSON document in the first text content item.
    Error results raise the typed UCP error their payload implies.
    """
    if not isinstance(result, dict):
        return result
    content = result.get("content")
    if result.get("isError"):
        # The structured payload carries the UCP classification
        # (messages / continue_url) even on error results, where the
        # text content is often only a human-readable description.
        # Classify from it first so a requires_buyer_input response
        # still reaches the buyer-input escalation path.
        structured_error = result.get("structuredContent")
        if isinstance(structured_error, dict):
            candidates: list[Any] = [structured_error]
            candidates.extend(
                value for value in structured_error.values() if isinstance(value, dict)
            )
            for candidate in candidates:
                messages = _messages_of(candidate)
                if messages:
                    _raise_for_messages(messages, candidate)
        text = ""
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    text = str(item.get("text") or "")
                    break
        if text:
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            messages = _messages_of(parsed)
            if messages:
                _raise_for_messages(messages, parsed)
            raise UCPError(text, body=result)
        raise UCPError(
            _("ucp.mcp_tool_error", default="MCP tool call reported an error"),
            body=result,
        )
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        _raise_for_error_envelope(structured)
        return structured
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                try:
                    parsed = json.loads(str(item.get("text") or ""))
                except json.JSONDecodeError:
                    continue
                _raise_for_error_envelope(parsed)
                return parsed
    return result


# ---------------------------------------------------------------------------
# Entry point used by ucp_shared.ucp_request
# ---------------------------------------------------------------------------


def ucp_mcp_request(
    endpoint: str,
    method: str,
    path: str,
    body: Any = None,
    idempotent: bool = False,
    headers: dict[str, str] | None = None,
    timeout: int = 15,
) -> Any:
    """Execute one UCP operation over the MCP binding.

    Args:
        endpoint: MCP endpoint URL from the business profile.
        method: HTTP method of the equivalent REST operation.
        path: API path of the equivalent REST operation.
        body: REST request body, if any.
        idempotent: If True, attach an idempotency key to the call
            metadata (the REST path's Idempotency-Key counterpart).
        headers: Extra HTTP headers (credential headers).
        timeout: Per-request timeout in seconds.

    Returns:
        The operation's UCP response payload, in the same shape the
        REST path returns.

    Raises:
        UCPUnrecoverableError: If the operation has no MCP mapping,
            or the platform profile URL is not configured.
        UCPError subclasses for typed error handling.
    """
    mapped = map_mcp_operation(method, path, body)
    if mapped is None:
        raise UCPUnrecoverableError(
            _(
                "ucp.no_mcp_operation",
                default=(
                    "Operation {method} {path} has no UCP MCP binding "
                    "mapping, and the business offers no REST endpoint."
                ),
                method=method,
                path=path,
            )
        )
    tool_name, arguments = mapped
    meta = build_mcp_meta(idempotent=idempotent)
    arguments = {"meta": meta, **arguments}
    params: dict[str, Any] = {
        "name": tool_name,
        "arguments": arguments,
        # The profile reference also rides in the standard MCP _meta
        # slot, where generic MCP servers look for request metadata.
        "_meta": {"ucp-agent": {"profile": meta["ucp-agent"]["profile"]}},
    }
    session = _McpSession(endpoint, headers=headers, timeout=timeout)
    session.initialize()
    result = session.rpc("tools/call", params)
    return _unwrap_tool_result(result)
