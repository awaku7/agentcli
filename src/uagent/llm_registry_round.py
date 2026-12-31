"""Provider-registry round path: one simple chat round through a
registered provider adapter (split out of uagent_llm).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping
import os

from .i18n import _
from .llm_helpers import (
    _auto_low_quality,
    _bump_effort,
    _effectively_empty_text,
)
from .llm_message_helpers import _get_shrink_max_tokens
from .providers.gemini_round import GEMINI_PROVIDERS, GeminiRoundState
from .providers.provider_caps import COLLECTED_CHAT_PROVIDERS, REASONING_CHAT_PROVIDERS
from .providers.responses_runtime import _responses_session_generation
from .runtime.context_plan_builder import context_plan_matches
from .runtime.error_renderer import provider_error_label
from .runtime.llm_error_classifier import is_context_overflow_error
from .runtime.provider_context import project_messages_for_provider
from .runtime.round_contracts import RoundTransportSelection
from .runtime.tool_discovery import MANAGEMENT_TOOL_NAMES as _MGMT_TOOLS
from .runtime.tool_discovery import native_message_api
from .tools.llm_tool_narrowing import (
    _select_tool_specs_legacy,
    resolve_tool_discovery,
)
from .llm_responses_runtime import (
    _sync_registry_responses_terminal,
    _try_responses_remote_recovery,
)
from .llm_turn_context import _build_round_context_plan


class _CoreInterruptCancellationToken:
    """Combine the provider token with the application's Stop/F12 signal."""

    def __init__(self, core: Any, delegate: Any = None) -> None:
        self._core = core
        self._delegate = delegate

    def is_cancelled(self) -> bool:
        try:
            from .llm_helpers import stream_stop_requested

            if stream_stop_requested(self._core):
                return True
        except Exception:
            pass
        is_cancelled = getattr(self._delegate, "is_cancelled", None)
        if callable(is_cancelled):
            try:
                return bool(is_cancelled())
            except Exception:
                return False
        return False


def _registry_stream_event_observer(
    core: Any,
    *,
    streaming: bool,
    progress_observer: Any = None,
    reasoning_provider: str = "",
) -> Any:
    """Render registry text deltas through the host's standard stream hook.

    With ``reasoning_provider`` reasoning is shown while it arrives, too.
    """
    snapshot = ""
    after_reasoning = False
    try:
        core._registry_stream_output_rendered = False
        core._registry_reasoning_rendered = False
        core._registry_stream_line_open = False
    except Exception:
        pass

    def observe(event: Any) -> None:
        nonlocal snapshot, after_reasoning
        event_type = str(getattr(event, "type", "") or "")
        data = getattr(event, "data", {})
        if event_type == "ResponseCompleted" and isinstance(data, Mapping):
            output_items = data.get("_responses_output_items")
            if isinstance(output_items, list) and all(
                isinstance(item, dict) for item in output_items
            ):
                try:
                    core._last_responses_output_items = output_items
                except Exception:
                    pass
        if callable(progress_observer):
            try:
                progress_observer(event)
            except Exception:
                # Progress rendering must not prevent text delivery or fail
                # the provider round.
                pass
        if not streaming:
            return
        if not hasattr(data, "get"):
            return
        text = str(data.get("text") or "")
        if event_type == "ReasoningDelta" and reasoning_provider and text:
            from .runtime.reasoning_renderer import render_reasoning

            render_reasoning(
                text,
                provider=reasoning_provider,
                core=core,
                is_first=not after_reasoning,
            )
            after_reasoning = True
            try:
                core._registry_reasoning_rendered = True
                core._registry_stream_line_open = not text.endswith("\n")
            except Exception:
                pass
            return
        if event_type == "TextSnapshot":
            if text.startswith(snapshot):
                text = text[len(snapshot) :]
            # A terminal cannot retract an already printed prefix. If the
            # provider revises it, emit the new snapshot as best effort.
            snapshot = str(data.get("text") or "")
        elif event_type != "TextDelta":
            return
        if not text:
            return
        if after_reasoning:
            after_reasoning = False
            text = "\n" + text
        is_web = bool(getattr(core, "_is_web", False))
        log_message = getattr(core, "log_message", None)
        render_delta = getattr(core, "print_stream_delta", None)
        if is_web and callable(log_message):
            log_message({"type": "assistant_stream_delta", "delta": text})
            rendered = True
        elif callable(render_delta):
            render_delta(text)
            rendered = True
        else:
            rendered = False
        if rendered:
            try:
                core._registry_stream_output_rendered = True
                core._registry_stream_line_open = not is_web and not text.endswith("\n")
            except Exception:
                pass

    return observe


