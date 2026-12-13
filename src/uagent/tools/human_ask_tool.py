from __future__ import annotations

# tools/human_ask_tool.py
import os
from typing import Any
import queue
import threading

from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


def confirmation_short_answer_hint(include_all: bool = True) -> str:
    """Show the single canonical localized answer for each shortcut."""
    yes_word = str(_("confirm.reply_yes", default="yes")).strip()
    no_word = str(_("confirm.reply_no", default="no")).strip()
    hint = "  - y = " + yes_word + " / n = " + no_word
    if include_all:
        all_word = str(_("confirm.reply_all", default="all")).strip()
        hint += " / all = " + all_word
    return hint


BUSY_LABEL = False  # human_ask disables Busy (handled specially by tools/__init__.py)
_HUMAN_ASK_SERIAL_LOCK = threading.RLock()

_MAX_CHOICES = 20


def clean_choices(args: dict[str, Any], *, is_password: bool = False) -> list[str]:
    """Return the validated answer choices for one ask, or ``[]``.

    Choices are plain string labels: non-strings, blanks, and duplicates
    are dropped, and the list is capped. A single surviving label is not
    a choice, and password asks never carry choices (masked free-text
    entry stays the only input there).
    """
    if is_password:
        return []
    raw = args.get("choices")
    if not isinstance(raw, (list, tuple)):
        return []
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        label = item.strip()
        if label and label not in cleaned:
            cleaned.append(label)
        if len(cleaned) >= _MAX_CHOICES:
            break
    return cleaned if len(cleaned) >= 2 else []


def format_choices(choices: list[str]) -> str:
    """Render the numbered choice list shown under the question."""
    return "\n".join(
        f"  {index}. {label}" for index, label in enumerate(choices, start=1)
    )


def resolve_choice_reply(reply: str, choices: list[str]) -> str:
    """Map a reply to the chosen label when it names one of the choices.

    A bare 1-based number selects by position; an exact label selects
    itself. Anything else is a free-text reply and passes through
    unchanged.
    """
    if not choices:
        return reply
    text = str(reply or "").strip()
    # isdigit() also accepts non-ASCII digits (e.g. superscripts) that
    # int() rejects; only ASCII digits select by position.
    if text.isascii() and text.isdigit():
        index = int(text)
        if 1 <= index <= len(choices):
            return choices[index - 1]
    if text in choices:
        return text
    return reply


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "human_ask",
        "x_scheck": {"emit_tool_trace": False},
        "description": _(
            "tool.description",
            default="A tool to ask the human user for an input/decision that the model cannot complete by itself. Security note: when requesting secrets (passwords/tokens) the input is masked.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "human_ask",
                "human ask",
                "ask user",
                "prompt user",
                "human input",
                "decision",
            ],
        ),
        "x_search_terms_en": [
            "human_ask",
            "human ask",
            "ask user",
            "prompt user",
            "human input",
            "decision",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": _(
                        "param.message.description",
                        default="Message to show to the human user.",
                    ),
                },
                "is_password": {
                    "type": "boolean",
                    "description": _(
                        "param.is_password.description",
                        default=(
                            "If true, hide input characters (mask). Use this when requesting passwords or tokens."
                        ),
                    ),
                    "default": False,
                },
                "choices": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": _(
                        "param.choices.description",
                        default=(
                            "Optional list of answer choices. The user can reply with a choice number or with the label itself, and the chosen label is returned as the reply. Ignored when asking for a password."
                        ),
                    ),
                },
            },
            "required": ["message"],
        },
    },
}


def _envelope(payload: dict[str, Any], ok: bool, *, status: str | None = None) -> str:
    """Wrap a human_ask payload in the standard envelope.

    The summary is the payload's display form (never the raw reply:
    for password asks the display form is "[SECRET]"); every original
    field is preserved under d for existing consumers.
    """
    summary = (
        str(payload.get("display_reply") or "")
        or str(payload.get("message") or "")
        or "human_ask"
    )
    return make_std_response(ok, summary, payload, status=status)


