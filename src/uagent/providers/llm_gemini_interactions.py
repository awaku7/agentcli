"""Google Gemini Interactions API adapter for legacy UAG rounds.

UAG keeps conversation state locally and sends stateless Interactions requests
(``store=False``). Provider-generated steps are retained on assistant messages
so thought signatures and function-call history can be replayed on later turns.
"""

from __future__ import annotations

import base64
import json
import uuid
from copy import deepcopy
from typing import Any

from ..env_utils import env_get
from ..llm_helpers import stream_stop_requested, stream_terminal_event
from ..llm_image_helpers import build_image_default_prompt
from ..reasoning_display import show_reasoning

_INTERACTIONS_HISTORY_KEY = "_gemini_interactions_steps"


def _get(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _dump(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return deepcopy(value)
    if _get(value, "is_unknown") is True:
        raw = _get(value, "raw")
        if isinstance(raw, dict):
            # Older google-genai generated schemas wrap newly introduced step
            # types as UnknownStep. Rehydrate the original wire object so
            # signatures and types survive UAG's stateless history replay.
            return deepcopy(raw)
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        for kwargs in (
            {"mode": "json", "exclude_none": True},
            {"exclude_none": True},
            {},
        ):
            try:
                result = model_dump(**kwargs)
                if isinstance(result, dict):
                    return result
            except Exception:
                continue
    return {}


def _message_text(message: dict[str, Any]) -> str:
    try:
        from .llm_gemini import _message_content_text

        return _message_content_text(message).strip()
    except Exception:
        content = message.get("content")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            return "\n".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            ).strip()
        return ""


def _native_interaction_steps(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Return previously received Interactions steps, preserving signatures."""
    payload = message.get("_gemini_content")
    if not isinstance(payload, dict):
        return []
    steps = payload.get(_INTERACTIONS_HISTORY_KEY)
    if not isinstance(steps, list):
        return []
    return [step for step in steps if isinstance(step, dict)]


# The Interactions API is in beta and changes its response schema by
# revision (docs: "Interactions API: Breaking changes migration guide (May
# 2026)"). This module reads the 2026-05-20 schema (``steps``), which has
# been the default since May 26, 2026. Requests pin it with the documented
# ``Api-Revision`` header (Gemini API and Vertex AI), so a later default
# does not change the response shape under us. google-genai sends this
# header only for Live interactions, not for ``interactions.create``.
_INTERACTIONS_API_REVISION = "2026-05-20"
_INTERACTIONS_HEADERS = {"Api-Revision": _INTERACTIONS_API_REVISION}


def _media_content_from_attachment(
    attachment: Any, pdf_allowed: set[int] | None = None
) -> dict[str, Any] | None:
    """Reuse the Gemini attachment reader and map its bytes to Interactions.

    ``pdf_allowed`` is passed through to the reader: PDFs are sent only
    within the request's budgets.
    """
    if not isinstance(attachment, dict):
        return None
    try:
        from .llm_gemini import _attachment_to_gemini_part

        part = _attachment_to_gemini_part(attachment, pdf_allowed)
    except Exception:
        return None
    if part is None:
        return None
    dumped = _dump(part)
    inline = dumped.get("inline_data") or dumped.get("inlineData")
    if not isinstance(inline, dict):
        return None
    mime = str(inline.get("mime_type") or inline.get("mimeType") or "").strip()
    data = inline.get("data")
    if isinstance(data, bytes):
        data = base64.b64encode(data).decode("ascii")
    if not isinstance(data, str) or not data:
        return None
    if mime.startswith("image/"):
        kind = "image"
    elif mime.startswith("audio/"):
        kind = "audio"
    elif mime.startswith("video/"):
        kind = "video"
    elif mime == "application/pdf":
        kind = "document"
    else:
        return None
    return {"type": kind, "mime_type": mime, "data": data}


def _function_arguments(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {"_raw": value}
    return {}


def _tool_result_content(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert a local tool result into Interactions text/media content blocks."""
    content = message.get("content")
    if not isinstance(content, str):
        try:
            content = json.dumps(content, ensure_ascii=False, default=str)
        except Exception:
            content = str(content or "")
    content = content or ""
    try:
        parsed = json.loads(content) if content else None
    except Exception:
        parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("screenshot_data"), str):
        text_result = {
            key: value for key, value in parsed.items() if key != "screenshot_data"
        }
        result = [
            {
                "type": "text",
                "text": json.dumps(text_result, ensure_ascii=False, default=str),
            }
        ]
        mime = str(parsed.get("screenshot_media_type") or "image/png")
        result.append(
            {"type": "image", "mime_type": mime, "data": parsed["screenshot_data"]}
        )
        return result
    return [{"type": "text", "text": content}]


def _build_interaction_input(
    messages: list[dict[str, Any]],
    *,
    exclude_management_tool_history: bool = False,
    model_name: str = "",
    provider: str = "gemini",
) -> tuple[list[dict[str, Any]], str | None]:
    steps: list[dict[str, Any]] = []
    system_parts: list[str] = []
    from .llm_gemini import _request_pdf_allowance

    pdf_allowed = _request_pdf_allowance(
        [m for m in messages if isinstance(m, dict)], model_name, provider
    )
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        text = _message_text(message)
        if role == "system":
            if text:
                system_parts.append(text)
            continue
        if role == "assistant":
            native_steps = _native_interaction_steps(message)
            if native_steps:
                steps.extend(deepcopy(native_steps))
                continue
            if text:
                steps.append(
                    {
                        "type": "model_output",
                        "content": [{"type": "text", "text": text}],
                    }
                )
            for call in message.get("tool_calls") or ():
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                if not isinstance(function, dict):
                    continue
                name = function.get("name")
                if not isinstance(name, str) or not name:
                    continue
                call_id = str(call.get("id") or f"uag_fc_{uuid.uuid4().hex}")
                steps.append(
                    {
                        "type": "function_call",
                        "id": call_id,
                        "name": name,
                        "arguments": _function_arguments(function.get("arguments")),
                    }
                )
            continue
        if role == "user":
            content: list[dict[str, Any]] = []
            attachments = message.get("attachments")
            has_attachments = isinstance(attachments, list) and bool(attachments)
            if not text and has_attachments:
                text = build_image_default_prompt("describe")
            if text:
                content.append({"type": "text", "text": text})
            if has_attachments:
                for attachment in attachments:
                    part = _media_content_from_attachment(attachment, pdf_allowed)
                    if part is not None:
                        content.append(part)
            if content:
                steps.append({"type": "user_input", "content": content})
            continue
        if role == "tool":
            call_id = str(message.get("tool_call_id") or "").strip()
            if not call_id:
                continue
            name = message.get("name")
            step: dict[str, Any] = {
                "type": "function_result",
                "call_id": call_id,
                "result": _tool_result_content(message),
            }
            if isinstance(name, str) and name:
                step["name"] = name
            try:
                result_obj = json.loads(str(message.get("content") or ""))
                if isinstance(result_obj, dict) and result_obj.get("success") is False:
                    step["is_error"] = True
            except Exception:
                pass
            steps.append(step)
    if exclude_management_tool_history:
        from ..runtime.tool_discovery import MANAGEMENT_TOOL_NAMES

        management_call_ids = {
            str(step.get("id") or "")
            for step in steps
            if step.get("type") == "function_call"
            and str(step.get("name") or "") in MANAGEMENT_TOOL_NAMES
            and step.get("id")
        }
        steps = [
            step
            for step in steps
            if not (
                step.get("type") == "function_call"
                and str(step.get("name") or "") in MANAGEMENT_TOOL_NAMES
            )
            and not (
                step.get("type") == "function_result"
                and (
                    str(step.get("name") or "") in MANAGEMENT_TOOL_NAMES
                    or str(step.get("call_id") or "") in management_call_ids
                )
            )
        ]
    return steps, "\n\n".join(system_parts) or None


def _build_interaction_tools(
    *,
    core: Any,
    provider: str,
    send_tools: bool,
    use_google_search: bool,
    use_tool_retrieval: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    from ..runtime.execution_broker import (
        computer_use_allowed,
        is_computer_use_tool_spec,
    )
    from ..runtime.tool_discovery import MANAGEMENT_TOOL_NAMES
    from .llm_gemini import _gemini_round_tool_specs

    tools_list: list[dict[str, Any]] = []
    computer_allowed = computer_use_allowed()
    native_tool = (
        getattr(core, "computer_use_native_tool", None)
        if core is not None and computer_allowed
        else None
    )
    if isinstance(native_tool, dict) and isinstance(
        native_tool.get("computer_use"), dict
    ):
        native_config = native_tool["computer_use"]
        environment = str(native_config.get("environment") or "browser").strip().lower()
        if environment.startswith("environment_"):
            environment = environment[len("environment_") :]
        computer_config: dict[str, Any] = {
            "type": "computer_use",
            "environment": environment,
        }
        if "enable_prompt_injection_detection" in native_config:
            computer_config["enable_prompt_injection_detection"] = bool(
                native_config["enable_prompt_injection_detection"]
            )
        tools_list.append(computer_config)

    if send_tools:
        context_specs = getattr(core, "context_tool_specs", None)
        if context_specs is None:
            try:
                from .. import tools

                context_specs = tools.get_tool_specs() or []
            except Exception:
                context_specs = []
        selected_specs = (
            list(context_specs) if isinstance(context_specs, (list, tuple)) else []
        )
        if use_tool_retrieval:
            # Native retrieval needs the complete eligible inventory, rather
            # than the context-budgeted subset prepared for client-side search.
            # Retain selected specs too because they may contain MCP/A2A tools
            # outside the local plugin registry.
            try:
                from .. import tools

                tool_specs = list(tools.get_tool_specs() or [])
            except Exception:
                tool_specs = []
            tool_specs.extend(selected_specs)
            filtered_specs: list[dict[str, Any]] = []
            seen_names: set[str] = set()
            for spec in tool_specs:
                function = spec.get("function") if isinstance(spec, dict) else None
                name = (
                    str(function.get("name") or "").strip()
                    if isinstance(function, dict)
                    else ""
                )
                if not name or name in MANAGEMENT_TOOL_NAMES or name in seen_names:
                    continue
                seen_names.add(name)
                filtered_specs.append(spec)
            tool_specs = filtered_specs
        else:
            tool_specs = selected_specs
        if not computer_allowed:
            tool_specs = [
                spec for spec in tool_specs if not is_computer_use_tool_spec(spec)
            ]
        if (
            core is not None
            and computer_allowed
            and getattr(core, "computer_use_runtime", None) is not None
        ):
            from ..computer_use.native import local_computer_tool_spec

            if not any(
                isinstance(spec, dict)
                and (spec.get("function") or {}).get("name") == "computer"
                for spec in tool_specs
            ):
                tool_specs.append(local_computer_tool_spec())

        initial_discovery = not use_tool_retrieval and (
            (provider or "").strip().lower() in {"gemini", "vertexai"}
            and core is not None
            and not getattr(core, "_gemini_tool_catalog_ready", False)
            and any(
                isinstance(spec, dict)
                and isinstance(spec.get("function"), dict)
                and str(spec["function"].get("name") or "").strip() == "tool_catalog"
                for spec in tool_specs
            )
        )
        if not use_tool_retrieval:
            tool_specs = _gemini_round_tool_specs(
                tool_specs, core=core, provider=provider
            )
        if use_google_search and not initial_discovery:
            tool_specs = [
                spec
                for spec in tool_specs
                if not (
                    isinstance(spec, dict)
                    and isinstance(spec.get("function"), dict)
                    and str(spec["function"].get("name") or "").strip() == "search_web"
                )
            ]
        for spec in tool_specs:
            if not isinstance(spec, dict):
                continue
            function = spec.get("function")
            if not isinstance(function, dict):
                continue
            name = function.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            parameters = function.get("parameters")
            if not isinstance(parameters, dict):
                parameters = {"type": "object", "properties": {}}
            interaction_tool = {
                "type": "function",
                "name": name,
                "description": str(function.get("description") or ""),
                "parameters": deepcopy(parameters),
            }
            # Client-declared tools (a hosted run's own tools) are
            # always loaded: they are never deferred to retrieval.
            from ..runtime.identity_context import EXTERNAL_TOOL_PREFIX

            if use_tool_retrieval and not name.startswith(EXTERNAL_TOOL_PREFIX):
                interaction_tool["defer_loading"] = True
            tools_list.append(interaction_tool)
    elif (
        core is not None
        and computer_allowed
        and getattr(core, "computer_use_runtime", None) is not None
    ):
        from ..computer_use.native import local_computer_tool_spec

        tools_list.append(local_computer_tool_spec())

    initial_discovery = bool(
        not use_tool_retrieval
        and core is not None
        and not getattr(core, "_gemini_tool_catalog_ready", False)
        and any(
            item.get("type") == "function" and item.get("name") == "tool_catalog"
            for item in tools_list
        )
    )
    if use_tool_retrieval and any(
        item.get("type") == "function" for item in tools_list
    ):
        tools_list.insert(0, {"type": "tool_search"})
    if use_google_search and not initial_discovery:
        tools_list.append({"type": "google_search", "search_types": ["web_search"]})
    return tools_list, initial_discovery


def _reasoning_level(model_name: str, user_text: str, force: str | None) -> str | None:
    from .llm_gemini import (
        _choose_auto_thinking_level,
        _llmcapa_reasoning_levels,
        _normalize_reasoning_env,
    )

    mode = _normalize_reasoning_env(env_get("UAGENT_REASONING"))
    if force:
        mode = force.strip().lower() or mode
    if not mode or mode == "off":
        return None
    if mode == "auto":
        mode = _choose_auto_thinking_level(user_text)
    if mode in {"xhigh", "max"}:
        mode = "high"
    levels = _llmcapa_reasoning_levels(model_name)
    if levels is not None:
        if not levels:
            return None
        if mode not in levels:
            strength_order = ("minimal", "low", "medium", "high", "max", "xhigh")
            mode = next(
                (level for level in strength_order if level in levels),
                sorted(levels)[0],
            )
    return mode if mode in {"minimal", "low", "medium", "high"} else None


def _normalise_tool_call(step: Any) -> dict[str, Any] | None:
    name = _get(step, "name")
    if not isinstance(name, str) or not name:
        return None
    call_id = str(_get(step, "id") or f"gemini_interactions_fc_{uuid.uuid4().hex}")
    arguments = _function_arguments(_get(step, "arguments"))
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments, ensure_ascii=False),
        },
    }