def _finish_registry_stream(core: Any, *, terminal_status: str) -> None:
    """Close the host stream surface after a registry response terminates."""
    if not (
        getattr(core, "_registry_stream_output_rendered", False)
        or getattr(core, "_registry_reasoning_rendered", False)
    ):
        return
    if bool(getattr(core, "_is_web", False)):
        log_message = getattr(core, "log_message", None)
        if callable(log_message):
            event_type = (
                "assistant_stream_interrupted"
                if terminal_status in {"cancelled", "interrupted"}
                else "assistant_stream_end"
            )
            try:
                log_message({"type": event_type})
            except Exception:
                pass
        return
    if bool(getattr(core, "_registry_stream_line_open", False)):
        close_line = getattr(core, "print_stream_delta", None)
        if callable(close_line):
            try:
                close_line("\n")
            except Exception:
                pass
        try:
            core._registry_stream_line_open = False
        except Exception:
            pass


def _select_registry_tool_specs(
    tool_specs: Any,
    *,
    discovery: Any,
    use_responses_api: bool,
    round_count: int,
) -> tuple[Any, ...]:
    """Apply the discovery-mode tool surface to registry requests."""
    specs = tuple(tool_specs or ())
    if discovery.uses_native_search and use_responses_api:
        # Native Responses tool search discovers tools server-side. Sending the
        # local catalog controls alongside regular schemas defeats that path.
        from .tools._tool_load_util import with_on_demand_tool_specs

        return tuple(
            spec
            for spec in with_on_demand_tool_specs(specs)
            if not (
                isinstance(spec, dict)
                and isinstance(spec.get("function"), dict)
                and spec["function"].get("name") in _MGMT_TOOLS
            )
        )
    if round_count <= 1 and discovery.uses_management_bootstrap(
        use_responses_api=use_responses_api
    ):
        # Client-declared tools (a hosted run's own, under the
        # reserved prefix) ride along with the bootstrap set: they
        # are always loaded, never discovered, so a bootstrap round
        # that dropped them would hide them from the model.
        from .runtime.identity_context import EXTERNAL_TOOL_PREFIX

        management_specs = tuple(
            spec
            for spec in specs
            if isinstance(spec, dict)
            and isinstance(spec.get("function"), dict)
            and (
                spec["function"].get("name") in _MGMT_TOOLS
                or str(spec["function"].get("name") or "").startswith(
                    EXTERNAL_TOOL_PREFIX
                )
            )
        )
        if management_specs:
            return management_specs
    return specs


@dataclass
class _RegistryAttempt:
    """One request of a registry round: what to change, and how it ended."""

    number: int = 0
    # Changes asked for by the recovery of an earlier attempt.
    disable_reasoning: bool = False
    effort: str | None = None
    remote_recovery_used: bool = False
    # Outcome, valid when the attempt returned None.
    error: Exception | None = None
    empty: bool = False
    empty_reason: str = ""
    reasoning_text: str = ""
    resend: bool = False
    effort_used: str | None = None
    used_previous_response_id: bool = False

    def next(self, **changes: Any) -> _RegistryAttempt:
        """The following attempt, keeping the changes made so far."""
        values: dict[str, Any] = {
            "number": self.number + 1,
            "disable_reasoning": self.disable_reasoning,
            "effort": self.effort,
            "remote_recovery_used": self.remote_recovery_used,
        }
        values.update(changes)
        return _RegistryAttempt(**values)


def _empty_reply_reason(
    incomplete: str, metadata: Mapping[str, Any], summary: Any, options: Any
) -> str:
    """What is known about an empty reply, to tell its possible causes apart."""
    parts = [incomplete or "completed without text"]
    kinds = metadata.get("output_types")
    if kinds:
        parts.append("output: " + ", ".join(map(str, kinds)))
    usage = getattr(summary, "usage_delta", None)
    used = usage.get("output_tokens_delta") if isinstance(usage, Mapping) else None
    if used:
        limit = next(
            (
                options[key]
                for key in ("max_output_tokens", "max_completion_tokens", "max_tokens")
                if isinstance(options, Mapping) and options.get(key)
            ),
            "none",
        )
        from .llmcapa_util import verbosity_output_token_budget

        if limit == verbosity_output_token_budget():
            # Easily missed: the setting reads like one for the style.
            limit = f"{limit} from UAGENT_VERBOSITY"
        parts.append(f"output tokens: {used}, limit: {limit}")
    return "; ".join(parts)