def _run_tool_unserialized(args: dict[str, Any]) -> str:
    """human_ask does not read from stdin directly.

    It delegates handling to the host's stdin_loop thread (in scheck.py) and receives the
    result via the shared callbacks.
    """

    cb = get_callbacks()

    message = args.get("message") or _(
        "msg.empty_request",
        default=(
            "(The request message from the model is empty. Please describe the required action/decision here.)"
        ),
    )

    is_password = bool(args.get("is_password", False))

    choices = clean_choices(args, is_password=bool(is_password))
    ask_message = message + "\n" + format_choices(choices) if choices else message

    # A tool confirmation (built by the confirmation callback) carries
    # its tool name and arguments so frontends mirroring the ask state
    # can present an approval instead of a plain question.  The
    # metadata is published below, inside the same serialized
    # registration as the ask queue, so it can never describe a
    # different ask than the one actually waiting.
    confirmation_info: dict[str, Any] | None = None
    if "_confirmation_args" in args:
        raw_confirmation_args = args.get("_confirmation_args")
        confirmation_info = {
            "tool": str(args.get("_auto_pilot_tool") or ""),
            "args": (
                raw_confirmation_args if isinstance(raw_confirmation_args, dict) else {}
            ),
        }

    # Background Jobs use the owner-aware CLI broker. Never fall through to
    # the legacy process-global human_ask path, which cannot safely attribute
    # a reply or cancel an individual Job.
    from ..runtime.sub_agent_jobs import (
        SubAgentConfirmationUnavailable,
        current_sub_agent_job_mode,
        get_current_sub_agent_job,
    )

    if current_sub_agent_job_mode() == "background":
        job = get_current_sub_agent_job()
        if job is not None:
            job.raise_if_cancelled()
            try:
                user_reply = job.ask_user(ask_message, is_password=is_password)
            except SubAgentConfirmationUnavailable as exc:
                blocked_message = f"Background Job {job.job_id} blocked: {exc}"
                return _envelope(
                    {
                        "tool": "human_ask",
                        "status": "blocked",
                        "message": message,
                        "user_reply": "",
                        "display_reply": blocked_message,
                        "cancelled": True,
                        "blocked": True,
                    },
                    False,
                    status="denied",
                )
            cancelled = user_reply.strip().lower() in {"c", "cancel"}
            if not cancelled:
                user_reply = resolve_choice_reply(user_reply, choices)
            return _envelope(
                {
                    "tool": "human_ask",
                    "status": "cancelled" if cancelled else "completed",
                    "message": message,
                    "choices": choices,
                    "user_reply": user_reply,
                    "display_reply": (
                        "[SECRET]" if is_password and not cancelled else user_reply
                    ),
                    "cancelled": cancelled,
                },
                not cancelled,
                status="cancelled" if cancelled else None,
            )

    # A2A task turn: the requester (the A2A client) answers, not a
    # local user. Record the question and end the turn; the task goes
    # to the input-required state and the client's next message on it
    # comes back as the answer. Tool confirmations keep their own path.
    from ..runtime.input_request import InputRequest, current_slot

    slot = current_slot()
    is_confirmation = "_confirmation_args" in args or bool(
        args.get("confirmation", False)
    )
    if slot is not None and not is_confirmation:
        if is_password:
            # The answer would travel and be stored as an ordinary
            # message, so secrets are not requested this way.
            return _envelope(
                {
                    "tool": "human_ask",
                    "message": message,
                    "user_reply": "",
                    "display_reply": _(
                        "a2a.password_denied",
                        default=(
                            "Secrets cannot be requested from the A2A requester: "
                            "the answer would be stored as an ordinary message. "
                            "Continue without it, or explain what is needed."
                        ),
                    ),
                    "cancelled": True,
                },
                False,
                status="denied",
            )
        slot.offer(InputRequest(message=str(message), choices=tuple(choices)))
        return _envelope(
            {
                "tool": "human_ask",
                "message": message,
                "choices": choices,
                "user_reply": "",
                "display_reply": _(
                    "a2a.input_required",
                    default=(
                        "The question was sent to the requester. This turn ends "
                        "now; their answer will arrive as the next user message."
                    ),
                ),
                "cancelled": False,
                "input_required": True,
            },
            True,
        )

    def _error_result(error_message: str) -> str:
        """Envelope when the host did not initialize human_ask callbacks."""
        return _envelope(
            {
                "tool": "human_ask",
                "message": message,
                "user_reply": "",
                "display_reply": error_message,
                "cancelled": True,
                "error": error_message,
            },
            False,
            status="denied",
        )

    # Non-interactive mode has no stdin/UI consumer. Never block waiting
    # for a reply; return an autonomous continuation result.
    non_interactive = os.environ.get("UAGENT_NON_INTERACTIVE", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    inject_absconfirm = False
    if non_interactive and os.environ.get("UAGENT_INJECT_MODE") == "1":
        try:
            from .enterprise_policy import get_enterprise_policy

            inject_absconfirm = get_enterprise_policy().inject_requires_confirmation(
                str(args.get("_auto_pilot_tool") or "human_ask"),
                {
                    "server_name": args.get("_server_name", ""),
                    "tool_name": args.get("_mcp_tool", ""),
                },
            )
        except Exception:
            inject_absconfirm = False
    if non_interactive and not inject_absconfirm:
        print(
            _(
                "ui.non_interactive_skip",
                default="[NON-INTERACTIVE] human_ask skipped; the model must decide autonomously.",
            ),
            flush=True,
        )
        payload = {
            "tool": "human_ask",
            "message": message,
            "user_reply": "",
            "display_reply": "[NON-INTERACTIVE mode] Cannot ask the user. Decide autonomously based on the available information and continue working toward the goal.",
            "cancelled": False,
            "non_interactive_skipped": True,
        }
        return _envelope(payload, False, status="policy")

    # Auto-pilot normally skips interaction.  A tool can opt into an
    # absolute confirmation via enterprise-policy.yaml.
    auto_pilot_absconfirm = False
    if cb.is_auto_pilot_active and cb.is_auto_pilot_active():
        try:
            from .enterprise_policy import get_enterprise_policy

            auto_tool = str(args.get("_auto_pilot_tool") or "human_ask")
            auto_pilot_absconfirm = (
                get_enterprise_policy().auto_pilot_requires_confirmation(
                    auto_tool,
                    {"_auto_pilot_mcp_key": args.get("_auto_pilot_mcp_key", "")},
                )
            )
        except Exception:
            auto_pilot_absconfirm = False
    if (
        cb.is_auto_pilot_active
        and cb.is_auto_pilot_active()
        and not auto_pilot_absconfirm
        and not inject_absconfirm
    ):
        print(
            _(
                "ui.auto_pilot_skip",
                default="[AUTO] human_ask skipped (auto-pilot mode). The model must decide autonomously.",
            ),
            flush=True,
        )
        payload = {
            "tool": "human_ask",
            "message": message,
            "user_reply": "",
            "display_reply": "[AUTO-PILOT mode] Cannot ask the user during auto-pilot. Please decide autonomously based on the available information and continue working toward the goal.",
            "cancelled": False,
            "auto_pilot_skipped": True,
        }
        return _envelope(payload, False, status="policy")

    # Stop + erase the spinner first, otherwise the title sticks
    # to the spinner frame like "⠧ [LLM:auto] ...=== Human request ===".
    from ..runtime.spinner import stop_quietly as _spinner_stop_quietly

    _spinner_stop_quietly()

    print(_("ui.title", default="=== Human request (human_ask) ==="), flush=True)
    print(message, flush=True)
    if choices:
        print(format_choices(choices), flush=True)
    print(_("ui.footer", default="=== /human_ask ==="), flush=True)

    # For GUI, do not print extra how-to text (GUI has its own controls).
    if not cb.is_gui:
        print(
            _(
                "ui.howto",
                default=(
                    "How to answer:\n"
                    "  - Type your answer and press Enter\n"
                    "  - Type 'f' to enter multi-line mode\n"
                    "  - Type 'c' or 'cancel' to cancel\n"
                ),
            ),
            flush=True,
        )
        if bool(args.get("confirmation", False)) and not bool(
            args.get("_confirmation_hint_in_message", False)
        ):
            print(
                _(
                    "ui.all_yes",
                    default="  - Type 'all' to allow this tool for the rest of the session\n",
                ),
                flush=True,
            )

    if cb.human_ask_lock is None:
        return _error_result(
            _(
                "err.lock_uninitialized",
                default="[human_ask error] human_ask_lock callback is not initialized.",
            )
        )

    if cb.human_ask_active_ref is None or cb.human_ask_set_active is None:
        return make_std_response(
            False,
            _(
                "err.active_uninitialized",
                default="[human_ask error] human_ask_active callbacks are not initialized.",
            ),
            status="denied",
        )

    if cb.human_ask_set_queue is None:
        return make_std_response(
            False,
            _(
                "err.queue_uninitialized",
                default="[human_ask error] human_ask_queue callback is not initialized.",
            ),
            status="denied",
        )

    if cb.human_ask_lines_ref is None:
        return make_std_response(
            False,
            _(
                "err.lines_uninitialized",
                default="[human_ask error] human_ask_lines callback is not initialized.",
            ),
            status="denied",
        )

    if cb.human_ask_set_multiline_active is None:
        return make_std_response(
            False,
            _(
                "err.multiline_uninitialized",
                default="[human_ask error] human_ask_multiline_active callback is not initialized.",
            ),
            status="denied",
        )

    if cb.human_ask_set_password is None:
        return make_std_response(
            False,
            _(
                "err.password_uninitialized",
                default="[human_ask error] human_ask_set_password callback is not initialized.",
            ),
            status="denied",
        )

    # Queue dedicated to this human_ask call
    local_q: "queue.Queue[str]" = queue.Queue()

    with cb.human_ask_lock:
        if cb.human_ask_active_ref():
            return make_std_response(
                False,
                _(
                    "err.already_active",
                    default="[human_ask error] Another human_ask is already active.",
                ),
            )

        cb.human_ask_set_active(True)
        cb.human_ask_set_password(is_password)
        cb.human_ask_set_queue(local_q)
        if cb.human_ask_set_confirmation is not None:
            cb.human_ask_set_confirmation(confirmation_info)
        if cb.human_ask_set_owner is not None:
            # Publish which external responder this ask belongs to
            # (the AG-UI run whose turn is asking), inside the same
            # serialized registration, so a mirroring frontend can
            # verify ownership before presenting the ask or accepting
            # an answer for it.  None when no responder was bound.
            try:
                from ..runtime.identity_context import external_interrupt_owner

                cb.human_ask_set_owner(external_interrupt_owner())
            except Exception:
                cb.human_ask_set_owner(None)
        if cb.human_ask_set_message is not None:
            # Expose the question text so other frontends (e.g. the Nostr
            # remote bridge) can forward it while the answer is pending.
            # With choices, the exposed text carries the numbered list so
            # every frontend shows the options the user can pick by number.
            cb.human_ask_set_message(ask_message)
        if cb.human_ask_set_choices is not None:
            cb.human_ask_set_choices(list(choices))

        lines = cb.human_ask_lines_ref()
        try:
            lines.clear()
        except Exception:
            pass

        cb.human_ask_set_multiline_active(False)

    # The ask is live and the wait is about to begin: this is the
    # Notification hook point (the agent needs a human now), for
    # plain questions and tool confirmations alike.
    try:
        from ..hooks_engine import fire_notification

        fire_notification(
            ask_message,
            kind="approval" if confirmation_info is not None else "question",
        )
    except Exception:
        pass

    try:
        # After all state is set, clear Busy so the frontend can show input.
        if cb.set_status:
            cb.set_status(False, "")

        # Keep browser sessions alive while waiting for human input.
        # human_ask can take longer than browser session TTL (default 300s).
        stop_keepalive = threading.Event()

        def _keepalive_browser_sessions() -> None:
            while not stop_keepalive.wait(30.0):
                try:
                    from . import browser_playwright_tool as bp

                    if hasattr(bp, "_touch_all_sessions"):
                        bp._touch_all_sessions()
                except Exception:
                    pass

        keepalive_thread = threading.Thread(
            target=_keepalive_browser_sessions,
            name="human-ask-browser-keepalive",
            daemon=True,
        )
        keepalive_thread.start()
        try:
            # stdin_loop/GUI sends the user input to local_q.  Never wait
            # forever: an unanswered confirmation must fail closed.
            try:
                timeout_sec = float(
                    os.environ.get("UAGENT_HUMAN_ASK_TIMEOUT_SEC", "300")
                )
            except (TypeError, ValueError):
                timeout_sec = 300.0
            if timeout_sec <= 0:
                timeout_sec = 300.0
            try:
                user_reply = local_q.get(timeout=timeout_sec) or ""
            except queue.Empty:
                with cb.human_ask_lock:
                    cb.human_ask_set_active(False)
                return _envelope(
                    {
                        "tool": "human_ask",
                        "message": message,
                        "user_reply": "",
                        "display_reply": "[confirmation timeout]",
                        "cancelled": True,
                        "timed_out": True,
                    },
                    False,
                    status="timeout",
                )
            # The answer has been received. Release stdin ownership before
            # post-processing the reply so the CLI cannot spin waiting for
            # human_ask to finish its JSON cleanup.
            with cb.human_ask_lock:
                cb.human_ask_set_active(False)
        finally:
            stop_keepalive.set()
            try:
                keepalive_thread.join(timeout=1.0)
            except Exception:
                pass
            # Final touch after answer arrives.
            try:
                from . import browser_playwright_tool as bp

                if hasattr(bp, "_touch_all_sessions"):
                    bp._touch_all_sessions()
            except Exception:
                pass

        def _split_keep_lines(s: str) -> list[str]:
            # normalize CRLF/CR to LF
            s2 = str(s).replace("\r\n", "\n").replace("\r", "\n")
            return s2.split("\n")

        reply_lines = _split_keep_lines(user_reply) if user_reply else []

        # ---------------------------------------------------------
        # Sync internal state (core.human_ask_lines)
        # ---------------------------------------------------------
        lines.clear()
        for line in reply_lines:
            lines.append(line)
        cb.human_ask_set_multiline_active(True)

        if not user_reply:
            user_reply = _("msg.no_user_reply", default="(no user reply)")

        # normalize cancel
        ur = user_reply.strip().lower()
        cancelled = ur in ("c", "cancel")

        if not cancelled:
            user_reply = resolve_choice_reply(user_reply, choices)

        display_reply = "[SECRET]" if is_password and not cancelled else user_reply
        payload = {
            "tool": "human_ask",
            "message": message,
            "choices": choices,
            "user_reply": user_reply,
            "display_reply": display_reply,
            "cancelled": cancelled,
        }
        return _envelope(
            payload, not cancelled, status="cancelled" if cancelled else None
        )

    finally:
        with cb.human_ask_lock:
            cb.human_ask_set_active(False)
            cb.human_ask_set_password(False)
            cb.human_ask_set_queue(None)
            if cb.human_ask_set_confirmation is not None:
                cb.human_ask_set_confirmation(None)
            if cb.human_ask_set_owner is not None:
                cb.human_ask_set_owner(None)
            cb.human_ask_set_multiline_active(False)
            if cb.human_ask_set_message is not None:
                cb.human_ask_set_message("")
            if cb.human_ask_set_choices is not None:
                cb.human_ask_set_choices([])


def run_tool(args: dict[str, Any]) -> str:
    """Serialize CLI/GUI human_ask calls across concurrent workers."""
    background = False
    try:
        from ..runtime.sub_agent_jobs import current_sub_agent_job_mode

        background = current_sub_agent_job_mode() == "background"
    except Exception:
        pass
    if background:
        # The Job-aware broker owns FIFO serialization; do not let the legacy
        # process-wide lock reorder queued confirmation requests.
        return _run_tool_unserialized(args)
    with _HUMAN_ASK_SERIAL_LOCK:
        return _run_tool_unserialized(args)
