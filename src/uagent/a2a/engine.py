from __future__ import annotations

import json
import math
import os
import shutil
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from typing import Any

from ..runtime.input_request import current_slot as _current_input_slot
from ..runtime.input_request import input_requested as _input_requested
from ..runtime.time_context import stamp_user_time
from ..env_utils import env_get
from ..tools.exec_background import current_notice_sink
from ..i18n import _
from .run_identity import (
    A2ARunIdentityError,
    a2a_run_turn_context,
    call_with_a2a_run_turn,
)

# Attaching the session store rewires process-wide core state (the
# log_message chain, the active session id, the tool callbacks), so
# two tasks attaching at once cross-wire their sessions: a task's
# messages land in the other task's session, and the first detach
# leaves the second task's wrapper installed after both finish.
# Store-attached tasks therefore run one at a time; tasks without a
# store (the store is opt-in per process) keep full concurrency.
_SESSION_ATTACH_LOCK = threading.Lock()

# The owning app's resolved sandbox mode, bound per turn by the server
# (build_app resolves it per app; see bind_sandbox_mode). Keeping it in
# a ContextVar instead of shared module state means two apps built in
# one process (embedding, tests) never read each other's mode.
_sandbox_mode: ContextVar[str] = ContextVar("uagent_a2a_sandbox_mode", default="off")


@contextmanager
def bind_sandbox_mode(mode: str):
    """Bind the owning app's sandbox mode for the context a turn runs in."""
    token = _sandbox_mode.set(str(mode or "off"))
    try:
        yield
    finally:
        _sandbox_mode.reset(token)


def _bound_sandbox_mode() -> str:
    return _sandbox_mode.get()


def _norm(v: str) -> str:
    return (v or "").strip().lower()


def _engine_mode() -> str:
    # Default: run the real uagent LLM flow.
    # Tests can set UAGENT_A2A_ENGINE=echo.
    return _norm(env_get("UAGENT_A2A_ENGINE", "uag")) or "uag"


def _capture_trusted_a2a_user_message(message: object) -> bool:
    """Capture only A2A inputs whose original request content was exact text."""

    try:
        from .models import current_a2a_input_content_is_exact_text

        if not current_a2a_input_content_is_exact_text():
            return False
        from ..runtime.observability.content_runtime import capture_trusted_user_message

        return bool(capture_trusted_user_message(message))
    except Exception:
        return False


def _a2a_task_authorization_is_current(scope: Any) -> bool:
    """Validate the active A2A task using task-local scope and lifecycle state."""
    try:
        from ..runtime.execution_broker import current_scope
        from ..runtime.execution import current_lifecycle

        if current_scope() != scope:
            return False
        lifecycle = current_lifecycle()
        if lifecycle is None:
            return False
        snapshot = lifecycle.snapshot()
        status = str(getattr(snapshot.status, "value", snapshot.status)).upper()
        # While a tool runs, its task waits for it. A sub-agent is such a tool,
        # and calls tools of its own.
        return status in {"RUNNING", "WAITING_TOOL"}
    except Exception:
        return False


def _a2a_task_cancelled_while_waiting() -> bool:
    """Whether this task's lifecycle left RUNNING while it waited.

    A task blocked on the session-attach lock can be cancelled from
    the server side: its asyncio task is cancelled and its lifecycle
    is moved out of RUNNING, but the worker thread launched through
    ``asyncio.to_thread()`` keeps running. Without a recheck after
    the lock wait, such a task would still attach a session and
    spend provider requests on a turn that was already reported
    cancelled. No lifecycle is bound for direct calls without a
    server task context; those have nothing that cancelled them.
    """
    try:
        from ..runtime.execution import current_lifecycle

        lifecycle = current_lifecycle()
        if lifecycle is None:
            return False
        snapshot = lifecycle.snapshot()
        status = str(getattr(snapshot.status, "value", snapshot.status)).upper()
        return status != "RUNNING"
    except Exception:
        return False


def _trusted_a2a_task_scope(task_id: str, project_path: str) -> Any:
    """Build the task scope from server-owned Task ID and Project context."""
    task = str(task_id or "").strip()
    if not task:
        raise ValueError("A2A task_id is required for tool execution scope")
    from ..runtime.execution_broker import TrustedSandboxScope

    return TrustedSandboxScope(
        deployment_id="a2a",
        principal_id="a2a-service",
        project_id=str(Path(project_path).resolve()),
        scope_kind="a2a-task",
        scope_id=task,
        settings_session_id=task,
    )


