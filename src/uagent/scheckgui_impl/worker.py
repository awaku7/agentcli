"""GUI background worker (split from scheckgui.py)."""

from __future__ import annotations

import os
import sys
import threading
from typing import Any, Optional
from queue import Empty as QueueEmpty

from PySide6 import QtCore

from ..i18n import _, detect_lang, set_thread_lang
from .. import core
from .. import tools
from ..core_impl.display import refresh_token_status, usage_display_enabled
from ..runtime import runtime_init as _runtime_init
from ..runtime.execution import lifecycle_execution
from ..runtime.local_messaging import (
    OUTCOME_FAILED,
    OUTCOME_REJECTED,
    RequestTurn,
    local_messaging_enabled,
    reply_notice,
    reply_turn_text,
    request_turn_text,
    safe_message_preview,
    start_host_local_messaging,
    stop_host_local_messaging,
)
from ..runtime.output_kind import output_kind
from ..runtime.steering import make_steering_message
from ..runtime.time_context import stamp_user_time
from ..runtime.token_ledger import TokenUsage
from ..runtime.usage_report import UsageReport, bind_usage_report
from ..runtime.turn_context_runtime import (
    call_with_resolved_turn_context,
    resolved_turn_context,
)
from ..scheduler import start_background_scheduler
from ..scheduler.delivery import (
    hold_timer_for_other_session,
    is_timer_event,
    take_held_timer,
    timer_line,
    timer_turn_text,
)
from ..util_tools import (
    append_result_to_outfile,
    build_initial_messages,
    build_long_memory_system_message,
    build_multimodal_user_message,
    extract_last_assistant_text,
    handle_command,
    _run_auto_pilot_loop,
    provider_allows_chat_vision,
)
from ..tools.pybitchat_shared import (
    cancel_bitchat_turn,
    finish_bitchat_turn,
    is_chat_mode,
    set_active_bitchat_turn,
    set_llm_event_queue,
)
from ..uagent_llm import run_llm_rounds as util_run_llm_rounds
from ..image_session import build_image_session_message
from ..providers.util_providers import make_client as util_make_client
from ..tools.context import ToolCallbacks, get_callbacks
from ..tools.skill_history import make_finish_skill_handler
from . import pending_messages
from .config import GuiConfig
from .leave_turn import turn_left
from .state import _log_buffer, _log_lock, mark_new_session_output


def _run_lifecycle(fn, *args, **kwargs):
    def _on_lifecycle(snapshot) -> None:
        try:
            core.set_status(
                snapshot.status.value
                not in {"COMPLETED", "FAILED", "CANCELLED", "TIMEOUT"},
                snapshot.status.value,
            )
        except Exception:
            pass

    with resolved_turn_context(
        entry_point="gui",
        project_path=os.getcwd(),
        session_id=str(getattr(core, "session_id", "") or ""),
    ) as turn_context:
        with lifecycle_execution(
            on_transition=_on_lifecycle,
            turn_context=turn_context,
        ):
            return fn(*args, **kwargs)


def _native_video_paths(
    paths: list[str], *, provider: str, model: Any, settings: Any
) -> list[str]:
    """The videos this model takes natively.

    The transport is predicted (None), as for documents, so an automatic
    Responses selection takes videos too.
    """
    from ..attachment_routing import native_file_attachments

    entries = native_file_attachments(
        paths,
        provider=provider,
        model=model,
        use_responses_api=None,
        settings=settings,
    )
    return [str(entry["saved_path"]) for entry in entries]


def _log_gui_user_message(
    message: dict[str, Any], *, attachment_derived: bool = False
) -> None:
    """Log a GUI user envelope without exposing attachment-derived text to capture."""
    if not attachment_derived:
        core.log_message(message)
        return
    envelope = dict(message)
    envelope["attachments"] = True
    core.log_message(envelope)


