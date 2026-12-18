"""Production prompt executor for object-skill methods (design 5, 10 PR4).

PR3 shipped :class:`~uagent.runtime.skill_object_runtime.SkillObjectRuntime`
with an injected prompt-execution seam
(:data:`~uagent.runtime.skill_object_runtime.PromptExecutor`) and no
built-in default. This module is that default: a dedicated, small
executor that runs ONE method body as one scoped LLM conversation
and returns the structured ``{"result": ..., "state_update": ...}``
output the runtime then validates against the pinned schemas.

Why not SubAgentRunner (``tools/sub_agent_tool.py``): its permission
model caps tools at a fixed read-only set, which would silently
shrink every method's declared ``tools`` -- the shipped pr-watch /
vup object skills declare execution tools such as ``cmd_exec_json``
and ``git_ops`` -- and it adds machinery a method call must not have
(a completion-judge cycle with extra LLM calls, and a process-wide
duplicate-call guard that would block legitimate repeated calls).
This executor instead offers the LLM EXACTLY the method's declared
tools -- the same set the runtime holds owner-scoped leases on
(design 7.1) -- and dispatches every call through
``uagent.tools.run_tool``, so UnifiedPolicy, ``human_ask`` and the
Sandbox checks apply unchanged. A call naming a tool outside the
declared set is never dispatched; the model is told the tool is not
available and may still finish the method.

Provider handling mirrors the sub-agent's split, reusing the same
provider-call functions: OpenAI-compatible providers get native
function calling (the Responses API for openai/azure when enabled,
Chat Completions otherwise), while gemini / vertexai / claude /
grok use single-round text calls with the in-text tool-call
convention. The split follows the TRANSPORT ``make_client``
actually returned, not just the provider name: openrouter /
deepseek configured for the Anthropic Messages API come back as
Messages clients and take the text path, and the default Grok
client is the xAI SDK, whose ``chat.create(...).sample()`` surface
is driven through the ``llm_grok`` adapter. The SubAgentRunner
methods themselves are not reused: they are bound to its role /
permission / job machinery, so the equivalents here are written
against the same SDK calls.

Bounds: at most :data:`MAX_TOOL_TURNS` LLM rounds per method call
and an overall :data:`EXECUTOR_TIMEOUT_SECONDS` wall clock.
Cancellation is polled from the host ``ToolCallbacks``
(``is_cancelled``) before every round and every tool dispatch, and
is signalled by raising ``CancelledError``, which the runtime maps
to ``CANCELLED``. No sub-agent job state is consulted.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import time
from typing import Any, Optional

from ..providers.util_providers import make_client
from .skill_object_runtime import (
    MethodExecutionRequest,
    PromptExecutor,
    _method_from_descriptor,
    _pinned_schema_doc,
    _ref_target_path,
    _schema_ref_strings,
    _snapshot_files_by_path,
)

# Bounds for one method call (design 10 PR4): a method may take
# several tool rounds (the pr-watch / vup methods do), so the turn
# budget is generous but finite, and the whole call has one wall
# clock regardless of how the rounds are spent.
MAX_TOOL_TURNS = 16
EXECUTOR_TIMEOUT_SECONDS = 300

# Cap on the referenced schema documents quoted into one method
# prompt (see _referenced_schema_documents): the snapshot closure
# is already size-capped, this only keeps prompt steering bounded
# for pathological reference graphs.
MAX_REFERENCED_SCHEMAS_IN_PROMPT = 32

# Providers whose clients are driven with single-round text calls
# plus the in-text tool-call convention instead of native function
# calling (the same split as the sub-agent runner).
_COMPAT_PROVIDERS = frozenset({"gemini", "vertexai", "claude", "grok"})

_COMPAT_CALL_START_RE = re.compile(r"(\w+)\s*\(")
_COMPAT_ARG_RE = re.compile(
    r'(\w+)\s*=\s*(?:"([^"]*)"|(\d+(?:\.\d+)?)|(True|False)|(None))'
)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)


def make_prompt_executor(callbacks: Any, store: Any = None) -> PromptExecutor:
    """Build the production prompt executor bound to one host context.

    ``callbacks`` is the current ``ToolCallbacks``: it creates the
    LLM client (via ``providers.util_providers.make_client``) and
    carries the host cancellation signal. ``store`` (the Session
    Store, when available) lets the executor read the method's
    pinned output / state-update schemas out of the instance
    snapshot so the prompt can quote them; without it the prompt
    falls back to the reply contract alone and the runtime's
    validation still applies.
    """

    def _execute(request: MethodExecutionRequest) -> Any:
        provider, client, model_name = make_client(callbacks)
        schemas = _pinned_method_schemas(store, request)
        return _run_method_call(
            callbacks, request, provider, client, model_name, schemas
        )

    return _execute


def _pinned_method_schemas(
    store: Any, request: MethodExecutionRequest
) -> Optional[tuple[Any, Any, tuple[tuple[str, Any], ...]]]:
    """The (output_schema, state_update_schema, referenced) pinned
    in the instance snapshot for this request's method, or None
    when the snapshot cannot be read (the prompt then steers by
    contract text alone; the runtime validates regardless).

    ``referenced`` holds the schema documents those two schemas
    reference (see :func:`_referenced_schema_documents`)."""
    if store is None:
        return None
    try:
        row = store.get_skill_object_instance(request.instance_id)
        if not row:
            return None
        snapshot = row.get("snapshot") or {}
        descriptor = next(
            (
                entry
                for entry in snapshot.get("methods") or []
                if entry.get("name") == request.method_name
            ),
            None,
        )
        if descriptor is None:
            return None
        files_by_path = _snapshot_files_by_path(snapshot)
        method = _method_from_descriptor(descriptor, files_by_path)
        referenced = _referenced_schema_documents(snapshot, files_by_path, method)
    except Exception:
        return None
    return method.output_schema, method.state_update_schema, referenced


def _referenced_schema_documents(
    snapshot: dict[str, Any],
    files_by_path: dict[str, bytes],
    method: Any,
) -> tuple[tuple[str, Any], ...]:
    """The schema documents the method's output / state-update
    schemas reference, collected from the pinned snapshot bytes.

    The runtime validates results against these documents
    transitively, so the prompt must show them too: a model steered
    only by the top-level document cannot see constraints that live
    in a ``$ref`` target. The walk reuses the runtime's own
    reference resolution (local refs only, resolved against the
    referencing document's directory) and labels each document by
    its snapshot key. Anything unresolvable or missing from the
    snapshot is skipped -- prompt steering is best-effort and the
    runtime's validation stays authoritative. Each document is
    included at most once (the visited set also breaks reference
    cycles) and the total is capped."""
    labels: dict[str, str] = {}
    for entry in snapshot.get("files") or []:
        path = entry.get("path")
        key = entry.get("key")
        if isinstance(path, str) and isinstance(key, str):
            labels[os.path.normcase(os.path.realpath(path))] = key
    collected: list[tuple[str, Any]] = []
    seen: set[str] = set()
    queue: list[tuple[Any, Optional[str]]] = []
    for schema, path in (
        (method.output_schema, method.output_schema_path),
        (method.state_update_schema, method.state_update_schema_path),
    ):
        base: Optional[str] = None
        if isinstance(path, str) and path:
            base = os.path.normcase(os.path.realpath(path))
            seen.add(base)
        queue.append((schema, base))
    while queue and len(collected) < MAX_REFERENCED_SCHEMAS_IN_PROMPT:
        doc, base_path = queue.pop(0)
        for ref in _schema_ref_strings(doc):
            target = _ref_target_path(ref, base_path=base_path)
            if target is None or target in seen:
                continue
            seen.add(target)
            target_doc = _pinned_schema_doc(files_by_path, target)
            if target_doc is None:
                continue
            collected.append(
                (labels.get(target) or os.path.basename(target), target_doc)
            )
            queue.append((target_doc, target))
            if len(collected) >= MAX_REFERENCED_SCHEMAS_IN_PROMPT:
                break
    return tuple(collected)


# ------------------------------
# Prompt
# ------------------------------


def _compat_tools_prompt(
    declared: tuple[str, ...],
    tool_specs: Optional[list[dict[str, Any]]],
) -> str:
    """The [Available tools] section for the compat (text) path.

    Native providers receive the declared tools' descriptions and
    parameter schemas through the API's ``tools`` field; the text
    path has no such field, so the same definitions must travel in
    the prompt itself. Without them the model sees only tool names
    and has to guess argument names, supported commands and types
    for repository-specific tools such as ``git_ops``, even though
    the definitions are available in the tools' ``TOOL_SPEC``.
    Specs come from :func:`_declared_tool_specs` (the same loader
    the native path uses), so an on-demand declared tool is loaded
    before its definition is quoted here too. A declared tool with
    no spec available stays listed by name alone, as before.
    """
    listed = ", ".join(f"`{name}`" for name in declared)
    lines = [
        "[Available tools]",
        f"Only these tools may be used: {listed}.",
        "Request a tool by writing a call in the form "
        'name({"arg1": "value", "arg2": 123}) in your reply: '
        "the arguments are a single JSON object, so arrays and "
        "nested objects are allowed. The result of each call "
        "is returned to you. All other tools are denied.",
    ]
    by_name: dict[str, dict[str, Any]] = {}
    for spec in tool_specs or []:
        if not isinstance(spec, dict):
            continue
        fn = spec.get("function") or {}
        if isinstance(fn, dict) and str(fn.get("name", "")):
            by_name[str(fn["name"])] = fn
    entries: list[str] = []
    for name in declared:
        fn = by_name.get(name)
        if fn is None:
            continue
        description = str(fn.get("description") or "").strip()
        parameters = fn.get("parameters") or {
            "type": "object",
            "properties": {},
        }
        entries.append(
            f"- `{name}`: {description}\n"
            "  Arguments (JSON Schema): "
            + json.dumps(parameters, ensure_ascii=False, indent=2)
        )
    if entries:
        lines.append(
            "Declared tool definitions (description and the JSON "
            "Schema for the tool's arguments):"
        )
        lines.extend(entries)
    return "\n".join(lines)


def _build_user_prompt(
    request: MethodExecutionRequest,
    schemas: Optional[tuple[Any, Any, tuple[tuple[str, Any], ...]]],
    *,
    compat_tools: bool,
    tool_specs: Optional[list[dict[str, Any]]] = None,
) -> str:
    parts = [
        f"Skill: {request.skill_name}\nMethod: {request.method_name}",
        "[Inputs]\n" + json.dumps(request.inputs, ensure_ascii=False, indent=2),
        "[Current state]\n" + json.dumps(request.state, ensure_ascii=False, indent=2),
    ]
    if compat_tools and request.tools:
        parts.append(_compat_tools_prompt(tuple(request.tools), tool_specs))
    contract = [
        "[How to reply]",
        "Carry out the method described in the system prompt, using "
        "the inputs and the current state above. When the work is "
        "done, reply with a single JSON object and nothing else:",
        '{"result": <the method result>, "state_update": <the state update>}',
    ]
    if schemas is not None:
        output_schema, state_update_schema, referenced = schemas
        if output_schema is not None:
            contract.append(
                '"result" is required and must match this JSON Schema:\n'
                + json.dumps(output_schema, ensure_ascii=False, indent=2)
            )
        if state_update_schema is not None:
            contract.append(
                'Include "state_update" only to change the instance '
                "state; it must match this JSON Schema:\n"
                + json.dumps(state_update_schema, ensure_ascii=False, indent=2)
            )
        else:
            contract.append(
                "This method does not declare a state update: omit "
                '"state_update" from the reply.'
            )
        if referenced:
            contract.append(
                "The schemas above reference the following documents, "
                "which are part of the schemas (each is headed by its "
                "path in the skill definition):"
            )
            for label, doc in referenced:
                contract.append(
                    f"--- {label}\n" + json.dumps(doc, ensure_ascii=False, indent=2)
                )
    else:
        contract.append(
            '"result" is required and must match the method\'s output '
            'schema. Include "state_update" only when the method '
            "declares a state-update schema, and make it match that "
            "schema."
        )
    parts.append("\n".join(contract))
    return "\n\n".join(parts)


# ------------------------------
# Bounds, tools, output parsing
# ------------------------------


def _check_bounds(
    callbacks: Any, deadline: float, request: MethodExecutionRequest
) -> float:
    """Poll cancellation and the wall clock; return seconds left.

    Cancellation comes only from the host callbacks -- the one
    signal that exists in a plain tool-call context."""
    if callbacks is not None:
        is_cancelled = getattr(callbacks, "is_cancelled", None)
        if callable(is_cancelled) and is_cancelled():
            raise concurrent.futures.CancelledError(
                f"skill object method call cancelled: {request.method_name}"
            )
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError(
            f"skill object method {request.method_name!r} exceeded "
            f"{EXECUTOR_TIMEOUT_SECONDS} seconds"
        )
    return remaining


def _declared_tool_specs(declared: tuple[str, ...]) -> list[dict[str, Any]]:
    """The live tool specs for EXACTLY the declared tool set (the
    spec-filtering approach of the sub-agent's native path).

    Declared tools are on-demand: on a fresh Chat Completions
    session they are absent from ``get_tool_specs()`` until loaded,
    and the runtime's lease only reference-counts them -- it does
    not load them. Load each missing declared tool the same way
    ``tool_load`` / ``skills_load`` do, best-effort: a tool that
    cannot load stays absent, and dispatching it fails in
    ``run_tool`` as before. In Sandbox mode the spec list is the
    worker's static set and host plugins must never load, so the
    load step is skipped there (same guard as ``get_tool_specs``).
    """
    if not declared:
        return []
    from .. import tools as _tools_pkg

    wanted = set(declared)
    specs = _tools_pkg.get_tool_specs()
    visible = {
        str(spec.get("function", {}).get("name", ""))
        for spec in specs
        if isinstance(spec, dict)
    }
    missing = sorted(wanted - visible)
    if missing and not _sandbox_specs_active():
        try:
            from ..tools._tool_load_util import enable_single_tool

            for name in missing:
                try:
                    enable_single_tool(name)
                except Exception:
                    pass
        except Exception:
            pass
        specs = _tools_pkg.get_tool_specs()
    return [
        spec
        for spec in specs
        if isinstance(spec, dict)
        and str(spec.get("function", {}).get("name", "")) in wanted
    ]


def _sandbox_specs_active() -> bool:
    """True when ``get_tool_specs()`` serves the Sandbox worker's
    static spec set (host plugins must not be loaded then)."""
    try:
        from ..runtime.execution_broker import (
            SecurityProfile,
            current_profile,
            current_sandbox_enabled,
        )

        return (
            current_profile() in {SecurityProfile.LOCAL_TRUSTED, SecurityProfile.REMOTE}
            and current_sandbox_enabled()
        )
    except Exception:
        return False


def _dispatch_tool(name: str, args: dict[str, Any]) -> str:
    """Run one declared tool through the existing router, so the
    policy / human_ask / Sandbox checks apply unchanged."""
    from .. import tools as _tools_pkg

    try:
        return str(_tools_pkg.run_tool(name, args))
    except Exception as exc:  # the router reports failures itself; backstop
        return f"[tool error] {name}: {exc}"


def _undeclared_tool_result(name: str, declared: tuple[str, ...]) -> str:
    """The tool result for a call outside the declared set: it is
    never dispatched; the model is told and may still finish."""
    return json.dumps(
        {
            "status": "blocked",
            "reason": "tool_not_declared",
            "message": (
                f"Tool {name!r} is not available in this method. "
                "Declared tools: "
                + (", ".join(declared) if declared else "(none)")
                + "."
            ),
        },
        ensure_ascii=False,
    )


def _extract_output(text: str) -> Any:
    """Extract the contract JSON object from the model's final text.

    Tries the whole text, then a fenced code block, then the
    outermost brace span. Returns the parsed mapping when one is
    found; otherwise returns the raw text and lets the runtime's
    own output parsing report the failure.
    """
    candidate = (text or "").strip()
    attempts = [candidate]
    fenced = _FENCED_JSON_RE.search(candidate)
    if fenced:
        attempts.append(fenced.group(1))
    start, end = candidate.find("{"), candidate.rfind("}")
    if 0 <= start < end:
        attempts.append(candidate[start : end + 1])
    for attempt in attempts:
        if not attempt:
            continue
        try:
            parsed = json.loads(attempt)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return text


# ------------------------------
# Provider rounds
# ------------------------------


def _call_chat_round(
    client: Any,
    model_name: str,
    system_prompt: str,
    messages: list[dict[str, Any]],
    tool_specs: list[dict[str, Any]],
    timeout: float,
    provider: str,
) -> tuple[str, list[dict[str, Any]], Optional[str]]:
    """One Chat Completions round with native function calling
    (the sub-agent's ``_call_openai_with_tools`` equivalent, minus
    the sub-agent telemetry). Returns (text, tool calls,
    reasoning_content): reasoning models (DeepSeek and similar)
    return ``reasoning_content`` alongside a tool call, and their
    API rejects the NEXT request when the assistant tool-call
    message omits it (the rule ``providers/llm_deepseek.py``
    documents), so it is carried through to the history."""
    kwargs: dict[str, Any] = {
        "model": model_name,
        "messages": [{"role": "system", "content": system_prompt}] + messages,
    }
    if tool_specs:
        kwargs["tools"] = tool_specs
        kwargs["tool_choice"] = "auto"
    # Token-parameter selection and reasoning-model temperature
    # compatibility are separate questions, and both are answered
    # by the shared capability helpers (the same pair the
    # compatibility fallback and the sub-agent use): a hard-coded
    # family check here missed supported reasoning models such as
    # gpt-6-*, which reject ``max_tokens`` / ``temperature``.
    from ..llmcapa_util import (
        openai_is_reasoning_model,
        openai_uses_max_completion_tokens,
    )

    if openai_uses_max_completion_tokens(model_name, provider):
        kwargs["max_completion_tokens"] = 4000
    else:
        kwargs["max_tokens"] = 4000
    if not openai_is_reasoning_model(model_name, provider):
        kwargs["temperature"] = 0.2
    if timeout > 0:
        kwargs["timeout"] = int(timeout)
    response = client.chat.completions.create(**kwargs)
    message = response.choices[0].message
    calls: list[dict[str, Any]] = []
    for call in getattr(message, "tool_calls", None) or []:
        fn = getattr(call, "function", None)
        calls.append(
            {
                "id": getattr(call, "id", ""),
                "type": "function",
                "function": {
                    "name": getattr(fn, "name", ""),
                    "arguments": getattr(fn, "arguments", "{}"),
                },
            }
        )
    reasoning = getattr(message, "reasoning_content", None)
    if not reasoning and isinstance(message, dict):
        reasoning = message.get("reasoning_content")
    return getattr(message, "content", None) or "", calls, reasoning or None


def _call_responses_round(
    client: Any,
    model_name: str,
    system_prompt: str,
    messages: list[dict[str, Any]],
    tool_specs: list[dict[str, Any]],
    timeout: float,
    provider: str,
) -> tuple[str, list[dict[str, Any]], Optional[str]]:
    """One Responses API round (the sub-agent's
    ``_call_responses_with_tools`` equivalent), reusing the shared
    request builder / response parser. Returns (text, tool calls,
    reasoning_content); the Responses surface carries reasoning as
    response items rather than a message field, so the third
    element is always None here."""
    from ..providers.llm_openai_responses import build_responses_request
    from ..providers.responses_common import parse_responses_response

    instructions, input_items, response_tools = build_responses_request(
        [{"role": "system", "content": system_prompt}] + messages,
        send_tools_this_round=bool(tool_specs),
        provider=provider,
        tool_specs=tool_specs,
    )
    # The shared builder adds environment-driven hosted tools
    # (UAGENT_OPENAI_WEB_SEARCH=1 adds ``web_search``) on top of
    # the given specs. A hosted tool executes server-side, so the
    # declared-name check in the native loop could never block it:
    # it would silently exceed the method's declared tool ceiling
    # (including ceilings narrowed by composition). Keep only the
    # function tools built from the declared specs.
    declared_names = {
        str(spec.get("function", {}).get("name", ""))
        for spec in tool_specs
        if isinstance(spec, dict)
    }
    response_tools = [
        tool
        for tool in response_tools or []
        if isinstance(tool, dict)
        and tool.get("type") == "function"
        and str(tool.get("name", "")) in declared_names
    ]
    # The builder also SUPPRESSES a declared local tool when it
    # adds its hosted replacement: with web search enabled it drops
    # the local ``search_web`` function in favour of the hosted
    # tool. Filtering the hosted tool out above must not take the
    # declared local tool with it, so restore any declared function
    # the builder left out, rebuilt from its declared spec exactly
    # as the builder flattens specs.
    present_names = {str(tool.get("name", "")) for tool in response_tools}
    for spec in tool_specs:
        if not isinstance(spec, dict):
            continue
        fn = spec.get("function") or {}
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name", ""))
        if not name or name in present_names:
            continue
        response_tools.append(
            {
                "type": "function",
                "name": name,
                "description": fn.get("description") or "",
                "parameters": fn.get("parameters")
                or {"type": "object", "properties": {}},
            }
        )
        present_names.add(name)
    kwargs: dict[str, Any] = {
        "model": model_name,
        "instructions": instructions or system_prompt,
        "input": input_items,
        "tools": response_tools,
    }
    if timeout > 0:
        kwargs["timeout"] = int(timeout)
    response = client.responses.create(**kwargs)
    text, _reasoning, calls, _response_id, _items = parse_responses_response(response)
    return text or "", calls, None


def _call_single_round(
    provider: str,
    client: Any,
    model_name: str,
    system_prompt: str,
    user_prompt: str,
    timeout: float,
) -> str:
    """One text-only round for the compat providers (the sub-agent's
    ``_call_llm_single_round`` equivalent, text only)."""
    max_tokens = 4000
    try:
        from ..llmcapa_util import clamp_max_tokens

        max_tokens = clamp_max_tokens(max_tokens, model_name, provider)
    except Exception:
        pass

    if provider in ("gemini", "vertexai"):
        from google.genai import types as gemini_types

        config_kw: dict[str, Any] = dict(
            system_instruction=system_prompt,
            temperature=0.2,
            max_output_tokens=max_tokens,
        )
        try:
            afc_cls = getattr(gemini_types, "AutomaticFunctionCallingConfig", None)
            if afc_cls is not None:
                config_kw["automatic_function_calling"] = afc_cls(disable=True)
        except Exception:
            pass
        if timeout > 0:
            # GenerateContentConfig has no ``timeout`` field (the SDK
            # rejects it as an extra field); the request timeout goes
            # through HttpOptions, whose timeout is in milliseconds.
            http_options_cls = getattr(gemini_types, "HttpOptions", None)
            if http_options_cls is not None:
                config_kw["http_options"] = http_options_cls(
                    timeout=int(timeout * 1000)
                )
        response = client.models.generate_content(
            model=model_name,
            contents=user_prompt,
            config=gemini_types.GenerateContentConfig(**config_kw),
        )
        return response.text or ""

    if provider == "grok" and _is_xai_sdk_client(client):
        # The default Grok transport is the xAI SDK (gRPC): its
        # client offers chat.create(...).sample(), not the OpenAI
        # chat.completions surface the fallback below drives. The
        # per-round timeout cannot be passed on this SDK path (the
        # client carries its own timeout); the executor's bounds
        # are still enforced between rounds.
        from ..providers.llm_grok import simple_xai_chat

        return simple_xai_chat(
            client,
            model_name,
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=max_tokens,
            temperature=0.2,
        )

    if _converse_api_enabled(provider):
        from ..providers.llm_bedrock_converse import bedrock_converse_simple_text

        text, _usage = bedrock_converse_simple_text(
            client,
            model_name,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=max_tokens,
            temperature=0.2,
        )
        return text

    if provider == "claude" or _messages_api_enabled(provider):
        kwargs: dict[str, Any] = dict(
            model=model_name,
            max_tokens=max_tokens,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )
        # Anthropic SDK 2.x (incl. AnthropicBedrock) removed the sampling
        # parameters from Messages.create; pass temperature only when the
        # client's signature still accepts it, matching the
        # signature-aware omission in providers/llm_claude.py.
        try:
            from ..providers.llm_claude import _messages_create_accepts

            accepts_temperature = _messages_create_accepts(client, "temperature")
        except Exception:
            accepts_temperature = True
        if accepts_temperature:
            kwargs["temperature"] = 0.2
        if timeout > 0:
            kwargs["timeout"] = int(timeout)
        response = client.messages.create(**kwargs)
        for block in getattr(response, "content", None) or []:
            text = getattr(block, "text", None)
            if text:
                return text
        return ""

    kwargs: dict[str, Any] = dict(
        model=model_name,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    )
    from ..llmcapa_util import (
        openai_is_reasoning_model,
        openai_uses_max_completion_tokens,
    )

    if not openai_is_reasoning_model(model_name, provider):
        kwargs["temperature"] = 0.2
    if openai_uses_max_completion_tokens(model_name, provider):
        kwargs["max_completion_tokens"] = max_tokens
    else:
        kwargs["max_tokens"] = max_tokens
    if timeout > 0:
        kwargs["timeout"] = int(timeout)
    response = client.chat.completions.create(**kwargs)
    return response.choices[0].message.content or ""


def _messages_api_enabled(provider: str) -> bool:
    """Whether ``make_client`` returned an Anthropic Messages
    client for this provider (openrouter / deepseek opt into that
    transport via ``UAGENT_<PROVIDER>_API=messages``). The call
    surface follows the transport, so the executor asks the same
    helper the client factory consulted."""
    try:
        from .tool_discovery import provider_messages_api_enabled

        return bool(provider_messages_api_enabled(provider))
    except Exception:
        return False


def _converse_api_enabled(provider: str) -> bool:
    """Whether ``make_client`` returned a boto3 Converse client for
    this provider (the default Bedrock route)."""
    try:
        from .tool_discovery import provider_converse_api_enabled

        return bool(provider_converse_api_enabled(provider))
    except Exception:
        return False


def _is_xai_sdk_client(client: Any) -> bool:
    """Whether the client is an xAI SDK client: its ``chat``
    offers ``create(...)`` (returning an object with ``sample()``)
    and has no OpenAI-style ``completions`` surface."""
    chat = getattr(client, "chat", None)
    return (
        chat is not None
        and hasattr(chat, "create")
        and not hasattr(chat, "completions")
    )


def _compat_call_spans(text: str) -> list[tuple[str, str]]:
    """(name, raw argument text) for each ``name(...)`` call in
    the text. Parentheses are matched with double-quoted-string
    awareness, so argument values may contain parentheses and
    escaped quotes; an unbalanced call is not a complete call and
    is skipped."""
    spans: list[tuple[str, str]] = []
    pos = 0
    while True:
        match = _COMPAT_CALL_START_RE.search(text, pos)
        if match is None:
            return spans
        depth = 1
        in_string = False
        escaped = False
        i = match.end()
        while i < len(text) and depth:
            ch = text[i]
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
            elif ch == '"':
                in_string = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            i += 1
        if depth:
            # Unbalanced: not a complete call; resume after its
            # opening so a later complete call is still found.
            pos = match.end()
            continue
        spans.append((match.group(1), text[match.end() : i - 1]))
        # Resume AFTER this call: function-like text inside its
        # argument values is data, not further calls.
        pos = i


def _parse_compat_args(args_str: str) -> dict[str, Any]:
    """Parse one call's argument text. The primary form is a
    single JSON object -- ``{"arg1": "value", "arg2": [1, 2]}`` --
    which preserves arrays, nested objects and arbitrary strings.
    The legacy scalar form (``arg1="value", arg2=123``) is still
    accepted for models that emit it."""
    stripped = args_str.strip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed
    args: dict[str, Any] = {}
    for arg_match in _COMPAT_ARG_RE.finditer(args_str):
        key = arg_match.group(1)
        if arg_match.group(2) is not None:
            args[key] = arg_match.group(2)
        elif arg_match.group(3) is not None:
            raw_num = arg_match.group(3)
            args[key] = int(raw_num) if "." not in raw_num else float(raw_num)
        elif arg_match.group(4) is not None:
            args[key] = arg_match.group(4) == "True"
        elif arg_match.group(5) is not None:
            args[key] = None
    return args


def _parse_compat_tool_calls(text: str) -> list[tuple[str, dict[str, Any]]]:
    """Parse the in-text tool-call convention used for providers
    without native function calling: ``name({...JSON arguments...})``
    (the legacy ``name(arg1="value", arg2=123)`` scalar form is
    also accepted). Each distinct call signature is parsed once."""
    seen: set[str] = set()
    parsed: list[tuple[str, dict[str, Any]]] = []
    for tool_name, args_str in _compat_call_spans(text or ""):
        signature = f"{tool_name}({args_str.strip()})"
        if signature in seen:
            continue
        seen.add(signature)
        parsed.append((tool_name, _parse_compat_args(args_str)))
    return parsed


# ------------------------------
# Loops
# ------------------------------


def _run_method_call(
    callbacks: Any,
    request: MethodExecutionRequest,
    provider: str,
    client: Any,
    model_name: str,
    schemas: Optional[tuple[Any, Any, tuple[tuple[str, Any], ...]]],
) -> Any:
    deadline = time.monotonic() + EXECUTOR_TIMEOUT_SECONDS
    compat = (
        provider in _COMPAT_PROVIDERS
        or _messages_api_enabled(provider)
        or _converse_api_enabled(provider)
    )
    if compat:
        # The text path cannot pass tool definitions through an API
        # field, so collect the declared specs (loading on-demand
        # tools as the native path does) and quote them in the
        # prompt; otherwise the model would only see tool names.
        tool_specs = _declared_tool_specs(tuple(request.tools))
        user_prompt = _build_user_prompt(
            request, schemas, compat_tools=True, tool_specs=tool_specs
        )
        return _run_compat_loop(
            callbacks, request, provider, client, model_name, user_prompt, deadline
        )
    user_prompt = _build_user_prompt(request, schemas, compat_tools=False)
    return _run_native_loop(
        callbacks, request, provider, client, model_name, user_prompt, deadline
    )


def _run_native_loop(
    callbacks: Any,
    request: MethodExecutionRequest,
    provider: str,
    client: Any,
    model_name: str,
    user_prompt: str,
    deadline: float,
) -> Any:
    declared = tuple(request.tools)
    tool_specs = _declared_tool_specs(declared)
    use_responses = (
        provider in ("openai", "azure")
        and hasattr(client, "responses")
        and (
            str(os.environ.get("UAGENT_RESPONSES", "") or "").strip().lower()
            in {"1", "true", "yes", "on"}
            or str(os.environ.get("UAGENT_REASONING", "") or "").strip() != ""
        )
    )
    messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
    for _turn in range(MAX_TOOL_TURNS):
        remaining = _check_bounds(callbacks, deadline, request)
        if use_responses:
            text, calls, reasoning = _call_responses_round(
                client,
                model_name,
                request.body,
                messages,
                tool_specs,
                remaining,
                provider,
            )
        else:
            text, calls, reasoning = _call_chat_round(
                client,
                model_name,
                request.body,
                messages,
                tool_specs,
                remaining,
                provider,
            )
        # Recheck after the provider call: a cancellation that
        # landed while the request was in flight must not let the
        # final response commit a state_update as a success.
        _check_bounds(callbacks, deadline, request)
        if not calls:
            return _extract_output(text)
        assistant_message: dict[str, Any] = {
            "role": "assistant",
            "content": text or None,
            "tool_calls": calls,
        }
        if reasoning:
            # Reasoning models require the reasoning_content of a
            # tool-call turn to be sent back with that assistant
            # message; omitting it fails the next request. This
            # message always carries tool calls (the no-call case
            # returned above), which is exactly the case the API
            # rule covers.
            assistant_message["reasoning_content"] = reasoning
        messages.append(assistant_message)
        for call in calls:
            fn = call.get("function", {}) if isinstance(call, dict) else {}
            name = str(fn.get("name") or "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except (TypeError, ValueError):
                args = {}
            if not isinstance(args, dict):
                args = {}
            _check_bounds(callbacks, deadline, request)
            if name not in declared:
                result_text = _undeclared_tool_result(name, declared)
            else:
                result_text = _dispatch_tool(name, args)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": result_text,
                }
            )
    raise RuntimeError(
        f"skill object method {request.method_name!r} did not finish "
        f"within {MAX_TOOL_TURNS} tool turns"
    )


def _run_compat_loop(
    callbacks: Any,
    request: MethodExecutionRequest,
    provider: str,
    client: Any,
    model_name: str,
    user_prompt: str,
    deadline: float,
) -> Any:
    declared = tuple(request.tools)
    conversation = user_prompt
    for _turn in range(MAX_TOOL_TURNS):
        remaining = _check_bounds(callbacks, deadline, request)
        raw = _call_single_round(
            provider,
            client,
            model_name,
            request.body,
            conversation,
            remaining,
        )
        # Recheck after the provider call, as in the native loop:
        # cancellation during the request must not commit state.
        _check_bounds(callbacks, deadline, request)
        # A valid structured final reply wins over the textual
        # tool-call scan: result text may legitimately contain
        # function-like text (``print()``, or even a declared tool's
        # name), which the regex would otherwise misread as a tool
        # request and dispatch / retry instead of finishing.
        extracted = _extract_output(raw)
        if isinstance(extracted, dict) and "result" in extracted:
            return extracted
        parsed = _parse_compat_tool_calls(raw)
        if not parsed:
            return extracted
        conversation += f"\n\n[Your response]:\n{raw}\n"
        for name, args in parsed:
            _check_bounds(callbacks, deadline, request)
            if name not in declared:
                conversation += (
                    f"\n[tool:{name} blocked]\n"
                    f"{_undeclared_tool_result(name, declared)}\n"
                )
            else:
                result_text = _dispatch_tool(name, args)
                conversation += f"\n[tool:{name} result]\n{result_text}\n"
    raise RuntimeError(
        f"skill object method {request.method_name!r} did not finish "
        f"within {MAX_TOOL_TURNS} tool turns"
    )