def _stage_workspace_files(
    manager: Any, scope: Any, files: list[tuple[str, str]]
) -> None:
    """Copy the thread's saved attachments into the task's tool workspace.

    Best effort: a staging failure is logged and the turn goes on (the
    model then finds the path missing and can say so).
    """
    try:
        # Existing files are kept: a task resumed after asking for input
        # finds its parked workspace, where the model may have edited a
        # staged attachment. (Destinations name the uploading task and
        # the file's position, so a new upload never collides.)
        error = manager.stage_files(
            scope,
            [(rel, Path(src)) for rel, src in files],
            replace_existing=False,
        )
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    if error:
        try:
            from ..runtime.logging_setup import log_event

            log_event("a2a.agui.attachments_not_staged", error=str(error)[:200])
        except Exception:
            pass


def _stage_host_workspace_files(files: list[tuple[str, str]]) -> None:
    """Copy the thread's saved attachments into the host working directory.

    In host mode (``--sandbox off``) the turn's tools run on the host
    in the server's working directory, so the workspace-relative
    paths the message advertises (``attachments/<taskId>/...``) must
    resolve there.  Best effort, mirroring ``_stage_workspace_files``:
    existing files are kept (a resumed task may have edited its copy)
    and a staging failure is logged, not raised.
    """
    error: str | None = None
    try:
        from ..runtime.mxc_backend import _staging_target

        root = Path(os.getcwd())
        for rel, src in files:
            target = _staging_target(root, rel)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if target.is_symlink():
                error = "[host staging] staging target is a symbolic link"
                break
            if target.exists():
                continue
            shutil.copyfile(Path(src), target, follow_symlinks=False)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    if error:
        try:
            from ..runtime.logging_setup import log_event

            log_event("a2a.agui.attachments_not_staged", error=str(error)[:200])
        except Exception:
            pass


_STRUCTURED_REPAIR_ATTEMPTS = 1


def _last_assistant_text(messages: list, start_idx: int) -> str:
    for msg in reversed(messages[start_idx:]):
        if isinstance(msg, dict) and msg.get("role") == "assistant":
            content = msg.get("content")
            if isinstance(content, str):
                return content
    return ""


