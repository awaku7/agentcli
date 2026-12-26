"""Make several independent changes at the same time.

Each task runs in a copy of the user's files. Their changes are put into the
user's files when all have ended, so the copies stay out of sight.
"""

from __future__ import annotations

import queue
import sys
import threading
import uuid
from contextvars import copy_context
from dataclasses import dataclass
from typing import Any

from ..runtime.workspace_context import current_workdir
from ..runtime.workspace_manager import WorkspaceManagerError
from ..runtime.worktree_task import (
    Snapshot,
    WorktreeTask,
    apply_changes,
    patch_folder,
    session_id_for_worktree,
    take_snapshot,
    worktree_task,
)
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:parallel_edits"

_MIN_TASKS = 2
_MAX_TASKS = 4
_MAX_TEXT = 20_000

TOOL_SPEC: dict[str, Any] = {
    "load_order": 20,
    "type": "function",
    "x_parallel_safe": False,
    # Always offered: the model has to notice by itself that it fits.
    "tool_level": 0,
    "std": 1,
    "function": {
        "name": "parallel_edits",
        "description": _(
            "tool.description",
            default="Make two to four independent changes to files at the same time, one agent per change, and put them into the user's files. Use it on your own when a request holds several changes that each take real work and do not build on each other. Not for small edits.",
        ),
        "x_search_terms": [
            "parallel",
            "at the same time",
            "several changes",
            "multiple tasks",
            "independent fixes",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "minItems": _MIN_TASKS,
                    "maxItems": _MAX_TASKS,
                    "description": _(
                        "param.tasks.description",
                        default="The changes. Two of them should not need the same place in a file.",
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {
                                "type": "string",
                                "description": _(
                                    "param.title.description",
                                    default="A few words for the user, in the user's language.",
                                ),
                            },
                            "instructions": {
                                "type": "string",
                                "description": _(
                                    "param.instructions.description",
                                    default="Everything the agent needs to know. It does not see this conversation or the other tasks: name the goal, the files you already know, what you found out, and the limits the user gave.",
                                ),
                            },
                        },
                        "required": ["title", "instructions"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["tasks"],
            "additionalProperties": False,
        },
    },
}

_DO_IT_YOURSELF = "Do not call this tool again for these tasks. Make the changes yourself, one after another."
_NEXT = (
    "The changes under `done` are in the user's files now. Nothing was tested: run "
    "the tests that fit. Read a changed file again before you edit it. Changes under "
    "`overlapping` and `unfinished` are NOT in the files: make them yourself in the "
    "files as they are now; `diff` shows what the agent had. "
    "`git apply -R <patch>` in `root` takes a change back. Tell the user per task what "
    "changed, not how it was organized."
)


@dataclass
class _Outcome:
    title: str
    ok: bool = False
    report: str = ""
    changes: WorktreeTask | None = None


def _titles(args: Any) -> list[str]:
    tasks = args.get("tasks") if isinstance(args, dict) else None
    if not isinstance(tasks, list):
        return []
    return [
        " ".join(str(task.get("title") or "").split())[:60]
        for task in tasks
        if isinstance(task, dict)
    ]


def describe(args: dict[str, Any]) -> str:
    """What the user reads when the work starts."""
    return _("describe", default="Working on %(count)d changes at the same time") % {
        "count": len(_titles(args))
    } + "".join(f"\n  - {title}" for title in _titles(args))


TOOL_DESCRIBER = describe


def _say(text: str) -> None:
    """Show progress without writing over the spinner or the full-screen view."""
    from .._pip_auto import _display_active

    if _display_active():
        try:
            from ..runtime.display_channel import post_notice

            post_notice(text, source="parallel-edits")
            return
        except Exception:
            pass
    print(text, file=sys.stderr)


def _stop_requested() -> bool:
    """The user stopped the turn, or the A2A task it belongs to was cancelled."""
    from .. import core
    from ..runtime.execution import current_lifecycle
    from ..runtime.lifecycle import AgentStatus

    if getattr(core, "interrupt_requested", False):
        return True
    lifecycle = current_lifecycle()
    return lifecycle is not None and lifecycle.status in {
        AgentStatus.CANCELLED,
        AgentStatus.TIMEOUT,
    }


def _may_still_write() -> bool:
    """The task or its owner may have lost its rights while the agents worked."""
    from ..runtime.execution_broker import (
        SecurityProfile,
        current_authorization_valid,
        current_profile,
    )

    return current_authorization_valid(
        require_check=current_profile() is SecurityProfile.REMOTE
    )


def _work(
    outcome: _Outcome,
    instructions: str,
    snapshot: Snapshot,
    session_id: str,
    stop: threading.Event,
) -> None:
    from . import sub_agent_tool

    patch = patch_folder() / f"{uuid.uuid4().hex}.patch"
    try:
        with worktree_task(
            snapshot, session_id=session_id, patch=patch
        ) as outcome.changes:
            result = sub_agent_tool.run_editor(outcome.title, instructions, stop=stop)
        outcome.ok = bool(result.get("ok")) and not outcome.changes.error
        text = (result.get("d") or {}).get("text") if outcome.ok else ""
        outcome.report = str(text or outcome.changes.error or result.get("msg") or "")
    except sub_agent_tool.EditorStopped:
        pass
    except Exception as exc:
        outcome.ok = False
        outcome.report = f"{type(exc).__name__}: {exc}"


def _run_all(
    outcomes: list[_Outcome], tasks: list[dict[str, Any]], snapshot: Snapshot
) -> bool:
    """Run the tasks and report each end; False when the user stopped them."""
    stop = threading.Event()
    ended: queue.Queue[_Outcome] = queue.Queue()
    session_id = session_id_for_worktree()

    def run(outcome: _Outcome, instructions: str) -> None:
        try:
            _work(outcome, instructions, snapshot, session_id, stop)
        finally:
            ended.put(outcome)

    threads = [
        # Daemons: a request that hangs must not keep a stopped turn waiting.
        threading.Thread(
            target=copy_context().run,
            args=(run, outcome, str(task["instructions"])),
            daemon=True,
            name="uag-parallel-edit",
        )
        for outcome, task in zip(outcomes, tasks)
    ]
    try:
        for thread in threads:
            thread.start()
        waiting = len(threads)
        while waiting:
            try:
                outcome = ended.get(timeout=0.2)
            except queue.Empty:
                if _stop_requested():
                    return False
                continue
            waiting -= 1
            if outcome.ok:
                _say(_("progress.done", default="Done: %s") % outcome.title)
            else:
                _say(_("progress.failed", default="Not finished: %s") % outcome.title)
        return not _stop_requested()
    finally:
        stop.set()


def _record_end(**counts: int) -> None:
    """Counts for traces and the event log; no titles, paths or contents."""
    try:
        from ..runtime.logging_setup import log_event
        from ..runtime.observability.bootstrap import get_observability_backend

        get_observability_backend().record_event(
            "uag.parallel_edits.finished",
            {f"uag.parallel_edits.{name}": count for name, count in counts.items()},
        )
        log_event("parallel_edits.finished", **counts)
    except Exception:
        pass


def _entry(outcome: _Outcome, *, diff: bool) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "title": outcome.title,
        "report": outcome.report[:_MAX_TEXT],
    }
    changes = outcome.changes
    if changes is None or not changes.changed_files:
        entry["files"] = []
        return entry
    entry["files"] = list(changes.changed_files)
    if changes.patch.is_file():
        # Missing if the files had the same changes already.
        entry["patch"] = str(changes.patch)
    if diff:
        text = changes.patch.read_text("utf-8", errors="replace")
        entry["diff"] = text[:_MAX_TEXT]
        if len(text) > _MAX_TEXT:
            entry["diff"] += "\n[cut; the rest is in `patch`]"
    return entry


