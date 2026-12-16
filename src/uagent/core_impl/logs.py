"""Log file helpers (split from core.py)."""

from __future__ import annotations

import glob
import json
import os
from typing import Any

from ..i18n import _
from ..utils.secret_mask import mask_message as _mask_message
from .. import core as _core


def log_message(message: dict[str, Any]) -> None:
    """Route background agent logs to their private bounded Job log."""
    try:
        from ..llm_helpers import is_abandoned_stream_output

        if is_abandoned_stream_output(message):
            # Late stream output of a call the user already stopped.
            return
    except Exception:
        pass
    background = False
    try:
        from ..runtime.sub_agent_jobs import (
            current_sub_agent_job_mode,
            get_current_sub_agent_job,
        )

        background = current_sub_agent_job_mode() == "background"
        if background:
            job = get_current_sub_agent_job()
            if job is not None:
                try:
                    job.log(
                        "agent_log",
                        json.dumps(
                            _mask_message(message), ensure_ascii=False, default=str
                        ),
                    )
                except Exception:
                    pass
    except Exception:
        pass
    if background:
        return
    from ..runtime.logging_setup import append_masked_message

    append_masked_message(_core.LOG_FILE, message, _mask_message)
    if isinstance(message, dict) and message.get("role") == "assistant":
        _print_pending_memory_notices()


def _print_pending_memory_notices() -> None:
    """Show one-line notices for memory notes saved since the last turn."""
    try:
        store = getattr(_core, "session_store", None)
        if store is None:
            return
        for notice in store.drain_memory_notices():
            print(notice)
    except Exception:
        pass
    try:
        from ..tools.long_memory import pop_pending_tool_save_notices

        for note in pop_pending_tool_save_notices():
            print(_("[memory] saved: %(note)s") % {"note": " ".join(note.split())[:80]})
    except Exception:
        pass
    try:
        from ..runtime.memory_consolidation import (
            pop_pending_consolidation_count,
            pop_pending_consolidation_texts,
        )

        texts = pop_pending_consolidation_texts()
        if texts:
            for note in texts:
                print(
                    _("[memory] auto-saved: %(note)s")
                    % {"note": " ".join(note.split())[:80]}
                )
        else:
            auto_saved = pop_pending_consolidation_count()
            if auto_saved:
                print(
                    _("[memory] auto-saved %(count)d note(s) from past conversations")
                    % {"count": auto_saved}
                )
    except Exception:
        pass


def rewrite_current_log_from_messages(messages: list[dict[str, Any]]) -> str:
    """Rewrite the active JSONL log or SQLite session history."""
    session_store = getattr(_core, "session_store", None)
    session_id = getattr(_core, "_session_store_active_id", None) or getattr(
        _core, "session_id", None
    )
    if (
        os.environ.get("UAGENT_SESSION_BACKEND", "sqlite").strip().lower() == "sqlite"
        and session_store is not None
        and session_id
    ):
        session_store.replace_messages(session_id, messages)
        return str(session_id)
    from ..runtime.history import rewrite_jsonl_log

    return rewrite_jsonl_log(
        _core.LOG_FILE,
        messages,
        read_responses_state_records(_core.LOG_FILE),
        _mask_message,
        read_tool_context_records(_core.LOG_FILE),
    )


def find_log_files(exclude_current: bool = False) -> list[str]:
    pattern = os.path.join(_core.BASE_LOG_DIR, "scheck_log_*.jsonl")
    files = glob.glob(pattern)
    if exclude_current:
        current_abs = os.path.abspath(_core.LOG_FILE)
        files = [f for f in files if os.path.abspath(f) != current_abs]
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return files


# path -> (mtime, size, final workdir); invalidated when the file changes.
_LOG_WORKDIR_CACHE: dict[str, tuple[float, int, str]] = {}

# The file list most recently displayed by list_logs, in display order.
# :load resolves numeric indices against this view so the number the
# user saw opens the file they saw, even when the view was filtered.
_LAST_LOG_VIEW: list[str] | None = None


def _record_log_view(view: list[str], view_owner: Any = None) -> None:
    """Record the displayed listing on its owner (or globally).

    Web rooms share one process, so a room's listing lives on the room
    itself — another room's :logs must not replace the rows this room
    saw. Non-Web callers keep the module-global fallback.
    """
    global _LAST_LOG_VIEW
    if view_owner is not None:
        view_owner._last_log_view = list(view)
    else:
        _LAST_LOG_VIEW = list(view)


