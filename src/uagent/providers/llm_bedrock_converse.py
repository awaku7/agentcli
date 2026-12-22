"""AWS Bedrock Converse API route for the bedrock provider.

This is UAG's default Bedrock route. Requests go through the boto3
``bedrock-runtime`` client's Converse API (``converse_stream`` for the
round path, ``converse`` for simple one-shot calls), so credentials and
region resolution follow the standard AWS chain. boto3 is imported
lazily inside the client factory: module import and UAG startup never
require it, and the provider dependency installer prepares it on first
use of this route (see ``util_providers.provider_sdk_module``).

The round function mirrors ``llm_claude.claude_chat_with_tools``: it
takes OpenAI-shaped messages and returns ``(assistant_text,
tool_calls_list)`` in the OpenAI shape the LLM loop consumes. The
Converse API has no server-side tool search, so callers resolve tool
discovery fail-closed to selected schemas on this route and no
tool_search constructs are ever sent here.

Prompt caching mirrors the Messages route's layout with Converse
``cachePoint`` blocks: stable breakpoints after the system blocks and
the tool definitions, plus a moving breakpoint at the end of the
conversation so the growing history is read from cache. The stable
breakpoints carry a one-hour TTL by default, like the Messages route
(``UAGENT_BEDROCK_CACHE_TTL=5m`` selects the five-minute default);
the moving breakpoint keeps the default TTL. When llmcapa's
prompt-cache record covers the model, placement follows the record
instead: a model recorded as not supporting explicit cache points on
this route gets none, and the TTL and the checkpoint fields are
clamped to the recorded values (see ``_converse_cache_plan``). A
model with no record keeps the retry-based behavior: one that rejects
the one-hour TTL is retried at the default TTL, and one that rejects
cache points entirely is retried without them.
"""

from __future__ import annotations

import base64
import copy
import json
import re
from typing import Any, Optional

from .. import tools
from ..env_utils import env_get
from ..i18n import _
from ..llm_helpers import iter_until_stopped, stream_stop_requested
from ..reasoning_display import show_reasoning

_CONVERSE_REQUEST_PATH_RE = re.compile(
    r"^(https?://.+?)(?:/model/[^/]+)?/(?:converse|converse-stream)$"
)


def _normalize_converse_endpoint(base_url: Any) -> str | None:
    """Normalize UAGENT_BEDROCK_BASE_URL into a bedrock-runtime endpoint.

    botocore appends the Converse paths (``/model/<id>/converse``) to
    the endpoint URL, so a gateway-style OpenAI path suffix is not part
    of the Converse endpoint and is stripped when present. The same
    applies to a full request URL copied from the AWS console or docs
    (``.../model/<id>/converse-stream``): keeping it would double the
    path, and the service's plain error body then surfaces as an
    event-stream checksum mismatch instead of the real error, so such
    a URL is reduced to the endpoint it was aimed at. The reduction
    also holds when the request path sits behind a proxy path prefix
    (the prefix is kept) or the copied URL carries a query or
    fragment (never part of an endpoint, and botocore would append
    its paths after it).
    """
    url = str(base_url or "").strip().rstrip("/")
    url = url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    if url.endswith("/openai/v1"):
        url = url[: -len("/openai/v1")].rstrip("/")
    request_path = _CONVERSE_REQUEST_PATH_RE.match(url)
    if request_path:
        url = request_path.group(1)
        if url.endswith("/openai/v1"):
            url = url[: -len("/openai/v1")].rstrip("/")
    return url or None


def _install_bedrock_api_key(session: Any, api_key: str) -> None:
    """Register a Bedrock API key as a bearer token on one boto3 session.

    botocore resolves bearer tokens for bedrock-runtime through the
    session token provider chain: ``ScopedEnvTokenProvider`` reads the
    ``AWS_BEARER_TOKEN_BEDROCK`` variable (the service signing name is
    "bedrock") and the BearerAuth signer turns it into an
    ``Authorization: Bearer <key>`` header, so no AWS access keys are
    needed. The provider inserted here is backed by a private environ
    mapping, which scopes the key to this session instead of mutating
    the process environment: a client built later without a key still
    uses the AWS credential chain, and this client keeps its own key
    even if another keyed client is built afterwards. Publishing the
    key to ``os.environ`` instead would leak it to every later client
    in the process.

    The session scope alone is not enough: botocore's bearer
    *preference* check reads ``os.environ`` only, so with any AWS
    credentials in the chain it would pick SigV4 and never consult
    this provider. The factory therefore also pins
    ``signature_version="bearer"`` on the client config (see
    ``_botocore_client_config``), which makes the bearer signer the
    in-code choice for this client; the token itself then comes from
    this session's provider chain.
    """
    from botocore.tokens import ScopedEnvTokenProvider

    botocore_session = getattr(session, "_session", session)
    chain = botocore_session._components.get_component("token_provider")
    provider = ScopedEnvTokenProvider(
        botocore_session, environ={"AWS_BEARER_TOKEN_BEDROCK": api_key}
    )
    chain.insert_before("env", provider)


def _timeout_seconds(name: str, default: float) -> float:
    """Read a shared LLM timeout env value (seconds), with a default."""
    raw = (env_get(name) or "").strip()
    if not raw:
        return float(default)
    try:
        return float(raw)
    except ValueError:
        return float(default)


def _botocore_client_config(*, bearer: bool = False) -> Any:
    """Build a botocore Config carrying the shared LLM timeout settings.

    botocore's own defaults (60s read/connect) would silently override
    the timeout budget every other route honors through
    ``make_httpx_client`` (``UAGENT_LLM_TIMEOUT_READ_SEC``, default
    300s; ``UAGENT_LLM_TIMEOUT_CONNECT_SEC``, default 10s), so long
    reasoning requests timed out after a minute despite the user's
    configured budget. Returns None when botocore is unavailable, in
    which case client construction proceeds without an explicit
    config (the factory's boto3 import check reports the real error).

    With ``bearer`` set (a Bedrock API key was configured), the config
    also pins ``signature_version="bearer"``: botocore decides whether
    bearer auth wins over SigV4 by checking ``AWS_BEARER_TOKEN_BEDROCK``
    in ``os.environ`` only, so a session-scoped token provider (see
    ``_install_bedrock_api_key``) is invisible to that check and the
    key would be silently ignored whenever AWS credentials are in the
    chain. Pinning the signature version in code makes this client
    use the bearer signer, which then resolves the token from the
    session's provider chain.
    """
    try:
        from botocore.config import Config
    except Exception:
        return None
    kwargs: dict[str, Any] = {
        "connect_timeout": _timeout_seconds("UAGENT_LLM_TIMEOUT_CONNECT_SEC", 10),
        "read_timeout": _timeout_seconds("UAGENT_LLM_TIMEOUT_READ_SEC", 300),
    }
    if bearer:
        kwargs["signature_version"] = "bearer"
    return Config(**kwargs)


