from __future__ import annotations

import json
import sys
import time
import uuid
from typing import Any

from ..env_utils import env_get
from ..llm_image_helpers import build_image_default_prompt
from ..i18n import _

from .. import tools
from ..reasoning_display import show_reasoning
from ..runtime.stream_renderer import StreamCallbacks
from .gemini_api_mode import gemini_api_mode
from ..llm_helpers import (
    iter_until_stopped,
    stream_stop_requested,
    stream_terminal_event,
)


def _vertex_debug(event: str, **fields: Any) -> None:
    """Emit opt-in timing diagnostics for Gemini/Vertex requests."""
    value = (env_get("UAGENT_DEBUG_VERTEXAI") or "").strip().lower()
    if value not in {"1", "true", "yes", "on"}:
        return
    details = " ".join(f"{key}={val}" for key, val in fields.items())
    print(f"[VERTEX_DEBUG] {event} {details}".rstrip(), file=sys.stderr, flush=True)


def _is_vertexai_client(client: Any, provider: str) -> bool:
    """Detect Vertex/Enterprise clients before adding Developer-only options."""
    if (provider or "").strip().lower() in {"vertex", "vertexai"}:
        return True

    candidates = [client, getattr(client, "_api_client", None)]
    for candidate in candidates:
        if candidate is None:
            continue
        for attr in ("vertexai", "_vertexai", "is_vertexai"):
            if getattr(candidate, attr, False) is True:
                return True
        config = getattr(candidate, "_config", None)
        if getattr(config, "vertexai", False) is True:
            return True
        for endpoint_holder in (
            candidate,
            getattr(candidate, "_http_options", None),
            getattr(candidate, "http_options", None),
        ):
            base_url = str(getattr(endpoint_holder, "base_url", "") or "").lower()
            if "aiplatform.googleapis.com" in base_url:
                return True
    return False


_GEMINI_INITIAL_TOOL_NAMES = frozenset(
    {"tool_catalog", "tool_load", "unload_tool", "human_ask"}
)


def _gemini_round_tool_specs(
    tool_specs: list[dict[str, Any]], *, core: Any, provider: str
) -> list[dict[str, Any]]:
    """Expose discovery tools first so Gemini uses catalog instead of guessing."""
    if (provider or "").strip().lower() not in {"gemini", "vertexai"}:
        return tool_specs
    if core is None or getattr(core, "_gemini_tool_catalog_ready", False):
        return tool_specs
    initial = [
        spec
        for spec in tool_specs
        if isinstance(spec, dict)
        and str((spec.get("function") or {}).get("name") or "")
        in _GEMINI_INITIAL_TOOL_NAMES
    ]
    # Embedded mode may not register management tools; do not make the model
    # tool-less in that mode.
    return initial or tool_specs


def _build_gemini_tool_config(
    gemini_types: Any, *, initial_discovery_round: bool, vertexai: bool
) -> Any:
    """Build compatible tool config without dropping Developer-only flags."""
    kwargs: dict[str, Any] = {}
    if initial_discovery_round:
        kwargs["function_calling_config"] = gemini_types.FunctionCallingConfig(
            mode="ANY", allowed_function_names=["tool_catalog"]
        )
    if not vertexai:
        # Built-in Google Search plus function calling requires this flag on
        # the Gemini Developer API. Vertex Enterprise rejects the field.
        kwargs["include_server_side_tool_invocations"] = True
    if not kwargs:
        return None
    try:
        return gemini_types.ToolConfig(**kwargs)
    except Exception:
        return None


# -----------------------------
# Gemini JSON Schema 変換（修正版）
# -----------------------------
def _gemini_map_type(t: str) -> str:
    """JSON Schema/OpenAPI の type を google-genai の enum 表記へ正規化する。"""
    if not t:
        return "TYPE_UNSPECIFIED"
    u = str(t).strip()
    if not u:
        return "TYPE_UNSPECIFIED"

    u_up = u.upper()
    if u_up in (
        "TYPE_UNSPECIFIED",
        "STRING",
        "NUMBER",
        "INTEGER",
        "BOOLEAN",
        "ARRAY",
        "OBJECT",
        "NULL",
    ):
        return u_up

    m = {
        "string": "STRING",
        "number": "NUMBER",
        "integer": "INTEGER",
        "boolean": "BOOLEAN",
        "array": "ARRAY",
        "object": "OBJECT",
        "null": "NULL",
    }
    return m.get(u.lower(), "TYPE_UNSPECIFIED")