def last_log_view(view_owner: Any = None) -> list[str] | None:
    """Return the files shown by the most recent :logs listing.

    ``None`` means no listing has been shown yet; an empty list is a
    real listing that happened to show nothing. Index resolution must
    preserve the empty listing instead of falling back to every log.
    With a ``view_owner`` (a bound Web room), only that owner's listing
    counts — never another room's.
    """

    if view_owner is not None:
        view = getattr(view_owner, "_last_log_view", None)
        return None if view is None else list(view)
    return None if _LAST_LOG_VIEW is None else list(_LAST_LOG_VIEW)


def log_final_workdir(path: str) -> str:
    """Return the final workdir recorded in a JSONL log ("" if unknown).

    The last ``[CWD]`` marker wins; the session-metadata record's
    project path is the fallback. Results are cached per file and
    invalidated when the file's mtime or size changes.
    """

    try:
        stat = os.stat(path)
        stamp = (stat.st_mtime, stat.st_size)
    except OSError:
        return ""
    cached = _LOG_WORKDIR_CACHE.get(path)
    if cached is not None and cached[0] == stamp[0] and cached[1] == stamp[1]:
        return cached[2]

    from ..runtime.session_store import cwd_path_from_content
    from ..util_message import _read_session_metadata

    workdir = ""
    try:
        # errors="replace": one damaged log must not abort the scan —
        # a strict decode raises UnicodeDecodeError mid-iteration,
        # which is not an OSError and would kill the whole listing.
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if '"[CWD] ' not in line:
                    continue
                try:
                    record = json.loads(line)
                except Exception:
                    continue
                if not isinstance(record, dict) or record.get("role") != "system":
                    continue
                found = cwd_path_from_content(record.get("content"))
                if found:
                    workdir = found
    except OSError:
        workdir = ""
    if not workdir:
        metadata = _read_session_metadata(path)
        workdir = str(metadata.get("project_path") or "")
    _LOG_WORKDIR_CACHE[path] = (stamp[0], stamp[1], workdir)
    return workdir