def make_bedrock_converse_client(
    *,
    region: str | None = None,
    endpoint_url: str | None = None,
    api_key: str | None = None,
) -> Any:
    """Create the boto3 bedrock-runtime client used by the Converse route.

    boto3 is imported here, at client construction time, never at
    module import. Credentials are left to the standard AWS chain
    (environment, shared config/credentials files, instance or task
    role) unless ``api_key`` carries a Bedrock API key, which is wired
    as bearer-token authentication on the session. ``endpoint_url``
    (from UAGENT_BEDROCK_BASE_URL) targets VPC endpoints or proxies.
    Only the region is passed explicitly, and only when one was
    resolved.
    """
    try:
        import boto3
    except ImportError as exc:
        raise RuntimeError(_("boto3 package is not installed.")) from exc
    session = boto3.session.Session()
    if api_key:
        _install_bedrock_api_key(session, api_key)
    kwargs: dict[str, Any] = {}
    if region:
        kwargs["region_name"] = region
    normalized_endpoint = _normalize_converse_endpoint(endpoint_url)
    if normalized_endpoint:
        kwargs["endpoint_url"] = normalized_endpoint
    client_config = _botocore_client_config(bearer=bool(api_key))
    if client_config is not None:
        kwargs["config"] = client_config
    return session.client("bedrock-runtime", **kwargs)


# ---------------------------------------------------------------------------
# Message conversion (OpenAI shape -> Converse shape)
# ---------------------------------------------------------------------------

_IMAGE_FORMAT_BY_MIME = {
    "image/png": "png",
    "image/jpeg": "jpeg",
    "image/gif": "gif",
    "image/webp": "webp",
}

_DOCUMENT_NAME_SANITIZE_RE = re.compile(r"[^A-Za-z0-9 \-\(\)\[\]]+")
_DOCUMENT_NAME_WHITESPACE_RE = re.compile(r"\s+")


def _sanitize_document_name(name: str) -> str:
    """Reduce an attachment filename to a Converse document name.

    Converse ``DocumentBlock.name`` accepts only alphanumeric
    characters, spaces, hyphens, parentheses and square brackets (no
    underscores or periods). The ``.pdf`` extension is removed before
    sanitizing so its period is not turned into a separator, every
    other unsupported run becomes one space, and consecutive
    whitespace collapses to a single space.
    """
    if name.lower().endswith(".pdf"):
        name = name[:-4]
    name = _DOCUMENT_NAME_SANITIZE_RE.sub(" ", name)
    name = _DOCUMENT_NAME_WHITESPACE_RE.sub(" ", name).strip()
    return name[:200].rstrip() or "document"


def _decode_data_url(url: str) -> tuple[str, bytes] | None:
    """Decode a base64 data URL into (mime type, raw bytes)."""
    if not url.startswith("data:"):
        return None
    try:
        header, data = url.split(",", 1)
        mime_type = header.split(";")[0].split(":", 1)[1].strip().lower()
        return mime_type, base64.b64decode(data)
    except Exception:
        return None


def _image_block_from_url(url: str) -> dict[str, Any] | None:
    """Build a Converse image block from a data URL, or None.

    Remote (non-data) URLs cannot be fetched by the Converse API, so
    they return None and the caller substitutes a text note, mirroring
    the Messages adapter.
    """
    decoded = _decode_data_url(url)
    if decoded is None:
        return None
    mime_type, raw = decoded
    image_format = _IMAGE_FORMAT_BY_MIME.get(mime_type)
    if image_format is None:
        return None
    return {"image": {"format": image_format, "source": {"bytes": raw}}}


def _image_block_from_part(item: dict[str, Any]) -> dict[str, Any] | None:
    """Build a Converse image block from an OpenAI/Responses image part."""
    item_type = item.get("type")
    url: Any = ""
    if item_type == "image_url":
        image_url = item.get("image_url")
        if isinstance(image_url, dict):
            url = image_url.get("url") or ""
        else:
            url = image_url or ""
    elif item_type in ("input_image", "image"):
        url = item.get("image_url") or item.get("url") or ""
        if isinstance(url, dict):
            url = url.get("url") or ""
    if isinstance(url, str) and url:
        return _image_block_from_url(url)
    return None