def _reject_json_constant(name: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {name}")


def _contains_non_finite(value: Any) -> bool:
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, dict):
        return any(_contains_non_finite(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_non_finite(item) for item in value)
    return False


def _parse_structured_candidate(text: str) -> tuple[bool, Any]:
    """Parse the model's answer as JSON, tolerating one code fence."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            raw = "\n".join(lines[1:-1]).strip()
    try:
        value = json.loads(raw, parse_constant=_reject_json_constant)
    except Exception:
        return False, None
    if _contains_non_finite(value):
        # Python's parser accepts the non-standard NaN / Infinity
        # constants (rejected above) and also maps overflow literals
        # such as 1e400 to inf.  A non-finite number can never be
        # re-serialized as strict JSON, so it counts as not
        # matching, never as an accepted value.
        return False, None
    return True, value


def _structured_validation_errors(schema: dict, value: Any) -> list[str]:
    import jsonschema
    import referencing
    from referencing.exceptions import Unresolvable

    def _never_retrieve(uri: str) -> Any:
        # A client-supplied schema must never make this process
        # fetch a reference (that would be a server-side request
        # outside the tool sandbox and its approvals).  Only
        # in-document fragment references can resolve; the run
        # endpoint already rejects external ones, and this registry
        # is the second line of defence.
        raise Unresolvable(ref=uri)

    try:
        registry = referencing.Registry(retrieve=_never_retrieve)
        validator = jsonschema.validators.validator_for(schema)(
            schema, registry=registry
        )
        errors = sorted(
            validator.iter_errors(value),
            key=lambda e: [str(p) for p in e.path],
        )
    except Exception:
        # A schema that cannot be applied (an unresolvable reference
        # is the realistic case) must not fail the run: the answer
        # simply counts as not matching.
        return ["(root): the answer could not be checked against the schema"]
    out: list[str] = []
    for error in errors[:5]:
        path = ".".join(str(p) for p in error.path) or "(root)"
        out.append(f"{path}: {error.message}"[:200])
    return out


def _close_streamed_answer() -> None:
    """Close the streamed answer before another turn appends text.

    A turn's answer may already have streamed as one message; the
    next turn's text must stream as a fresh message instead of being
    concatenated onto it in a client's reconstruction of the
    conversation.  Only the AG-UI layer binds a boundary; every
    other entry point leaves this a no-op.
    """
    from ..runtime.identity_context import message_boundary

    boundary = message_boundary()
    if boundary is not None:
        try:
            boundary()
        except Exception:
            pass


def _apply_structured_output(
    run_scope: Any,
    messages: list,
    start_idx: int,
    run_turn: Any,
    *,
    log_message: Any = None,
) -> None:
    """Validate the turn's final answer against the run's schema.

    On a mismatch, one repair turn runs inside the same task: the
    problem goes back as a user message (the failed answer stays in
    the history) and the model answers again.  The outcome lands on
    the scope either way: ``structured_output`` on success, or
    ``structured_output_invalid`` when the last answer still does
    not match — the run itself still succeeds with its text.
    """
    schema = run_scope.output_schema
    if not isinstance(schema, dict):
        return
    try:
        import jsonschema  # noqa: F401
    except Exception:
        return
    # The verdict describes the answer that is final when this
    # validation runs: clear whatever an earlier turn of this run
    # left, so a Stop continuation cannot leak a stale value (or a
    # stale invalid flag) into the run's reported result.
    from ..runtime.identity_context import reset_structured_output

    reset_structured_output(run_scope)
    for attempt in range(_STRUCTURED_REPAIR_ATTEMPTS + 1):
        parsed_ok, value = _parse_structured_candidate(
            _last_assistant_text(messages, start_idx)
        )
        errors = _structured_validation_errors(schema, value) if parsed_ok else []
        if parsed_ok and not errors:
            run_scope.structured_output = value
            return
        if attempt >= _STRUCTURED_REPAIR_ATTEMPTS:
            break
        if run_scope.stop_reason == "max_tool_rounds":
            # The turn already spent the tool-round budget: a
            # repair turn would restart that budget from zero and
            # bury the limit stop.  Keep what there is and finish.
            break
        if parsed_ok:
            detail = "the answer did not match the schema:\n" + "\n".join(
                f"- {line}" for line in errors
            )
        else:
            detail = "the answer was not valid JSON"
        # The failed answer was already streamed as one message:
        # close it, so the repair's answer streams as a fresh
        # message instead of being concatenated onto the failed one
        # in a client's reconstruction of the conversation.
        _close_streamed_answer()
        correction = {
            "role": "user",
            "content": (
                "Your previous answer could not be used as the "
                f"structured result: {detail}.\n\nReply with only the "
                "corrected JSON value that matches the response "
                "schema. Do not add explanations, prose, or code "
                "fences."
            ),
        }
        messages.append(correction)
        if log_message is not None:
            try:
                log_message(correction)
            except Exception:
                pass
        run_turn()
    run_scope.structured_output_invalid = True


# How many times a Stop consultation may continue one run.  Fixed
# on purpose: the cap is a safety property of the run, not a tuning
# knob, and a client that could raise it could loop a run forever.
_STOP_CONTINUE_LIMIT = 3
# Extra turns per run for background commands that ended during it.
_BACKGROUND_NOTICE_LIMIT = 3


def _apply_stop_continuations(
    run_scope: Any,
    messages: list,
    start_idx: int,
    run_turn: Any,
    *,
    consult: Any,
    log_message: Any = None,
) -> dict[str, Any] | None:
    """Let a declared Stop hook continue a naturally finished turn.

    The consultant is asked only when the turn ended on its own —
    no recorded stop reason: a turn that spent the tool-round
    budget, failed, or was interrupted keeps its outcome and is
    never consulted, and cancellations never reach this point.
    A returned reason is appended as a user
    message and one more turn runs inside the same task — the same
    shape as the structured-output repair — at most
    ``_STOP_CONTINUE_LIMIT`` times per run.  No answer (or a failing
    consultant) simply ends the run: the consultation is advisory
    and fail-open, the opposite of the PreToolUse gate.

    A continuation the client asked for is not advisory in the
    same way: if its turn fails (recorded stop reason ``error``)
    or produces no new answer, the run must not quietly fall back
    to the earlier answer and report success — the failure is
    returned as the run's error instead.
    """
    for _round in range(_STOP_CONTINUE_LIMIT):
        if run_scope is not None and run_scope.stop_reason:
            # Only a natural completion — no recorded stop reason —
            # is consulted.  A spent budget (``max_tool_rounds``), a
            # failed turn (``error``), an interruption, or an
            # internal loop exit all end the run as they are.
            return None
        reason = consult("Stop", _last_assistant_text(messages, start_idx))
        if not reason:
            return None
        _close_streamed_answer()
        boundary_idx = len(messages)
        note = {"role": "user", "content": reason}
        messages.append(note)
        if log_message is not None:
            try:
                log_message(note)
            except Exception:
                pass
        run_turn()
        # Budget exhaustion comes first: a continuation that spent
        # the tool-round budget on tool calls, without producing a
        # final text answer, ends the run with the max_tool_rounds
        # outcome — a defined result, not a failed continuation.
        if (run_scope is not None and run_scope.stop_reason == "error") or (
            not _last_assistant_text(messages, boundary_idx)
            and not (
                run_scope is not None and run_scope.stop_reason == "max_tool_rounds"
            )
        ):
            return {
                "code": "INTERNAL",
                "message": _(
                    "The Stop continuation did not produce a new answer.",
                    default="The Stop continuation did not produce a new answer.",
                ),
            }
        if run_scope is not None and run_scope.output_schema is not None:
            _apply_structured_output(
                run_scope,
                messages,
                start_idx,
                run_turn,
                log_message=log_message,
            )
    return None


def _apply_background_notices(
    messages: list,
    run_turn: Any,
    *,
    commands: Any,
    stop_reason: Any,
    cancelled: Any,
    log_message: Any = None,
) -> None:
    """Continue a finished turn whose background commands have ended.

    Like the CLI, which hands a completion notice to the model as its next
    input. Commands still running are not waited for: they may be servers
    that never end. Their notices go to the conversation's next run.
    """
    for _round in range(_BACKGROUND_NOTICE_LIMIT):
        # A spent budget, a failure, or an interruption ends the run as it is.
        if stop_reason() or cancelled():
            return
        text = commands.take_model_text()
        if not text:
            return
        _close_streamed_answer()
        note = {"role": "user", "content": text}
        messages.append(note)
        if log_message is not None:
            try:
                log_message(note)
            except Exception:
                pass
        run_turn()
        if _input_requested():
            return


def run_once_uag(
    *,
    user_text: str,
    task_id: str = "",
    history: list[dict[str, Any]] | None = None,
    attachments: list[Any] | None = None,
    workspace_files: list[tuple[str, str]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Run one uagent round-trip and return (assistant_message, error).

    ``history`` carries earlier turns of the same A2A context (plain
    user/assistant message dicts, oldest first); they are placed after
    the initial messages and before the new user message so the round
    continues the conversation instead of starting over.
    ``attachments`` are the AG-UI run's validated attachments
    (:mod:`.agui_attachments`); they shape the new user message.
    ``workspace_files`` pairs workspace-relative paths with saved host
    files (the thread's attachments): they are copied into the task's
    isolated tool workspace once its scope is active.
    """
    if not str(task_id or "").strip():
        raise ValueError("A2A task_id is required for tool execution scope")

    # Local imports to avoid import-time side effects unless A2A server is used.
    from .. import core as core
    from .. import uagent_llm as llm_util
    from ..providers import util_providers as providers
    from .. import util_tools as tools_util
    from ..util_tools import build_initial_messages, image_file_to_data_url
    from ..runtime.identity_context import current_run_scope, hook_consultant
    from ..runtime.llm_error_log import capture_llm_errors
    from ..runtime.session_store import (
        attach_opt_in_session_store,
        detach_opt_in_session_store,
    )

    # A hosted run (AG-UI) may bind per-run options: a model override
    # applies to this turn only (the provider stays the server's
    # configured one).  The override goes INTO client construction —
    # parts of it depend on the model, e.g. Gemini's preview API
    # version — and mid-turn client rebuilds go through the same
    # wrapper so it holds for the whole turn.
    run_scope = current_run_scope()

    def _make_client(core_obj):
        if run_scope is not None and run_scope.model:
            return providers.make_client(core_obj, model_override=run_scope.model)
        return providers.make_client(core_obj)

    provider, client, depname = _make_client(core)
    if run_scope is not None:
        # The pair this turn actually runs on (the override when one
        # was declared); the AG-UI terminal usage entry names it.
        run_scope.effective_provider = str(provider or "")
        run_scope.effective_model = str(depname or "")
    _SESSION_ATTACH_LOCK.acquire()
    if _a2a_task_cancelled_while_waiting():
        # Cancelled while blocked on the lock: do not attach a
        # session or start the turn, and let the next task proceed.
        _SESSION_ATTACH_LOCK.release()
        return (
            {"role": "assistant", "content": ""},
            {
                "code": "CANCELLED",
                "message": _(
                    "A2A task was cancelled before its turn started.",
                    default="A2A task was cancelled before its turn started.",
                ),
            },
        )
    try:
        attached_store, _session_id = attach_opt_in_session_store(
            core, project_path=os.getcwd(), entry_point="a2a"
        )
    except BaseException:
        _SESSION_ATTACH_LOCK.release()
        raise
    if attached_store is None:
        _SESSION_ATTACH_LOCK.release()
    try:
        # Bind this task's session and the process's optional A2A local-message
        # endpoint to tool callbacks. A2A receives inbox messages only by explicit
        # task-level tool call, never through the background listener.
        tools_util.init_tools_callbacks(core, frontend="a2a")

        # The Responses API continuation is process-wide, and the previous
        # turn may belong to another conversation. This turn sends its own
        # history, so it must not continue that response.
        core.clear_responses_continuation()

        def _run_a2a_turn(fn, *args, **kwargs):
            return call_with_a2a_run_turn(
                fn,
                *args,
                session_id=str(_session_id or ""),
                **kwargs,
            )

        # A2A tasks have no local user to answer the instruction-file
        # selection prompt; never let a task block on console input.
        messages = build_initial_messages(core=core, skip_instruction_prompt=True)

        def _consult_hook(point: str, excerpt: str = "") -> str | None:
            # The hook consultations (SessionStart / UserPromptSubmit
            # context, the Stop verdict) are advisory: a consultant
            # that fails, times out, or returns nothing simply means
            # no context — or no continuation — for this run.
            consultant = hook_consultant()
            if consultant is None:
                return None
            try:
                text = consultant(point, excerpt)
            except Exception:
                return None
            return text if isinstance(text, str) and text else None

        def _append_context_message(text: str) -> None:
            context_msg = {"role": "system", "content": text}
            messages.append(context_msg)
            try:
                core.log_message(context_msg)
            except Exception:
                pass

        if not history:
            # First turn of this context: the session is starting,
            # so a declared SessionStart hook gets its consultation
            # and any context it returns joins the initial block.
            _session_context = _consult_hook("SessionStart")
            if _session_context:
                _append_context_message(_session_context)
        if run_scope is not None and run_scope.system_prompt_append:
            # Extra system text the hosting client supplied for this
            # run only: one more system message at the end of the
            # initial block, before any replayed history.
            append_msg = {
                "role": "system",
                "content": run_scope.system_prompt_append,
            }
            messages.append(append_msg)
            try:
                core.log_message(append_msg)
            except Exception:
                pass
        if run_scope is not None and run_scope.permission_mode == "plan":
            # Plan mode: the policy layer caps this run's tool
            # calls at read-only, so tell the model up front —
            # it should investigate and present a plan instead of
            # attempting changes that will be denied.
            plan_msg = {
                "role": "system",
                "content": (
                    "Permission mode for this run: plan. You may use "
                    "read-only tools to investigate, but you must not "
                    "modify anything: tool calls that write, send, or "
                    "delete will be denied. Present a concrete plan "
                    "for the user to approve instead of carrying it "
                    "out."
                ),
            }
            messages.append(plan_msg)
            try:
                core.log_message(plan_msg)
            except Exception:
                pass
        if run_scope is not None and run_scope.sub_agents:
            # Declared sub-agents: advertise them up front so the
            # model knows the extra agent_name values the
            # run_sub_agent tool accepts for this run (the tool's
            # own description lists only the built-in roles).
            agents_msg = {
                "role": "system",
                "content": (
                    "Additional sub-agents are defined for this run. "
                    "Delegate a task to one by calling the run_sub_agent "
                    "tool with its name as agent_name:\n"
                    + "\n".join(
                        f"- {agent.name}: {agent.description}"
                        for agent in run_scope.sub_agents
                    )
                ),
            }
            messages.append(agents_msg)
            try:
                core.log_message(agents_msg)
            except Exception:
                pass
        if run_scope is not None and run_scope.output_schema is not None:
            # Structured output for this run, expressed in the marker
            # form the provider adapters already read from system
            # messages (native json_schema where llmcapa confirms
            # support, the marker text itself as the instruction
            # everywhere else).  Validation of the final answer
            # happens after the turn, below.
            marker_msg = {
                "role": "system",
                "content": "response_mode: json\n\nresponse_schema:\n"
                + json.dumps(run_scope.output_schema, ensure_ascii=False, indent=2),
            }
            messages.append(marker_msg)
            try:
                core.log_message(marker_msg)
            except Exception:
                pass
        for prior in history or []:
            role = str(prior.get("role") or "")
            content = str(prior.get("content") or "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        background_commands = current_notice_sink()
        if background_commands is not None:
            # Commands of earlier runs that ended in the meantime.
            _ended_text = background_commands.take_model_text()
            if _ended_text:
                _append_context_message(_ended_text)
        # The prompt is being submitted: a declared
        # UserPromptSubmit hook may add context, which rides as a
        # system message immediately before the user's own words
        # (history replay never carries it — it stays this turn's).
        _prompt_context = _consult_hook("UserPromptSubmit", user_text)
        if _prompt_context:
            _append_context_message(_prompt_context)
        user_msg: dict[str, Any]
        if attachments:
            from .agui_attachments import build_user_message

            # The run's model override, else the client's model: the
            # routing asks llmcapa about the model that answers.
            user_msg = build_user_message(
                user_text,
                list(attachments),
                provider=str(provider or ""),
                model=(run_scope.model if run_scope is not None else None) or depname,
            )
            from ..runtime.identity_context import record_attachment_delivery
            from .agui_attachments import delivery_report

            record_attachment_delivery(
                delivery_report(
                    user_msg,
                    provider=str(provider or ""),
                    model=(run_scope.model if run_scope is not None else None)
                    or depname,
                )
            )
        else:
            user_msg = {"role": "user", "content": user_text}
        stamp_user_time(user_msg, core, remote=True)
        messages.append(user_msg)
        _capture_trusted_a2a_user_message(user_msg)
        try:
            core.log_message(user_msg)
        except Exception:
            pass

        start_idx = len(messages)

        # A2A is always a Remote ingress. MXC isolation is opt-in
        # (--sandbox / UAGENT_SANDBOX_MODE, resolved by build_app per
        # app and bound into this turn's context by the server): an
        # opted-in turn runs its tools in the isolated per-task
        # ProcessContainer scope, while the default off mode runs them
        # on the Host under the same Remote profile, with the
        # host-execution permission bound explicitly in the execution
        # profile below.
        from ..runtime.execution_broker import SecurityProfile, execution_profile
        from ..runtime.mxc_backend import current_session_manager

        scope = _trusted_a2a_task_scope(task_id, os.getcwd())
        tools_enabled = bool(getattr(core, "tools_enabled", True))
        sandbox_mode = _bound_sandbox_mode()
        sandbox_enabled = tools_enabled and sandbox_mode != "off"
        host_execution = tools_enabled and sandbox_mode == "off"
        sandbox_manager = current_session_manager() if sandbox_enabled else None
        scope_activated = False
    except BaseException:
        if attached_store is not None:
            try:
                detach_opt_in_session_store(core)
            except Exception:
                pass
            finally:
                _SESSION_ATTACH_LOCK.release()
        raise
    try:
        if sandbox_enabled and sandbox_manager is not None:
            sandbox_manager.activate_scope(scope)
            scope_activated = True
            if workspace_files:
                _stage_workspace_files(sandbox_manager, scope, workspace_files)
        elif host_execution and workspace_files:
            _stage_host_workspace_files(workspace_files)
        with (
            capture_llm_errors() as llm_errors,
            execution_profile(
                SecurityProfile.REMOTE,
                sandbox_enabled=sandbox_enabled,
                scope=scope,
                authorization_check=lambda: _a2a_task_authorization_is_current(scope),
                remote_host_execution=host_execution,
            ),
        ):
            if _a2a_task_cancelled_while_waiting():
                # Cancelled after the lock check above (for example
                # while building the initial messages): the finally
                # block still closes the sandbox scope, detaches the
                # session and releases the lock, but no provider
                # request is spent on this turn.
                return (
                    {"role": "assistant", "content": ""},
                    {
                        "code": "CANCELLED",
                        "message": _(
                            "A2A task was cancelled before its turn started.",
                            default="A2A task was cancelled before its turn started.",
                        ),
                    },
                )

            def _run_turn() -> None:
                _run_a2a_turn(
                    llm_util.run_llm_rounds,
                    provider,
                    client,
                    depname,
                    messages,
                    core=core,
                    make_client_fn=_make_client,
                    append_result_to_outfile_fn=tools_util.append_result_to_outfile,
                    try_open_images_from_text_fn=tools_util.try_open_images_from_text,
                )

            _run_turn()
            if background_commands is not None and not _input_requested():
                _apply_background_notices(
                    messages,
                    _run_turn,
                    commands=background_commands,
                    # Ordinary A2A requests have no run scope.
                    stop_reason=lambda: (
                        run_scope.stop_reason
                        if run_scope is not None
                        else str(getattr(core, "_last_round_reason", "") or "")
                    ),
                    cancelled=_a2a_task_cancelled_while_waiting,
                    log_message=core.log_message,
                )
            if _input_requested():
                # The turn asked the requester a question: it ends as
                # it is, without the structured-output pass or Stop
                # continuations (they run once the task completes).
                pass
            elif run_scope is not None and run_scope.output_schema is not None:
                _apply_structured_output(
                    run_scope,
                    messages,
                    start_idx,
                    _run_turn,
                    log_message=core.log_message,
                )
            _stop_error = (
                None
                if _input_requested()
                else _apply_stop_continuations(
                    run_scope,
                    messages,
                    start_idx,
                    _run_turn,
                    consult=_consult_hook,
                    log_message=core.log_message,
                )
            )
            if _stop_error is not None:
                return (
                    {"role": "assistant", "content": ""},
                    _stop_error,
                )
    finally:
        try:
            if sandbox_manager is not None and scope_activated:
                park = getattr(sandbox_manager, "park_scope", None)
                if _input_requested() and callable(park):
                    # The task waits for its requester's answer: keep
                    # the files this turn made for the resumed turn.
                    park(scope)
                else:
                    sandbox_manager.close_scope(scope)
        finally:
            # Sandbox cleanup must never skip detachment or the lock
            # release: a cleanup failure would otherwise block every
            # subsequent store-attached task at lock acquisition.
            if attached_store is not None:
                try:
                    detach_opt_in_session_store(core)
                finally:
                    _SESSION_ATTACH_LOCK.release()

    def _collect_attachments() -> list[dict[str, Any]]:
        attachments: list[dict[str, Any]] = []
        seen: set[str] = set()

        def _add_image_path(raw_path: str) -> None:
            if not raw_path:
                return
            expanded = Path(os.path.expandvars(os.path.expanduser(raw_path)))
            try:
                abs_path = expanded if expanded.is_absolute() else expanded.resolve()
            except Exception:
                abs_path = expanded
            key = str(abs_path)
            if key in seen:
                return
            if not abs_path.exists() or not abs_path.is_file():
                return
            try:
                data_url = image_file_to_data_url(str(abs_path))
            except Exception:
                return
            seen.add(key)
            attachments.append(
                {
                    "type": "image",
                    "mime": "image/png",
                    "name": abs_path.name,
                    "data_url": data_url,
                }
            )

        for msg in messages[start_idx:]:
            if not isinstance(msg, dict):
                continue
            if msg.get("role") != "tool":
                continue

            for att in msg.get("attachments") or []:
                if not isinstance(att, dict):
                    continue
                if str(att.get("type") or "").lower() != "image":
                    continue
                data_url = att.get("data_url") or att.get("dataUrl") or att.get("data")
                if not (isinstance(data_url, str) and data_url.startswith("data:")):
                    b64 = att.get("data_base64") or att.get("base64")
                    if isinstance(b64, str) and b64:
                        mime = str(att.get("mime") or "image/png")
                        data_url = f"data:{mime};base64,{b64}"
                if not isinstance(data_url, str) or not data_url.startswith("data:"):
                    continue
                name = str(att.get("name") or att.get("filename") or "image.png")
                mime = str(att.get("mime") or "image/png")
                key = f"{name}:{mime}:{hash(data_url)}"
                if key in seen:
                    continue
                seen.add(key)
                attachments.append(
                    {"type": "image", "mime": mime, "name": name, "data_url": data_url}
                )
        return attachments

    request_slot = _current_input_slot()
    if request_slot is not None and request_slot.request is not None:
        return _input_request_message(messages[start_idx:], request_slot.request), None

    # Find last assistant message produced by this turn only: replayed
    # history sits before start_idx, and a turn that fails before
    # producing a reply must report that instead of returning an
    # earlier turn's reply as if it were new.
    last_assistant: dict[str, Any] | None = None
    for m in reversed(messages[start_idx:]):
        if m.get("role") == "assistant":
            last_assistant = m
            break

    if not last_assistant:
        return (
            {"role": "assistant", "content": ""},
            {
                "code": "INTERNAL",
                # The provider's reason is otherwise only printed on
                # the server's console, where the requester (or an SDK
                # that launched the server) never sees it.
                "message": (llm_errors[-1] if llm_errors else "")
                or _(
                    "No assistant message produced.",
                    default="No assistant message produced.",
                ),
            },
        )

    attachments = _collect_attachments()
    if attachments:
        last_assistant = dict(last_assistant)
        last_assistant["attachments"] = attachments
        if not str(last_assistant.get("content") or "").strip():
            last_assistant["content"] = _(
                "Generated image(s).", default="Generated image(s)."
            )

    return last_assistant, None


# Bounds of the work summary replayed when an input-required task resumes.
_REPLAY_ITEM_CHARS = 1500
_REPLAY_TOTAL_CHARS = 8000


def _input_request_message(
    turn_messages: list[dict[str, Any]], request: Any
) -> dict[str, Any]:
    """The agent message of a turn that ended by asking the requester.

    ``content`` is the question the requester sees. ``input_required``
    marks the result for the server, and ``replay`` is the text the
    model gets back as its own turn when the task resumes: what it said
    and which tools it ran (with excerpts of their results) before it
    asked, so the work is not redone, then the question.
    """
    question = str(request.message)
    if request.choices:
        question += "\n" + "\n".join(
            f"{i}. {choice}" for i, choice in enumerate(request.choices, 1)
        )

    def _clip(text: str, limit: int) -> str:
        text = text.strip()
        return text if len(text) <= limit else text[:limit] + " …(truncated)"

    lines: list[str] = []
    for msg in turn_messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "assistant":
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                lines.append("Said: " + _clip(content, _REPLAY_ITEM_CHARS))
            for call in msg.get("tool_calls") or []:
                fn = (call or {}).get("function") or {}
                name = str(fn.get("name") or "")
                if not name or name == "human_ask":
                    continue
                lines.append(
                    f"Called {name}: " + _clip(str(fn.get("arguments") or ""), 300)
                )
        elif role == "tool":
            name = str(msg.get("name") or "tool")
            if name == "human_ask":
                continue
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                lines.append(f"Result of {name}: " + _clip(content, _REPLAY_ITEM_CHARS))
    work = "\n".join(lines)
    if len(work) > _REPLAY_TOTAL_CHARS:
        work = "…(earlier steps omitted)\n" + work[-_REPLAY_TOTAL_CHARS:]
    replay = (
        ("Before asking, I did the following:\n" + work + "\n\n" if work else "")
        + "I asked the requester:\n"
        + question
    )
    return {
        "role": "assistant",
        "content": question,
        "input_required": True,
        "replay": replay,
    }


def _mark_current_lifecycle_failed_if_error(
    error: dict[str, Any] | None,
) -> None:
    if error is None:
        return
    try:
        from ..runtime.execution import mark_current_lifecycle_failed

        mark_current_lifecycle_failed()
    except Exception:
        pass


def run_once(
    *,
    user_text: str,
    task_id: str = "",
    history: list[dict[str, Any]] | None = None,
    attachments: list[Any] | None = None,
    workspace_files: list[tuple[str, str]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    # The run's turn identity: the local principal, or -- when
    # UAGENT_A2A_MEMORY_PRINCIPAL names one -- that principal's scoped
    # turn (see run_identity). A preparation refusal on the configured
    # path fails the run as FAILED_PRECONDITION instead of escaping
    # as an exception, like an initialization failure below.
    try:
        with a2a_run_turn_context():
            return _run_once_in_turn(
                user_text=user_text,
                task_id=task_id,
                history=history,
                attachments=attachments,
                workspace_files=workspace_files,
            )
    except A2ARunIdentityError as e:
        result = (
            {"role": "assistant", "content": ""},
            {
                "code": "FAILED_PRECONDITION",
                "message": _(
                    "uagent initialization failed: %(err)s",
                    default=f"uagent initialization failed: {e}",
                )
                % {"err": e},
            },
        )
        _mark_current_lifecycle_failed_if_error(result[1])
        return result


def _run_once_in_turn(
    *,
    user_text: str,
    task_id: str = "",
    history: list[dict[str, Any]] | None = None,
    attachments: list[Any] | None = None,
    workspace_files: list[tuple[str, str]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    mode = _engine_mode()

    if mode == "echo":
        result = (
            {
                "role": "assistant",
                "content": _("ECHO: %(text)s", default=f"ECHO: {user_text}")
                % {"text": user_text},
            },
            None,
        )
    elif mode in ("uag", "uagent"):
        try:
            result = run_once_uag(
                user_text=user_text,
                task_id=task_id,
                history=history,
                attachments=attachments,
                workspace_files=workspace_files,
            )
        except (SystemExit, ValueError, RuntimeError) as e:
            result = (
                {"role": "assistant", "content": ""},
                {
                    "code": "FAILED_PRECONDITION",
                    "message": _(
                        "uagent initialization failed: %(err)s",
                        default=f"uagent initialization failed: {e}",
                    )
                    % {"err": e},
                },
            )
        except Exception as e:
            result = (
                {"role": "assistant", "content": ""},
                {
                    "code": "INTERNAL",
                    "message": _(
                        "uagent execution failed: %(etype)s: %(err)s",
                        default=f"uagent execution failed: {type(e).__name__}: {e}",
                    )
                    % {"etype": type(e).__name__, "err": e},
                },
            )
    else:
        result = (
            {"role": "assistant", "content": ""},
            {
                "code": "FAILED_PRECONDITION",
                "message": _("Unknown UAGENT_A2A_ENGINE: %(mode)s") % {"mode": mode},
            },
        )

    _mark_current_lifecycle_failed_if_error(result[1])
    return result