def _attempt_failure(
    attempt: _RegistryAttempt, runtime: Any, *, status: str, error: Any = None
) -> None:
    """Store why an attempt failed, as an exception the recovery can read."""
    from .runtime.round_error_recovery import ProviderStreamError

    exc = getattr(runtime, "last_error", None)
    if not isinstance(exc, Exception):
        exc = (
            TimeoutError("the request timed out")
            if status == "timed_out"
            else ProviderStreamError(error)
        )
    attempt.error = exc
    # xAI rejected its own compaction item; the next request goes without it.
    attempt.resend = bool(getattr(runtime, "dropped_server_compaction", False))


def _prepare_retry(core: Any, *, keep_continuation: bool = False) -> None:
    """Let the next attempt start from a fresh continuation state."""
    if keep_continuation:
        return
    state = getattr(core, "responses_state", None)
    if isinstance(state, dict):
        state.pop("previous_response_id", None)
    clear = getattr(
        getattr(core, "responses_runtime", None), "clear_continuation", None
    )
    if callable(clear):
        clear("registry_retry")


def _result_tuple(
    result: Any,
) -> tuple[bool, str, str, list[dict[str, Any]]] | None:
    """``(ok, text, reasoning, tool calls)`` of a completed result, for the loop."""

    if getattr(result, "status", None) != "completed":
        return None
    assistant_text = str(getattr(result, "assistant_text", "") or "")
    reasoning_text = str(getattr(result, "reasoning_text", "") or "")
    raw_tool_calls = getattr(result, "tool_calls", ()) or ()
    if (
        not assistant_text
        and not raw_tool_calls
        and not getattr(result, "continuation_update", {})
    ):
        return None

    normalized_tool_calls: list[dict[str, Any]] = []
    for call in raw_tool_calls:
        function = call.get("function")
        if not isinstance(function, dict):
            function = {
                "name": str(call.get("name") or ""),
                "arguments": str(call.get("arguments") or "{}"),
            }
        # The conversation keeps this call and later requests repeat it, so the
        # other fields of the stream event must not come along. Claude's computer
        # actions need their place in the native batch.
        normalized_tool_calls.append(
            {
                **{
                    key: value
                    for key, value in call.items()
                    if str(key).startswith("computer_")
                },
                "id": str(
                    call.get("id")
                    or call.get("tool_call_id")
                    or call.get("call_id")
                    or ""
                ),
                "type": str(call.get("type") or "function"),
                "function": function,
            }
        )
    return True, assistant_text, reasoning_text, normalized_tool_calls