def _sanitize_gemini_parameters(params: Any) -> Any:
    """TOOL_SPEC の JSON Schema(parameters) を Gemini(FunctionDeclaration.parameters) 互換へ変換する。"""
    if not params or not isinstance(params, dict):
        return {"type": "OBJECT", "properties": {}}

    _ALLOW_KEYS = {
        "type",
        "description",
        "enum",
        "items",
        "properties",
        "required",
        "nullable",
        "format",
    }

    def _is_null_schema(s: Any) -> bool:
        if not isinstance(s, dict):
            return False
        t = s.get("type")
        if t == "null" or t == "NULL":
            return True
        if isinstance(t, list) and any(str(x).lower() == "null" for x in t):
            return True
        return False

    def _collapse_nullable_union(schema: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        nullable = False
        out = dict(schema)

        t = out.get("type")
        if isinstance(t, list):
            ts = [str(x) for x in t if x is not None]
            has_null = any(x.lower() == "null" for x in ts)
            non_null = [x for x in ts if x.lower() != "null"]
            if has_null:
                nullable = True
                if len(non_null) >= 1:
                    out["type"] = non_null[0]
                else:
                    out["type"] = "null"

        for key in ("anyOf", "oneOf"):
            variants = out.get(key)
            if not isinstance(variants, list) or not variants:
                continue

            non_null_vars = [v for v in variants if not _is_null_schema(v)]
            has_null = len(non_null_vars) != len(variants)

            if (
                has_null
                and len(non_null_vars) == 1
                and isinstance(non_null_vars[0], dict)
            ):
                nullable = True
                base = dict(non_null_vars[0])

                for mk in ("description", "enum", "format"):
                    if mk in out and mk not in base:
                        base[mk] = out[mk]

                out.pop(key, None)
                out = {**out, **base}
                break

        return out, nullable

    def _sanitize(obj: Any) -> Any:
        if isinstance(obj, dict):
            src = {k: v for k, v in obj.items() if not str(k).startswith("$")}
            src.pop("additionalProperties", None)
            src.pop("additional_properties", None)

            src, nullable_from_union = _collapse_nullable_union(src)

            dst: dict[str, Any] = {}

            t = src.get("type")
            if isinstance(t, str):
                dst["type"] = _gemini_map_type(t)
            elif t is None:
                if "properties" in src:
                    dst["type"] = "OBJECT"
                elif "items" in src:
                    dst["type"] = "ARRAY"
                else:
                    dst["type"] = "TYPE_UNSPECIFIED"
            else:
                dst["type"] = "TYPE_UNSPECIFIED"

            if src.get("nullable") is True or nullable_from_union:
                dst["nullable"] = True

            for k in ("description", "format"):
                v = src.get(k)
                if isinstance(v, str) and v:
                    dst[k] = v

            v_enum = src.get("enum")
            if isinstance(v_enum, list) and v_enum:
                dst["enum"] = v_enum

            v_req = src.get("required")
            if isinstance(v_req, list) and v_req:
                dst["required"] = [str(x) for x in v_req if isinstance(x, (str, int))]

            props = src.get("properties")
            if isinstance(props, dict):
                new_props: dict[str, Any] = {}
                for pk, pv in props.items():
                    if not isinstance(pk, str) or not pk:
                        continue
                    new_props[pk] = _sanitize(pv)
                dst["properties"] = new_props

            items = src.get("items")
            if isinstance(items, dict):
                dst["items"] = _sanitize(items)
            elif isinstance(items, list):
                dst["items"] = _sanitize(items[0]) if items else {"type": "STRING"}

            dst = {k: v for k, v in dst.items() if k in _ALLOW_KEYS}
            return dst

        if isinstance(obj, list):
            return [_sanitize(x) for x in obj]

        return obj

    out = _sanitize(params)

    if not isinstance(out, dict):
        return {"type": "OBJECT", "properties": {}}
    if out.get("type") != "OBJECT":
        return {"type": "OBJECT", "properties": {}}
    if "properties" not in out or not isinstance(out.get("properties"), dict):
        out["properties"] = {}

    # Gemini requires that every key in "required" exists in "properties".
    # Remove dangling required entries to avoid 400 INVALID_ARGUMENT.
    v_req = out.get("required")
    if isinstance(v_req, list):
        valid_keys = set(out.get("properties", {}).keys())
        out["required"] = [k for k in v_req if k in valid_keys]

    return out


# -----------------------------
# Reasoning / Verbosity (Gemini)
# -----------------------------

_GEMINI_THINKING_LEVELS = {"minimal", "low", "medium", "high"}
_GEMINI_VERBOSITY_LEVELS = {"low", "medium", "high"}


def _normalize_reasoning_env(value: str | None) -> str:
    v = (value or "off").strip().lower()
    m = {
        "0": "off",
        "1": "low",
        "2": "medium",
        "3": "high",
        "unset": "off",
        "none": "off",
    }
    v = m.get(v, v)
    if v in {"off", "auto", "minimal", "low", "medium", "high", "xhigh"}:
        return v
    return "off"


def _normalize_verbosity_env(value: str | None) -> str:
    v = (value or "off").strip().lower()
    m = {
        "0": "off",
        "1": "low",
        "2": "medium",
        "3": "high",
        "unset": "off",
        "none": "off",
    }
    v = m.get(v, v)
    if v in {"off", "low", "medium", "high"}:
        return v
    return "off"


def _extract_latest_user_text(messages: list[dict[str, Any]]) -> str:
    for m in reversed(messages or []):
        if not isinstance(m, dict):
            continue
        if m.get("role") != "user":
            continue
        c = _message_content_text(m)
        if c.strip():
            return c
    return ""


def _message_content_text(message: dict[str, Any]) -> str:
    """Normalize message content to plain text for Gemini helpers."""
    c = message.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts: list[str] = []
        for item in c:
            if isinstance(item, dict):
                t = item.get("type")
                if t in ("text", "input_text", "output_text"):
                    txt = item.get("text")
                    if isinstance(txt, str) and txt.strip():
                        parts.append(txt)
            elif isinstance(item, str) and item.strip():
                parts.append(item)
        if parts:
            return "\n".join(parts)
    if c is None:
        return ""
    return str(c)


def _normalize_gemini_content_turns(
    contents: list[Any], gemini_types: Any
) -> tuple[list[Any], bool]:
    """Normalize provider contents before sending them to Gemini/Vertex.

    The API requires user/model turns and rejects a request ending in a model
    turn. Reconstructing history from tool calls can also create adjacent model
    turns, so repair those locally instead of waiting for a 400 response.
    """
    normalized: list[Any] = []
    repaired = False

    def role_name(content: Any) -> str:
        role = getattr(content, "role", None)
        role = getattr(role, "value", role)
        text = str(role or "").strip().lower()
        if text == "user" or text.endswith(".user"):
            return "user"
        if text == "model" or text.endswith(".model"):
            return "model"
        if text == "tool" or text.endswith(".tool"):
            return "tool"
        return ""

    for content in contents:
        parts = getattr(content, "parts", None)
        role = role_name(content)
        if (
            not isinstance(parts, list)
            or not parts
            or role not in {"user", "model", "tool"}
        ):
            repaired = True
            continue
        parts = [part for part in parts if part is not None]
        if not parts:
            repaired = True
            continue
        try:
            content.parts = parts
        except Exception:
            pass
        if normalized and role_name(normalized[-1]) == role:
            try:
                normalized[-1].parts.extend(parts)
                repaired = True
                continue
            except Exception:
                repaired = True
        normalized.append(content)

    # A model turn cannot start a standalone GenerateContent request. This
    # situation indicates stale/incomplete history, so discard the prefix.
    while normalized and role_name(normalized[0]) == "model":
        normalized.pop(0)
        repaired = True

    if not normalized or role_name(normalized[-1]) not in {"user", "tool"}:
        normalized.append(
            gemini_types.Content(
                role="user", parts=[gemini_types.Part(text="Continue.")]
            )
        )
        repaired = True

    return normalized, repaired


# Gemini API PDF limits for the whole request (docs: Document
# understanding, "up to 1000 pages in a single request"; inline data is
# 100 MB per request).  The page budget is attachment_routing.pdf_page_limit
# (1000 unless UAGENT_ATTACHMENT_NATIVE_MAX_PAGES lowers it), the same
# value that caps one file; across the conversation the newest PDFs are
# kept within the budgets.
_REQUEST_PDF_BYTE_BUDGET = 48 * 1024 * 1024


def _request_pdf_allowance(
    messages: list[dict[str, Any]], model_name: str = "", provider: str = "gemini"
) -> set[int]:
    """ids of the PDF attachments that fit this request's budgets."""
    from ..attachment_routing import request_pdf_allowance_for

    name = (provider or "").strip().lower()
    if name not in {"gemini", "vertexai"}:
        name = "gemini"
    return request_pdf_allowance_for(messages, name, model_name)


def _attachment_to_gemini_part(
    att: dict[str, Any], pdf_allowed: set[int] | None = None
) -> Any | None:
    """Convert an attachment dict to a Gemini image, audio, video or PDF Part.

    A PDF is sent only when the shared routing sent it natively (see
    :func:`attachment_routing.pdf_attachment_data`) and, given
    ``pdf_allowed`` (from :func:`_request_pdf_allowance`), it fits the
    request's budgets.  Without ``pdf_allowed`` no PDF is sent.
    """

    if not isinstance(att, dict):
        return None
    # The shared attachment routing decided this one goes by path only
    # (attachment_routing.route_attachment): never send it natively.
    if att.get("native") is False:
        return None

    att_mime = str(att.get("mime") or "").strip().lower()
    if att_mime == "application/pdf":
        from ..attachment_routing import pdf_attachment_data

        found = pdf_attachment_data(att)
        if found is None or pdf_allowed is None or id(att) not in pdf_allowed:
            return None
        try:
            import base64

            from google.genai import types as gemini_types  # lazy

            return gemini_types.Part.from_bytes(
                data=base64.b64decode(found[0]), mime_type="application/pdf"
            )
        except Exception:
            return None

    try:
        import base64
        import mimetypes
        from pathlib import Path
        from google.genai import types as gemini_types  # lazy
    except Exception:
        return None

    mime = (
        str(
            att.get("mime")
            or att.get("mime_type")
            or att.get("content_type")
            or att.get("type")
            or ""
        )
        .strip()
        .lower()
    )

    def _normalize_mime(m: str, path: str | None = None) -> str:
        mm = (m or "").strip().lower()
        if mm.startswith(("image/", "audio/", "video/")):
            return mm
        if mm == "image":
            mm = ""
        if mm == "audio":
            mm = ""
        if path:
            guessed, mime_subtype = mimetypes.guess_type(path)
            if isinstance(guessed, str) and guessed.startswith(
                ("image/", "audio/", "video/")
            ):
                return guessed
            suffix = Path(path).suffix.lower()
            if suffix in (".jpg", ".jpeg"):
                return "image/jpeg"
            if suffix == ".png":
                return "image/png"
            if suffix == ".webp":
                return "image/webp"
            if suffix == ".gif":
                return "image/gif"
            if suffix == ".mp3":
                return "audio/mp3"
            if suffix == ".wav":
                return "audio/wav"
            if suffix in (".ogg", ".oga"):
                return "audio/ogg"
            if suffix in (".m4a", ".aac"):
                return "audio/aac"
            if suffix == ".flac":
                return "audio/flac"
            if suffix == ".mp4":
                return "video/mp4"
            if suffix == ".mov":
                return "video/quicktime"
            if suffix == ".webm":
                return "video/webm"
            if suffix in (".mpeg", ".mpg"):
                return "video/mpeg"
        return "image/png"

    data_url = att.get("data_url") or att.get("dataUrl") or att.get("data")
    if not (isinstance(data_url, str) and data_url.startswith("data:")):
        b64 = att.get("data_base64") or att.get("base64")
        if isinstance(b64, str) and b64:
            mime = str(att.get("mime") or "image/png")
            data_url = f"data:{mime};base64,{b64}"
    if isinstance(data_url, str) and data_url.startswith("data:"):
        try:
            header, b64 = data_url.split(",", 1)
            data_mime = header[5:].split(";", 1)[0].strip()
            if (
                data_mime
                and not data_mime.lower().startswith(("image/", "audio/", "video/"))
                and mime
                and not mime.startswith(("image/", "audio/", "video/"))
                and mime not in ("image", "audio", "video")
            ):
                # Only supported media go this way (PDFs are handled above);
                # never relabel another type as an image.
                return None
            payload = base64.b64decode(b64)
            return gemini_types.Part.from_bytes(
                data=payload,
                mime_type=_normalize_mime(data_mime or mime),
            )
        except Exception:
            pass

    path = (
        att.get("saved_path")
        or att.get("path")
        or att.get("file_path")
        or att.get("url")
    )
    if not isinstance(path, str) or not path.strip():
        return None
    path = path.strip()

    if not mime.startswith(("image/", "audio/", "video/")) and mime not in (
        "image",
        "audio",
        "video",
        "",
    ):
        return None

    try:
        p = Path(path)
        if not p.exists() or not p.is_file():
            return None
        if p.stat().st_size > 10_000_000:
            return None
        return gemini_types.Part.from_bytes(
            data=p.read_bytes(),
            mime_type=_normalize_mime(mime, str(p)),
        )
    except Exception:
        return None


def _choose_auto_thinking_level(user_text: str) -> str:
    t = (user_text or "").strip()
    n = len(t)

    # Light heuristics (keep local; avoid importing uagent_llm to prevent circular deps).
    tl = t.lower()
    keywords = (
        "why",
        "explain",
        "analyze",
        "analysis",
        "compare",
        "design",
        "plan",
        "strategy",
        "debug",
        "refactor",
        "optimize",
        "architecture",
        "tradeoff",
        "pros",
        "cons",
        "root cause",
        "root cause",
        "investigation",
        "analysis",
        "design",
        "comparison",
        "policy",
        "strategy",
        "optimization",
        "debugging",
        "implementation",
        "fix",
        "improvement",
    )

    if any(k in tl for k in keywords):
        # If explicitly asking for analysis/design/debug, start from at least 'low'.
        if n >= 900:
            return "high"
        if n >= 450:
            return "medium"
        return "low"

    if n >= 900:
        return "medium"
    if n >= 450:
        return "low"
    return "minimal"


def _model_uses_thinking_budget(model_name: str) -> bool:
    # llmcapa 0.5.25 (google-genai spec): thinking_control.kind takes
    # precedence over the legacy supports_thinking_budget flag.
    try:
        from uagent.llmcapa_util import current_provider, get_thinking_control

        control = get_thinking_control(model_name, current_provider() or "gemini")
        if isinstance(control, dict) and control:
            kind = str(control.get("kind") or "").strip().lower()
            param = str(control.get("parameter") or "").strip().lower()
            if kind == "budget" or param == "thinking_budget":
                return True
            if kind or param:
                return False
    except Exception:
        pass
    try:
        from uagent.llmcapa_util import get_capability, current_provider

        cap = get_capability(model_name, current_provider() or "gemini")
        if cap is not None:
            return bool(getattr(cap, "supports_thinking_budget", False))
    except Exception:
        pass
    mn = (model_name or "").lower()
    return "2.5" in mn


def _llmcapa_reasoning_levels(model_name: str) -> set[str] | None:
    """Return llmcapa-advertised reasoning levels for a Gemini model.

    llmcapa 0.5.25 (google-genai spec) advertises discrete levels via
    ``thinking_level_values`` (e.g. Gemini 3) instead of
    ``reasoning_effort_values``. Prefer the new field, fall back to the
    legacy one, and finally to the ``supports_reasoning`` flag.
    """
    try:
        from uagent.llmcapa_util import (
            current_provider,
            get_capability,
            get_reasoning_effort_values,
            get_thinking_level_values,
        )

        prov = current_provider() or "gemini"
        try:
            levels = get_thinking_level_values(model_name, prov)
        except Exception:
            levels = None
        values = levels if levels else get_reasoning_effort_values(model_name, prov)
        if values is not None:
            cleaned = {
                str(value).strip().lower()
                for value in values
                if str(value).strip()
                and str(value).strip().lower() not in ("none", "off")
            }
            if cleaned:
                return cleaned
            # Advertised but no usable level: treat as non-reasoning.
            return set()
        cap = get_capability(model_name, prov)
        if cap is None:
            return None
        return set() if not bool(getattr(cap, "supports_reasoning", False)) else None
    except Exception:
        return None


def _build_thinking_config(
    *,
    gemini_types: Any,
    model_name: str,
    reasoning_mode: str,
    user_text_for_auto: str,
) -> Any:
    """Map UAGENT_REASONING -> google-genai ThinkingConfig.

    Model family:
    - Gemini 2.5: use thinking_budget
    - Gemini 3.x: use thinking_level

    Policy:
    - off/unset: for 2.5 => thinking_budget=0 (disable). for others => return None.
    - auto: choose MINIMAL/LOW/MEDIUM/HIGH
    - xhigh: round to HIGH
    - include_thoughts: True by default (can be opted out via UAGENT_GEMINI_INCLUDE_THOUGHTS=0/false)
    """
    rm = (reasoning_mode or "").strip().lower()
    use_budget = _model_uses_thinking_budget(model_name)

    # Opt-out logic for include_thoughts (defaults to True)
    inc_thoughts_env = (env_get("UAGENT_GEMINI_INCLUDE_THOUGHTS") or "").strip().lower()
    include_thoughts = inc_thoughts_env not in ("0", "false", "no", "off")

    if not rm or rm == "off":
        # Gemini 2.5: explicitly disable thinking with thinking_budget=0.
        if use_budget:
            return gemini_types.ThinkingConfig(
                thinking_budget=0,
                include_thoughts=False,
            )
        return None

    if rm == "auto":
        rm = _choose_auto_thinking_level(user_text_for_auto)

    if rm == "xhigh":
        rm = "high"

    # ``minimal`` is an agent-side convenience level. Use llmcapa's
    # advertised values so unsupported values are never sent to Gemini.
    advertised_levels = _llmcapa_reasoning_levels(model_name)
    if advertised_levels is not None:
        if not advertised_levels:
            return None
        if rm == "minimal" or rm not in advertised_levels:
            # NOTE: sorted()[0] is alphabetical (high < low < medium), so
            # pick the weakest known level in strength order when "low"
            # is absent instead of accidentally picking "high".
            _level_order = ("minimal", "low", "medium", "high", "max", "xhigh")
            if "low" in advertised_levels:
                rm = "low"
            else:
                rm = next(
                    (lv for lv in _level_order if lv in advertised_levels),
                    sorted(advertised_levels)[0],
                )
    elif rm == "minimal":
        # Unknown models must not receive the least portable Gemini value.
        rm = "low"

    if use_budget:
        # NOTE: budget values are conservative defaults.
        budget_map = {
            "minimal": 128,
            "low": 512,
            "medium": 2048,
            "high": 4096,
        }
        budget = budget_map.get(rm)
        if budget is None:
            return None
        return gemini_types.ThinkingConfig(
            thinking_budget=budget,
            include_thoughts=include_thoughts,
        )

    if rm not in _GEMINI_THINKING_LEVELS:
        return None

    # Gemini 3+: thinking_level
    return gemini_types.ThinkingConfig(
        thinking_level=rm,
        include_thoughts=include_thoughts,
    )


def _verbosity_to_max_output_tokens(
    verbosity_mode: str,
    model_id: str | None = None,
    provider: str = "gemini",
) -> int | None:
    """Resolve Gemini's model-clamped cap using the shared verbosity policy."""
    from ..llmcapa_util import resolve_max_output_tokens

    return resolve_max_output_tokens(
        model_id,
        provider,
        default=65536,
        provider_env_names=("UAGENT_GEMINI_MAX_OUTPUT_TOKENS",),
        verbosity=verbosity_mode,
    )


def _verbosity_to_instruction(verbosity_mode: str) -> str | None:
    vm = (verbosity_mode or "").strip().lower()
    if not vm or vm == "off":
        return None

    if vm == "low":
        return "Verbosity=low: be concise; avoid extra explanation unless asked."
    if vm == "medium":
        return "Verbosity=medium: normal level of detail; include key steps."
    if vm == "high":
        return "Verbosity=high: be detailed; explain reasoning at a high level; include important edge cases."

    return None


def client_has_vertexai_interactions_path(client: Any) -> bool:
    """Return False for a Vertex AI client that has no project.

    The Interactions API on Vertex AI lives only under
    ``projects/{project}/locations/{location}/interactions``. A client in
    Express mode (API key, no project) sends ``/v1beta1/interactions``
    instead, which returns 404. The client is what builds the URL, so it is
    checked directly rather than re-deriving the configuration from the
    environment. Gemini API clients and unknown client shapes return True.
    """
    api_client = getattr(client, "_api_client", None)
    if api_client is None or getattr(api_client, "vertexai", False) is not True:
        return True
    return bool(getattr(api_client, "project", None))


def gemini_chat_with_tools(
    client: Any,
    model_name: str,
    messages: list[dict[str, Any]],
    cached_content: str = None,
    stream: bool = False,
    core: Any = None,
    force_thinking_level: str | None = None,
    send_tools: bool = True,
    provider: str = "gemini",
    callbacks: StreamCallbacks | None = None,
    raise_early_errors: bool = False,
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Run one Gemini/Vertex turn through its configured Google API transport.

    A stream that fails normally ends with the error as text. With
    ``raise_early_errors`` a failure before any answer is raised instead, so the
    caller can recover from it.
    """

    api_mode = gemini_api_mode(model_name, provider)
    if api_mode == "interactions" and not client_has_vertexai_interactions_path(client):
        # Express mode can be missed by the environment check in
        # gemini_api_mode(); the client is authoritative for the URL.
        api_mode = "generate_content"
    if api_mode == "interactions":
        from .llm_gemini_interactions import gemini_interactions_chat_with_tools

        return gemini_interactions_chat_with_tools(
            client,
            model_name,
            messages,
            stream=stream,
            core=core,
            force_thinking_level=force_thinking_level,
            send_tools=send_tools,
            provider=provider,
            callbacks=callbacks,
        )

    callbacks = callbacks or StreamCallbacks()
    try:
        from google import genai  # lazy
        from google.genai import types as gemini_types
    except Exception:
        genai = None
        gemini_types = None
    if genai is None or gemini_types is None:
        raise RuntimeError(
            _(
                "google-genai could not be imported (pip install google-genai is required)."
            )
        )

    # OpenAIの環境変数命名規則（UAGENT_OPENAI_WEB_SEARCH）に合わせ、
    # Gemini用の組み込みWeb検索有効化環境変数を UAGENT_GEMINI_WEB_SEARCH とします。
    use_google_search_env = (env_get("UAGENT_GEMINI_WEB_SEARCH") or "").strip().lower()
    if use_google_search_env == "":
        use_google_search = True
    else:
        use_google_search = use_google_search_env in ("1", "true", "yes", "on")

    tools_list: list[Any] = []

    from ..runtime.execution_broker import (
        computer_use_allowed,
        is_computer_use_tool_spec,
    )

    _computer_use_allowed = computer_use_allowed()
    native_tool = (
        getattr(core, "computer_use_native_tool", None)
        if core is not None and _computer_use_allowed
        else None
    )
    if (
        getattr(core, "computer_use_runtime", None) is None
        and isinstance(native_tool, dict)
        and "computer_use" in native_tool
    ):
        tools_list.append(native_tool)

    if send_tools:
        context_tool_specs = getattr(core, "context_tool_specs", None)
        tool_specs = list(
            context_tool_specs
            if context_tool_specs is not None
            else (tools.get_tool_specs() or [])
        )
        if not _computer_use_allowed:
            tool_specs = [
                spec for spec in tool_specs if not is_computer_use_tool_spec(spec)
            ]
    else:
        tool_specs = []
    if (
        core is not None
        and _computer_use_allowed
        and getattr(core, "computer_use_runtime", None) is not None
    ):
        from ..computer_use.native import local_computer_tool_spec

        if not any(
            (spec.get("function", {}).get("name") == "computer")
            for spec in tool_specs
            if isinstance(spec, dict)
        ):
            tool_specs = list(tool_specs)
            tool_specs.append(local_computer_tool_spec())
    if not isinstance(tool_specs, list):
        tool_specs = []

    initial_discovery_round = (
        (provider or "").strip().lower() in {"gemini", "vertexai"}
        and core is not None
        and not getattr(core, "_gemini_tool_catalog_ready", False)
        and any(
            isinstance(spec, dict)
            and str((spec.get("function") or {}).get("name") or "") == "tool_catalog"
            for spec in tool_specs
        )
    )
    tool_specs = _gemini_round_tool_specs(tool_specs, core=core, provider=provider)

    # Cached content cannot be combined with request-level tools/tool_config.
    # Do not let a stale cache silently disable the forced first-round
    # discovery call.
    if initial_discovery_round and cached_content:
        _vertex_debug(
            "cache_bypass_for_discovery",
            provider=provider,
            model=model_name,
        )
        cached_content = None

    # Keep the discovery request function-only. Gemini/Vertex built-in tools
    # can otherwise interfere with the forced catalog function call.
    if use_google_search and not initial_discovery_round:
        try:
            tools_list.append(
                gemini_types.Tool(google_search=gemini_types.GoogleSearch())
            )
        except Exception:
            tools_list.append({"google_search": {}})

        # Keep local tools enabled, but exclude the local DuckDuckGo web search
        # when Gemini built-in Google Search is active.
        tool_specs = [
            spec
            for spec in tool_specs
            if not (
                isinstance(spec, dict)
                and isinstance(spec.get("function"), dict)
                and str((spec.get("function") or {}).get("name") or "").strip()
                == "search_web"
            )
        ]

    func_decls: list[gemini_types.FunctionDeclaration] = []

    for spec in tool_specs:
        if not isinstance(spec, dict):
            continue
        fn = spec.get("function", {})
        if not isinstance(fn, dict):
            continue

        name = fn.get("name")
        if not isinstance(name, str) or not name:
            continue

        desc = fn.get("description", "")
        if not isinstance(desc, str):
            desc = str(desc)

        raw_params = fn.get("parameters", {})
        if not isinstance(raw_params, dict):
            raw_params = {"type": "object", "properties": {}}

        params = _sanitize_gemini_parameters(raw_params)

        func_decls.append(
            gemini_types.FunctionDeclaration(
                name=name,
                description=desc,
                parameters=params,
            )
        )

    if func_decls:
        tools_list.append(gemini_types.Tool(function_declarations=func_decls))

    system_instruction_parts: list[str] = []
    contents: list[gemini_types.Content] = []

    # Defaults to avoid NameError if early errors occur before we compute them.
    thinking_cfg = None
    max_output_tokens = None

    def _try_content_from_dump(d: Any) -> Any:
        if not isinstance(d, dict):
            return None
        try:
            mv = getattr(gemini_types.Content, "model_validate", None)
            if callable(mv):
                return mv(d)
        except Exception:
            pass
        try:
            return gemini_types.Content(**d)
        except Exception:
            return None

    def _append(role: str, part: gemini_types.Part) -> None:
        # Gemini generate_content accepts only user/model content roles.
        # Function responses are represented by a function_response Part, but
        # must be wrapped in a user Content (the SDK/API rejects role="tool").
        gemini_role = role
        if role == "assistant":
            gemini_role = "model"
        elif role == "tool":
            gemini_role = "user"

        last_role = getattr(contents[-1], "role", None) if contents else None
        last_role = getattr(last_role, "value", last_role)
        if contents and str(last_role).lower() == gemini_role.lower():
            try:
                contents[-1].parts.append(part)
                return
            except Exception:
                pass
        contents.append(gemini_types.Content(role=gemini_role, parts=[part]))

    def _emit_stream_delta(delta_text: str) -> None:
        if not delta_text:
            return
        if callable(callbacks.on_delta):
            try:
                callbacks.on_delta(delta_text)
                return
            except Exception:
                pass
        try:
            if core is not None and bool(getattr(core, "_is_web", False)):
                lm = getattr(core, "log_message", None)
                if callable(lm):
                    lm({"type": "assistant_stream_delta", "delta": delta_text})
                    return
        except Exception:
            pass
        _psd = getattr(core, "print_stream_delta", None) if core is not None else None
        if callable(_psd):
            _psd(delta_text)
        else:
            print(delta_text, end="", flush=True)

    pdf_allowed = _request_pdf_allowance(messages, model_name, provider)

    for m in messages:
        if not isinstance(m, dict):
            continue

        role = m.get("role")
        content = _message_content_text(m).strip()

        if role == "system":
            if content:
                system_instruction_parts.append(content)
            continue

        if role == "assistant":
            gemini_dump = m.get("_gemini_content")
            cobj = _try_content_from_dump(gemini_dump)
            if cobj is not None:
                contents.append(cobj)
                continue

            tool_calls = m.get("tool_calls") or []
            has_tool_calls = isinstance(tool_calls, list) and bool(tool_calls)

            if content and not has_tool_calls:
                _append("model", gemini_types.Part(text=content))

            if has_tool_calls:
                first_fc = True
                for tc in tool_calls:
                    if not isinstance(tc, dict):
                        continue
                    fnc = tc.get("function") or {}
                    if not isinstance(fnc, dict):
                        continue
                    fc_name = fnc.get("name")
                    if not isinstance(fc_name, str) or not fc_name:
                        continue
                    fc_id = tc.get("id")
                    args_str = fnc.get("arguments") or "{}"
                    try:
                        parsed = (
                            json.loads(args_str)
                            if isinstance(args_str, str)
                            else args_str
                        )
                        args_obj = parsed if isinstance(parsed, dict) else {}
                    except Exception:
                        args_obj = {}

                    fc_dict = {"name": fc_name, "args": args_obj}
                    if isinstance(fc_id, str) and fc_id:
                        fc_dict["id"] = fc_id

                    if first_fc:
                        try:
                            part_fc = gemini_types.Part(
                                function_call=fc_dict,
                                thought_signature="skip_thought_signature_validator",
                            )
                        except Exception:
                            part_fc = gemini_types.Part(function_call=fc_dict)
                        first_fc = False
                    else:
                        try:
                            part_fc = gemini_types.Part(function_call=fc_dict)
                        except Exception:
                            part_fc = gemini_types.Part(function_call=fc_dict)

                    _append("model", part_fc)
            continue

        if role == "user":
            user_parts: list[Any] = []
            attachments = m.get("attachments")
            has_attachments = isinstance(attachments, list) and bool(attachments)

            if not content and has_attachments:
                content = build_image_default_prompt("describe")

            if content:
                user_parts.append(gemini_types.Part(text=content))

            if has_attachments:
                for att in attachments:
                    part = _attachment_to_gemini_part(att, pdf_allowed)
                    if part is not None:
                        user_parts.append(part)

            if user_parts:
                for part in user_parts:
                    _append("user", part)
            continue

        if role == "tool":
            tool_name = m.get("name") or "tool"
            if not isinstance(tool_name, str) or not tool_name:
                tool_name = "tool"
            tool_call_id = m.get("tool_call_id")

            resp_obj: dict[str, Any]
            if content:
                try:
                    parsed = json.loads(content)
                    resp_obj = (
                        parsed if isinstance(parsed, dict) else {"content": content}
                    )
                except Exception:
                    resp_obj = {"content": content}
            else:
                resp_obj = {"content": ""}

            if isinstance(resp_obj, dict) and resp_obj.get("screenshot_data"):
                resp_obj = {
                    "content": [
                        {
                            "inline_data": {
                                "mime_type": resp_obj.get(
                                    "screenshot_media_type", "image/png"
                                ),
                                "data": resp_obj["screenshot_data"],
                            }
                        }
                    ],
                    "success": resp_obj.get("success", False),
                }
            try:
                fr_dict = {"name": tool_name, "response": resp_obj}
                if isinstance(tool_call_id, str) and tool_call_id:
                    fr_dict["id"] = tool_call_id

                part = gemini_types.Part(function_response=fr_dict)
                # Gemini tool results must be sent with role="tool" in google-genai SDK.
                # Sending them as "user" causes Gemini to fail to recognize the response and repeat the same tool call.
                _append("tool", part)
            except Exception:
                if content:
                    _append(
                        "tool", gemini_types.Part(text=f"[Tool:{tool_name}] {content}")
                    )
            continue

        if content:
            _append("model", gemini_types.Part(text=f"{role}:\n{content}"))

    # Apply reasoning/verbosity controls from env.
    reasoning_mode = _normalize_reasoning_env(env_get("UAGENT_REASONING"))
    verbosity_mode = (env_get("UAGENT_VERBOSITY", "") or "").strip().lower()

    verbosity_instr = _verbosity_to_instruction(verbosity_mode)
    if verbosity_instr:
        if cached_content:
            # NOTE: GenerateContent requests using cached_content cannot set system_instruction.
            # Send the style hint as a leading user message instead.
            contents.insert(
                0,
                gemini_types.Content(
                    role="user",
                    parts=[gemini_types.Part(text=verbosity_instr)],
                ),
            )
        else:
            system_instruction_parts.append(verbosity_instr)

    if force_thinking_level:
        reasoning_mode = force_thinking_level.strip().lower() or reasoning_mode

    # Resolve and display the effective reasoning level when reasoning=auto.
    _auto_user_text = _extract_latest_user_text(messages)
    if core is not None:
        try:
            if reasoning_mode == "auto":
                _eff = _choose_auto_thinking_level(_auto_user_text)
                core.set_status(True, f"LLM:auto->{_eff}")
            elif reasoning_mode in ("minimal", "low", "medium", "high", "xhigh"):
                _eff = "high" if reasoning_mode == "xhigh" else reasoning_mode
                core.set_status(True, f"LLM:{_eff}")
        except Exception:
            pass

    thinking_cfg = _build_thinking_config(
        gemini_types=gemini_types,
        model_name=model_name,
        reasoning_mode=reasoning_mode,
        user_text_for_auto=_auto_user_text,
    )

    max_output_tokens = _verbosity_to_max_output_tokens(
        verbosity_mode, model_name, provider or "gemini"
    )

    system_instruction = (
        "\n\n".join(system_instruction_parts) if system_instruction_parts else None
    )
    contents, content_repaired = _normalize_gemini_content_turns(contents, gemini_types)
    if content_repaired and cached_content:
        # A repaired request must not be combined with a potentially stale
        # cached turn. The next outer round will rebuild the cache as well.
        cached_content = None
        try:
            core._gemini_cache_needs_refresh = True
        except Exception:
            pass

    cfg_kwargs: dict[str, Any] = {}

    # NOTE:
    # When using cached_content, Gemini forbids setting system_instruction/tools/tool_config
    # on the GenerateContent request. Those must be part of the CachedContent.
    if cached_content:
        cfg_kwargs["cached_content"] = cached_content
    else:
        if tools_list:
            cfg_kwargs["tools"] = tools_list
            tool_config = _build_gemini_tool_config(
                gemini_types,
                initial_discovery_round=initial_discovery_round,
                vertexai=_is_vertexai_client(client, provider),
            )
            if tool_config is not None:
                cfg_kwargs["tool_config"] = tool_config
        if system_instruction:
            cfg_kwargs["system_instruction"] = system_instruction

        # UAG executes returned function calls itself and never relies on SDK
        # automatic function calling (AFC). Explicitly disable AFC to prevent
        # google-genai from issuing an advisory warning on generate_content[_stream].
        try:
            afc_cls = getattr(gemini_types, "AutomaticFunctionCallingConfig", None)
            if afc_cls is not None:
                cfg_kwargs["automatic_function_calling"] = afc_cls(disable=True)
        except Exception:
            pass

    # Resolve temperature (default 0.2 for deterministic tool use and stable reasoning)
    # Preference: UAGENT_GEMINI_TEMPERATURE > UAGENT_TEMPERATURE > 0.2
    temp_env = (
        env_get("UAGENT_GEMINI_TEMPERATURE") or env_get("UAGENT_TEMPERATURE") or ""
    ).strip()
    if temp_env:
        try:
            cfg_kwargs["temperature"] = float(temp_env)
        except ValueError:
            cfg_kwargs["temperature"] = 0.2
    else:
        cfg_kwargs["temperature"] = 0.2

    if thinking_cfg is not None:
        cfg_kwargs["thinking_config"] = thinking_cfg

    if max_output_tokens is not None:
        cfg_kwargs["max_output_tokens"] = max_output_tokens

    # Shared Structured Output configuration. The runtime capability gate is
    # consulted before emitting Gemini-native fields; unknown model evidence
    # must keep the request on the portable path.
    try:
        from ..runtime.capability_resolver import (
            native_structured_output_request_for_runtime,
        )

        output_format = native_structured_output_request_for_runtime(
            messages, model_id=model_name, provider=provider
        )
        if output_format is not None:
            cfg_kwargs["response_mime_type"] = "application/json"
            if output_format.get("type") == "json_schema":
                cfg_kwargs["response_schema"] = output_format["json_schema"]["schema"]
    except Exception:
        pass

    # Apply safety settings to prevent Gemini from silently blocking or muting responses.
    # Users can opt out or customize via environment variables if needed.
    safety_off_env = (env_get("UAGENT_GEMINI_SAFETY_OFF") or "1").strip().lower()
    if safety_off_env in ("1", "true", "yes", "on"):
        try:
            safety_settings = [
                gemini_types.SafetySetting(
                    category=cat,
                    threshold=gemini_types.HarmBlockThreshold.BLOCK_NONE,
                )
                for cat in [
                    gemini_types.HarmCategory.HARM_CATEGORY_HARASSMENT,
                    gemini_types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
                    gemini_types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
                    gemini_types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
                    gemini_types.HarmCategory.HARM_CATEGORY_CIVIC_INTEGRITY,
                ]
            ]
            cfg_kwargs["safety_settings"] = safety_settings
        except Exception:
            pass

    config_obj = (
        gemini_types.GenerateContentConfig(**cfg_kwargs) if cfg_kwargs else None
    )

    gen_kwargs: dict[str, Any] = {
        "model": model_name,
        "contents": contents,
    }
    if config_obj is not None:
        gen_kwargs["config"] = config_obj

    assistant_text_parts: list[str] = []
    tool_calls_list: list[dict[str, Any]] = []
    gemini_content_dump: dict[str, Any] = {}

    def _record_usage(usage: Any, response: Any = None) -> None:
        if core is None:
            return
        from ..runtime.provider_usage import gemini_usage_to_dict

        measured = gemini_usage_to_dict(usage)
        if measured and response is not None:
            from ..runtime.observability.runtime import response_metadata_snapshot

            measured.update(response_metadata_snapshot(response))
        if measured:
            try:
                core._last_responses_usage = measured
            except (AttributeError, TypeError):
                pass

    def _collect_from_response_obj(
        response_obj: Any,
        *,
        stream_mode: bool,
        text_so_far: str,
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any], str]:
        candidates = getattr(response_obj, "candidates", None)
        if not candidates:
            return "", [], {}, text_so_far

        candidate = candidates[0]
        content_obj = getattr(candidate, "content", None)
        parts = getattr(content_obj, "parts", None)

        gemini_content_dump: dict[str, Any] = {}
        try:
            fr = getattr(candidate, "finish_reason", None)
            if fr is not None:
                fr_str = str(fr)
                gemini_content_dump["finish_reason"] = fr_str
                if fr_str.lower() not in (
                    "stop",
                    "finish_reason_unspecified",
                    "max_tokens",
                ):
                    # STOP以外の異常系（length, safetyなど）だけ出力
                    pass  # print(f"\\n[Gemini] finish_reason={fr_str}")
        except Exception:
            pass
        try:
            if content_obj is not None:
                md = getattr(content_obj, "model_dump", None)
                if callable(md):
                    dumped = md(exclude_none=True)
                    if isinstance(dumped, dict):
                        gemini_content_dump.update(dumped)
                    else:
                        gemini_content_dump.update(
                            {"role": getattr(content_obj, "role", "model")}
                        )
                else:
                    gemini_content_dump.update(
                        {"role": getattr(content_obj, "role", "model")}
                    )
        except Exception:
            gemini_content_dump = {
                "finish_reason": gemini_content_dump.get("finish_reason", "unknown")
            }

        chunk_texts: list[str] = []
        chunk_tool_calls: list[dict[str, Any]] = []

        if stream_mode:
            # Avoid response.text here because google-genai emits a warning when
            # the chunk contains non-text parts such as function_call.
            # We reconstruct text only from content.parts below.
            pass

        _thought_printed = False
        if parts:
            for part in parts:
                fc = getattr(part, "function_call", None)
                if fc is not None:
                    if isinstance(fc, dict):
                        name3 = fc.get("name")
                        args_raw = fc.get("args")
                        native_id = fc.get("id")
                    else:
                        name3 = getattr(fc, "name", None)
                        args_raw = getattr(fc, "args", None)
                        native_id = getattr(fc, "id", None)

                    if isinstance(name3, str) and name3:
                        if isinstance(args_raw, str):
                            try:
                                args_obj = json.loads(args_raw)
                            except Exception:
                                args_obj = {"_raw": args_raw}
                        elif isinstance(args_raw, dict):
                            args_obj = args_raw
                        else:
                            args_obj = {}

                        # Tool-call IDs share one global primary key in the
                        # session store, so they must never repeat across
                        # sessions. Reuse the provider-assigned ID when the API
                        # supplies one, otherwise mint a unique fallback.
                        if isinstance(native_id, str) and native_id.strip():
                            call_id3 = native_id.strip()
                        else:
                            call_id3 = f"gemini_fc_{uuid.uuid4().hex[:12]}"

                        chunk_tool_calls.append(
                            {
                                "id": call_id3,
                                "type": "function",
                                "function": {
                                    "name": name3,
                                    "arguments": json.dumps(
                                        args_obj, ensure_ascii=False
                                    ),
                                },
                            }
                        )

                is_thought = getattr(part, "thought", False)

                if not stream_mode:
                    t = getattr(part, "text", None)
                    if isinstance(t, str) and t:
                        if is_thought:
                            # Non-streaming: show reasoning via unified display
                            show_reasoning(
                                t,
                                provider="Gemini",
                                is_first=(not _thought_printed),
                                print_fn=getattr(core, "print_stream_delta", None)
                                or (lambda s: print(s, end="", flush=True)),
                                core=core,
                            )
                            _thought_printed = True
                        else:
                            chunk_texts.append(t)
                else:
                    t = getattr(part, "text", None)
                    if isinstance(t, str) and t:
                        if is_thought:
                            # Streaming mode: route thought text through the
                            # host callback when one is supplied.
                            if callable(callbacks.on_reasoning):
                                try:
                                    callbacks.on_reasoning(t)
                                except Exception:
                                    pass
                            else:
                                show_reasoning(
                                    t,
                                    provider="Gemini",
                                    is_first=(not _thought_printed),
                                    core=core,
                                )
                            _thought_printed = True
                        else:
                            delta_text = t
                            if text_so_far and t.startswith(text_so_far):
                                delta_text = t[len(text_so_far) :]
                            if delta_text:
                                chunk_texts.append(delta_text)
                                _emit_stream_delta(delta_text)
                                text_so_far += delta_text

        return "".join(chunk_texts), chunk_tool_calls, gemini_content_dump, text_so_far

    if stream:
        _request_started = time.monotonic()
        _vertex_debug(
            "request_start",
            provider=provider,
            model=model_name,
            # This reflects the effective request, not only the environment flag.
            server_search=bool(use_google_search and not initial_discovery_round),
            tools=len(tool_specs),
        )
        _first_chunk = True
        if callable(callbacks.on_terminal):
            try:
                callbacks.on_terminal("ResponseStarted", {})
            except Exception:
                pass
        try:
            if core is not None and bool(getattr(core, "_is_web", False)):
                lm = getattr(core, "log_message", None)
                if callable(lm):
                    lm({"type": "assistant_stream_start"})
        except Exception:
            pass

        text_so_far = ""
        latest_usage = None
        latest_response = None
        stream_complete = True
        try:
            from .util_providers import iter_vertexai_stream_with_region_fallback

            stream_iter = iter_vertexai_stream_with_region_fallback(
                core,
                client,
                model_name,
                lambda active_client: active_client.models.generate_content_stream(
                    **gen_kwargs
                ),
                provider=provider,
            )
            for response in iter_until_stopped(stream_iter, core):
                if _first_chunk:
                    _first_chunk = False
                    _vertex_debug(
                        "first_chunk",
                        elapsed=f"{time.monotonic() - _request_started:.3f}s",
                    )
                # Stop consuming Gemini chunks once the F12 interrupt is set.
                # The outer round handles the common stop-prompt path.
                try:
                    if core is not None:
                        with core.interrupt_lock:
                            if core.interrupt_requested:
                                stream_complete = False
                                break
                except Exception:
                    pass
                usage = getattr(response, "usage_metadata", None)
                if usage is not None:
                    # Streaming metadata is cumulative; never sum chunks.
                    latest_usage = usage
                    latest_response = response
                (
                    chunk_text,
                    chunk_tool_calls,
                    chunk_dump,
                    text_so_far,
                ) = _collect_from_response_obj(
                    response,
                    stream_mode=True,
                    text_so_far=text_so_far,
                )
                if chunk_text:
                    assistant_text_parts.append(chunk_text)
                if chunk_tool_calls:
                    tool_calls_list.extend(chunk_tool_calls)
                if chunk_dump:
                    gemini_content_dump = chunk_dump
            if stream_stop_requested(core):
                # Ended early by Stop: the cumulative usage is partial and
                # must not be published as this response's usage.
                stream_complete = False
            _vertex_debug(
                "request_end",
                elapsed=f"{time.monotonic() - _request_started:.3f}s",
                text_len=sum(len(part) for part in assistant_text_parts),
                tool_calls=len(tool_calls_list),
            )
        except Exception as e:
            stream_complete = False
            if (
                "input token count exceeds" in str(e).lower()
                or "maximum number of tokens allowed" in str(e).lower()
            ):
                raise
            _vertex_debug(
                "request_error",
                elapsed=f"{time.monotonic() - _request_started:.3f}s",
                error=type(e).__name__,
            )
            from ..llm_errors import _is_rate_limit_error

            if _is_rate_limit_error(e):
                raise e

            err_str = str(e).lower()
            is_blocked = (
                "finish_reason" in err_str
                or "safety" in err_str
                or "blocked" in err_str
            )
            if (
                raise_early_errors
                and not is_blocked
                and not assistant_text_parts
                and not tool_calls_list
            ):
                if core is not None and bool(getattr(core, "_is_web", False)):
                    core.log_message({"type": "assistant_stream_end"})
                raise
            if is_blocked:
                warning_msg = "\n\n" + _(
                    "[Gemini Error: Response blocked by safety filter or finish reason]",
                    default="[Gemini Error: Response blocked by safety filter or finish reason]",
                )
            else:
                warning_msg = "\n\n" + _(
                    "[Gemini Error: %(err)s]", default="[Gemini Error: %(err)s]"
                ) % {"err": str(e)}

            # Append the warning message so the user knows why it stopped
            assistant_text_parts.append(warning_msg)
            _emit_stream_delta(warning_msg)

        try:
            if core is not None and bool(getattr(core, "_is_web", False)):
                lm = getattr(core, "log_message", None)
                if callable(lm):
                    lm({"type": "assistant_stream_end"})
        except Exception:
            pass

        assistant_content = "".join(assistant_text_parts)
        if (
            assistant_content
            and not bool(getattr(core, "_is_web", False))
            and not assistant_content.endswith("\n")
        ):
            print("")

        # Gemini stream deduplication for tool calls
        unique_tcs = []
        seen = set()
        for tc in tool_calls_list:
            sig = json.dumps(tc.get("function", {}), sort_keys=True)
            if sig not in seen:
                seen.add(sig)
                unique_tcs.append(tc)
        tool_calls_list = unique_tcs
        if callable(callbacks.on_tool_call):
            for tool_call in tool_calls_list:
                try:
                    callbacks.on_tool_call(dict(tool_call))
                except Exception:
                    pass
        if callable(callbacks.on_terminal):
            try:
                callbacks.on_terminal(stream_terminal_event(core), {})
            except Exception:
                pass

        if stream_complete:
            _record_usage(latest_usage, latest_response)
        return assistant_content, tool_calls_list, gemini_content_dump

    _request_started = time.monotonic()
    _vertex_debug(
        "request_start",
        provider=provider,
        model=model_name,
        # This reflects the effective request, not only the environment flag.
        server_search=bool(use_google_search and not initial_discovery_round),
        initial_discovery=initial_discovery_round,
        cached_content=bool(cached_content),
        catalog_ready=bool(
            getattr(core, "_gemini_tool_catalog_ready", False)
            if core is not None
            else False
        ),
        tools=len(tool_specs),
        stream=False,
    )
    try:
        from .util_providers import call_vertexai_with_region_fallback

        response = call_vertexai_with_region_fallback(
            core,
            client,
            model_name,
            lambda active_client: active_client.models.generate_content(**gen_kwargs),
            provider=provider,
        )
    except Exception as e:
        _vertex_debug(
            "request_error",
            elapsed=f"{time.monotonic() - _request_started:.3f}s",
            error=type(e).__name__,
        )
        raise
    _vertex_debug(
        "request_end",
        elapsed=f"{time.monotonic() - _request_started:.3f}s",
    )
    assistant_content, tool_calls_list, gemini_content_dump, response_meta = (
        _collect_from_response_obj(
            response,
            stream_mode=False,
            text_so_far="",
        )
    )

    # Gemini deduplication for tool calls (just in case)
    unique_tcs = []
    seen = set()
    for tc in tool_calls_list:
        sig = json.dumps(tc.get("function", {}), sort_keys=True)
        if sig not in seen:
            seen.add(sig)
            unique_tcs.append(tc)
    tool_calls_list = unique_tcs

    _record_usage(getattr(response, "usage_metadata", None), response)
    return assistant_content, tool_calls_list, gemini_content_dump