class InteractionNotCompletedError(RuntimeError):
    """The API ended the interaction without a complete answer."""

    # It has already used tokens, so the same request is not sent again.
    may_repeat = False


def _read_response(
    response: Any, *, callbacks: Any, core: Any, stream: bool
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    assistant_text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    raw_steps: list[dict[str, Any]] = []
    for step in _get(response, "steps", []) or []:
        step_data = _dump(step)
        if step_data:
            raw_steps.append(step_data)
        step_type = str(_get(step, "type") or step_data.get("type") or "")
        if step_type == "function_call":
            call = _normalise_tool_call(step)
            if call is not None:
                tool_calls.append(call)
        elif step_type == "model_output":
            for content in _get(step, "content", []) or []:
                if str(_get(content, "type") or "") == "text":
                    text = str(_get(content, "text") or "")
                    if text:
                        assistant_text_parts.append(text)
        elif step_type == "thought":
            for content in _get(step, "summary", []) or []:
                if str(_get(content, "type") or "") != "text":
                    continue
                text = str(_get(content, "text") or "")
                if not text:
                    continue
                callback = getattr(callbacks, "on_reasoning", None)
                if callable(callback):
                    try:
                        callback(text)
                    except Exception:
                        pass
                else:
                    try:
                        show_reasoning(text, provider="Gemini", core=core)
                    except Exception:
                        pass
    assistant_text = "".join(assistant_text_parts)
    if not assistant_text:
        assistant_text = str(_get(response, "output_text") or "")
    content_dump = {_INTERACTIONS_HISTORY_KEY: raw_steps} if raw_steps else {}
    return assistant_text, tool_calls, content_dump


def _record_usage(core: Any, usage: Any, response: Any = None) -> None:
    if core is None or usage is None:
        return
    from ..runtime.provider_usage import gemini_interactions_usage_to_dict

    measured: dict[str, Any] = dict(gemini_interactions_usage_to_dict(usage))
    if measured and response is not None:
        from ..runtime.observability.runtime import response_metadata_snapshot

        measured.update(response_metadata_snapshot(response))
    if measured:
        try:
            core._last_responses_usage = measured
        except (AttributeError, TypeError):
            pass


def _emit_stream_delta(callbacks: Any, core: Any, text: str) -> None:
    if not text:
        return
    callback = getattr(callbacks, "on_delta", None)
    if callable(callback):
        try:
            callback(text)
            return
        except Exception:
            pass
    try:
        if core is not None and bool(getattr(core, "_is_web", False)):
            log_message = getattr(core, "log_message", None)
            if callable(log_message):
                log_message({"type": "assistant_stream_delta", "delta": text})
                return
    except Exception:
        pass
    print_delta = (
        getattr(core, "print_stream_delta", None) if core is not None else None
    )
    if callable(print_delta):
        print_delta(text)
    else:
        print(text, end="", flush=True)


def gemini_interactions_chat_with_tools(
    client: Any,
    model_name: str,
    messages: list[dict[str, Any]],
    *,
    stream: bool = False,
    core: Any = None,
    force_thinking_level: str | None = None,
    send_tools: bool = True,
    provider: str = "gemini",
    callbacks: Any = None,
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Call the Gemini Interactions API and normalize its result for UAG."""
    callbacks = callbacks or object()
    interactions = getattr(client, "interactions", None)
    create = getattr(interactions, "create", None)
    if not callable(create):
        raise RuntimeError(
            "The configured google-genai client has no Interactions API; "
            "install the supported google-genai 3.9.0+ SDK."
        )

    try:
        from ..llmcapa_util import get_capability

        capability = get_capability(model_name, provider)
        if (
            capability is not None
            and getattr(capability, "supports_interactions_api", None) is False
            and getattr(capability, "supports_tool_search", None) is not True
        ):
            raise ValueError(
                f"Model {model_name!r} is not listed as supporting the Interactions API "
                f"for provider {provider!r}. Select a supported model or set "
                "UAGENT_GEMINI_API_MODE=generate_content."
            )
    except ValueError:
        raise
    except Exception:
        # Capability data is optional; the API remains the final authority for
        # custom model IDs and installations with an older llmcapa snapshot.
        pass

    api_key_search = (env_get("UAGENT_GEMINI_WEB_SEARCH") or "").strip().lower()
    use_google_search = (
        True if api_key_search == "" else api_key_search in {"1", "true", "yes", "on"}
    )
    from ..runtime.tool_discovery import gemini_interactions_tool_retrieval_enabled

    use_tool_retrieval = gemini_interactions_tool_retrieval_enabled(
        provider, model_name
    )
    input_steps, system_instruction = _build_interaction_input(
        messages,
        exclude_management_tool_history=use_tool_retrieval,
        model_name=model_name,
        provider=provider,
    )
    tools_list, initial_discovery = _build_interaction_tools(
        core=core,
        provider=provider,
        send_tools=send_tools,
        use_google_search=use_google_search,
        use_tool_retrieval=use_tool_retrieval,
    )
    if not input_steps:
        input_steps = [
            {"type": "user_input", "content": [{"type": "text", "text": "Continue."}]}
        ]

    from .llm_gemini import _extract_latest_user_text, _resolve_gemini_max_output_tokens

    latest_user = _extract_latest_user_text(messages)
    reasoning_level = _reasoning_level(model_name, latest_user, force_thinking_level)
    generation_config: dict[str, Any] = {}
    from ..llmcapa_util import current_provider

    max_output_tokens = _resolve_gemini_max_output_tokens(
        model_name, current_provider() or provider
    )
    if isinstance(max_output_tokens, int) and max_output_tokens > 0:
        generation_config["max_output_tokens"] = max_output_tokens
    if reasoning_level:
        generation_config["thinking_level"] = reasoning_level
    include_thoughts = (
        (env_get("UAGENT_GEMINI_INCLUDE_THOUGHTS") or "1").strip().lower()
    )
    generation_config["thinking_summaries"] = (
        "none" if include_thoughts in {"0", "false", "no", "off"} else "auto"
    )
    if initial_discovery:
        generation_config["tool_choice"] = {
            "allowed_tools": {"mode": "any", "tools": ["tool_catalog"]}
        }

    request: dict[str, Any] = {
        "model": model_name,
        "input": input_steps,
        # UAG owns and persists the conversation locally. Do not store prompts
        # or tool results in Google's Interaction history by default.
        "store": False,
    }
    from ..runtime.verbosity import verbosity_instruction

    system_instruction = "\n\n".join(
        part for part in (system_instruction, verbosity_instruction()) if part
    )
    if system_instruction:
        request["system_instruction"] = system_instruction
    if tools_list:
        # Interactions tool definitions are request-scoped; resend them even
        # when the stateless input contains previous function-call/result steps.
        request["tools"] = tools_list
    if generation_config:
        request["generation_config"] = generation_config
    try:
        from ..runtime.capability_resolver import (
            native_structured_output_request_for_runtime,
        )

        output_format = native_structured_output_request_for_runtime(
            messages, model_id=model_name, provider=provider
        )
        if isinstance(output_format, dict):
            if output_format.get("type") == "json_schema":
                schema = (output_format.get("json_schema") or {}).get("schema")
                if isinstance(schema, dict):
                    request["response_format"] = {
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": schema,
                    }
            elif output_format.get("type") == "json_object":
                request["response_format"] = {
                    "type": "text",
                    "mime_type": "application/json",
                }
    except Exception:
        # Keep structured-output fallback prompt markers intact if the optional
        # runtime capability resolver is unavailable or rejects this model.
        pass
    safety_off = (env_get("UAGENT_GEMINI_SAFETY_OFF") or "1").strip().lower()
    if safety_off in {"1", "true", "yes", "on"}:
        request["safety_settings"] = [
            {"type": category, "threshold": "off"}
            for category in (
                "harassment",
                "hate_speech",
                "sexually_explicit",
                "dangerous_content",
                "jailbreak",
            )
        ]

    # Temperature is documented for Interactions generation_config, but is
    # absent from some google-genai typed schemas. Send it through extra_body
    # while retaining the other typed generation_config fields.
    temperature_env = (
        env_get("UAGENT_GEMINI_TEMPERATURE") or env_get("UAGENT_TEMPERATURE") or ""
    ).strip()
    try:
        temperature = float(temperature_env) if temperature_env else 0.2
    except ValueError:
        temperature = 0.2
    generation_config_extra = dict(generation_config)
    generation_config_extra["temperature"] = temperature
    extra_body = {"generation_config": generation_config_extra}

    if stream:
        if callable(getattr(callbacks, "on_terminal", None)):
            try:
                callbacks.on_terminal("ResponseStarted", {})
            except Exception:
                pass
        try:
            if core is not None and bool(getattr(core, "_is_web", False)):
                log_message = getattr(core, "log_message", None)
                if callable(log_message):
                    log_message({"type": "assistant_stream_start"})
        except Exception:
            pass

    def _notify_stream_failure(status_value: str | None = None) -> None:
        if not stream:
            return
        try:
            if core is not None and bool(getattr(core, "_is_web", False)):
                log_message = getattr(core, "log_message", None)
                if callable(log_message):
                    log_message({"type": "assistant_stream_end"})
        except Exception:
            pass
        callback = getattr(callbacks, "on_terminal", None)
        if callable(callback):
            try:
                data = {"status": status_value} if status_value else {}
                callback("ResponseFailed", data)
            except Exception:
                pass

    active_client = client

    def _create_interaction(request_client: Any) -> Any:
        nonlocal active_client
        active_client = request_client
        request_body = dict(request)
        request_extra_body = dict(extra_body)
        if use_tool_retrieval:
            # google-genai versions whose generated Interactions schema does
            # not yet know ``tool_search`` / ``defer_loading`` reject these
            # values before sending the HTTP request. Put the tools array in
            # extra_body so the SDK merges it into the serialized JSON after
            # typed request validation; the API still receives the same body.
            deferred_tools = request_body.pop("tools", None)
            if deferred_tools is not None:
                request_extra_body["tools"] = deferred_tools
        return request_client.interactions.create(
            **request_body,
            extra_body=request_extra_body,
            extra_headers=dict(_INTERACTIONS_HEADERS),
        )

    try:
        from .util_providers import call_vertexai_with_region_fallback

        response = call_vertexai_with_region_fallback(
            core,
            client,
            model_name,
            _create_interaction,
            provider=provider,
        )
    except Exception:
        _notify_stream_failure()
        raise

    continuation_responses = [response]
    stopped_before_continuation = False
    for _ in range(16):
        response_status = str(_get(response, "status") or "").strip().lower()
        if response_status != "requires_continuation":
            break
        if stream and stream_stop_requested(core):
            stopped_before_continuation = True
            break
        continuation_token = _get(response, "continuation_token") or _get(
            response, "continuationToken"
        )
        if not isinstance(continuation_token, str) or not continuation_token:
            _notify_stream_failure("requires_continuation")
            raise InteractionNotCompletedError(
                "Gemini Interactions API requires continuation but returned no "
                "continuation token."
            )
        try:
            response = active_client.interactions.create(
                model=model_name,
                continuation_token=continuation_token,
                store=False,
                extra_headers=dict(_INTERACTIONS_HEADERS),
            )
        except Exception:
            _notify_stream_failure()
            raise
        continuation_responses.append(response)
    else:
        if (
            str(_get(response, "status") or "").strip().lower()
            == "requires_continuation"
        ):
            _notify_stream_failure("requires_continuation")
            raise InteractionNotCompletedError(
                "Gemini Interactions API exceeded UAG's continuation limit (16)."
            )

    if len(continuation_responses) > 1:
        # Continuation responses can contain only the newly generated steps.
        # Preserve the complete sequence so tool calls and thought signatures
        # remain available to the next stateless request.
        merged_response = _dump(response)
        merged_steps: list[dict[str, Any]] = []
        seen_steps: set[str] = set()
        for continuation_response in continuation_responses:
            for step in _get(continuation_response, "steps", []) or []:
                step_data = _dump(step)
                if not step_data:
                    continue
                signature = json.dumps(
                    step_data, sort_keys=True, ensure_ascii=False, default=str
                )
                if signature not in seen_steps:
                    seen_steps.add(signature)
                    merged_steps.append(step_data)
        merged_response["steps"] = merged_steps
        response = merged_response

    status = str(_get(response, "status") or "").strip().lower()
    if status == "requires_continuation" and not stopped_before_continuation:
        _notify_stream_failure(status)
        raise InteractionNotCompletedError(
            "Gemini Interactions API still requires continuation after UAG's "
            "continuation limit."
        )
    if (
        status
        in {
            "failed",
            "cancelled",
            "budget_exceeded",
            "incomplete",
            "in_progress",
        }
        and not stopped_before_continuation
    ):
        errors = _get(response, "errors") or []
        error_text = "; ".join(str(_get(error, "message") or error) for error in errors)
        _notify_stream_failure(status)
        raise InteractionNotCompletedError(
            f"Gemini Interactions API returned status {status}"
            + (f": {error_text}" if error_text else ".")
        )
    assistant_text, tool_calls, content_dump = _read_response(
        response, callbacks=callbacks, core=core, stream=stream
    )
    if core is not None and stream_stop_requested(core):
        assistant_text = ""
        tool_calls = []
        content_dump = {}
    elif stream:
        _emit_stream_delta(callbacks, core, assistant_text)
        for tool_call in tool_calls:
            callback = getattr(callbacks, "on_tool_call", None)
            if callable(callback):
                try:
                    callback(dict(tool_call))
                except Exception:
                    pass

    _record_usage(core, _get(response, "usage"), response)
    if stream:
        try:
            if core is not None and bool(getattr(core, "_is_web", False)):
                log_message = getattr(core, "log_message", None)
                if callable(log_message):
                    log_message({"type": "assistant_stream_end"})
        except Exception:
            pass
        callback = getattr(callbacks, "on_terminal", None)
        if callable(callback):
            try:
                callback(stream_terminal_event(core), {})
            except Exception:
                pass
        if (
            assistant_text
            and not bool(getattr(core, "_is_web", False))
            and not assistant_text.endswith("\n")
        ):
            print("")

    return assistant_text, tool_calls, content_dump


__all__ = ["gemini_interactions_chat_with_tools"]