def _document_blocks(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Converse document blocks for the message's PDF attachments.

    Mirrors the Messages route: only PDFs the shared attachment
    routing sends natively (``attachments`` entries carrying data
    URLs) become document blocks.
    """
    blocks: list[dict[str, Any]] = []
    attachments = message.get("attachments") or []
    if not attachments:
        return blocks
    try:
        from ..attachment_routing import pdf_attachment_data
    except Exception:
        return blocks
    for att in attachments:
        try:
            found = pdf_attachment_data(att)
        except Exception:
            found = None
        if found is None:
            continue
        data_b64, _pages = found
        try:
            raw = base64.b64decode(data_b64)
        except Exception:
            continue
        name = ""
        if isinstance(att, dict):
            name = str(att.get("name") or att.get("filename") or "")
        name = _sanitize_document_name(name)
        blocks.append(
            {
                "document": {
                    "format": "pdf",
                    "name": name,
                    "source": {"bytes": raw},
                }
            }
        )
    return blocks


def _content_blocks_for_user_content(content: Any) -> list[dict[str, Any]]:
    """Convert a user message's content into Converse content blocks."""
    blocks: list[dict[str, Any]] = []
    if isinstance(content, str):
        if content:
            blocks.append({"text": content})
        return blocks
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                if item:
                    blocks.append({"text": item})
                continue
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type in ("text", "input_text", "output_text"):
                text = item.get("text") or ""
                if text:
                    blocks.append({"text": str(text)})
            elif item_type in ("image_url", "input_image", "image"):
                block = _image_block_from_part(item)
                if block is not None:
                    blocks.append(block)
                else:
                    image_url = item.get("image_url")
                    url = (
                        image_url.get("url")
                        if isinstance(image_url, dict)
                        else image_url
                    )
                    if url:
                        blocks.append({"text": f"[Image URL: {url}]"})
            elif item_type == "file":
                # Responses-style file parts carry no inline bytes the
                # Converse API could consume; note the omission.
                blocks.append({"text": "[file attachment omitted]"})
    return blocks


def _tool_result_blocks(
    message: dict[str, Any], *, send_tools: bool = True
) -> list[dict[str, Any]]:
    """Build the toolResult block for an OpenAI-shaped tool message.

    When tools are disabled for the request, the result is converted
    to plain text (image payloads stay image blocks): Converse
    rejects toolResult blocks in a request that carries no
    toolConfig.
    """
    content = message.get("content")
    result_content: list[dict[str, Any]] = []
    text = content if isinstance(content, str) else ""
    if not isinstance(content, str) and content is not None:
        try:
            text = json.dumps(content, ensure_ascii=False)
        except Exception:
            text = str(content)
    # Computer-use tool results carry a screenshot payload in their
    # JSON envelope; surface it as an image block like the Messages
    # adapter does.
    if text:
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None
        if isinstance(parsed, dict) and parsed.get("screenshot_data"):
            try:
                raw = base64.b64decode(str(parsed["screenshot_data"]))
            except Exception:
                raw = b""
            media_type = str(parsed.get("screenshot_media_type") or "image/png")
            image_format = _IMAGE_FORMAT_BY_MIME.get(media_type)
            if raw and image_format is not None:
                result_content.append(
                    {
                        "image": {
                            "format": image_format,
                            "source": {"bytes": raw},
                        }
                    }
                )
            if parsed.get("error"):
                result_content.append({"text": str(parsed["error"])})
    if not result_content:
        result_content.append({"text": text})
    if not send_tools:
        label = "Tool result (error)" if message.get("is_error") else "Tool result"
        converted: list[dict[str, Any]] = []
        for item in result_content:
            if "image" in item:
                converted.append({"image": item["image"]})
            else:
                converted.append({"text": f"[{label}: {item.get('text') or ''}]"})
        return converted
    block: dict[str, Any] = {
        "toolResult": {
            "toolUseId": str(message.get("tool_call_id") or ""),
            "content": result_content,
        }
    }
    if message.get("is_error"):
        block["toolResult"]["status"] = "error"
    return [block]


def _has_signed_reasoning_blocks(blocks: Any) -> bool:
    """True if any block is a signed or redacted reasoning block.

    Those blocks are opaque: AWS requires the reasoning text and its
    signature (or the redacted content) to be submitted unmodified in
    subsequent Converse requests, so they must be replayed verbatim
    instead of being flattened into ordinary assistant text.
    """
    if not isinstance(blocks, list):
        return False
    for block in blocks:
        if not isinstance(block, dict):
            continue
        reasoning = block.get("reasoningContent")
        if not isinstance(reasoning, dict):
            continue
        if reasoning.get("redactedContent") is not None:
            return True
        reasoning_text = reasoning.get("reasoningText")
        if isinstance(reasoning_text, dict) and reasoning_text.get("signature"):
            return True
    return False


_BYTES_MARKER = "__uagent_b64__"
_DICT_MARKER = "__uagent_dict__"


def _encode_bytes_for_history(value: Any) -> Any:
    """Return a JSON-safe copy with bytes replaced by a tagged dict.

    boto3 returns Blob fields such as ``redactedContent`` as raw
    bytes. History messages are persisted as JSON (session store and
    JSONL log), where bytes are not serializable: the session store
    falls back to a bare role/content payload and silently drops the
    native blocks and any tool calls on the same message. Encoding
    bytes as base64 in a single-key tagged dict keeps the preserved
    blocks JSON-safe and exactly reversible on replay.

    A plain dict whose only key is one of the reserved markers would
    be misread on replay (as tagged bytes, or as an escaped dict), so
    it is wrapped in the dict marker instead: the round trip stays
    exact even for tool inputs that legitimately contain a dict of
    the tagged shape.
    """
    if isinstance(value, (bytes, bytearray)):
        return {_BYTES_MARKER: base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, dict):
        encoded = {key: _encode_bytes_for_history(item) for key, item in value.items()}
        if set(encoded) in ({_BYTES_MARKER}, {_DICT_MARKER}):
            return {_DICT_MARKER: encoded}
        return encoded
    if isinstance(value, (list, tuple)):
        return [_encode_bytes_for_history(item) for item in value]
    return copy.deepcopy(value)


def _decode_bytes_from_history(value: Any) -> Any:
    """Reverse ``_encode_bytes_for_history`` for a Converse request.

    Plain values (including raw bytes in blocks built in-process)
    pass through unchanged, so only the tagged representation is
    decoded.
    """
    if isinstance(value, dict):
        if set(value) == {_BYTES_MARKER} and isinstance(value[_BYTES_MARKER], str):
            try:
                return base64.b64decode(value[_BYTES_MARKER], validate=True)
            except Exception:
                return copy.deepcopy(value)
        if (
            set(value) == {_DICT_MARKER}
            and isinstance(value[_DICT_MARKER], dict)
            and set(value[_DICT_MARKER]) in ({_BYTES_MARKER}, {_DICT_MARKER})
        ):
            # An escaped plain dict: decode its values, but do not
            # reinterpret the dict itself as tagged bytes. The encoder
            # only wraps marker-shaped dicts, so a dict marker whose
            # inner dict is not marker-shaped cannot be an escape: it
            # is a plain dict from history written before this marker
            # existed, and it stays intact.
            inner = value[_DICT_MARKER]
            return {
                key: _decode_bytes_from_history(item) for key, item in inner.items()
            }
        return {key: _decode_bytes_from_history(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_decode_bytes_from_history(item) for item in value]
    return copy.deepcopy(value)


def _preserved_converse_blocks(blocks: Any) -> list[dict[str, Any]]:
    """Copy native blocks for history when they carry signed reasoning.

    The copy is JSON-safe: binary Blob values (redacted reasoning)
    are base64-tagged by ``_encode_bytes_for_history`` so the blocks
    survive session persistence, and ``_assistant_blocks`` decodes
    them back to bytes when building the next Converse request.
    """
    if (
        isinstance(blocks, list)
        and blocks
        and all(isinstance(block, dict) for block in blocks)
        and _has_signed_reasoning_blocks(blocks)
    ):
        return _encode_bytes_for_history(blocks)
    return []


def _publish_converse_blocks(core: Any, blocks: Any) -> None:
    """Stash preservable native blocks on the core for the round loop.

    Mirrors ``core._last_claude_content_blocks`` on the Messages
    route: the legacy Converse round reads the attribute after the
    round and stores it on the assistant history message as
    ``_converse_content_blocks``, which ``_assistant_blocks`` replays
    verbatim on the next request.
    """
    preserved = _preserved_converse_blocks(blocks)
    if core is None or not preserved:
        return
    try:
        core._last_converse_content_blocks = preserved
    except (AttributeError, TypeError):
        pass


def _assistant_blocks(
    message: dict[str, Any], *, send_tools: bool = True
) -> list[dict[str, Any]]:
    """Convert an assistant message into Converse content blocks.

    When tools are disabled for the request, historical tool calls
    are converted to plain text: Converse rejects toolUse blocks in
    a request that carries no toolConfig.
    """
    native_blocks = message.get("_converse_content_blocks")
    if (
        isinstance(native_blocks, list)
        and native_blocks
        and all(isinstance(block, dict) for block in native_blocks)
        and _has_signed_reasoning_blocks(native_blocks)
    ):
        # Replay the native blocks (signed/redacted reasoning, text,
        # toolUse) verbatim: flattening the reasoning into plain text
        # would drop its signature and Converse would reject the
        # continuation. Only toolUse blocks change shape when tools
        # are disabled, matching the conversion below.
        blocks: list[dict[str, Any]] = []
        for native_block in _decode_bytes_from_history(native_blocks):
            tool_use = native_block.get("toolUse")
            if isinstance(tool_use, dict) and not send_tools:
                name = str(tool_use.get("name") or "")
                arguments = json.dumps(tool_use.get("input") or {}, ensure_ascii=False)
                blocks.append({"text": f"[Tool call: {name}({arguments})]"})
                continue
            blocks.append(native_block)
        return blocks
    blocks = []
    content = message.get("content")
    if isinstance(content, str):
        if content:
            blocks.append({"text": content})
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") in (
                "text",
                "output_text",
            ):
                text = item.get("text") or ""
                if text:
                    blocks.append({"text": str(text)})
    for tool_call in message.get("tool_calls") or []:
        if not isinstance(tool_call, dict):
            continue
        function = tool_call.get("function") or {}
        if not isinstance(function, dict):
            function = {}
        raw_arguments = function.get("arguments") or "{}"
        try:
            parsed = (
                json.loads(raw_arguments)
                if isinstance(raw_arguments, str)
                else raw_arguments
            )
        except Exception:
            parsed = {}
        if not isinstance(parsed, dict):
            parsed = {}
        if not send_tools:
            name = str(function.get("name") or "")
            arguments = json.dumps(parsed, ensure_ascii=False)
            blocks.append({"text": f"[Tool call: {name}({arguments})]"})
            continue
        blocks.append(
            {
                "toolUse": {
                    "toolUseId": str(tool_call.get("id") or ""),
                    "name": str(function.get("name") or ""),
                    "input": parsed,
                }
            }
        )
    return blocks


def messages_to_converse(
    messages: list[dict[str, Any]],
    *,
    send_tools: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Convert OpenAI-shaped messages to (system blocks, Converse messages).

    System messages move to the Converse ``system`` parameter. Tool
    results become toolResult blocks inside user messages. Consecutive
    same-role messages are merged, as the Converse API requires
    alternating roles. When ``send_tools`` is false, historical
    toolUse and toolResult blocks are converted to text instead,
    because Converse requires a toolConfig whenever those blocks
    are present.
    """
    system_blocks: list[dict[str, Any]] = []
    converse_messages: list[dict[str, Any]] = []

    def _append(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            blocks = [{"text": " "}]
        if converse_messages and converse_messages[-1]["role"] == role:
            converse_messages[-1]["content"].extend(blocks)
        else:
            converse_messages.append({"role": role, "content": list(blocks)})

    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "").lower()
        if role == "system":
            content = message.get("content")
            text = ""
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                parts = [
                    str(item.get("text") or "")
                    for item in content
                    if isinstance(item, dict)
                    and item.get("type") in ("text", "input_text")
                ]
                text = "\n".join(part for part in parts if part)
            if text.strip():
                system_blocks.append({"text": text.strip()})
            continue
        if role == "tool":
            _append("user", _tool_result_blocks(message, send_tools=send_tools))
            continue
        if role == "assistant":
            _append("assistant", _assistant_blocks(message, send_tools=send_tools))
            continue
        # user (and any other conversational role)
        blocks = _document_blocks(message)
        blocks.extend(_content_blocks_for_user_content(message.get("content")))
        _append("user", blocks)

    return system_blocks, converse_messages


# ---------------------------------------------------------------------------
# Tool configuration
# ---------------------------------------------------------------------------


def build_converse_tool_config(
    *,
    send_tools: bool,
    core: Any = None,
    tool_specs: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any] | None:
    """Build the Converse ``toolConfig`` from OpenAI-shaped tool specs.

    The spec selection mirrors the Messages route: the round's
    context-selected specs when present, otherwise the full catalog,
    with computer-use specs filtered by the execution policy. No
    tool_search constructs exist on Converse, so every selected tool
    is sent as a plain toolSpec.
    """
    if not send_tools:
        return None
    if tool_specs is not None:
        specs_iter = list(tool_specs)
    else:
        context_tool_specs = getattr(core, "context_tool_specs", None)
        specs_iter = list(
            context_tool_specs
            if context_tool_specs is not None
            else (tools.get_tool_specs() or [])
        )
    try:
        from ..runtime.execution_broker import (
            computer_use_allowed,
            is_computer_use_tool_spec,
        )

        if not computer_use_allowed():
            specs_iter = [
                spec for spec in specs_iter if not is_computer_use_tool_spec(spec)
            ]
        elif (
            core is not None
            and getattr(core, "computer_use_runtime", None) is not None
            and not any(
                (spec.get("function", {}).get("name") == "computer")
                for spec in specs_iter
                if isinstance(spec, dict)
            )
        ):
            from ..computer_use.native import local_computer_tool_spec

            specs_iter.append(local_computer_tool_spec())
    except Exception:
        pass

    converse_tools: list[dict[str, Any]] = []
    for spec in specs_iter:
        if not isinstance(spec, dict):
            continue
        function = spec.get("function") or {}
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if not name:
            continue
        tool_spec: dict[str, Any] = {"name": str(name)}
        description = str(function.get("description") or "")
        if description:
            # Converse ToolSpecification.description requires at least
            # one character, so an empty description (possible for
            # client-declared tools) must be omitted, not sent as "".
            tool_spec["description"] = description
        tool_spec["inputSchema"] = {
            "json": function.get("parameters") or {"type": "object", "properties": {}}
        }
        converse_tools.append({"toolSpec": tool_spec})
    if not converse_tools:
        return None
    return {"tools": converse_tools, "toolChoice": {"auto": {}}}


# ---------------------------------------------------------------------------
# Request assembly
# ---------------------------------------------------------------------------


def _resolve_temperature() -> float | None:
    """Temperature only when explicitly configured (Messages-route style)."""
    temp_env = (
        env_get("UAGENT_BEDROCK_TEMPERATURE") or env_get("UAGENT_TEMPERATURE") or ""
    ).strip()
    if not temp_env:
        return None
    try:
        return float(temp_env)
    except ValueError:
        return None


def _resolve_max_tokens(model_name: str, provider: str) -> int:
    try:
        from ..llmcapa_util import resolve_max_output_tokens

        resolved = resolve_max_output_tokens(
            model_name, provider or "bedrock", default=4096
        )
    except Exception:
        resolved = None
    return int(resolved) if resolved else 4096


def _cache_point(ttl: str | None = None) -> dict[str, Any]:
    """One Converse prompt-cache checkpoint block.

    Without ``ttl`` the block uses Bedrock's five-minute default TTL;
    ``ttl="1h"`` requests the one-hour TTL (supported models only).
    """
    cache_point: dict[str, Any] = {"type": "default"}
    if ttl:
        cache_point["ttl"] = ttl
    return {"cachePoint": cache_point}


def _prompt_cache_enabled() -> bool:
    """Prompt caching is on unless UAGENT_BEDROCK_PROMPT_CACHE opts out."""
    raw = (env_get("UAGENT_BEDROCK_PROMPT_CACHE") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _stable_cache_ttl(override: str | None = None) -> str | None:
    """TTL for the stable (system / tools) cache breakpoints.

    Mirrors the Messages route's ``UAGENT_CLAUDE_CACHE_TTL``: the
    one-hour TTL is the default, and ``UAGENT_BEDROCK_CACHE_TTL=5m``
    selects Bedrock's five-minute default (no ``ttl`` field is sent).
    ``override`` (``"1h"`` / ``"5m"``) wins over the environment; the
    rejection fallback passes ``"5m"`` to retry without the long TTL.
    """
    raw = (override or env_get("UAGENT_BEDROCK_CACHE_TTL") or "").strip().lower()
    if raw in ("5m", "5min", "5"):
        return None
    return "1h"


def _converse_cache_plan(model_name: str, provider: str) -> dict[str, Any] | None:
    """Interpret llmcapa's prompt-cache record for the Converse route.

    Returns None when llmcapa has no record for the model, or the
    record does not state whether explicit caching applies: the caller
    then keeps the historical behavior (place the standard layout and
    let the rejection ladder adapt). Otherwise the plan says whether
    cache points may be placed at all (``place``) and, when they may,
    which request fields accept them (``fields``) and which TTL values
    the record allows (``ttls``); a None member means the record does
    not state that point and the standard behavior applies to it.

    Explicit support is judged for this route specifically. A record
    that scopes explicit support to other APIs (``explicit_apis``
    without "converse"), or whose bedrock-runtime endpoint entry
    denies it, means the model only caches automatically on Converse,
    so no cachePoint blocks are sent. A record whose allowed TTLs
    cannot be expressed in Converse either (the CacheTTL enum knows
    only "5m" and "1h") likewise places no points: the model's
    automatic caching still applies, while sending an unlisted TTL
    (or the one-hour default the record does not allow) would be
    rejected on every round.
    """
    try:
        from ..llmcapa_util import bedrock_prompt_cache_record

        record = bedrock_prompt_cache_record(model_name, provider or "bedrock")
    except Exception:
        return None
    if record is None:
        return None
    explicit = record.get("explicit")
    if explicit is None:
        return None
    if explicit is False:
        return {"place": False, "fields": None, "ttls": None}
    explicit_apis = record.get("explicit_apis")
    if explicit_apis and "converse" not in explicit_apis:
        return {"place": False, "fields": None, "ttls": None}
    ttls = record.get("ttls")
    if ttls is not None and not any(ttl in ttls for ttl in ("5m", "1h")):
        return {"place": False, "fields": None, "ttls": None}
    return {"place": True, "fields": record.get("fields"), "ttls": ttls}


def _record_clamped_ttls(
    stable_ttl: str | None, ttls: tuple[str, ...] | None
) -> tuple[str | None, str | None]:
    """Clamp the desired breakpoint TTLs to a record's allowed values.

    Returns (stable TTL, moving-breakpoint TTL), where None sends no
    ``ttl`` field (Bedrock's five-minute default). Without a record
    TTL list the desired values pass through and the moving
    breakpoint keeps the default TTL. With one, the stable TTL becomes
    the allowed expressible value closest to the desired one, and the
    moving breakpoint uses the default TTL only when "5m" is allowed,
    else the same clamped value: a checkpoint carrying a longer TTL
    must never follow one with a shorter TTL, and no unlisted TTL is
    sent.
    """
    if ttls is None:
        return stable_ttl, None
    if stable_ttl == "1h":
        clamped = "1h" if "1h" in ttls else None
    else:
        clamped = None if "5m" in ttls else "1h"
    moving = None if "5m" in ttls else clamped
    return clamped, moving


def _is_nova_model(model_name: str) -> bool:
    """Whether the model is an Amazon Nova model.

    Nova model IDs carry ``nova`` in the model name proper
    (``amazon.nova-pro-v1:0``, cross-Region forms such as
    ``us.amazon.nova-lite-v1:0``), never in a provider prefix alone.
    """
    return "nova" in str(model_name or "").lower()


def _apply_cache_points(
    *,
    system_blocks: list[dict[str, Any]],
    tool_config: dict[str, Any] | None,
    converse_messages: list[dict[str, Any]],
    send_tools: bool,
    model_name: str = "",
    stable_ttl: str | None = None,
    cache_plan: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, list[dict[str, Any]]]:
    """Insert cachePoint blocks, mirroring the Messages route's layout.

    The stable breakpoints sit after the system blocks and after the
    tool definitions; both prefixes are identical on every round, so
    they carry the stable TTL (one hour by default, like the Messages
    route). The moving breakpoint goes at the end of the last message
    so the growing conversation is read from cache on the next round;
    it keeps the default TTL, which also satisfies Bedrock's rule that
    longer-TTL checkpoints precede shorter-TTL ones (checkpoints are
    processed tools, then system, then messages). Tool-less auxiliary
    calls (history summaries) keep only the system breakpoint, like the
    Claude compaction request, which omits the automatic breakpoint.
    The blocks are request-side only: they are added to the freshly
    converted structures, never to the stored history.

    Checkpoint placement is model-aware: AWS permits cache points for
    Amazon Nova models only in ``system`` and ``messages``, not in
    ``toolConfig.tools``, so Nova requests skip the tools checkpoint
    and keep their supported system/message checkpoints instead of
    having every checkpoint rejected (and dropped by the fallback).
    A conversation checkpoint is only placed directly after a text
    block, for every model: Nova rejects one after any other block
    kind, and OpenAI models reject one after a ``toolResult`` block
    ("Cache point cannot be inserted after the preceding content
    block for this model", seen on a real run), so the moving
    checkpoint is omitted when the last message ends with another
    block kind (a tool continuation ends with ``toolResult`` blocks).

    When llmcapa's prompt-cache record covers the model, ``cache_plan``
    (see ``_converse_cache_plan``) further restricts the layout:
    checkpoints go only into the recorded fields (the Nova tools
    exclusion above is the name-based fallback for models without a
    record), and both TTLs are clamped to the recorded values.
    """
    fields = cache_plan.get("fields") if cache_plan else None
    stable_ttl, moving_ttl = _record_clamped_ttls(
        stable_ttl, cache_plan.get("ttls") if cache_plan else None
    )
    if system_blocks and (fields is None or "system" in fields):
        system_blocks = [*system_blocks, _cache_point(stable_ttl)]
    if (
        tool_config is not None
        and not _is_nova_model(model_name)
        and (fields is None or "tools" in fields)
    ):
        tool_config = {
            **tool_config,
            "tools": [*tool_config["tools"], _cache_point(stable_ttl)],
        }
    if send_tools and converse_messages:
        last = converse_messages[-1]
        last_content = last.get("content") or []
        last_block = last_content[-1] if last_content else None
        # The moving checkpoint goes only after a text block (see the
        # docstring); after any other trailing block some models
        # reject the whole request, so it is omitted there instead
        # (the stable checkpoints are kept).
        if (
            isinstance(last_block, dict)
            and "text" in last_block
            and (fields is None or "messages" in fields)
        ):
            converse_messages = [
                *converse_messages[:-1],
                {**last, "content": [*last_content, _cache_point(moving_ttl)]},
            ]
    return system_blocks, tool_config, converse_messages


def _request_has_cache_points(request: dict[str, Any]) -> bool:
    """Whether a built request carries any cachePoint block."""
    return any(
        isinstance(block, dict) and "cachePoint" in block
        for block in _request_blocks(request)
    )


def _request_has_long_ttl(request: dict[str, Any]) -> bool:
    """Whether any cachePoint block in the request carries the 1h TTL."""
    for block in _request_blocks(request):
        cache_point = block.get("cachePoint") if isinstance(block, dict) else None
        if isinstance(cache_point, dict) and cache_point.get("ttl") == "1h":
            return True
    return False


def _request_blocks(request: dict[str, Any]) -> list[Any]:
    """Every system, tool and message block of a built request."""
    blocks: list[Any] = list(request.get("system") or [])
    tool_config = request.get("toolConfig") or {}
    blocks += list(tool_config.get("tools") or [])
    for message in request.get("messages") or []:
        blocks += list((message or {}).get("content") or [])
    return blocks


def _is_cache_point_rejection(exc: BaseException) -> bool:
    """Whether an API error reads as the model rejecting cache points."""
    msg = str(exc).lower()
    if (
        "cachepoint" in msg
        or "cache point" in msg
        or "cache_point" in msg
        or "prompt caching" in msg
    ):
        return True
    # Older Bedrock Claude models reject the one-hour TTL through the
    # model's native cache_control validation instead of naming the
    # Converse cachePoint field: the error names cache_control (often
    # its ttl member) and reports it as an extra input, e.g.
    # "system.0.cache_control.ttl: Extra inputs are not permitted".
    # A bare "Extra inputs are not permitted" without any cache
    # reference is not enough: that wording also reports unrelated
    # invalid fields, and treating it as a cache rejection would
    # retry (and, on a successful unrelated fallback, remember) a
    # downgrade the model never asked for.
    return "cache_control" in msg


def build_converse_request(
    model_name: str,
    messages: list[dict[str, Any]],
    *,
    provider: str = "bedrock",
    send_tools: bool = True,
    core: Any = None,
    tool_specs: Optional[list[dict[str, Any]]] = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    prompt_cache: bool = True,
    prompt_cache_ttl: str | None = None,
) -> dict[str, Any]:
    """Assemble a Converse API request from OpenAI-shaped messages."""
    # Resolve the toolConfig first: a request without one (tools
    # disabled, or no tool specs selected) must not carry historical
    # toolUse/toolResult blocks, so the conversion below keys off
    # whether a toolConfig will actually be sent.
    tool_config = build_converse_tool_config(
        send_tools=send_tools, core=core, tool_specs=tool_specs
    )
    system_blocks, converse_messages = messages_to_converse(
        messages, send_tools=tool_config is not None
    )
    if prompt_cache and _prompt_cache_enabled():
        cache_plan = _converse_cache_plan(model_name, provider)
        if cache_plan is None or cache_plan["place"]:
            system_blocks, tool_config, converse_messages = _apply_cache_points(
                system_blocks=system_blocks,
                tool_config=tool_config,
                converse_messages=converse_messages,
                send_tools=send_tools,
                model_name=model_name,
                stable_ttl=_stable_cache_ttl(prompt_cache_ttl),
                cache_plan=cache_plan,
            )
    inference_config: dict[str, Any] = {
        "maxTokens": (
            int(max_tokens) if max_tokens else _resolve_max_tokens(model_name, provider)
        )
    }
    resolved_temperature = (
        temperature if temperature is not None else _resolve_temperature()
    )
    if resolved_temperature is not None:
        inference_config["temperature"] = resolved_temperature

    request: dict[str, Any] = {
        "modelId": model_name,
        "messages": converse_messages,
        "inferenceConfig": inference_config,
    }
    if system_blocks:
        request["system"] = system_blocks
    if tool_config is not None:
        request["toolConfig"] = tool_config
    return request


# ---------------------------------------------------------------------------
# Response assembly
# ---------------------------------------------------------------------------


def _usage_from_converse(usage: Any) -> dict[str, int]:
    """Normalize Converse usage to the loop's per-request snapshot keys.

    Converse ``inputTokens`` counts only the uncached portion of the
    input: tokens read from or written to the prompt cache are
    reported separately in ``cacheReadInputTokens`` /
    ``cacheWriteInputTokens``. The normalized ``input_tokens`` is the
    full input, so both cache portions are added to it, consistent
    with ``runtime.telemetry.anthropic_usage_to_dict``. A missing
    ``totalTokens`` is derived from that normalized count.
    """
    if not isinstance(usage, dict):
        return {}
    result: dict[str, int] = {}
    cache_read = usage.get("cacheReadInputTokens")
    cache_write = usage.get("cacheWriteInputTokens")
    if isinstance(cache_read, int):
        result["cache_read_input_tokens"] = cache_read
    if isinstance(cache_write, int):
        result["cache_write_input_tokens"] = cache_write
    input_tokens = usage.get("inputTokens")
    output_tokens = usage.get("outputTokens")
    total_tokens = usage.get("totalTokens")
    if isinstance(input_tokens, int):
        result["input_tokens"] = (
            input_tokens
            + result.get("cache_read_input_tokens", 0)
            + result.get("cache_write_input_tokens", 0)
        )
    if isinstance(output_tokens, int):
        result["output_tokens"] = output_tokens
    if isinstance(total_tokens, int):
        result["total_tokens"] = total_tokens
    elif "input_tokens" in result and "output_tokens" in result:
        result["total_tokens"] = result["input_tokens"] + result["output_tokens"]
    return result


def _record_usage(core: Any, usage: dict[str, int]) -> None:
    if core is None or not usage:
        return
    try:
        core._last_responses_usage = dict(usage)
    except (AttributeError, TypeError):
        pass


def _notify_stop_reason(
    stop_reason: str,
    on_output_config_fallback: Optional[Any],
) -> None:
    notice = ""
    if stop_reason == "max_tokens":
        notice = _("output truncated (stop_reason=max_tokens); raise UAGENT_MAX_TOKENS")
    elif stop_reason == "content_filtered":
        notice = _("model response was filtered (stopReason=content_filtered)")
    if not notice:
        return
    try:
        if callable(on_output_config_fallback):
            on_output_config_fallback("[Bedrock Converse] " + notice)
        else:
            print("[Bedrock Converse] " + notice)
    except Exception:
        pass


class _StreamAssembler:
    """Assemble Converse stream events into the loop's round result."""

    def __init__(self, *, core: Any = None) -> None:
        self._core = core
        self._text_parts: list[str] = []
        self._tool_calls: list[dict[str, Any]] = []
        self._blocks: dict[int, dict[str, Any]] = {}
        self._reasoning_text = ""
        self._reasoning_shown = 0
        # Native Converse blocks in completion order, kept so signed
        # reasoning can be preserved through history (see
        # ``_publish_converse_blocks``).
        self.native_blocks: list[dict[str, Any]] = []
        self.stop_reason = ""
        self.usage: dict[str, int] = {}

    def feed(self, event: Any) -> None:
        if not isinstance(event, dict):
            return
        for key in event:
            if "Exception" in key or key.endswith("Error"):
                detail = event.get(key)
                message = ""
                if isinstance(detail, dict):
                    message = str(detail.get("message") or detail.get("Message") or "")
                raise RuntimeError(
                    f"Bedrock Converse stream error ({key}): {message}".strip()
                )
        if "contentBlockStart" in event:
            start = event.get("contentBlockStart") or {}
            index = start.get("contentBlockIndex") or 0
            tool_use = (start.get("start") or {}).get("toolUse")
            if isinstance(tool_use, dict):
                self._blocks[index] = {
                    "kind": "tool",
                    "id": str(tool_use.get("toolUseId") or ""),
                    "name": str(tool_use.get("name") or ""),
                    "parts": [],
                }
        elif "contentBlockDelta" in event:
            wrapped = event.get("contentBlockDelta") or {}
            index = wrapped.get("contentBlockIndex") or 0
            delta = wrapped.get("delta") or {}
            if not isinstance(delta, dict):
                return
            if delta.get("text"):
                self._text_parts.append(str(delta["text"]))
                text_block = self._blocks.setdefault(
                    index, {"kind": "text", "parts": []}
                )
                if text_block.get("kind") == "text":
                    text_block["parts"].append(str(delta["text"]))
            tool_delta = delta.get("toolUse")
            if isinstance(tool_delta, dict):
                block = self._blocks.setdefault(
                    index, {"kind": "tool", "id": "", "name": "", "parts": []}
                )
                block["parts"].append(str(tool_delta.get("input") or ""))
            reasoning = delta.get("reasoningContent")
            if isinstance(reasoning, dict):
                # The stream delta is a flat union: text, signature
                # and redactedContent arrive as separate members (the
                # signature typically in a later delta of the same
                # block). Tolerate a nested reasoningText shape too.
                reasoning_text_value = reasoning.get("text")
                signature = reasoning.get("signature")
                redacted = reasoning.get("redactedContent")
                nested = reasoning.get("reasoningText")
                if isinstance(nested, dict):
                    if reasoning_text_value is None:
                        reasoning_text_value = nested.get("text")
                    if signature is None:
                        signature = nested.get("signature")
                if reasoning_text_value or signature or redacted is not None:
                    block = self._blocks.setdefault(
                        index,
                        {
                            "kind": "reasoning",
                            "parts": [],
                            "signature": "",
                            "redacted_parts": [],
                        },
                    )
                    if block.get("kind") == "reasoning":
                        if reasoning_text_value:
                            block["parts"].append(str(reasoning_text_value))
                        if signature:
                            block["signature"] = str(signature)
                        if redacted is not None:
                            block["redacted_parts"].append(redacted)
        elif "contentBlockStop" in event:
            wrapped = event.get("contentBlockStop") or {}
            index = wrapped.get("contentBlockIndex") or 0
            block = self._blocks.pop(index, None)
            if block is not None:
                self._finish_block(block)
        elif "messageStop" in event:
            self.stop_reason = str(
                (event.get("messageStop") or {}).get("stopReason") or ""
            )
        elif "metadata" in event:
            usage = (event.get("metadata") or {}).get("usage")
            normalized = _usage_from_converse(usage)
            if normalized:
                self.usage = normalized

    def _finish_block(self, block: dict[str, Any]) -> None:
        if block.get("kind") == "text":
            text = "".join(block.get("parts") or [])
            if text:
                self.native_blocks.append({"text": text})
        elif block.get("kind") == "tool":
            arguments = "".join(block.get("parts") or [])
            self._tool_calls.append(
                {
                    "id": block.get("id") or "",
                    "type": "function",
                    "function": {
                        "name": block.get("name") or "",
                        "arguments": arguments if arguments else "{}",
                    },
                }
            )
            try:
                parsed_input = json.loads(arguments) if arguments else {}
            except Exception:
                parsed_input = {}
            if not isinstance(parsed_input, dict):
                parsed_input = {}
            self.native_blocks.append(
                {
                    "toolUse": {
                        "toolUseId": block.get("id") or "",
                        "name": block.get("name") or "",
                        "input": parsed_input,
                    }
                }
            )
        elif block.get("kind") == "reasoning":
            text = "".join(block.get("parts") or [])
            signature = str(block.get("signature") or "")
            if text or signature:
                reasoning_text_block: dict[str, Any] = {"text": text}
                if signature:
                    reasoning_text_block["signature"] = signature
                self.native_blocks.append(
                    {"reasoningContent": {"reasoningText": reasoning_text_block}}
                )
            redacted_parts = block.get("redacted_parts") or []
            if redacted_parts:
                if all(isinstance(part, (bytes, bytearray)) for part in redacted_parts):
                    redacted_content: Any = b"".join(
                        bytes(part) for part in redacted_parts
                    )
                else:
                    redacted_content = "".join(str(part) for part in redacted_parts)
                self.native_blocks.append(
                    {"reasoningContent": {"redactedContent": redacted_content}}
                )
            if not text:
                return
            self._reasoning_text += text
            if text.strip():
                try:
                    show_reasoning(
                        text,
                        provider="Bedrock",
                        is_first=(self._reasoning_shown == 0),
                        core=self._core,
                    )
                    self._reasoning_shown += 1
                except Exception:
                    pass

    def finish(self) -> tuple[str, list[dict[str, Any]]]:
        for index in sorted(self._blocks):
            self._finish_block(self._blocks[index])
        self._blocks.clear()
        assistant_text = "".join(self._text_parts)
        if self._reasoning_text:
            assistant_text = (
                f"<thinking>\n{self._reasoning_text}\n</thinking>\n" + assistant_text
            )
        return assistant_text, self._tool_calls


def _assemble_converse_response(
    response: Any,
) -> tuple[str, list[dict[str, Any]], str, dict[str, int], list[dict[str, Any]]]:
    """Assemble a non-streaming Converse response into the round result.

    The fifth element is the response's native content blocks, kept
    verbatim so signed reasoning blocks can be preserved through
    history (see ``_publish_converse_blocks``).
    """
    if not isinstance(response, dict):
        return "", [], "", {}, []
    message = ((response.get("output") or {}).get("message")) or {}
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    reasoning_text = ""
    native_blocks: list[dict[str, Any]] = []
    for block in message.get("content") or []:
        if not isinstance(block, dict):
            continue
        if "text" in block:
            text_parts.append(str(block.get("text") or ""))
            if block.get("text"):
                native_blocks.append(copy.deepcopy(block))
        elif "toolUse" in block:
            native_blocks.append(copy.deepcopy(block))
            tool_use = block.get("toolUse") or {}
            tool_calls.append(
                {
                    "id": str(tool_use.get("toolUseId") or ""),
                    "type": "function",
                    "function": {
                        "name": str(tool_use.get("name") or ""),
                        "arguments": json.dumps(tool_use.get("input") or {}),
                    },
                }
            )
        elif "reasoningContent" in block:
            native_blocks.append(copy.deepcopy(block))
            reasoning = block.get("reasoningContent") or {}
            reasoning_text_obj = reasoning.get("reasoningText") or {}
            if isinstance(reasoning_text_obj, dict):
                reasoning_text += str(reasoning_text_obj.get("text") or "")
    assistant_text = "".join(text_parts)
    if reasoning_text:
        assistant_text = f"<thinking>\n{reasoning_text}\n</thinking>\n" + assistant_text
    stop_reason = str(response.get("stopReason") or "")
    usage = _usage_from_converse(response.get("usage"))
    return assistant_text, tool_calls, stop_reason, usage, native_blocks


# ---------------------------------------------------------------------------
# Round entry points
# ---------------------------------------------------------------------------


# Cache-point support learned from rejections, per process and model:
# a model that rejected the one-hour TTL is built at the default TTL
# from the next round on, and a model that rejected cache points
# entirely is built without them, so later rounds do not pay a
# rejected request before the fallback. A restart relearns.
_MODELS_WITHOUT_LONG_CACHE_TTL: set[str] = set()
_MODELS_WITHOUT_CACHE_POINTS: set[str] = set()


def bedrock_converse_chat_with_tools(
    client: Any,
    model_name: str,
    messages: list[dict[str, Any]],
    *,
    provider: str = "bedrock",
    output_config: Optional[dict[str, Any]] = None,
    on_output_config_info: Optional[Any] = None,
    on_output_config_fallback: Optional[Any] = None,
    send_tools: bool = True,
    core: Any = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Run one Converse round; mirror of ``claude_chat_with_tools``.

    Converts the loop's OpenAI-shaped messages to the Converse API,
    streams the response through ``converse_stream`` (falling back to
    ``converse`` when the client has no streaming surface), and
    returns the assistant text plus OpenAI-shaped tool calls.
    ``output_config`` is accepted for signature parity with the
    Messages round and ignored: Converse has no equivalent field.
    """
    del output_config, on_output_config_info
    if core is not None:
        # Clear any previous round's native blocks so a round without
        # signed reasoning never re-publishes stale blocks.
        try:
            core._last_converse_content_blocks = None
        except (AttributeError, TypeError):
            pass
    request = build_converse_request(
        model_name,
        messages,
        provider=provider,
        send_tools=send_tools,
        core=core,
        prompt_cache=model_name not in _MODELS_WITHOUT_CACHE_POINTS,
        prompt_cache_ttl=(
            "5m" if model_name in _MODELS_WITHOUT_LONG_CACHE_TTL else None
        ),
    )
    try:
        return _run_converse_round(
            client,
            request,
            core=core,
            on_output_config_fallback=on_output_config_fallback,
        )
    except Exception as exc:
        if not (_request_has_cache_points(request) and _is_cache_point_rejection(exc)):
            raise
        if _request_has_long_ttl(request):
            # The one-hour TTL is supported by only some models. Retry
            # at the default (five-minute) TTL before giving up on
            # prompt caching entirely. Remember the rejection only
            # once that retry succeeds: if every fallback fails, the
            # error may not have been about the TTL at all, and a
            # remembered downgrade would silently disable the
            # one-hour TTL for the rest of the process.
            request = build_converse_request(
                model_name,
                messages,
                provider=provider,
                send_tools=send_tools,
                core=core,
                prompt_cache_ttl="5m",
            )
            try:
                result = _run_converse_round(
                    client,
                    request,
                    core=core,
                    on_output_config_fallback=on_output_config_fallback,
                )
            except Exception as retry_exc:
                if not _is_cache_point_rejection(retry_exc):
                    raise
            else:
                _MODELS_WITHOUT_LONG_CACHE_TTL.add(model_name)
                return result
        # The model does not accept cachePoint blocks (prompt caching
        # support varies by model). Drop them and retry once, the same
        # fallback the Messages route applies to a rejected
        # cache_control. As with the TTL downgrade above, remember the
        # rejection only once the no-cache retry succeeds, so a round
        # where every fallback fails leaves no memory behind.
        try:
            notice = "[Bedrock Converse] " + _(
                "cachePoint rejected; retrying without prompt caching"
            )
            if callable(on_output_config_fallback):
                on_output_config_fallback(notice)
            else:
                print(notice)
        except Exception:
            pass
        request = build_converse_request(
            model_name,
            messages,
            provider=provider,
            send_tools=send_tools,
            core=core,
            prompt_cache=False,
        )
        result = _run_converse_round(
            client,
            request,
            core=core,
            on_output_config_fallback=on_output_config_fallback,
        )
        _MODELS_WITHOUT_CACHE_POINTS.add(model_name)
        return result


def _run_converse_round(
    client: Any,
    request: dict[str, Any],
    *,
    core: Any = None,
    on_output_config_fallback: Optional[Any] = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Send one built Converse request and assemble the round result."""
    stream_fn = getattr(client, "converse_stream", None)
    if callable(stream_fn):
        response = stream_fn(**request)
        events = (
            response.get("stream")
            if isinstance(response, dict)
            else getattr(response, "stream", None)
        )
        if events is None:
            raise RuntimeError(_("Bedrock Converse stream is unavailable."))
        assembler = _StreamAssembler(core=core)
        for event in iter_until_stopped(events, core):
            assembler.feed(event)
        assistant_text, tool_calls_list = assembler.finish()
        if stream_stop_requested(core):
            # Stopped while streaming: the loop above already closed
            # the event stream. The result is partial, so publish
            # neither its usage nor its stop-reason notice; an
            # abandoned worker must not overwrite the next turn's
            # usage snapshot on the shared core.
            return assistant_text, tool_calls_list
        _notify_stop_reason(assembler.stop_reason, on_output_config_fallback)
        _record_usage(core, assembler.usage)
        _publish_converse_blocks(core, assembler.native_blocks)
        return assistant_text, tool_calls_list

    response = client.converse(**request)
    (
        assistant_text,
        tool_calls_list,
        stop_reason,
        usage,
        native_blocks,
    ) = _assemble_converse_response(response)
    if stream_stop_requested(core):
        # The blocking call returned after a Stop: same publication
        # guard as the streaming path above.
        return assistant_text, tool_calls_list
    _notify_stop_reason(stop_reason, on_output_config_fallback)
    _record_usage(core, usage)
    _publish_converse_blocks(core, native_blocks)
    return assistant_text, tool_calls_list


def bedrock_converse_simple_text(
    client: Any,
    model_name: str,
    *,
    system_prompt: str = "",
    user_prompt: str = "",
    max_tokens: int = 1024,
    temperature: float | None = None,
) -> tuple[str, dict[str, int]]:
    """One-shot text completion through the Converse API (no tools).

    Used by auxiliary callers (profile generation, sub-agents, skill
    objects) whose client is the boto3 bedrock-runtime client on this
    route. Returns the text and an OpenAI-shaped usage dict.
    """
    request: dict[str, Any] = {
        "modelId": model_name,
        "messages": [{"role": "user", "content": [{"text": user_prompt}]}],
        "inferenceConfig": {"maxTokens": int(max_tokens)},
    }
    if system_prompt:
        request["system"] = [{"text": system_prompt}]
    if temperature is not None:
        request["inferenceConfig"]["temperature"] = temperature
    response = client.converse(**request)
    assistant_text, _tool_calls, _stop_reason, usage, _native = (
        _assemble_converse_response(response)
    )
    openai_usage: dict[str, int] = {}
    if usage:
        openai_usage = {
            "prompt_tokens": usage.get("input_tokens", 0),
            "completion_tokens": usage.get("output_tokens", 0),
            "total_tokens": usage.get(
                "total_tokens",
                usage.get("input_tokens", 0) + usage.get("output_tokens", 0),
            ),
        }
    return assistant_text, openai_usage


__all__ = [
    "bedrock_converse_chat_with_tools",
    "bedrock_converse_simple_text",
    "build_converse_request",
    "build_converse_tool_config",
    "make_bedrock_converse_client",
    "messages_to_converse",
]