def _try_registry_simple_chat_round(
    *,
    provider: str,
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    core: Any,
    use_responses_api: bool,
    send_tools_this_round: bool,
    recovery: Any = None,
    adopt_client_fn: Any = None,
    history_messages: list[dict[str, Any]] | None = None,
    gemini_cache_name: Any = None,
    **kwargs: Any,
) -> tuple[bool, str, str, list[dict[str, Any]]] | None:
    """Run one round on the provider registry, including its retries.

    ``recovery`` (a ``RoundErrorRecovery``) decides whether a failure is tried
    again or ends the round, and shows why. Without it a failure returns ``None``.
    """
    selection = kwargs.get("transport_selection")
    if selection is not None:
        use_responses_api = selection.use_responses_api
    try:
        core._registry_empty_reply = False
        core._registry_empty_reason = ""
    except Exception:
        pass
    # A model that has refused reasoning is not asked again in this session.
    reasoning_key = (provider, depname, str(getattr(core, "SESSION_ID", "") or ""))
    attempt = _RegistryAttempt(
        disable_reasoning=getattr(core, "_model_without_reasoning", None)
        == reasoning_key
    )
    empty_retried = compaction_retried = False
    gemini_state = (
        GeminiRoundState(
            provider=provider,
            model=depname,
            core=core,
            history=history_messages,
            cache_name=gemini_cache_name,
            thinking_level="off" if attempt.disable_reasoning else None,
        )
        if provider in GEMINI_PROVIDERS
        else None
    )
    from .providers.openai_video import (
        delete_uploaded_video_files,
        needs_video_upload,
    )

    # One upload serves every attempt of the round.
    video_files: dict[tuple[str, str], str] | None = (
        {}
        if needs_video_upload(
            call_messages,
            provider=provider,
            model=depname,
            use_responses_api=use_responses_api,
        )
        else None
    )
    try:
        while True:
            result = _registry_attempt(
                provider=provider,
                client=client,
                depname=depname,
                call_messages=call_messages,
                core=core,
                use_responses_api=use_responses_api,
                send_tools_this_round=send_tools_this_round,
                attempt=attempt,
                video_files=video_files,
                gemini_state=gemini_state,
                **kwargs,
            )
            if result is not None:
                if recovery is not None:
                    recovery.clear_stale_marker()
                return result
            if recovery is None:
                return None
            if attempt.remote_recovery_used and attempt.resend:
                # The server compacted its stored context; continue from there.
                _prepare_retry(core, keep_continuation=True)
                attempt = attempt.next()
                continue
            if attempt.empty:
                if (
                    not empty_retried
                    and getattr(client, "runs_tools", False) is not True
                    and recovery.authorize("transport", "empty reply")
                ):
                    empty_retried = True
                    # Each of these requests can take a minute.
                    print(
                        _(
                            "[WARN] The model returned an empty reply (%(reason)s). Asking again."
                        )
                        % {"reason": attempt.empty_reason}
                    )
                    _prepare_retry(core)
                    attempt = attempt.next()
                    continue
                # The round loop decides what an empty reply means for the turn.
                _prepare_retry(core)
                core._registry_empty_reply = True
                core._registry_empty_reason = attempt.empty_reason
                return True, "", attempt.reasoning_text, []
            if attempt.error is None:
                return None
            if attempt.resend and not compaction_retried:
                compaction_retried = True
                _prepare_retry(core)
                attempt = attempt.next()
                continue

            if gemini_state is not None:
                repaired = gemini_state.repaired_messages(
                    attempt.error, call_messages, recovery.authorize
                )
                if repaired is not None:
                    # Rebuilt from the history, with its internal fields.
                    call_messages = project_messages_for_provider(
                        repaired, provider=provider, model=depname
                    )
                    _prepare_retry(core)
                    attempt = attempt.next()
                    continue
                if is_context_overflow_error(attempt.error):
                    # The notice about the removed history is a system message,
                    # which a request with cached content cannot have.
                    call_messages = gemini_state.without_cache(call_messages)

            from .runtime.round_error_recovery import fallback_reasoning_effort

            effort = (
                fallback_reasoning_effort(attempt.effort_used, attempt.error)
                if use_responses_api
                else None
            )
            if effort and recovery.authorize("feature_fallback", "effort unsupported"):
                _prepare_retry(core)
                attempt = attempt.next(effort=effort)
                continue
            decision = recovery.handle(
                attempt.error,
                client=client,
                call_messages=call_messages,
                send_tools=send_tools_this_round,
                use_responses_api=use_responses_api,
                used_previous_response_id=attempt.used_previous_response_id,
            )
            if decision.client is not client:
                client = decision.client
                if callable(adopt_client_fn):
                    adopt_client_fn(client)
            if not decision.retry:
                return False, "", "", []
            if _CoreInterruptCancellationToken(
                core, delegate=getattr(core, "cancellation_token", None)
            ).is_cancelled():
                core._last_round_reason = "interrupted"
                return True, "", "", []
            call_messages = decision.call_messages
            send_tools_this_round = decision.send_tools
            if decision.disable_reasoning:
                if gemini_state is not None:
                    gemini_state.thinking_level = "off"
                try:
                    core._model_without_reasoning = reasoning_key
                except Exception:
                    pass
            _prepare_retry(core)
            attempt = attempt.next(
                disable_reasoning=attempt.disable_reasoning
                or decision.disable_reasoning
            )
    finally:
        if video_files:
            delete_uploaded_video_files(client, list(video_files.values()))