def read_responses_state_records(path: str) -> list[dict[str, Any]]:
    """Read Responses API metadata records from a JSONL conversation log."""
    records: list[dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if not isinstance(obj, dict) or obj.get("type") != "responses_state":
                    continue
                if obj.get("schema_version", 1) != 1:
                    continue
                records.append(obj)
    except (OSError, TypeError):
        return []
    return records


def latest_responses_state(path: str) -> dict[str, Any] | None:
    """Return the newest Responses API metadata record in a JSONL log."""
    records = read_responses_state_records(path)
    return records[-1] if records else None


def read_tool_context_records(path: str) -> list[dict[str, Any]]:
    """Read opaque per-tool context records from a conversation log."""
    records: list[dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if (
                    isinstance(obj, dict)
                    and obj.get("type") == "tool_context"
                    and isinstance(obj.get("tool"), str)
                    and isinstance(obj.get("context"), dict)
                ):
                    records.append(obj)
    except (OSError, TypeError):
        pass
    return records


def latest_tool_context(path: str) -> dict[str, dict[str, Any]]:
    """Return the latest context for each tool."""
    result: dict[str, dict[str, Any]] = {}
    for record in read_tool_context_records(path):
        result[record["tool"]] = record["context"]
    return result


def guess_topics_from_content(content: str) -> set[str]:
    """
    Roughly estimate topic candidates from the log content.
    """
    topics: set[str] = set()
    lower = content.lower()

    # Category definitions
    mapping = {
        "System Development/Design": [
            "design",
            "architecture",
            "requirements",
            "specification",
            "sequence",
            "class diagram",
            "database",
            "db",
            "sql",
            "git",
            "github",
            "docker",
            "k8s",
        ],
        "Programming/Python": [
            "python",
            "pip",
            "pandas",
            "numpy",
            "django",
            "flask",
            "fastapi",
        ],
        "Programming/C#/.NET": [
            "c#",
            "csharp",
            ".net",
            "dotnet",
            "visual studio",
            "wpf",
            "winforms",
        ],
        "Programming/JS/TS": [
            "javascript",
            "typescript",
            "node.js",
            "nodejs",
            "react",
            "vue",
            "next.js",
            "html",
            "css",
        ],
        "Programming/Rust": ["rust", "cargo"],
        "Programming/C/C++": [" c ", "c++", "cpp", "cmake", "gcc", "clang"],
        "Web/Network": [
            "http",
            "api",
            "url",
            "fetch",
            "curl",
            "dns",
            "ip",
            "ssl",
            "certificate",
            "browser",
            "domain",
        ],
        "Infrastructure/OS Settings": [
            "linux",
            "ubuntu",
            "windows",
            "powershell",
            "shell",
            "bash",
            "environment variable",
            "path",
            "service",
            "registry",
        ],
        "Media Processing": [
            "ffmpeg",
            "image",
            "video",
            "audio",
            "video",
            "audio",
            "mp4",
            "wav",
            "mp3",
            "png",
            "jpg",
        ],
        "AI/LLM": [
            "llm",
            "openai",
            "azure",
            "chatgpt",
            "gemini",
            "claude",
            "prompt",
            "reasoning",
            "generative AI",
        ],
        "SNS/Automation": [
            "sns",
            "twitter",
            " x ",
            "discord",
            "slack",
            "bluesky",
            "mastodon",
            "automation",
            "scraping",
        ],
        "Documents/Research": [
            "readme",
            "markdown",
            "materials",
            "research",
            "search",
            "research",
        ],
        "Debugging/Analysis": [
            "traceback",
            "exception",
            "error",
            "exception",
            "error",
            "analysis",
            "logs",
        ],
        "Data Analysis/Excel": [
            "excel",
            "xlsx",
            "csv",
            "analysis",
            "aggregation",
            "statistics",
            "chart",
        ],
        "Security": [
            "security",
            "vulnerability",
            "encryption",
            "authentication",
            "password",
            "token",
            "key",
            "attack",
        ],
    }

    topics = {
        topic
        for topic, keywords in mapping.items()
        if any(kw in lower for kw in keywords)
    }

    return topics


def list_logs(
    *,
    limit: int = 10,
    show_all: bool = False,
    workdir: str | None = None,
    view_owner: Any = None,
) -> list[str]:
    """Display a list of logs.

    Purpose:
    - Maintain the index for use with :load.
    - Make each log distinguishable at a glance.

    Display contents:
    - index
    - Last modified time (mtime)
    - Number of messages :load would load (matches "Conversation message count")
    - First user utterance (shortened)
    - Topics (estimated) shortened to top few items

    When ``workdir`` is given, only logs whose final recorded workdir
    equals it (after path normalization) are listed; the limit applies
    after filtering, and logs with an unknown workdir are excluded.
    """

    files = find_log_files(exclude_current=True)
    if not files:
        print(_("No log files found."))
        _record_log_view([], view_owner)
        return []

    if workdir is not None:
        from ..runtime.session_store import normalize_workdir_key

        target_key = normalize_workdir_key(workdir)
        files = [
            path
            for path in files
            if normalize_workdir_key(log_final_workdir(path)) == target_key
        ]
        print(_("[logs] workdir: %(path)s") % {"path": workdir})
        if not files:
            print(
                _(
                    "[logs] No sessions found for this workdir. "
                    "Use :logs --global to list all workdirs."
                )
            )
            _record_log_view([], view_owner)
            return []

    if show_all or limit <= 0:
        view = files
    else:
        view = files[:limit]
    _record_log_view(view, view_owner)

    def _shorten(s: str, n: int) -> str:
        s = " ".join((s or "").strip().splitlines())
        return s if len(s) <= n else s[: max(0, n - 1)] + "\u2026"

    def _fmt_ts(ts: float) -> str:
        try:
            import datetime

            return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
        except Exception:
            return _("(unknown time)")

    print(
        _("logs: showing %(shown)d/%(total)d (dir=%(dir)s)")
        % {"shown": len(view), "total": len(files), "dir": _core.BASE_LOG_DIR}
    )
    print(_("Log files:"))

    for idx, path in enumerate(view):
        try:
            mtime = os.path.getmtime(path)
            mtime_text = _fmt_ts(mtime)
        except Exception:
            mtime_text = _("(mtime unknown)")

        response_state = latest_responses_state(path)
        response_count = len(read_responses_state_records(path))
        response_marker = "[R]" if response_count else "[ ]"
        response_summary = ""
        if response_state:
            rid = str(response_state.get("response_id") or "")
            rid_short = rid if len(rid) <= 18 else rid[:18] + "..."
            response_summary = f" | {response_marker} {response_count} · {rid_short}"
        else:
            response_summary = f" | {response_marker}"
        # Read up to 200 lines from the beginning to get the first user message
        head_lines: list[str] = []
        try:
            with open(path, encoding="utf-8") as f:
                for i, line in enumerate(f):
                    if i >= 200:
                        break
                    line = line.strip()
                    if line:
                        head_lines.append(line)
        except Exception:
            head_lines = []

        # Read up to N bytes from the end to get the "actual last user" message
        # (Upper limit to prevent slowdowns even with huge logs. User specified: 16MB)
        tail_max_bytes = 16 * 1024 * 1024
        tail_text = ""
        try:
            size = os.path.getsize(path)
            start = max(0, size - tail_max_bytes)
            with open(path, "rb") as bf:
                bf.seek(start)
                data = bf.read()

            # Discard the first incomplete line as it may start in the middle of a line
            try:
                tail_text = data.decode("utf-8", errors="replace")
            except Exception:
                tail_text = ""

            if start > 0:
                nl = tail_text.find("\\n")
                if nl >= 0:
                    tail_text = tail_text[nl + 1 :]
        except Exception:
            tail_text = ""

        tail_lines: list[str] = []
        if tail_text:
            for ln in tail_text.splitlines():
                ln = (ln or "").strip()
                if ln:
                    tail_lines.append(ln)
        # Scan all lines to count exactly what :load would load
        # (load_conversation_from_log): user/assistant/tool messages,
        # preserved [SKILL]/[HOOK] system messages, and the last [CWD] marker.
        # + Also pick up "first/last user content in the entire log" for fallback
        total_user_count = 0
        total_assistant_count = 0
        total_tool_count = 0
        preserved_system_count = 0
        last_cwd_path: str | None = None
        first_user_any = ""
        last_user_any = ""
        try:
            with open(path, encoding="utf-8") as f_all:
                for ln in f_all:
                    ln = (ln or "").strip()
                    if not ln:
                        continue
                    try:
                        obj = json.loads(ln)
                    except Exception:
                        continue
                    role = obj.get("role")
                    if role == "user":
                        total_user_count += 1
                        content = str(obj.get("content") or "").strip()
                        if content:
                            if not first_user_any:
                                first_user_any = content
                            last_user_any = content
                    elif role == "assistant":
                        total_assistant_count += 1
                    elif role == "tool":
                        total_tool_count += 1
                    elif role == "system":
                        content = obj.get("content")
                        if isinstance(content, str):
                            if content.startswith("[SKILL] ") or content.startswith(
                                "[HOOK] "
                            ):
                                preserved_system_count += 1
                            if content.startswith("[CWD] "):
                                tail = content[len("[CWD] ") :].strip()
                                try:
                                    cobj = json.loads(tail)
                                except Exception:
                                    cobj = None
                                if isinstance(cobj, dict):
                                    p = cobj.get("path")
                                    if isinstance(p, str) and p.strip():
                                        last_cwd_path = p
        except Exception:
            # Treat as 0 if unreadable (better than crashing the display)
            total_user_count = 0
            total_assistant_count = 0
            total_tool_count = 0
            preserved_system_count = 0
            last_cwd_path = None
            first_user_any = ""
            last_user_any = ""

        # Get the first user message from the beginning (lightweight)
        first_user: str = ""
        for line in head_lines:
            try:
                obj = json.loads(line)
            except Exception:
                continue

            if obj.get("role") != "user":
                continue

            content = str(obj.get("content") or "").strip()
            if content:
                first_user = content
                break

        # Get the last user message from the end (the actual last one)
        last_user: str = ""
        for line in reversed(tail_lines):
            try:
                obj = json.loads(line)
            except Exception:
                continue

            if obj.get("role") != "user":
                continue

            content = str(obj.get("content") or "").strip()
            if content:
                last_user = content
                break

        # Fallback: If first/last user cannot be retrieved (no user message), use the values picked up during the full scan
        if not first_user and first_user_any:
            first_user = first_user_any
        if not last_user and last_user_any:
            last_user = last_user_any

        # "msgs" must match what :load reports ("Conversation message count"):
        # 1 (re-inserted SYSTEM_PROMPT) + preserved [SKILL]/[HOOK] system messages
        # + user/assistant/tool messages + a [CWD] marker when the last recorded
        # workdir still exists on disk (auto-restored by :load).
        cwd_bonus = 1 if (last_cwd_path and os.path.isdir(last_cwd_path)) else 0
        turns = (
            1
            + preserved_system_count
            + total_user_count
            + total_assistant_count
            + total_tool_count
            + cwd_bonus
        )

        first_user_text = (
            _shorten(first_user, 60) if first_user else _("(no user message)")
        )
        last_user_text = (
            _shorten(last_user, 80) if last_user else _("(no user message)")
        )

        print(
            _(
                "[%(idx)d] %(mtime_text)s | %(turns)d msgs | first: %(first_user)s | last: %(last_user)s%(response_summary)s"
            )
            % {
                "idx": idx,
                "mtime_text": mtime_text,
                "turns": turns,
                "first_user": first_user_text,
                "last_user": last_user_text,
                "response_summary": response_summary,
            }
        )

    return view