class ScheckWorker(QtCore.QObject):
    """Worker that runs the LLM loop."""

    sig_finished = QtCore.Signal()
    sig_history_bootstrap = QtCore.Signal(list)
    sig_image_event = QtCore.Signal(dict)
    sig_job_notice = QtCore.Signal(dict)
    sig_job_confirmation_request = QtCore.Signal(object)
    sig_job_confirmation_cancel = QtCore.Signal(str)
    sig_inception_diffusion = QtCore.Signal(object)
    sig_token_usage = QtCore.Signal(str, str)  # full and narrow text

    def __init__(self, cfg: GuiConfig):
        super().__init__()
        self.cfg = cfg
        self.tools = tools
        self.messages: list[dict[str, Any]] = []
        self.image_session: Optional[dict[str, Any]] = None
        self._stop = threading.Event()
        self._local_request_turn: RequestTurn | None = None
        self._provider = ""
        self._client = None
        self._depname = ""

    def _attach_native_files(self, message, files, provider, use_responses_api):
        """Add the files the shared routing sends natively (e.g. a PDF to
        Claude) to the message's attachments; others stay named by path."""
        try:
            from ..attachment_routing import native_file_attachments

            extra = native_file_attachments(
                list(files or []),
                provider=provider,
                model=getattr(self, "_depname", None),
                use_responses_api=use_responses_api,
            )
        except Exception:
            return
        if extra:
            message["attachments"] = list(message.get("attachments") or []) + extra

    def _run_gui_turn(self, fn, *args, **kwargs):
        from .sub_agent_jobs import refresh_gui_job_owner

        refresh_gui_job_owner(core, str(getattr(core, "session_id", "") or ""))
        if bool(getattr(core, "_sandbox_enabled", False)):
            from ..runtime.execution_broker import SecurityProfile, execution_profile
            from ..runtime.mxc_backend import current_session_manager, startup_scope

            active_scope = startup_scope(
                entry_point="gui",
                project_path=os.getcwd(),
                session_id=str(getattr(core, "session_id", "") or ""),
            )
            sandbox_manager = current_session_manager()
            if sandbox_manager is not None:
                sandbox_manager.activate_scope(active_scope)
            with execution_profile(
                SecurityProfile.LOCAL_TRUSTED,
                sandbox_enabled=True,
                scope=active_scope,
            ):
                return call_with_resolved_turn_context(
                    fn,
                    *args,
                    entry_point="gui",
                    project_path=os.getcwd(),
                    session_id=str(getattr(core, "session_id", "") or ""),
                    **kwargs,
                )
        return call_with_resolved_turn_context(
            fn,
            *args,
            entry_point="gui",
            project_path=os.getcwd(),
            session_id=str(getattr(core, "session_id", "") or ""),
            **kwargs,
        )

    def _prepare_steering_message(
        self, text: str, history: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        # The turn's context is active already, so the hook needs no other.
        if is_chat_mode() == "on":
            return None
        return make_steering_message(text, history, core)

    def _run_steerable_rounds(self, *args, **kwargs):
        """Run a turn that takes the messages its user sends meanwhile."""
        with pending_messages.PENDING.inbox.turn(self._prepare_steering_message):
            return util_run_llm_rounds(*args, **kwargs)

    def _rounds_for(self, ev: dict[str, Any]):
        """The round loop for an event: only the user of this window may steer."""
        if (
            ev.get("run_id")
            or ev.get("src") in {"bitchat", "local_messaging"}
            or self._local_request_turn is not None
            or is_chat_mode() == "on"
        ):
            return util_run_llm_rounds
        return self._run_steerable_rounds

    def _init_callbacks(self):
        cb = ToolCallbacks(
            set_status=core.set_status,
            debug=getattr(core, "debug", None),
            log=getattr(core, "log", None),
            error=getattr(core, "error", None),
            exception=getattr(core, "exception", None),
            rewrite_current_log_from_messages=getattr(
                core, "rewrite_current_log_from_messages", None
            ),
            log_message=getattr(core, "log_message", None),
            image_event=self.sig_image_event.emit,
            get_env=core.get_env,
            truncate_output=core.truncate_output,
            human_ask_lock=core.human_ask_lock,
            human_ask_active_ref=(lambda: core.human_ask_active),
            human_ask_set_active=(lambda v: setattr(core, "human_ask_active", bool(v))),
            human_ask_queue_ref=(lambda: core.human_ask_queue),
            human_ask_set_queue=(lambda q: setattr(core, "human_ask_queue", q)),
            human_ask_lines_ref=(lambda: core.human_ask_lines),
            human_ask_multiline_active_ref=(lambda: core.human_ask_multiline_active),
            human_ask_set_multiline_active=(
                lambda v: setattr(core, "human_ask_multiline_active", bool(v))
            ),
            human_ask_set_password=(
                lambda v: setattr(core, "human_ask_is_password", bool(v))
            ),
            human_ask_set_message=(
                lambda v: setattr(core, "human_ask_message", str(v))
            ),
            human_ask_set_choices=(
                lambda v: setattr(core, "human_ask_choices", list(v))
            ),
            is_auto_pilot_active=(lambda: core.auto_pilot_active),
            event_queue=core.event_queue,
            session_id=getattr(core, "session_id", None),
            local_messaging_runtime_ref=lambda: getattr(
                core, "_local_messaging_runtime", None
            ),
            cmd_encoding=core.CMD_ENCODING,
            cmd_exec_timeout_ms=core.CMD_EXEC_TIMEOUT_MS,
            python_exec_timeout_ms=core.PYTHON_EXEC_TIMEOUT_MS,
            exec_progress_enabled=getattr(core, "EXEC_PROGRESS_ENABLED", True),
            exec_slice_ms=getattr(core, "EXEC_SLICE_MS", 15_000),
            url_fetch_timeout_ms=core.URL_FETCH_TIMEOUT_MS,
            url_fetch_max_bytes=core.URL_FETCH_MAX_BYTES,
            read_file_max_bytes=core.READ_FILE_MAX_BYTES,
            is_gui=True,
            frontend="gui",
        )
        self.tools.init_callbacks(cb)

    def _publish_token_usage(self, usage: TokenUsage) -> bool:
        shown = usage_display_enabled()
        self.sig_token_usage.emit(*(usage.lines() if shown else ("", "")))
        return shown

    @QtCore.Slot()
    def run(self):
        with bind_usage_report(UsageReport(self._publish_token_usage)):
            self._run()

    def _run(self):
        prev_finish_skill = None
        try:
            self._init_callbacks()
            from .sub_agent_jobs import initialize_gui_job_runtime

            initialize_gui_job_runtime(core, self)
            try:
                setattr(
                    core,
                    "_inception_diffusion_callback",
                    self.sig_inception_diffusion.emit,
                )
            except Exception:
                pass
            start_background_scheduler(core.event_queue)
            set_llm_event_queue(core.event_queue)
            if local_messaging_enabled():
                try:
                    _local_runtime, _local_peers = start_host_local_messaging(
                        core,
                        core.event_queue,
                        entrypoint="gui",
                        status_provider=core.local_peer_status_text,
                        deliver_requests=True,
                    )
                    if _local_peers:
                        print(_("[LOCAL] Available UAG peers:"))
                        for _peer in _local_peers:
                            print(
                                "  %(endpoint)s (%(entrypoint)s, pid=%(pid)s)"
                                % {
                                    "endpoint": safe_message_preview(
                                        str(_peer.get("endpoint_id") or "")
                                    ),
                                    "entrypoint": _peer.get("entrypoint", "cli"),
                                    "pid": _peer.get("pid", "?"),
                                }
                            )
                except Exception as exc:
                    print(
                        _("[LOCAL] Local messaging could not start: %(error)s")
                        % {"error": f"{type(exc).__name__}: {exc}"}
                    )
            if not bool(getattr(core, "_sandbox_enabled", False)):
                try:
                    self.tools.start_tools_warmup()
                except Exception:
                    pass

            try:
                set_thread_lang(detect_lang())
            except Exception:
                pass
            if not bool(getattr(core, "_sandbox_enabled", False)):
                try:
                    from ..runtime.runtime_plugins import load_plugins_status_at_startup

                    _plugins, _plugins_status = load_plugins_status_at_startup(
                        activate=True
                    )
                    if _plugins_status:
                        print(_plugins_status, flush=True)
                except Exception as e:
                    try:
                        print(
                            "[WARN] " + _("Plugin load failed: %(err)s") % {"err": e},
                            flush=True,
                        )
                    except Exception:
                        pass

            try:
                self._provider, self._client, self._depname = util_make_client(core)
            except Exception as e:
                print(
                    "[FATAL] "
                    + _("Failed to initialize LLM client: %(err)s") % {"err": e},
                    file=sys.stderr,
                )
                return
            if (
                self._provider == "openrouter"
                and (self._depname or "").strip() == "openrouter/auto"
            ):
                raw_fb = (
                    os.environ.get("UAGENT_OPENROUTER_FALLBACK_MODELS", "") or ""
                ).strip()
                if raw_fb:
                    print("[INFO] " + _("OpenRouter fallback models enabled."))

            self.messages = build_initial_messages(
                core=core, defer_instruction_prompt=True
            )
            history_entries = []
            for msg in self.messages:
                if msg.get("role") != "user":
                    continue
                content = msg.get("content")
                if isinstance(content, str) and content.strip():
                    normalized = content.replace("\r", "").strip()
                    if normalized and normalized not in history_entries:
                        history_entries.append(normalized)
            if history_entries:
                self.sig_history_bootstrap.emit(history_entries)
            cb = get_callbacks()
            prev_finish_skill = cb.finish_skill
            cb.finish_skill = make_finish_skill_handler(self.messages, core)

            from ..tools import long_memory as personal_long_memory

            print("[INFO] " + _("Loaded long-term memory."))

            try:
                before_len = len(self.messages)
                _runtime_init.append_long_memory_system_messages(
                    core=core,
                    messages=self.messages,
                    build_long_memory_system_message_fn=build_long_memory_system_message,
                    personal_long_memory_mod=personal_long_memory,
                )

                for m in self.messages[before_len:]:
                    core.log_message(m)

            except Exception as e:
                print(
                    "[WARN] "
                    + _(
                        "Exception occurred while loading shared long-term memory: %(err)s"
                    )
                    % {"err": e}
                )

            # The instruction-file selection was deferred while the
            # initial messages were built; the window is up now, so
            # ask through its human_ask dialog before the first turn.
            try:
                from ..runtime import runtime_instructions as _instructions

                if _instructions.has_pending_instructions():
                    _instructions.resolve_pending_instructions_via_prompt(
                        self.messages, core=core
                    )
                    initial_prompt = _instructions.consume_pending_initial_prompt()
                    if initial_prompt:
                        core.event_queue.put(
                            {"kind": "gui_user", "text": initial_prompt}
                        )
            except Exception:
                pass

            from ..scheduler import (
                SchedulerRunStore,
                SchedulerWorker,
                run_scheduled_callback_with_tools,
            )

            scheduled_run_store = SchedulerRunStore()

            def _run_scheduled_lifecycle(event, *args, **kwargs):
                run_id = str(event.get("run_id") or "").strip()
                if not run_id:
                    return _run_lifecycle(*args, **kwargs)
                run = scheduled_run_store.get(run_id)
                metadata = dict((run.metadata if run else {}) or {})
                try:

                    def _execute_scheduled(_payload):
                        return run_scheduled_callback_with_tools(
                            _run_lifecycle,
                            *args,
                            tool_names=metadata.get("required_tools") or [],
                            reason=f"scheduled run:{run_id}",
                            sandbox_enabled=bool(
                                getattr(core, "_sandbox_enabled", False)
                            ),
                            **kwargs,
                        )

                    result = SchedulerWorker(scheduled_run_store).execute(
                        run_id,
                        _execute_scheduled,
                        timeout_sec=float(metadata.get("timeout_sec") or 0),
                        retry_limit=int(metadata.get("retry_limit") or 0),
                        retry_backoff_sec=int(metadata.get("retry_backoff_sec") or 0),
                    )
                except Exception as exc:
                    try:
                        scheduled_run_store.finish(
                            run_id, status="failed", error=str(exc)
                        )
                    except Exception:
                        pass
                    raise
                else:
                    try:
                        scheduled_run_store.finish(run_id)
                    except Exception:
                        pass
                    return result

            def _run_direct_event(event):
                run_id = str(event.get("run_id") or "").strip()
                if not run_id:
                    raise RuntimeError("direct scheduled event has no run_id")
                run = scheduled_run_store.get(run_id)
                metadata = dict((run.metadata if run else {}) or {})
                target_tool = str(metadata.get("target_tool") or "").strip()
                target_args = metadata.get("target_args") or {}
                required = list(metadata.get("required_tools") or [])
                if target_tool and target_tool not in required:
                    required.append(target_tool)
                from ..scheduler import execute_direct_tool

                def _execute_scheduled(_payload):
                    return run_scheduled_callback_with_tools(
                        self._run_gui_turn,
                        execute_direct_tool,
                        target_tool,
                        target_args,
                        tool_names=required,
                        reason=f"scheduled direct run:{run_id}",
                        sandbox_enabled=bool(getattr(core, "_sandbox_enabled", False)),
                    )

                result = SchedulerWorker(scheduled_run_store).execute(
                    run_id,
                    _execute_scheduled,
                    timeout_sec=float(metadata.get("timeout_sec") or 0),
                    retry_limit=int(metadata.get("retry_limit") or 0),
                    retry_backoff_sec=int(metadata.get("retry_backoff_sec") or 0),
                )
                print(
                    _("[SCHEDULE] Direct tool %(tool)s completed: %(result)s")
                    % {"tool": target_tool, "result": result}
                )
                return result

            while not self._stop.is_set():
                try:
                    if self._local_request_turn is not None:
                        # The previous iteration ran a local peer's request;
                        # its turn has ended on every path back here.
                        _finished_turn = self._local_request_turn
                        self._local_request_turn = None
                        _finished_turn.finish(
                            self.messages,
                            round_reason=getattr(core, "_last_round_reason", ""),
                        )
                    ev = (
                        take_held_timer(core)
                        or pending_messages.PENDING.next_event()
                        or core.event_queue.get(timeout=0.5)
                    )
                    turn_left(core)
                    if not pending_messages.PENDING.claim(ev):
                        continue
                    kind = ev.get("kind")
                    if is_timer_event(ev):
                        if hold_timer_for_other_session(ev, core):
                            continue
                        print(timer_line(ev))
                        kind = "timer"
                        ev = {**ev, "kind": kind, "text": timer_turn_text(ev)}
                    # Progress notes (tool / reasoning) for a bitchat
                    # peer are scoped to the event about to run.
                    set_active_bitchat_turn(
                        ev.get("reply_route") if ev.get("src") == "bitchat" else None
                    )

                    if isinstance(ev.get("chat_room"), dict):
                        # A room-bound device's messages belong to its
                        # own session, which only the CLI loop binds.
                        # Never run one against the GUI's history.
                        print(
                            _(
                                "[bitchat] Skipped a room-bound device message: "
                                "device rooms are handled by the CLI."
                            )
                        )
                        if ev.get("src") == "bitchat":
                            cancel_bitchat_turn()
                        continue

                    if kind == "local_agent_started":
                        _peer = (
                            ev.get("peer") if isinstance(ev.get("peer"), dict) else {}
                        )
                        _runtime = getattr(core, "_local_messaging_runtime", None)
                        _peer_id = str(_peer.get("endpoint_id") or "")
                        if _runtime is not None and _runtime.is_peer_active(_peer_id):
                            print(
                                _(
                                    "[LOCAL] Another UAG peer is online: %(endpoint)s (pid=%(pid)s)"
                                )
                                % {
                                    "endpoint": safe_message_preview(_peer_id),
                                    "pid": _peer.get("pid", "?"),
                                }
                            )
                        continue

                    if kind == "local_status_received":
                        _message = (
                            ev.get("message")
                            if isinstance(ev.get("message"), dict)
                            else {}
                        )
                        print(
                            _("[LOCAL] Status from %(sender)s: %(status)s")
                            % {
                                "sender": safe_message_preview(
                                    str(_message.get("sender_endpoint_id") or "peer")
                                ),
                                "status": safe_message_preview(
                                    str(_message.get("body") or "")
                                ),
                            }
                        )
                        continue

                    if kind == "local_request_received":
                        _message = (
                            ev.get("message")
                            if isinstance(ev.get("message"), dict)
                            else {}
                        )
                        _sender = str(_message.get("sender_endpoint_id") or "peer")
                        print(
                            _("[LOCAL] Request from %(sender)s: %(text)s")
                            % {
                                "sender": safe_message_preview(_sender),
                                "text": safe_message_preview(
                                    str(_message.get("body") or "")
                                )[:200],
                            }
                        )
                        # Mirror the CLI loop: deliver the request as the
                        # next turn's input, fenced as untrusted external
                        # content, through the user-turn path below.
                        ev = {
                            "kind": "user",
                            "src": "local_messaging",
                            "text": request_turn_text(_message),
                        }
                        kind = "user"
                        self._local_request_turn = RequestTurn(
                            getattr(core, "_local_messaging_runtime", None),
                            _message,
                            self.messages,
                        )

                    if kind == "local_reply_received":
                        _message = (
                            ev.get("message")
                            if isinstance(ev.get("message"), dict)
                            else {}
                        )
                        print(reply_notice(_message))
                        ev = {
                            "kind": "user",
                            "src": "local_messaging",
                            "text": reply_turn_text(_message),
                        }
                        kind = "user"

                    if kind == "exec_job_notice":
                        # Mirror the CLI loop: show the lifecycle line,
                        # then hand the notice to the LLM as a timer
                        # event (below) unless exec_poll already
                        # delivered the terminal state in full.
                        notice = (
                            ev.get("notice")
                            if isinstance(ev.get("notice"), dict)
                            else {}
                        )
                        try:
                            from ..cli_impl.exec_notices import (
                                format_exec_notice,
                                format_exec_notice_prompt,
                            )
                            from ..tools.exec_background import (
                                claim_notice_llm_delivery,
                                notice_targets_other_session,
                                stash_pending_notice,
                            )

                            print(format_exec_notice(notice))
                            if notice_targets_other_session(
                                notice, getattr(core, "session_id", None)
                            ):
                                # Started by another session (switched
                                # away from while it ran): hold it for
                                # that session's next turn instead of
                                # delivering it to the wrong conversation.
                                stash_pending_notice(core, notice)
                                continue
                            llm_notice = claim_notice_llm_delivery(notice)
                        except Exception:
                            llm_notice = None
                        if llm_notice is None:
                            continue
                        ev = {
                            "kind": "timer",
                            "text": format_exec_notice_prompt(llm_notice),
                        }
                        kind = "timer"

                    if kind == "command":
                        command_text = ev.get("text", "")
                        ev["started"] = True
                        if ev.get("echo"):
                            # Given with a button: name what the output is for.
                            with output_kind("user"):
                                sys.stdout.write(command_text + "\n")
                        from .sub_agent_jobs import (
                            run_gui_command_with_session_transition_guard,
                        )

                        previous_session = getattr(core, "session_id", None)
                        command_executed, result, lingering = (
                            run_gui_command_with_session_transition_guard(
                                core,
                                command_text,
                                lambda: handle_command(
                                    command_text,
                                    self.messages,
                                    self._client,
                                    self._depname,
                                    core=core,
                                ),
                            )
                        )
                        if not command_executed:
                            print(
                                "GUI session switch cancelled; Sub-Agent workers "
                                "are still running: " + ", ".join(lingering)
                            )
                            continue
                        if (
                            command_text.lower().split()[1:2] == ["new"]
                            and getattr(core, "session_id", None) != previous_session
                        ):
                            mark_new_session_output()
                        if getattr(core, "session_id", None) != previous_session:
                            refresh_token_status(self.messages, model=self._depname)
                        if not result:
                            self._stop.set()
                            break
                        if getattr(result, "run_llm", False):
                            prompt = (
                                getattr(result, "prompt", None)
                                or "Run the loaded skill."
                            )
                            m = {"role": "user", "content": prompt}
                            stamp_user_time(m, core, remote=ev.get("src") == "bitchat")
                            self.messages.append(m)
                            core.log_message(m)
                            self.image_session = build_image_session_message(
                                self.messages, self._depname
                            )
                            _run_scheduled_lifecycle(
                                ev,
                                self._run_gui_turn,
                                self._rounds_for(ev),
                                self._provider,
                                self._client,
                                self._depname,
                                self.messages,
                                core=core,
                                make_client_fn=util_make_client,
                                append_result_to_outfile_fn=append_result_to_outfile,
                                try_open_images_from_text_fn=lambda _: None,
                            )
                            if core.auto_pilot_active:
                                _run_lifecycle(
                                    self._run_gui_turn,
                                    _run_auto_pilot_loop,
                                    self._provider,
                                    self._client,
                                    self._depname,
                                    self.messages,
                                    core=core,
                                    make_client_fn=util_make_client,
                                    append_result_to_outfile_fn=append_result_to_outfile,
                                    try_open_images_from_text_fn=lambda _: None,
                                )
                    elif kind == "schedule_notice":
                        notice = (ev.get("text", "") or "").strip()
                        if notice:
                            print("[INFO] " + notice)
                        continue
                    elif kind == "scheduled_direct":
                        try:
                            _run_direct_event(ev)
                        except Exception as exc:
                            print(
                                _("Scheduled direct tool failed: %(err)s")
                                % {"err": exc}
                            )
                        continue
                    elif kind in ("user", "timer", "gui_user"):
                        text = ev.get("text", "")
                        if (
                            kind != "timer"
                            and ev.get("src") != "local_messaging"
                            and is_chat_mode() == "on"
                        ):
                            continue
                        # Completion notices held for this session join
                        # its next turn, ahead of its text (see the CLI
                        # loop's exec_job_notice handling).
                        try:
                            from ..cli_impl.exec_notices import (
                                format_exec_notice_prompt,
                            )
                            from ..tools.exec_background import (
                                drain_pending_notices,
                            )

                            held_notices = drain_pending_notices(
                                core, getattr(core, "session_id", None)
                            )
                        except Exception:
                            held_notices = []
                        if held_notices:
                            text = (
                                "\n\n".join(
                                    format_exec_notice_prompt(held)
                                    for held in held_notices
                                )
                                + "\n\n"
                                + text
                            )
                        files = list(ev.get("files", []) or [])
                        attachment_derived = bool(
                            files or ev.get("images") or ev.get("videos")
                        )

                        if files:
                            file_lines = [
                                _("[Attached File] %(name)s (%(path)s)")
                                % {"name": os.path.basename(p), "path": p}
                                for p in files
                            ]
                            if file_lines:
                                if text.strip():
                                    text = (
                                        text.rstrip() + "\n\n" + "\n".join(file_lines)
                                    )
                                else:
                                    text = "\n".join(file_lines)

                        try:
                            from ..hooks_engine import (
                                fire_user_prompt_submit,
                                inject_hook_context,
                                collect_hook_block_decision,
                            )

                            _ups_results = self._run_gui_turn(
                                fire_user_prompt_submit, text
                            )
                            _ups_block = collect_hook_block_decision(_ups_results)
                            if _ups_block is not None:
                                _reason = (_ups_block.get("reason") or "").strip()
                                if not _reason:
                                    _reason = "Blocked by UserPromptSubmit hook."
                                print(_reason)
                                core.set_status(False, "")
                                if self._local_request_turn is not None:
                                    self._local_request_turn.outcome = OUTCOME_REJECTED
                                continue
                            inject_hook_context(
                                self.messages,
                                _ups_results,
                                event_name="UserPromptSubmit",
                                replace_event=True,
                            )
                        except Exception:
                            pass

                        use_responses_api = (
                            os.environ.get("UAGENT_RESPONSES", "") or ""
                        ).lower() in (
                            "1",
                            "true",
                        )
                        prov = (os.environ.get("UAGENT_PROVIDER") or "").lower()
                        allow_multimodal = provider_allows_chat_vision(
                            prov,
                            use_responses_api=use_responses_api,
                            model_id=getattr(self, "_depname", None),
                        )
                        from ..attachment_routing import NATIVE, route_attachment
                        from ..runtime.attachment_settings import attachment_settings

                        attach_settings = attachment_settings()

                        def _native_size_ok(path: str) -> bool:
                            # The shared native switch and size ceiling.
                            if attach_settings.native == "off":
                                return False
                            ceiling = attach_settings.native_max_bytes
                            return not ceiling or os.path.getsize(path) <= ceiling

                        if allow_multimodal:
                            img_paths = [
                                p
                                for p in (ev.get("images") or [])
                                if isinstance(p, str) and os.path.isfile(p)
                            ]
                            # Shared routing: an image routed to the path
                            # (native off, over the size ceiling) is given by
                            # path only.
                            path_only = [
                                p
                                for p in img_paths
                                if route_attachment(
                                    media_type="image/unknown",
                                    size=os.path.getsize(p),
                                    provider=prov,
                                    model=getattr(self, "_depname", None),
                                    use_responses_api=use_responses_api,
                                    settings=attach_settings,
                                )
                                != NATIVE
                            ]
                            if img_paths:
                                # Name every image: a model that sees one still
                                # needs its path to edit it with a tool.
                                image_lines = []
                                for p in img_paths:
                                    image_lines.append(
                                        _("[Attached Image] %(path)s") % {"path": p}
                                    )
                                    image_lines.append(
                                        _("[Image Path] %(path)s") % {"path": p}
                                    )
                                text = (
                                    (text.rstrip() + "\n\n") if text.strip() else ""
                                ) + "\n".join(image_lines)
                                img_paths = [p for p in img_paths if p not in path_only]
                            video_candidates = [
                                p
                                for p in (ev.get("videos") or [])
                                if (
                                    isinstance(p, str)
                                    and os.path.isfile(p)
                                    and os.path.getsize(p) <= 50_000_000
                                )
                            ]
                            video_paths = (
                                video_candidates if prov == "llama_cpp" else []
                            )
                            native_video_paths: list[str] = []
                            if prov in {"gemini", "vertexai", "openai"}:
                                native_video_paths = _native_video_paths(
                                    video_candidates,
                                    provider=prov,
                                    model=getattr(self, "_depname", None),
                                    settings=attach_settings,
                                )
                            # Unsupported, oversized, or non-native videos
                            # remain available to local file-reading tools.
                            accepted_videos = set(video_paths) | set(native_video_paths)
                            path_videos = [
                                p
                                for p in video_candidates
                                # OpenAI gets a video only on its own turn, so
                                # later turns need the path.
                                if p not in accepted_videos or prov == "openai"
                            ]
                            if prov == "llama_cpp":
                                path_videos.extend(
                                    p for p in video_paths if not _native_size_ok(p)
                                )
                                video_paths = [
                                    p for p in video_paths if _native_size_ok(p)
                                ]
                            if path_videos:
                                video_lines = [
                                    _("[Attached File] %(name)s (%(path)s)")
                                    % {"name": os.path.basename(p), "path": p}
                                    for p in path_videos
                                ]
                                text = (
                                    (text.rstrip() + "\n\n") if text.strip() else ""
                                ) + "\n".join(video_lines)
                            m = build_multimodal_user_message(
                                text.strip(),
                                img_paths,
                                video_paths=video_paths,
                                provider=prov,
                                use_responses_api=use_responses_api,
                            )
                            # Documents: the transport is not known yet, so the
                            # routing predicts the round's (an automatic
                            # Responses selection included).
                            self._attach_native_files(
                                m,
                                list(
                                    dict.fromkeys([*(files or []), *native_video_paths])
                                ),
                                prov,
                                None,
                            )
                            stamp_user_time(m, core, remote=ev.get("src") == "bitchat")
                            self.messages.append(m)
                            _log_gui_user_message(
                                m, attachment_derived=attachment_derived
                            )

                            _run_scheduled_lifecycle(
                                ev,
                                self._run_gui_turn,
                                self._rounds_for(ev),
                                self._provider,
                                self._client,
                                self._depname,
                                self.messages,
                                core=core,
                                make_client_fn=util_make_client,
                                append_result_to_outfile_fn=append_result_to_outfile,
                                try_open_images_from_text_fn=lambda _: None,
                            )
                            if core.auto_pilot_active:
                                _run_lifecycle(
                                    self._run_gui_turn,
                                    _run_auto_pilot_loop,
                                    self._provider,
                                    self._client,
                                    self._depname,
                                    self.messages,
                                    core=core,
                                    make_client_fn=util_make_client,
                                    append_result_to_outfile_fn=append_result_to_outfile,
                                    try_open_images_from_text_fn=lambda _: None,
                                )
                            if ev.get("src") == "bitchat":
                                _reply = extract_last_assistant_text(self.messages)
                                finish_bitchat_turn(_reply or "", ev.get("reply_route"))
                            continue

                        for p in ev.get("images", []):
                            if os.path.isfile(p):
                                core.set_status(True, "analyze_image")
                                try:
                                    res = self._run_gui_turn(
                                        self.tools.run_tool,
                                        "analyze_image",
                                        {"image_path": p},
                                    )
                                except Exception as e:
                                    res = (
                                        f"[analyze_image error] {type(e).__name__}: {e}"
                                    )
                                text += (
                                    _("[Attached Image] %(path)s") % {"path": p}
                                    + "\n"
                                    + _("[Image Path] %(path)s") % {"path": p}
                                    + "\n"
                                    + str(res)
                                )
                        if text.strip():
                            m = {"role": "user", "content": text.strip()}
                            # Documents: the transport is not known yet, so the
                            # routing predicts the round's (an automatic
                            # Responses selection included).
                            self._attach_native_files(m, files, prov, None)
                            stamp_user_time(m, core, remote=ev.get("src") == "bitchat")
                            self.messages.append(m)
                            _log_gui_user_message(
                                m, attachment_derived=attachment_derived
                            )
                            self.image_session = build_image_session_message(
                                self.messages, self._depname
                            )
                            _run_scheduled_lifecycle(
                                ev,
                                self._run_gui_turn,
                                self._rounds_for(ev),
                                self._provider,
                                self._client,
                                self._depname,
                                self.messages,
                                core=core,
                                make_client_fn=util_make_client,
                                append_result_to_outfile_fn=append_result_to_outfile,
                                try_open_images_from_text_fn=lambda _: None,
                            )
                            if core.auto_pilot_active:
                                _run_lifecycle(
                                    self._run_gui_turn,
                                    _run_auto_pilot_loop,
                                    self._provider,
                                    self._client,
                                    self._depname,
                                    self.messages,
                                    core=core,
                                    make_client_fn=util_make_client,
                                    append_result_to_outfile_fn=append_result_to_outfile,
                                    try_open_images_from_text_fn=lambda _: None,
                                )
                            if ev.get("src") == "bitchat":
                                _reply = extract_last_assistant_text(self.messages)
                                finish_bitchat_turn(_reply or "", ev.get("reply_route"))
                except QueueEmpty:
                    continue
                except Exception:
                    if self._local_request_turn is not None:
                        self._local_request_turn.outcome = OUTCOME_FAILED
                    try:
                        with _log_lock:
                            _log_buffer.write(_("[ERROR] Worker exception:\n"))
                            import traceback

                            traceback.print_exc(file=_log_buffer)
                    except Exception:
                        pass
                    continue
        finally:
            if self._local_request_turn is not None:
                # Closing the window ended the loop right after the turn.
                self._local_request_turn.finish(
                    self.messages,
                    round_reason=getattr(core, "_last_round_reason", ""),
                )
                self._local_request_turn = None
            try:
                stop_host_local_messaging(core)
            except Exception as exc:
                print(
                    _("[LOCAL] Local messaging shutdown failed: %(error)s")
                    % {"error": f"{type(exc).__name__}: {exc}"}
                )
            try:
                delattr(core, "_inception_diffusion_callback")
            except Exception:
                pass
            if prev_finish_skill is not None:
                get_callbacks().finish_skill = prev_finish_skill
            self.sig_finished.emit()

    def stop(self):
        self._stop.set()