def _registry_attempt(
    *,
    provider: str,
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    core: Any,
    use_responses_api: bool,
    stream_responses: bool,
    send_tools_this_round: bool,
    round_count: int,
    transport_selection: RoundTransportSelection | None = None,
    tool_discovery: Any | None = None,
    attempt: _RegistryAttempt,
    video_files: dict[tuple[str, str], str] | None = None,
    gemini_state: GeminiRoundState | None = None,
    call_maybe_thread_fn: Any = None,
) -> tuple[bool, str, str, list[dict[str, Any]]] | None:
    """Send one request. ``attempt`` tells how it ended when this returns None."""
    runtime: Any = None
    if transport_selection is not None:
        use_responses_api = transport_selection.use_responses_api
        stream_responses = transport_selection.streaming
    collected_chat = provider in COLLECTED_CHAT_PROVIDERS and not use_responses_api
    if collected_chat:
        stream_responses = False
    # Claude and the Messages and Converse APIs of other providers.
    message_api = not use_responses_api and bool(native_message_api(provider))
    if message_api:
        stream_responses = False
    live_reasoning = provider in REASONING_CHAT_PROVIDERS and not message_api
    reasoning_chat = live_reasoning and not use_responses_api
    gemini = provider in GEMINI_PROVIDERS
    # These requests take every tool as it is, and a weak answer is not repeated.
    plain_request = reasoning_chat or message_api or gemini
    discovery = tool_discovery
    if discovery is None:
        discovery = resolve_tool_discovery(
            provider=provider,
            depname=depname,
            # Capability is needed for both transports because the registry may
            # use Chat Completions while bootstrapping tool discovery.
            use_responses_api=True,
        )
    try:
        from .providers.runtime_registry import build_provider_runtime_registry
        from .runtime.round_contracts import RoundIdentifiers
        from .runtime.round_identity import (
            CredentialStoreWorkspaceKeyProvider,
            RoundIdentityFactory,
        )
        from .runtime.round_orchestrator import RoundOrchestrator

        marker = f"registry-{provider}-{round_count}-{id(core)}"
        if attempt.number:
            marker += f"-{attempt.number}"
        identifiers = RoundIdentifiers(
            turn_id=marker,
            round_id=marker,
            attempt_id=marker,
            request_id=marker,
            stream_id=marker,
            session_generation=_responses_session_generation(core),
        )
        workspace_id = str(getattr(core, "workdir", "") or os.getcwd())
        identity_factory = getattr(core, "round_identity_factory", None)
        supplied_key_provider = getattr(identity_factory, "key_provider", None)
        if not callable(
            getattr(identity_factory, "projection_id", None)
        ) or not callable(getattr(supplied_key_provider, "get_key", None)):
            key_provider = CredentialStoreWorkspaceKeyProvider()
            identity_factory = RoundIdentityFactory(workspace_id, key_provider)
        else:
            key_provider = supplied_key_provider
        if video_files is not None:
            from .providers.openai_video import prepare_video_references

            try:
                call_messages, _file_ids = prepare_video_references(
                    client, call_messages, model=depname, uploaded_files=video_files
                )
            except Exception as exc:
                attempt.error = exc
                return None
        tool_specs = getattr(core, "context_tool_specs", None)
        if send_tools_this_round and tool_specs is None:
            from . import tools as _tools

            tool_specs = _tools.get_tool_specs()
        tool_specs = tuple(tool_specs or ())
        if (
            send_tools_this_round
            and use_responses_api
            and discovery.uses_legacy_catalog
        ):
            tool_specs = tuple(_select_tool_specs_legacy(call_messages) or ())
        elif send_tools_this_round and not plain_request:
            tool_specs = _select_registry_tool_specs(
                tool_specs,
                discovery=discovery,
                use_responses_api=use_responses_api,
                round_count=round_count,
            )
        if provider == "sarashina" and send_tools_this_round and round_count <= 1:
            from .runtime.chat_tool_policy import (
                initial_sarashina_chat_completion_tools,
            )

            tool_specs = tuple(initial_sarashina_chat_completion_tools(tool_specs))
        if send_tools_this_round and not use_responses_api:
            from .runtime.chat_tool_policy import (
                limit_chat_completion_tools as _limit_chat_completion_tools,
            )
            from . import tools as _tools

            if not (collected_chat or plain_request):
                # The tool-count limit is OpenAI's.
                tool_specs = tuple(
                    _limit_chat_completion_tools(list(tool_specs), call_messages)
                )
            _tools.log_tools_being_sent(tool_specs, where="registry_chatcompletions")
        prepared_plan = getattr(core, "context_plan", None)
        if context_plan_matches(
            prepared_plan,
            call_messages,
            tool_specs if send_tools_this_round else (),
            history_revision=str(getattr(core, "history_revision", "") or ""),
            schema_revision=str(getattr(core, "context_schema_revision", "1") or "1"),
        ):
            # Reuse the standard hand-off when ContextManager already prepared
            # the exact post-transform context for this provider round.
            plan = prepared_plan
        else:
            plan = _build_round_context_plan(
                provider=provider,
                depname=depname,
                call_messages=call_messages,
                core=core,
                workspace_id=workspace_id,
                tool_specs=tool_specs if send_tools_this_round else (),
                key_provider=key_provider,
                history_revision=str(getattr(core, "history_revision", "") or ""),
                schema_revision=str(
                    getattr(core, "context_schema_revision", "1") or "1"
                ),
            )
        core.context_plan = plan
        transport = "responses" if use_responses_api else "chat_completions"
        from .providers.openai_projection_policy import build_openai_projection

        projection = build_openai_projection(
            provider=provider,
            model=depname,
            transport=transport,
            messages=call_messages,
            send_tools=send_tools_this_round,
            compaction_threshold=_get_shrink_max_tokens(depname),
            disable_reasoning=attempt.disable_reasoning,
        )
        options = projection.options
        reasoning = projection.reasoning
        auto_user_text = projection.auto_user_text
        effort_used = projection.effort_used
        if (live_reasoning or message_api) and effort_used:
            prefix = "auto->" if reasoning == "auto" else ""
            try:
                core.set_status(True, f"LLM:{prefix}{effort_used}")
            except Exception:
                pass
        if attempt.disable_reasoning:
            if options.get("reasoning") != {"effort": "none"}:
                options.pop("reasoning", None)
            options.pop("reasoning_effort", None)
        elif attempt.effort and isinstance(options.get("reasoning"), dict):
            options["reasoning"] = {**options["reasoning"], "effort": attempt.effort}
        if isinstance(options.get("reasoning"), dict):
            attempt.effort_used = options["reasoning"].get("effort")
        if use_responses_api:
            from .providers.responses_manager import get_responses_capabilities

            state = getattr(core, "responses_state", {})
            previous_id = (
                state.get("previous_response_id") if isinstance(state, dict) else None
            )
            if (
                isinstance(previous_id, str)
                and previous_id.startswith("resp_")
                and get_responses_capabilities(provider).previous_response_id
            ):
                options["previous_response_id"] = previous_id
                attempt.used_previous_response_id = True
        registry = build_provider_runtime_registry(
            provider=provider,
            client=client,
            model=depname,
            identifiers=identifiers,
            transport=transport,
            streaming=stream_responses,
            transport_selection=transport_selection,
            core=core,
            options=options,
            call_maybe_thread_fn=call_maybe_thread_fn,
            gemini_state=gemini_state,
        )
        runtime = registry.resolve(provider)
        foundry_progress_observer: Any = None
        if provider.strip().lower() == "foundry_local":
            from .providers.llm_foundry_local import FoundryLocalProgressObserver

            foundry_progress_observer = FoundryLocalProgressObserver(core)

        registry_event_observer = _registry_stream_event_observer(
            core,
            # Auto reasoning can retry a low-quality answer after the first
            # attempt completes. Do not publish that provisional attempt; the
            # final accepted answer is rendered once by the compatibility loop.
            # Gemini's adapter shows the stream itself.
            streaming=(
                stream_responses
                and not gemini
                and (reasoning_chat or str(reasoning or "").strip().lower() != "auto")
            ),
            progress_observer=foundry_progress_observer,
            reasoning_provider=provider_error_label(provider) if live_reasoning else "",
        )
        # Only some requests return raw items. Items left by an earlier response
        # must not be attached to this reply or decide whether its usage can be trusted.
        core._last_responses_output_items = None
        if use_responses_api and provider in {"openai", "azure", "lmstudio", "meta"}:
            # Commands that manage a stored response use this client.
            core._responses_client = client
            core._responses_provider = provider
            core._responses_model = depname

        cancellation = _CoreInterruptCancellationToken(
            core,
            delegate=getattr(core, "cancellation_token", None),
        )
        result = (
            RoundOrchestrator(registry)
            .run(
                plan,
                provider=provider,
                session={
                    "core": core,
                    "send_tools": send_tools_this_round,
                    "tool_discovery": discovery,
                    "identity_factory": identity_factory,
                    "responses_runtime": getattr(core, "responses_runtime", None),
                    "recovery_hint": getattr(core, "last_recovery_update", None),
                },
                cancellation=cancellation,
                on_event=registry_event_observer,
            )
            .result
        )
        if (
            reasoning == "auto"
            and not plain_request
            and getattr(client, "runs_tools", False) is not True
            and effort_used is not None
            and not attempt.disable_reasoning
            and result.status == "completed"
            and not result.tool_calls
            and _auto_low_quality(auto_user_text, result.assistant_text)
        ):
            from dataclasses import replace

            from .runtime.round_runtime import RoundAttemptBudget, RetryRequest

            next_effort = _bump_effort(effort_used)
            retry_budget = RoundAttemptBudget(
                total_limit=1, reason_limits={"feature_fallback": 1}
            )
            if next_effort and retry_budget.try_consume(
                RetryRequest("feature_fallback", "reasoning auto quality retry")
            ):
                retry_options = dict(options)
                if use_responses_api:
                    retry_options["reasoning"] = {"effort": next_effort}
                else:
                    retry_options["reasoning_effort"] = next_effort
                retry_identifiers = replace(
                    identifiers,
                    attempt_id=f"{identifiers.attempt_id}-auto-retry",
                    request_id=f"{identifiers.request_id}-auto-retry",
                    stream_id=f"{identifiers.stream_id}-auto-retry",
                )
                retry_registry = build_provider_runtime_registry(
                    provider=provider,
                    client=client,
                    model=depname,
                    identifiers=retry_identifiers,
                    transport=transport,
                    streaming=stream_responses,
                    transport_selection=transport_selection,
                    core=core,
                    options=retry_options,
                    call_maybe_thread_fn=call_maybe_thread_fn,
                )
                runtime = retry_registry.resolve(provider)
                result = (
                    RoundOrchestrator(retry_registry)
                    .run(
                        plan,
                        provider=provider,
                        session={
                            "core": core,
                            "send_tools": send_tools_this_round,
                            "tool_discovery": discovery,
                            "identity_factory": identity_factory,
                            "responses_runtime": getattr(
                                core, "responses_runtime", None
                            ),
                            "recovery_hint": getattr(
                                core, "last_recovery_update", None
                            ),
                        },
                        cancellation=cancellation,
                        on_event=registry_event_observer,
                    )
                    .result
                )
                core.round_attempt_budget = retry_budget
                core.last_auto_reasoning_retry = {
                    "initial_effort": effort_used,
                    "retry_effort": next_effort,
                }
        _finish_registry_stream(core, terminal_status=result.status)
        if result.status == "failed":
            core.context_projection_id = result.projection_id
            from .runtime.llm_error_classifier import LLMErrorClassifier

            # Keep structured provider fields (notably OpenAI's
            # context_length_exceeded error code) visible to the recovery
            # classifier, not just the human-readable message.
            error_text = str(result.error or "")
            # Compact the stored Responses session first. Shortening the local
            # history is the job of the round's error recovery.
            if (
                use_responses_api
                and not attempt.remote_recovery_used
                and LLMErrorClassifier().classify(RuntimeError(error_text)).kind
                == "context_overflow"
            ):
                from dataclasses import replace

                from .runtime.context_recovery import ContextRecoveryManager

                recovery = ContextRecoveryManager().plan(
                    context_plan=plan,
                    projection_id=result.projection_id,
                    error_text=error_text,
                    attempt_id=identifiers.attempt_id,
                    preserve_latest_user=True,
                )
                remote_plan = replace(
                    recovery,
                    strategy="provider_compact",
                    remote_session_mutation=True,
                )
                attempt.remote_recovery_used = True
                if _try_responses_remote_recovery(core, client, remote_plan):
                    attempt.resend = True
                    return None
        # A non-completed registry response is not a usable assistant turn. The
        # caller decides whether to send it again.
        if result.status != "completed":
            if use_responses_api:
                _sync_registry_responses_terminal(core, result.status)
            if result.status in {"cancelled", "interrupted"}:
                # An empty, handled result, so that no second request is sent. The
                # round loop consumes the pending interrupt and runs its
                # normal interrupt cleanup immediately after dispatch.
                try:
                    core._last_round_reason = "interrupted"
                except Exception:
                    pass
                return True, "", "", []
            _attempt_failure(attempt, runtime, status=result.status, error=result.error)
            return None

        if send_tools_this_round and not (
            collected_chat or plain_request or result.tool_calls
        ):
            # Some models write a tool call into their text.
            from dataclasses import replace

            from .providers.responses_common import parse_assistant_text_tool_calls

            text, written_calls = parse_assistant_text_tool_calls(result.assistant_text)
            if written_calls:
                result = replace(
                    result, assistant_text=text, tool_calls=tuple(written_calls)
                )

        # A completed registry response without text or tool calls is not a
        # usable assistant turn, also when it has a response ID. Let the caller
        # retry it rather than treating it as a successful final answer.
        metadata = getattr(result, "provider_metadata", None) or {}
        incomplete = str(metadata.get("incomplete_reason") or "")
        if not result.tool_calls and _effectively_empty_text(result.assistant_text):
            attempt.empty = True
            attempt.empty_reason = _empty_reply_reason(
                incomplete, metadata, getattr(result, "summary", None), options
            )
            attempt.reasoning_text = str(result.reasoning_text or "")
            return None
        if incomplete:
            print(
                _("[WARN] The reply was cut off (%(reason)s).") % {"reason": incomplete}
            )
        if video_files:
            # The files are deleted right after this round, so no later request
            # can continue this response.
            pass
        elif result.continuation_update and isinstance(
            getattr(core, "responses_state", None), dict
        ):
            core.responses_state["previous_response_id"] = result.continuation_update[
                "response_id"
            ]
            # Persist the runtime generation with the response ID. Otherwise
            # a restart restores the response but resets the ToolCallKey
            # generation used to validate its tool outputs.
            runtime = getattr(core, "responses_runtime", None)
            if runtime is not None:
                try:
                    core.responses_state["session_generation"] = int(
                        getattr(runtime, "session_generation", 0) or 0
                    )
                except (TypeError, ValueError):
                    pass
            # The session record of this response. Without it a reopened session
            # would continue from an older one.
            record_response = getattr(core, "set_active_response", None)
            if callable(record_response):
                record_response(
                    result.continuation_update["response_id"], status="completed"
                )
        elif use_responses_api:
            _sync_registry_responses_terminal(core, result.status)
        normalized_result = _result_tuple(result)
        if normalized_result is None:
            return None
        # The compatibility round loop publishes usage from the legacy core
        # snapshot after this adapter returns. Registry-backed rounds carry
        # provider-reported usage in RoundSummary instead, so bridge that
        # per-request delta back to the core or the CLI status line sees only
        # stale/empty legacy usage.
        summary = getattr(result, "summary", None)
        usage_delta = getattr(summary, "usage_delta", None)
        if isinstance(usage_delta, Mapping):
            usage_snapshot = {
                key[: -len("_delta")]: value
                for key, value in usage_delta.items()
                if isinstance(key, str)
                and key.endswith("_delta")
                and type(value) is int
                and value >= 0
            }
            try:
                core._last_responses_usage = usage_snapshot
            except (AttributeError, TypeError):
                pass
        if (
            (use_responses_api or collected_chat or reasoning_chat)
            and result.tool_calls
            and result.reasoning_text
            and not getattr(core, "_registry_reasoning_rendered", False)
        ):
            # Registry rounds collect stream events instead of displaying them
            # during execution. Preserve the reasoning summary on tool turns,
            # which do not reach the final-answer renderer.
            from .runtime.reasoning_renderer import render_tool_call_reasoning

            render_tool_call_reasoning(
                result.reasoning_text,
                provider=provider.capitalize(),
                core=core,
            )
        if gemini and stream_responses:
            core._registry_stream_output_rendered = True
        return normalized_result
    except Exception as exc:
        if use_responses_api:
            _sync_registry_responses_terminal(core, "failed")
        _finish_registry_stream(core, terminal_status="failed")
        _attempt_failure(attempt, runtime, status="failed")
        if getattr(runtime, "last_error", None) is not exc:
            # Our own code failed, before or after the request.
            attempt.error = exc
        return None