def _refuse(message: str) -> str:
    return make_std_response(False, message, {"next": _DO_IT_YOURSELF})


def run_tool(args: dict[str, Any]) -> str:
    tasks = args.get("tasks")
    if (
        not isinstance(tasks, list)
        or not _MIN_TASKS <= len(tasks) <= _MAX_TASKS
        or not all(
            isinstance(task, dict)
            and str(task.get("title") or "").strip()
            and str(task.get("instructions") or "").strip()
            for task in tasks
        )
    ):
        return make_std_response(
            False,
            _(
                "err.tasks",
                default="Two to four tasks are needed, each with a title and instructions.",
            ),
            status="invalid_args",
        )

    try:
        snapshot = take_snapshot(current_workdir())
    except (OSError, WorkspaceManagerError) as exc:
        return _refuse(
            _(
                "err.unavailable",
                default="These changes are made one after another, because they cannot run at the same time here (%s).",
            )
            % exc
        )

    outcomes = [_Outcome(title) for title in _titles(args)]
    from . import sub_agent_tool

    with sub_agent_tool.sub_agent_status_lease(
        sub_agent_tool.get_callbacks(), "parallel"
    ):
        finished = _run_all(outcomes, tasks, snapshot)
    if not finished or not _may_still_write():
        _record_end(tasks=len(outcomes), done=0, stopped=1)
        return make_std_response(
            False,
            _("stopped", default="Stopped. Your files were not changed."),
            status="cancelled",
        )

    done: list[dict[str, Any]] = []
    overlapping: list[dict[str, Any]] = []
    unfinished: list[dict[str, Any]] = []
    for outcome in outcomes:
        changes = outcome.changes
        if not outcome.ok or changes is None:
            unfinished.append(_entry(outcome, diff=True))
        elif not changes.changed_files or apply_changes(snapshot, changes):
            done.append(_entry(outcome, diff=False))
        else:
            overlapping.append(_entry(outcome, diff=True))
    _record_end(
        tasks=len(outcomes),
        done=len(done),
        overlapping=len(overlapping),
        unfinished=len(unfinished),
        stopped=0,
    )
    data: dict[str, Any] = {"root": str(snapshot.repo_root), "done": done}
    if overlapping:
        data["overlapping"] = overlapping
    if unfinished:
        data["unfinished"] = unfinished
    data["next"] = _NEXT
    message = _(
        "summary", default="%(done)d of %(total)d changes are in your files"
    ) % {"done": len(done), "total": len(outcomes)}
    return make_std_response(bool(done), message, data)
