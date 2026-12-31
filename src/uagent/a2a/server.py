from __future__ import annotations

import copy
import os
import re
import sys

import argparse
import asyncio
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from contextlib import asynccontextmanager, nullcontext, suppress
from contextvars import copy_context
from typing import Any, AsyncIterator, Optional
from uuid import uuid4

try:
    import uvicorn
except ImportError:
    from .._pip_auto import install_with_status as _install_uv

    _install_uv("uvicorn")
    import uvicorn

try:
    from fastapi import Depends, FastAPI, Request
    from fastapi.responses import JSONResponse, Response, StreamingResponse
except ImportError:
    from .._pip_auto import install_with_status as _install_fa

    _install_fa("fastapi")
    from fastapi import Depends, FastAPI, Request
    from fastapi.responses import JSONResponse, Response, StreamingResponse

from ..fastapi_compat import telemetry_off_kwargs

from ..decision.settings import (
    add_decision_provider_argument,
    configure_decision_settings,
)
from ..env_utils import env_get
from ..auth import CredentialStore, get_default_credential_store
from ..i18n import (
    _,
    detect_lang,
    reset_contextvar_locale,
    set_contextvar_locale,
)
from ..runtime.runtime_init import reload_dotenv_custom
from ..runtime.runtime_workdir import (
    apply_workdir,
    capture_startup_workdir,
    decide_workdir,
)
from ..runtime.runtime_env import validate_or_exit_startup_env
from ..runtime.logging_setup import bind_event_context, log_event, reset_event_context
from ..runtime.observability.bootstrap import get_observability_backend
from .auth import require_bearer_auth
from .agui_chunks import chunking_capabilities, register_agui_chunks_routes
from .direct_tool import (
    CONVERSATION_ONLY_TOOLS,
    finished_message,
    list_direct_tools,
    run_direct_tool,
)
from .agui_embeddings import embedding_capabilities, register_agui_embeddings_routes
from .agui_me_memories import register_agui_me_memories_routes
from .agui_memories import register_agui_memories_routes
from .agui_ops import register_agui_ops_routes
from .agui_profile import register_agui_profile_routes
from .agui_settings import register_agui_settings_routes
from .agui_shared_memories import register_agui_shared_memories_routes
from .agui import (
    AguiRun,
    HumanAskWatcher,
    active_run_for_task as _agui_active_run_for_task,
    active_runs_by_thread as _agui_active_runs_by_thread,
    get_run as _agui_get_run,
    pump_display_channel as _agui_pump_channel,
    register_run as _agui_register_run,
)
from .agui_attachments import (
    AttachmentError as _AguiAttachmentError,
    metadata_note as _agui_metadata_note,
    parse_attachments as _agui_parse_attachments,
    public_metadata as _agui_public_attachment_metadata,
    discard_namespace as _agui_discard_namespace,
    discard_uploads as _agui_discard_uploads,
    is_valid_media_type as _agui_is_valid_media_type,
    save_attachments as _agui_save_attachments,
    stored_metadata as _agui_attachment_metadata,
    sweep_orphan_uploads as _agui_sweep_orphan_uploads,
    upload_base as _agui_upload_base,
    workspace_files as _agui_workspace_files,
)
from .discovery import (
    A2A_PROTOCOL_VERSION,
    EXTENSION_URI,
    SSDP_SERVICE_TYPE,
    AgentIdentity,
    advertise_enabled,
    advertise_interfaces,
    advertise_subnets,
    load_or_create_identity,
    note_agent_start,
    pairing_gate,
    pairing_supported,
)
from .engine import _trusted_a2a_task_scope, bind_sandbox_mode, run_once
from .errors import (
    CONTENT_TYPE_NOT_SUPPORTED,
    PUSH_NOTIFICATION_NOT_SUPPORTED,
    TASK_NOT_CANCELABLE,
    TASK_NOT_FOUND,
    UNSUPPORTED_OPERATION,
    A2AHttpError,
    error_body,
)
from .versioning import negotiate_a2a_version
from . import tck_scenarios
from .background_commands import ConversationCommands
from .models import (
    REPLAY_KEY,
    ROLE_AGENT,
    ROLE_USER,
    A2AMessage,
    ListTasksResponse,
    SendMessageRequest,
    SendMessageResponse,
    internal_statuses_for_task_state,
    is_known_task_state,
    message_from_stored,
    task_to_model,
)
from .task_store import (
    InMemoryTaskStore,
    PruneResult,
    SQLiteTaskStore,
    TaskRecord,
    TaskRuntime,
    TaskStatus,
    _now_iso,
)
from ..runtime.execution import lifecycle_execution
from ..tools.exec_background import bind_notice_sink
from ..runtime.input_request import InputRequestSlot, collect_input_request
from ..runtime.lifecycle import InvalidLifecycleTransition
from ..runtime.sub_agent_job_access import bind_a2a_job_runtime_context
from ..runtime.sub_agent_jobs import (
    SubAgentJobManager,
    SubAgentJobOwner,
    SubAgentJobSettings,
)

try:
    from .. import __version__ as _UAG_VERSION
except Exception:  # pragma: no cover - source tree without metadata
    _UAG_VERSION = "unknown"


_AGENT_CARD_CACHE_CONTROL = "public, max-age=300"


class A2AJSONResponse(JSONResponse):
    """JSON response with the A2A media type (A2A 1.0 §11.1)."""

    media_type = "application/a2a+json"


def _is_a2a_operation_path(path: str) -> bool:
    return (
        path.startswith("/message:")
        or path == "/tasks"
        or path.startswith("/tasks/")
        or path == "/extendedAgentCard"
    )


# Media types a message part may carry (A2A Agent Card defaultInputModes).
# Any text/* type and JSON (including +json types) are accepted as well.
_INPUT_MEDIA_TYPES = ("text/plain", "application/json")


def _accepted_input_media_type(media_type: str) -> bool:
    return (
        media_type.startswith("text/")
        or media_type == "application/json"
        or (media_type.startswith("application/") and media_type.endswith("+json"))
    )


def _parse_status_timestamp(value: str) -> datetime | None:
    """Parse an ISO 8601 timestamp; a naive value is read as UTC."""
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _bool_env(name: str, default: bool = False) -> bool:
    v = (env_get(name, "") or "").strip().lower()
    if not v:
        return bool(default)
    return v in ("1", "true", "yes", "on")


def _a2a_local_messaging_enabled() -> bool:
    """Require both the global opt-in and the A2A-specific admin opt-in."""
    from ..runtime.local_messaging import local_messaging_enabled

    return local_messaging_enabled() and _bool_env("UAGENT_LOCAL_MESSAGING_A2A", False)


def _lifecycle_transition(runtime: TaskRuntime | None, method: str) -> None:
    if runtime is None:
        return
    try:
        getattr(runtime.lifecycle, method)()
    except InvalidLifecycleTransition:
        # Task cancellation and worker completion race by design. The task store
        # remains authoritative when a terminal transition already happened.
        pass


_DEFAULT_A2A_PORT = 8765

# AG-UI session management (GET /agui/sessions, .../messages).
_AGUI_SESSION_PAGE_DEFAULT = 50
_AGUI_SESSION_PREVIEW_CHARS = 200
_AGUI_SESSION_TITLE_MAX_CHARS = 200
# Where an AG-UI turn's attachment metadata rides in its stored input
# message (a key of its own, so a plain A2A client's message metadata
# is never read as AG-UI attachments).
_AGUI_ATTACHMENTS_METADATA_KEY = "aguiAttachments"


def _stored_attachment_metadata(stored: Any) -> list[dict[str, Any]]:
    """An AG-UI turn's attachment metadata from its stored input message."""
    if not isinstance(stored, dict):
        return []
    metadata = stored.get("metadata")
    if not isinstance(metadata, dict):
        return []
    items = metadata.get(_AGUI_ATTACHMENTS_METADATA_KEY)
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _read_file_bytes(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


def _content_disposition(name: str) -> str:
    """``attachment`` with an ASCII fallback and the RFC 5987 UTF-8 name."""
    from urllib.parse import quote

    ascii_name = (
        "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name)
        or "attachment"
    )
    return (
        f'attachment; filename="{ascii_name}"; '
        f"filename*=UTF-8''{quote(name, safe='')}"
    )


def _agui_attachment_note(stored: Any) -> str:
    return _agui_metadata_note(_stored_attachment_metadata(stored))


def _task_store_port() -> int | None:
    """The port this server listens on, as main() synced it.

    main() writes the port it actually binds (after the in-use
    fallback) to UAGENT_A2A_PORT before building the app. None when
    the value is missing or not a number (e.g. an embedder that
    builds the app without main()).
    """
    raw = (env_get("UAGENT_A2A_PORT", "") or "").strip()
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


_DEFAULT_A2A_HOST = "0.0.0.0"


def _task_store_host() -> str | None:
    """The bind address this server listens on, as main() synced it.

    Normalized for comparison (trimmed, lower-case, IPv6 brackets
    removed). None when missing or the default wildcard address.
    """
    raw = (env_get("UAGENT_A2A_HOST", "") or "").strip().strip("[]").lower()
    if not raw or raw == _DEFAULT_A2A_HOST:
        return None
    return raw


def _task_store_host_label(host: str) -> str:
    """A file-name-safe label that stays unique per address.

    Characters outside ``[a-z0-9.-]`` (e.g. the colons of an IPv6
    address) become ``_``; when anything was replaced, a short hash
    of the address is appended so two addresses that differ only in
    replaced characters still get different files.
    """
    import hashlib

    label = re.sub(r"[^a-z0-9.-]", "_", host)
    if label != host:
        digest = hashlib.sha256(host.encode("utf-8")).hexdigest()[:8]
        label = f"{label}-{digest}"
    return label


def _default_task_store_path(port: int | None, host: str | None = None) -> str | None:
    """Default SQLite file for a server on ``host``:``port``; None for no file.

    Each listener (bind address and port) gets its own file, because
    a server marks every unfinished task in its file as interrupted
    when it starts: two servers sharing one file would fail each
    other's running tasks. Two servers can share a port when they
    bind different addresses (e.g. 127.0.0.1 and 127.0.0.2), so the
    port alone is not enough. On the default wildcard address the
    default port (and an unknown port) keeps the original name
    ``tasks.sqlite3`` so existing data stays where it was, and other
    ports use ``tasks-<port>.sqlite3``; any other address uses
    ``tasks-<address>-<port>.sqlite3``. An OS-assigned port (0 or
    less) changes on every start, so there is no stable file to
    reuse: None, and the caller keeps tasks in memory.
    """
    from ..utils.paths import get_state_dir

    base = get_state_dir() / "a2a"
    if port is not None and port <= 0:
        return None
    if host is None:
        if port is None or port == _DEFAULT_A2A_PORT:
            return str(base / "tasks.sqlite3")
        return str(base / f"tasks-{port}.sqlite3")
    effective_port = _DEFAULT_A2A_PORT if port is None else port
    return str(base / f"tasks-{_task_store_host_label(host)}-{effective_port}.sqlite3")


def _build_task_store() -> InMemoryTaskStore | SQLiteTaskStore:
    # SQLite is the default so tasks, conversation continuation and
    # restart recovery survive a server restart. UAGENT_TASK_STORE=memory
    # keeps everything in process memory (nothing is written to disk).
    backend = (env_get("UAGENT_TASK_STORE", "sqlite") or "sqlite").strip().lower()
    if backend == "sqlite":
        path = env_get("UAGENT_TASK_STORE_PATH", "") or ""
        if not path:
            port = _task_store_port()
            default_path = _default_task_store_path(port, _task_store_host())
            if default_path is None:
                log_event(
                    "a2a.task_store.memory_for_ephemeral_port",
                    port=port,
                    status="memory",
                )
                return InMemoryTaskStore()
            path = default_path
        return SQLiteTaskStore(path)
    if backend not in {"memory", "inmemory"}:
        raise ValueError(f"unsupported UAGENT_TASK_STORE backend: {backend}")
    return InMemoryTaskStore()


# Retention (docs/archive/A2A_TASK_STORE_RETENTION_DESIGN.md, R2/R4).
_DEFAULT_TASK_STORE_RETENTION_DAYS = 30
_TASK_STORE_SWEEP_INTERVAL_SEC = 6 * 3600


def _task_store_retention_days() -> int:
    """Days of inactivity after which a context is deleted; 0 = never.

    UAGENT_TASK_STORE_RETENTION_DAYS, default 30. A value that is not
    a non-negative integer falls back to the default (and is logged)
    rather than silently disabling cleanup or failing startup.
    """
    raw = (env_get("UAGENT_TASK_STORE_RETENTION_DAYS", "") or "").strip()
    if not raw:
        return _DEFAULT_TASK_STORE_RETENTION_DAYS
    try:
        days = int(raw)
    except ValueError:
        days = -1
    if days < 0:
        log_event(
            "task_store.retention_invalid",
            value=raw[:32],
            fallback_days=_DEFAULT_TASK_STORE_RETENTION_DAYS,
        )
        return _DEFAULT_TASK_STORE_RETENTION_DAYS
    return days


def _sweep_agui_uploads(store: Any) -> int:
    """Remove saved AG-UI attachments whose task is gone from the store."""
    try:
        removed = _agui_sweep_orphan_uploads(
            _agui_upload_base(os.getcwd(), store),
            lambda task_id: store.get(task_id) is not None,
        )
    except Exception:
        return 0
    if removed:
        log_event("a2a.agui.uploads_swept", directories=removed)
    return removed


def _sweep_parked_workspaces(store: Any) -> int:
    """Remove workspaces parked for tasks that are gone from ``store``.

    A task that asked for input parks its sandbox workspace for its next
    turn; once retention or a session deletion removes the task, no turn
    can resume it, so the workspace is deleted. Returns the count.
    """
    try:
        from ..runtime.mxc_backend import current_session_manager

        manager = current_session_manager()
        parked = getattr(manager, "parked_a2a_task_ids", None)
        if manager is None or not callable(parked):
            return 0
        removed = 0
        for task_id in parked():
            if store.get(task_id) is None:
                manager.close_scope(_trusted_a2a_task_scope(task_id, os.getcwd()))
                removed += 1
        return removed
    except Exception as exc:
        log_event("a2a.parked_workspace_sweep_failed", error=type(exc).__name__)
        return 0


def _sweep_task_store(
    store: Any, days: int, *, trigger: str, dry_run: bool = False
) -> PruneResult | None:
    """Delete contexts inactive for ``days`` days; None when ``days`` is 0.

    Logs counts only (task_store.pruned), never message content.
    Every non-dry sweep also removes saved AG-UI attachments whose task
    is gone, whatever retention removed (or with retention off): a
    directory skipped by the age guard at session deletion is caught by
    the next sweep. Workspaces parked for input-required tasks that are
    gone are removed the same way.
    """
    if days <= 0:
        if not dry_run:
            _sweep_agui_uploads(store)
            _sweep_parked_workspaces(store)
        return None
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    result = store.prune_contexts(cutoff, dry_run=dry_run)
    if not dry_run:
        _sweep_agui_uploads(store)
        _sweep_parked_workspaces(store)
    log_event(
        "task_store.pruned",
        trigger=trigger,
        retention_days=days,
        dry_run=dry_run,
        contexts=result.contexts,
        tasks=result.tasks,
    )
    return result


def _dispatch_core_image_event(event: dict[str, Any]) -> None:
    """Route a core image-generation progress event to the bound run.

    Installed as the core ``image_event`` callback at app-build time
    (see build_app): the image tools report streamed partial and
    final images through that callback, and record_image_event hands
    each one to the run scope bound for the turn -- for an AG-UI run,
    the run republishes it as an ``image_progress`` CUSTOM event.
    Without a bound scope callback this is a no-op.
    """
    from ..runtime.identity_context import record_image_event

    record_image_event(event)


def build_app(
    *,
    credential_store: CredentialStore | None = None,
    recover_tasks: bool = False,
    sandbox_manager: Any | None = None,
    sandbox_required: bool | None = None,
    sandbox_mode: str | None = None,
    tck_scenarios_enabled: bool = False,
) -> FastAPI:
    """Build the Remote A2A app.

    MXC sandbox isolation is opt-in: ``sandbox_mode`` (falling back to
    the ``UAGENT_SANDBOX_MODE`` environment variable) selects ``off``
    (the default; tools run on the Host), ``auto``, or ``mxc``. The
    resolved mode is published on the app (``app.state.a2a_sandbox_mode``)
    for the AG-UI operations gate and bound into each turn's context
    for the turn engine, so apps built in one process stay separate.
    ``sandbox_required``
    overrides the lifespan's MXC initialization directly (the
    historical test seam); when it is None, the lifespan initializes
    the backend exactly when a sandbox mode is selected and tools are
    enabled, and an opted-in startup still fails closed when the
    backend is unavailable.

    ``tck_scenarios_enabled`` answers A2A TCK scripted messages from the
    script instead of the model (see ``a2a/tck_scenarios.py``); test use
    only.
    """
    # Capture the workspace before any route resolves it: the Memory
    # V3 endpoints fall back to the server workspace project, which
    # reads the captured startup workdir, and main() may never have
    # run (embedded builds). Capturing here, at app-build time, keeps
    # that fallback off the request-time mutable CWD.
    capture_startup_workdir()
    # Route image-generation progress into AG-UI runs: the image
    # tools report through the core ``image_event`` callback (the
    # engine snapshots it into the tool callbacks every turn), so
    # point it at the run-scope dispatcher -- the same host-init
    # move the Web UI makes with its room broadcast.  An image_event
    # a host already installed is left alone: that host owns image
    # presentation in its process.
    from .. import core as _core_module

    if getattr(_core_module, "image_event", None) is None:
        _core_module.image_event = _dispatch_core_image_event
    # Resolve the sandbox mode once, at app-build time, so the
    # lifespan, the turn engine, and the AG-UI tools-enabled gate all
    # read the same value: it is stored on the app below and bound
    # into each turn's context (engine.bind_sandbox_mode).
    from ..runtime.sandbox_config import resolve_sandbox_mode

    resolved_sandbox_mode = resolve_sandbox_mode(
        sandbox_mode, env_get("UAGENT_SANDBOX_MODE")
    )
    if sandbox_required is None:
        sandbox_required = resolved_sandbox_mode != "off" and bool(
            getattr(_core_module, "tools_enabled", True)
        )
    shutdown_callback: Any = None
    local_messaging_host: Any = None

    async def _periodic_task_store_sweep() -> None:
        # Every _TASK_STORE_SWEEP_INTERVAL_SEC (read each round, so it
        # can be changed for tests); retention is re-read too, so a
        # changed setting applies without a restart of the loop.
        while True:
            await asyncio.sleep(_TASK_STORE_SWEEP_INTERVAL_SEC)
            try:
                await asyncio.to_thread(
                    _sweep_task_store,
                    store,
                    _task_store_retention_days(),
                    trigger="periodic",
                )
            except Exception as exc:
                log_event(
                    "task_store.prune_failed",
                    trigger="periodic",
                    error=type(exc).__name__,
                )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        nonlocal sandbox_manager, local_messaging_host
        sweeper: asyncio.Task[None] | None = None
        try:
            if sandbox_required:
                from ..runtime.execution_broker import (
                    IsolationLevel,
                    SecurityProfile,
                    required_sandbox_capabilities,
                )
                from ..runtime.mxc_backend import (
                    MxcSessionManager,
                    current_session_manager,
                    describe_probe,
                    install_session_manager,
                )

                report = None
                if sandbox_manager is None:
                    sandbox_manager, report = await asyncio.to_thread(
                        MxcSessionManager.initialize, allow_install=False
                    )
                minimum, required = required_sandbox_capabilities(
                    SecurityProfile.REMOTE
                )
                capabilities = getattr(sandbox_manager, "capabilities", None)
                if (
                    capabilities is None
                    or not capabilities.satisfies(
                        minimum_isolation=minimum, required=required
                    )
                    or (
                        minimum >= IsolationLevel.VM
                        and not capabilities.remote_acceptance_passed
                    )
                ):
                    raise RuntimeError(
                        "MXC backend does not meet the configured Remote isolation minimum"
                    )
                if current_session_manager() is not sandbox_manager:
                    install_session_manager(sandbox_manager)
                _app.state.sandbox_session_manager = sandbox_manager
                if report is not None:
                    print(
                        f"[sandbox] A2A enabled: {describe_probe(report)}",
                        file=sys.stderr,
                    )
            if _a2a_local_messaging_enabled():
                from ..runtime.local_messaging import start_host_local_messaging

                from .. import core as _core_module

                try:
                    local_messaging_host = _core_module
                    runtime, peers = await asyncio.to_thread(
                        start_host_local_messaging,
                        local_messaging_host,
                        None,
                        entrypoint="a2a",
                        receive_messages=False,
                        announce_peers=False,
                    )
                    _app.state.local_messaging_runtime = runtime
                    print(
                        "[local-messaging] A2A endpoint enabled "
                        f"({len(peers)} participating peer(s)); inbox delivery is task-pull only.",
                        file=sys.stderr,
                    )
                except Exception as exc:
                    local_messaging_host = None
                    print(
                        "[local-messaging] A2A endpoint unavailable: "
                        f"{type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )
            if recover_tasks:
                # The serving process (main) also sweeps periodically,
                # so a server that runs for months is cleaned too.
                sweeper = asyncio.create_task(_periodic_task_store_sweep())
            yield
        finally:
            if sweeper is not None:
                sweeper.cancel()
                with suppress(asyncio.CancelledError):
                    await sweeper
            if shutdown_callback is not None:
                await shutdown_callback()
            # A store without a file loses its tasks with the process:
            # its saved attachments go too.
            with suppress(Exception):
                _agui_discard_namespace(os.getcwd(), store)

    app = FastAPI(title=_("uagent A2A"), lifespan=_lifespan, **telemetry_off_kwargs())
    app.state.credential_store = credential_store or get_default_credential_store()
    app.state.sandbox_session_manager = sandbox_manager
    app.state.a2a_sandbox_mode = resolved_sandbox_mode
    if sandbox_manager is not None:
        from ..runtime.mxc_backend import install_session_manager

        install_session_manager(sandbox_manager)

    store = _build_task_store()
    if recover_tasks:
        try:
            recovered = store.recover_incomplete()
        except AttributeError:
            recovered = []
        if recovered:
            log_event(
                "task.recovered_after_restart", count=len(recovered), status="failed"
            )
        # Retention sweep right after recovery, so tasks it just marked
        # FAILED are judged like any other finished task. A failure
        # (e.g. the file is locked) must never keep the server down.
        try:
            _sweep_task_store(store, _task_store_retention_days(), trigger="startup")
        except Exception as exc:
            log_event(
                "task_store.prune_failed", trigger="startup", error=type(exc).__name__
            )
    # Tool confirmation is configured by the executable entry point. Keeping
    # app construction free of the large tools package makes unit tests and
    # embedders deterministic and avoids unrelated plugin warmup work.
    from ..runtime.mxc_backend import MAX_ACTIVE_SESSIONS

    configured_concurrency = max(1, int(env_get("UAGENT_A2A_CONCURRENCY", "1") or "1"))
    sem = asyncio.Semaphore(min(configured_concurrency, MAX_ACTIVE_SESSIONS))
    job_manager: SubAgentJobManager | None = None

    def _get_job_manager() -> SubAgentJobManager:
        nonlocal job_manager
        if job_manager is None or getattr(job_manager, "_closed", False):
            settings = SubAgentJobSettings.from_env()
            # Preserve child results until an A2A parent has joined its Jobs;
            # keep individual output and total shared context bounded.
            result_ttl_sec = (
                0
                if settings.result_ttl_sec == 0
                else max(settings.result_ttl_sec, 172_800)
            )
            settings = replace(
                settings,
                result_ttl_sec=result_ttl_sec,
                result_max_bytes=min(settings.result_max_bytes, 65_536),
                shared_store_max_bytes=min(settings.shared_store_max_bytes, 1_048_576),
            )
            job_manager = SubAgentJobManager(
                settings, notice_callback=_route_sub_agent_job_notice
            )
            app.state.sub_agent_job_manager = job_manager
        return job_manager

    def _route_sub_agent_job_notice(notice: dict[str, Any]) -> None:
        """Route one background-job lifecycle notice to its AG-UI run.

        The job manager's notices are how every host learns that a
        job started or reached a terminal state (the CLI prints
        them).  Here they additionally become the dedicated AG-UI
        sub-agent events on the run executing the owning task; a
        task with no active AG-UI run (a plain A2A task) has no
        stream to publish to, so its notices go nowhere, exactly
        as before.  For a finished job the stored snapshot is
        fetched back so the run can name the result / error text;
        the notice itself carries only the state and reason.
        """
        owner_info = notice.get("owner")
        if not isinstance(owner_info, dict):
            return
        task_id = str(owner_info.get("a2a_task_id") or "")
        if not task_id:
            return
        run = _agui_active_run_for_task(task_id)
        if run is None:
            return
        result_text: Any = None
        error_text: Any = None
        if notice.get("event") == "finished":
            owner = SubAgentJobOwner(
                entry_point=str(owner_info.get("entry_point") or "a2a"),
                session_id=str(owner_info.get("session_id") or task_id),
                room_id=owner_info.get("room_id"),
                principal_id=owner_info.get("principal_id"),
                a2a_task_id=task_id,
            )
            snapshot = _get_job_manager().get(
                owner=owner, job_id=str(notice.get("job_id") or "")
            )
            if snapshot.get("reason") != "not_found":
                result_text = snapshot.get("result")
                error_text = snapshot.get("error")
        run.emit_subagent_job_notice(
            notice, result_text=result_text, error_text=error_text
        )

    conversation_commands = ConversationCommands()

    def _task_job_owner(task_id: str) -> SubAgentJobOwner:
        task = str(task_id or "").strip()
        return SubAgentJobOwner(entry_point="a2a", session_id=task, a2a_task_id=task)

    async def _wait_for_owned_jobs(
        task_id: str, runtime: TaskRuntime | None
    ) -> tuple[list[dict[str, Any]], bool]:
        manager = _get_job_manager()
        owner = _task_job_owner(task_id)
        terminal = {"completed", "blocked", "failed", "cancelled", "timed_out"}
        while True:
            if runtime and runtime.cancel_event and runtime.cancel_event.is_set():
                manager.pause_owner(owner)
                manager.cancel_all(owner=owner, reason="parent A2A task cancelled")
                raise asyncio.CancelledError
            jobs = manager.summary(owner=owner)
            if not any(str(item.get("state")) not in terminal for item in jobs):
                break
            await asyncio.sleep(0.05)

        truncated = len(jobs) > 32
        reports: list[dict[str, Any]] = []
        for item in jobs[-32:]:
            job_id = str(item.get("job_id") or "")
            detail = manager.get(owner=owner, job_id=job_id) if job_id else item
            report = {
                "job_id": job_id,
                "agent_name": item.get("agent_name"),
                "state": detail.get("state", item.get("state")),
            }
            for key in ("result", "error", "reason", "truncated"):
                if key in detail:
                    report[key] = detail[key]
            reports.append(report)
        return reports, truncated

    async def _shutdown_job_manager() -> None:
        if local_messaging_host is not None:
            from ..runtime.local_messaging import stop_host_local_messaging

            try:
                await asyncio.to_thread(stop_host_local_messaging, local_messaging_host)
            except Exception as exc:
                print(
                    "[local-messaging] A2A endpoint cleanup failed: "
                    f"{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
        for record in store.list(limit=500):
            if record.status not in (
                TaskStatus.IN_PROGRESS.value,
                TaskStatus.CANCEL_REQUESTED.value,
            ):
                continue
            owner = _task_job_owner(record.id)
            if job_manager is not None:
                job_manager.pause_owner(owner)
                job_manager.cancel_all(owner=owner, reason="A2A server shutdown")
            runtime = store.runtime(record.id)
            if runtime is not None:
                if runtime.cancel_event:
                    runtime.cancel_event.set()
                if runtime.asyncio_task and not runtime.asyncio_task.done():
                    runtime.asyncio_task.cancel()
                _lifecycle_transition(runtime, "cancel")
            requested = store.transition(
                record.id,
                TaskStatus.IN_PROGRESS.value,
                TaskStatus.CANCEL_REQUESTED.value,
            )
            if (
                requested is not None
                or record.status == TaskStatus.CANCEL_REQUESTED.value
            ):
                store.transition(
                    record.id,
                    TaskStatus.CANCEL_REQUESTED.value,
                    TaskStatus.CANCELLED.value,
                )
        if job_manager is not None:
            await asyncio.to_thread(job_manager.shutdown)
        if sandbox_manager is not None:
            from ..runtime.mxc_backend import (
                current_session_manager,
                install_session_manager,
            )

            if current_session_manager() is sandbox_manager:
                install_session_manager(None)
            else:
                await asyncio.to_thread(sandbox_manager.close_all)

    @app.exception_handler(A2AHttpError)
    async def _handle_a2a_http_error(req: Request, exc: A2AHttpError):
        # A2A 1.0 §11.1: A2A responses SHOULD use application/a2a+json;
        # AG-UI and other routes keep application/json.
        response_class = (
            A2AJSONResponse if _is_a2a_operation_path(req.url.path) else JSONResponse
        )
        return response_class(status_code=exc.status_code, content=error_body(exc))

    async def require_a2a_version(request: Request) -> str:
        # A2A 1.0 service parameter: every A2A operation names the
        # protocol version; an absent value means 0.3, which this
        # server does not serve (VersionNotSupportedError).
        # The version may also come as a request parameter (§3.6.1).
        value = request.headers.get("A2A-Version")
        if value is None:
            value = request.query_params.get("A2A-Version")
        return negotiate_a2a_version(value)

    a2a_operation = [Depends(require_a2a_version)]

    # The agent identity used by the Agent Card. Resolved once per
    # process: if persisting a new identity fails (read-only or
    # inaccessible state directory), the card must stay available, so
    # the process falls back to an ephemeral identity retained for
    # its lifetime instead of failing every card request. This mirrors
    # main(), which keeps the server running when identity recording
    # fails at startup.
    card_identity: AgentIdentity | None = None

    def _card_agent_uuid() -> str:
        nonlocal card_identity
        if card_identity is None:
            try:
                card_identity = load_or_create_identity()
            except Exception:
                card_identity = AgentIdentity(agent_uuid=str(uuid4()), boot_id=0)
        return card_identity.agent_uuid

    def _task_context_id(rec: TaskRecord) -> str:
        stored = rec.input_message if isinstance(rec.input_message, dict) else {}
        return str(stored.get("contextId") or "")

    def _continuation_target(req: SendMessageRequest) -> TaskRecord | None:
        """The task a message continues, or None for a new task.

        A2A 1.0 §3.4: a message naming a taskId continues that task.
        This server accepts it while the task waits for input
        (input-required); the contextId, when absent, is the task's,
        and a different one is rejected. A task that is still working
        or already finished accepts no further message.
        """
        supplied = (req.message.taskId or "").strip()
        if not supplied:
            return None
        rec = store.get(supplied)
        if rec is None:
            raise A2AHttpError(
                status_code=404,
                code="NOT_FOUND",
                reason=TASK_NOT_FOUND,
                message="Task not found",
            )
        task_context = _task_context_id(rec)
        if req.message.contextId and req.message.contextId != task_context:
            raise A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                message="message.contextId does not match the task's contextId",
                details={"taskId": supplied},
            )
        if rec.status in (
            TaskStatus.SUCCEEDED.value,
            TaskStatus.FAILED.value,
            TaskStatus.CANCELLED.value,
        ):
            raise A2AHttpError(
                status_code=400,
                code="FAILED_PRECONDITION",
                reason=UNSUPPORTED_OPERATION,
                message=(
                    "Task is in a terminal state and accepts no further "
                    "messages; send a new message without taskId"
                ),
                details={"state": task_to_model(rec).status.state},
            )
        if rec.status != TaskStatus.INPUT_REQUIRED.value:
            raise A2AHttpError(
                status_code=400,
                code="FAILED_PRECONDITION",
                reason=UNSUPPORTED_OPERATION,
                message=(
                    "Task is still working; a message can continue it only "
                    "while it waits for input"
                ),
                details={"state": task_to_model(rec).status.state},
            )
        if task_context:
            req.message.contextId = task_context
        return rec

    def _resume_task(req: SendMessageRequest, target: TaskRecord) -> str:
        """Put an input-required task back to work with ``req`` as the answer."""
        task_id = target.id
        req.message.taskId = task_id
        if not req.message.messageId:
            req.message.messageId = str(uuid4())
        history = list(target.history or []) + [req.message.model_dump()]
        resumed = store.transition(
            task_id,
            TaskStatus.INPUT_REQUIRED.value,
            TaskStatus.IN_PROGRESS.value,
            history=history,
        )
        if resumed is None:
            # Another message resumed it, or it was cancelled, first.
            current = store.get(task_id)
            raise A2AHttpError(
                status_code=400,
                code="FAILED_PRECONDITION",
                reason=UNSUPPORTED_OPERATION,
                message="Task no longer waits for input",
                details={
                    "state": (
                        task_to_model(current).status.state if current else "unknown"
                    )
                },
            )
        log_event("a2a.task.resumed", task_id=task_id)
        return task_id

    def _validate_part_media_types(req: SendMessageRequest) -> None:
        # A2A 1.0 §3.3.2: a part whose media type the agent does not
        # accept is a ContentTypeNotSupportedError, not silently read as
        # text. The agent reads text (any text/*) and JSON; a part that
        # names no media type is taken as its content field says.
        for index, part in enumerate(req.message.parts):
            media_type = (part.mediaType or "").split(";", 1)[0].strip().lower()
            if not media_type or _accepted_input_media_type(media_type):
                continue
            raise A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                reason=CONTENT_TYPE_NOT_SUPPORTED,
                message=f"Media type {media_type} is not supported",
                details={
                    "part": str(index),
                    "mediaType": media_type,
                    "supportedMediaTypes": ",".join(_INPUT_MEDIA_TYPES),
                },
            )

    def _agent_card_payload() -> dict[str, Any]:
        # Standard A2A 1.0 Agent Card (see the UPnP discovery
        # extension draft, Section 4): the protocol version lives in
        # supportedInterfaces and is distinct from the implementation
        # version, the vendor is named in provider, and authentication
        # is declared in securitySchemes / securityRequirements. The
        # discovery extension is declared with the persistent agent
        # UUID so clients can verify what they found over SSDP (or by
        # manual registration).
        base_url = (env_get("UAGENT_A2A_PUBLIC_BASE_URL", "") or "").strip()
        if not base_url:
            host = (env_get("UAGENT_A2A_HOST", "0.0.0.0") or "0.0.0.0").strip()
            port = int(env_get("UAGENT_A2A_PORT", "8765") or "8765")
            # When host is 0.0.0.0, a client typically uses localhost/real host.
            # An IPv6 wildcard likewise hints at the IPv6 loopback, and
            # any other IPv6 literal must be bracketed to form a valid
            # URL authority (``http://::1:8765`` is not one).
            if host == "0.0.0.0":
                hint_host = "127.0.0.1"
            elif host == "::":
                hint_host = "[::1]"
            elif ":" in host and not host.startswith("["):
                hint_host = f"[{host}]"
            else:
                hint_host = host
            base_url = f"http://{hint_host}:{port}"

        return {
            "name": "uagent",
            "description": "uagent A2A server",
            "version": _UAG_VERSION,
            "provider": {
                "organization": "UAG Project",
                "url": "https://github.com/awaku7/agentcli",
            },
            "supportedInterfaces": [
                {
                    "url": base_url,
                    "protocolBinding": "HTTP+JSON",
                    "protocolVersion": A2A_PROTOCOL_VERSION,
                }
            ],
            "capabilities": {
                "streaming": True,
                # A2A 1.0: the authenticated extended card is served at
                # /extendedAgentCard; push notifications are not.
                "pushNotifications": False,
                "extendedAgentCard": True,
                "extensions": [
                    {
                        "uri": EXTENSION_URI,
                        "description": (
                            "Announces this agent on the local network via "
                            "UPnP (SSDP) so clients can discover and "
                            "register it."
                        ),
                        "required": False,
                        "params": {
                            "serviceType": SSDP_SERVICE_TYPE,
                            "agentUuid": _card_agent_uuid(),
                            **({"tokenPairing": True} if pairing_supported() else {}),
                        },
                    }
                ],
            },
            "securitySchemes": {
                "bearer": {"httpAuthSecurityScheme": {"scheme": "bearer"}},
            },
            "securityRequirements": [{"schemes": {"bearer": {"list": []}}}],
            "defaultInputModes": list(_INPUT_MEDIA_TYPES),
            "defaultOutputModes": ["text/plain"],
            "skills": [
                {
                    "id": "general",
                    "name": "General assistance",
                    "description": (
                        "Answers questions and runs tasks on this machine."
                    ),
                    "tags": ["general"],
                }
            ],
        }

    @app.get("/.well-known/agent-card.json")
    async def agent_card(request: Request) -> Response:
        # A2A 1.0 §8.6 (caching): the card carries Cache-Control and an
        # ETag, and a matching If-None-Match is answered with 304.
        body = json.dumps(
            _agent_card_payload(), ensure_ascii=False, sort_keys=True
        ).encode("utf-8")
        etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
        headers = {"Cache-Control": _AGENT_CARD_CACHE_CONTROL, "ETag": etag}
        candidates = {
            tag.strip()
            for tag in (request.headers.get("If-None-Match") or "").split(",")
        }
        if etag in candidates or "*" in candidates:
            return Response(status_code=304, headers=headers)
        return Response(content=body, media_type="application/json", headers=headers)

    @app.get(
        "/extendedAgentCard", dependencies=a2a_operation, response_class=A2AJSONResponse
    )
    async def extended_agent_card(
        _auth: Any = Depends(require_bearer_auth),
    ) -> dict[str, Any]:
        # The extended card is the authenticated form of the agent
        # card; it carries the same standard content.
        return _agent_card_payload()

    @app.post("/pairing/claim")
    async def pairing_claim(payload: dict[str, Any]) -> dict[str, Any]:
        # UPnP discovery extension, Section 8: exchange the one-time
        # pairing code shown on this server's console for the server's
        # bearer token, so registration does not need the token copied
        # by hand. The endpoint is unauthenticated by design -- the
        # code itself is the credential -- and is bounded instead: it
        # exists only while discovery advertisement is opted in, a
        # code can be claimed exactly once, and a few wrong guesses
        # lock pairing until the server restarts.
        if not pairing_supported():
            raise A2AHttpError(
                status_code=404,
                code="NOT_FOUND",
                message="Token pairing is not enabled on this agent.",
            )
        outcome = pairing_gate().claim(str((payload or {}).get("code") or ""))
        if outcome == "claimed":
            raise A2AHttpError(
                status_code=409,
                code="CONFLICT",
                message="The pairing code was already claimed.",
            )
        if outcome == "locked":
            raise A2AHttpError(
                status_code=429,
                code="RESOURCE_EXHAUSTED",
                message="Too many wrong pairing codes; restart the agent to issue a new one.",
            )
        if outcome != "ok":
            raise A2AHttpError(
                status_code=403,
                code="PERMISSION_DENIED",
                message="The pairing code does not match.",
            )
        from starlette.concurrency import run_in_threadpool

        from ..auth import CredentialKind, resolve_credential_secret

        secret = await run_in_threadpool(
            resolve_credential_secret,
            "a2a/default",
            kind=CredentialKind.A2A,
            store=app.state.credential_store,
            env_names=("UAGENT_A2A_TOKEN",),
        )
        if not secret:
            raise A2AHttpError(
                status_code=503,
                code="UNAVAILABLE",
                message="This agent has no bearer token configured.",
            )
        return {"token": str(secret)}

    # A continued context replays at most this many earlier tasks, so a
    # long-lived conversation cannot grow the prompt without bound.
    _CONTEXT_HISTORY_MAX_TASKS = 10

    def _context_history(
        context_id: str,
        *,
        exclude_task_id: str,
        attachments_out: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Earlier completed turns of one A2A context, oldest first.

        Rebuilt from the task store: every completed task whose input
        message carries this contextId contributes its user text and its
        agent reply. Tasks that failed or were cancelled contribute
        nothing, so a broken turn does not poison the continuation.
        """
        if not context_id:
            return []
        try:
            # One bounded store query for the latest turns of this
            # context. Paging through every matching task instead
            # rebuilt and re-sorted the whole listing on each page,
            # which grew quadratically for a long-lived context.
            # One extra record is fetched because the excluded task
            # can occupy a slot in the latest window.
            turns = store.recent_context_tasks(
                context_id,
                internal_statuses=(TaskStatus.SUCCEEDED.value,),
                limit=_CONTEXT_HISTORY_MAX_TASKS + 1,
            )
        except Exception:
            return []
        turns = [rec for rec in turns if rec.id != exclude_task_id]
        history: list[dict[str, Any]] = []
        for rec in turns[-_CONTEXT_HISTORY_MAX_TASKS:]:
            user = message_from_stored(
                rec.input_message,
                fallback_id=f"{rec.id}:input",
                default_role="ROLE_USER",
            )
            user_text = user.text_content() if user is not None else ""
            # An AG-UI turn's attachments are stored as metadata only;
            # replaying a note keeps the fact that they were sent.
            if attachments_out is not None:
                attachments_out.extend(_stored_attachment_metadata(rec.input_message))
            note = _agui_attachment_note(rec.input_message)
            if note:
                user_text = f"{user_text}\n\n{note}" if user_text else note
            if user_text:
                history.append({"role": "user", "content": user_text})
            # A task that asked for input carries its questions and
            # the answers between the first input and the result.
            history.extend(_task_exchanges(rec))
            agent = message_from_stored(
                rec.output_message,
                fallback_id=f"{rec.id}:output",
                default_role="ROLE_AGENT",
            )
            if agent is not None and agent.text_content():
                history.append({"role": "assistant", "content": agent.text_content()})
        return history

    def _replay_text(stored: Any, *, fallback_id: str, role: str) -> str:
        if isinstance(stored, dict) and role == ROLE_AGENT:
            replay = stored.get(REPLAY_KEY)
            if isinstance(replay, str) and replay:
                return replay
            stored = {k: v for k, v in stored.items() if k != REPLAY_KEY}
        message = message_from_stored(
            stored, fallback_id=fallback_id, default_role=role
        )
        return message.text_content() if message is not None else ""

    def _task_exchanges(rec: TaskRecord) -> list[dict[str, Any]]:
        """The in-task exchanges after the first input, as model messages."""
        out: list[dict[str, Any]] = []
        for index, stored in enumerate(rec.history or []):
            role = (
                ROLE_AGENT
                if isinstance(stored, dict) and stored.get("role") == ROLE_AGENT
                else ROLE_USER
            )
            text = _replay_text(
                stored, fallback_id=f"{rec.id}:history:{index}", role=role
            )
            if text:
                out.append(
                    {
                        "role": "assistant" if role == ROLE_AGENT else "user",
                        "content": text,
                    }
                )
        return out

    def _scenario_for(req: SendMessageRequest) -> tck_scenarios.Scenario | None:
        if not tck_scenarios_enabled:
            return None
        return tck_scenarios.match(req.message.messageId)

    async def _scripted_output(
        scenario: tck_scenarios.Scenario,
    ) -> tuple[dict[str, Any] | None, None]:
        # TCK scripted answer: no model call. A delay keeps the task
        # working (and cancelable) for the resubscription scenario.
        if scenario.delay > 0:
            await asyncio.sleep(scenario.delay)
        if scenario.input_required:
            return {
                "role": "assistant",
                "content": scenario.question,
                "input_required": True,
            }, None
        parts = tck_scenarios.output_parts(scenario)
        if not parts:
            return None, None
        return {"role": ROLE_AGENT, "parts": parts}, None

    def _scripted_message(
        req: SendMessageRequest, scenario: tck_scenarios.Scenario
    ) -> A2AMessage:
        return A2AMessage.model_validate(
            {
                "messageId": str(uuid4()),
                "contextId": req.message.contextId,
                "role": ROLE_AGENT,
                "parts": tck_scenarios.output_parts(scenario),
            }
        )

    async def _execute_task(
        task_id: str,
        user_text: str,
        attachments: list[Any] | None = None,
        scenario: tck_scenarios.Scenario | None = None,
        input_requests: bool = False,
    ) -> None:
        # input_requests: an A2A message turn, whose human_ask questions
        # go to the requester (input-required) instead of blocking. AG-UI
        # runs answer human_ask through their own interrupt instead.
        runtime = store.runtime(task_id)
        manager = _get_job_manager()
        owner = _task_job_owner(task_id)
        event_token = bind_event_context(task_id=task_id, correlation_id=task_id)
        locale_token = set_contextvar_locale(
            runtime.locale if runtime else detect_lang()
        )
        try:
            async with sem:
                if runtime and runtime.cancel_event and runtime.cancel_event.is_set():
                    manager.pause_owner(owner)
                    manager.cancel_all(owner=owner, reason="parent A2A task cancelled")
                    _lifecycle_transition(runtime, "cancel")
                    store.transition(
                        task_id,
                        TaskStatus.CANCEL_REQUESTED.value,
                        TaskStatus.CANCELLED.value,
                    )
                    return
                _lifecycle_transition(runtime, "start")
                try:
                    with lifecycle_execution(runtime.lifecycle):
                        with (
                            bind_a2a_job_runtime_context(
                                manager,
                                owner,
                                runtime.cancel_event if runtime else None,
                            ),
                            bind_sandbox_mode(resolved_sandbox_mode),
                        ):
                            ctx = copy_context()
                        rec = store.get(task_id)
                        stored_input = (
                            rec.input_message
                            if rec is not None and isinstance(rec.input_message, dict)
                            else {}
                        )
                        # The store query is synchronous (SQLite /
                        # in-memory scan); keep it off the event loop
                        # so other requests are not blocked behind it.
                        thread_attachments: list[dict[str, Any]] = []
                        history = await asyncio.to_thread(
                            _context_history,
                            str(stored_input.get("contextId") or ""),
                            exclude_task_id=task_id,
                            attachments_out=thread_attachments,
                        )
                        if rec is not None and rec.history:
                            # A resumed task: its first input and the
                            # exchanges before the answer being run now
                            # (the last entry, passed as user_text).
                            first = _replay_text(
                                stored_input,
                                fallback_id=f"{task_id}:input",
                                role=ROLE_USER,
                            )
                            if first:
                                history.append({"role": "user", "content": first})
                            earlier = TaskRecord(id=task_id, history=rec.history[:-1])
                            history.extend(_task_exchanges(earlier))
                        # Files attached on this thread (earlier turns
                        # and this one) are copied into this turn's
                        # isolated tool workspace by the engine.
                        thread_attachments.extend(
                            _stored_attachment_metadata(stored_input)
                        )
                        staged = (
                            await asyncio.to_thread(
                                _agui_workspace_files,
                                thread_attachments,
                                _agui_upload_base(os.getcwd(), store),
                            )
                            if thread_attachments
                            else []
                        )
                        run_kwargs: dict[str, Any] = {
                            "user_text": user_text,
                            "task_id": task_id,
                            "history": history,
                        }
                        if attachments:
                            run_kwargs["attachments"] = attachments
                        if staged:
                            run_kwargs["workspace_files"] = staged

                        conversation = str(stored_input.get("contextId") or "")

                        def _run(**kwargs: Any) -> Any:
                            from ..runtime.identity_context import current_run_scope

                            with (
                                conversation_commands.use(
                                    conversation or f"task:{task_id}"
                                ) as commands,
                                bind_notice_sink(commands),
                            ):
                                scope = current_run_scope()
                                if scope is None or scope.tool_call is None:
                                    return run_once(**kwargs)
                                name, args = scope.tool_call
                                result, error = run_direct_tool(
                                    task_id=task_id, name=name, args=args
                                )
                                if result is None:
                                    return {}, error
                                scope.tool_result = result
                                return finished_message(result["status"]), None

                        if scenario is not None:
                            assistant_msg, err = await _scripted_output(scenario)
                        elif input_requests:
                            slot = InputRequestSlot()

                            def _run_collecting(**kwargs: Any) -> Any:
                                with collect_input_request(slot):
                                    return _run(**kwargs)

                            assistant_msg, err = await asyncio.to_thread(
                                ctx.run, _run_collecting, **run_kwargs
                            )
                        else:
                            assistant_msg, err = await asyncio.to_thread(
                                ctx.run, _run, **run_kwargs
                            )
                    if err is None:
                        child_jobs, jobs_truncated = await _wait_for_owned_jobs(
                            task_id, runtime
                        )
                        if child_jobs and isinstance(assistant_msg, dict):
                            assistant_msg = dict(assistant_msg)
                            assistant_msg["background_jobs"] = child_jobs
                            if jobs_truncated:
                                assistant_msg["background_jobs_truncated"] = True
                except asyncio.CancelledError:
                    manager.pause_owner(owner)
                    manager.cancel_all(owner=owner, reason="parent A2A task cancelled")
                    _lifecycle_transition(runtime, "cancel")
                    store.transition(
                        task_id,
                        (
                            TaskStatus.IN_PROGRESS.value,
                            TaskStatus.CANCEL_REQUESTED.value,
                        ),
                        TaskStatus.CANCELLED.value,
                    )
                    raise
                except Exception as exc:
                    manager.pause_owner(owner)
                    manager.cancel_all(owner=owner, reason="parent A2A task failed")
                    _lifecycle_transition(runtime, "fail")
                    store.transition(
                        task_id,
                        TaskStatus.IN_PROGRESS.value,
                        TaskStatus.FAILED.value,
                        error={"code": "INTERNAL", "message": str(exc)},
                    )
                    return
                if err:
                    manager.pause_owner(owner)
                    manager.cancel_all(owner=owner, reason="parent A2A task failed")
                    _lifecycle_transition(runtime, "fail")
                    store.transition(
                        task_id,
                        TaskStatus.IN_PROGRESS.value,
                        TaskStatus.FAILED.value,
                        error=err,
                    )
                    return
                _lifecycle_transition(runtime, "complete")
                if isinstance(assistant_msg, dict) and assistant_msg.get(
                    "input_required"
                ):
                    # The turn asked the requester a question: the task
                    # waits (input-required) with the question as its
                    # status message; no turn stays open meanwhile.
                    current = store.get(task_id)
                    question = str(assistant_msg.get("content") or "")
                    entry = {
                        "messageId": str(uuid4()),
                        "contextId": str(stored_input.get("contextId") or "") or None,
                        "taskId": task_id,
                        "role": ROLE_AGENT,
                        "parts": [{"text": question}] if question else [],
                        REPLAY_KEY: str(assistant_msg.get("replay") or question),
                    }
                    if entry["contextId"] is None:
                        del entry["contextId"]
                    store.transition(
                        task_id,
                        TaskStatus.IN_PROGRESS.value,
                        TaskStatus.INPUT_REQUIRED.value,
                        history=list(current.history if current else []) + [entry],
                    )
                    log_event("a2a.task.input_required", task_id=task_id)
                    return
                store.transition(
                    task_id,
                    TaskStatus.IN_PROGRESS.value,
                    TaskStatus.SUCCEEDED.value,
                    output_message=assistant_msg,
                )
        finally:
            reset_contextvar_locale(locale_token)
            reset_event_context(event_token)

    def _discard_task_workspace(task_id: str) -> None:
        # Best effort: a parked workspace left behind is removed with
        # the sandbox manager at shutdown or by the next start's sweep.
        try:
            from ..runtime.mxc_backend import current_session_manager

            manager = current_session_manager()
            if manager is not None:
                manager.close_scope(_trusted_a2a_task_scope(task_id, os.getcwd()))
        except Exception:
            pass

    def _create_task(req: SendMessageRequest, request: Request) -> str:
        task_id = str(uuid4())
        if not req.message.messageId:
            req.message.messageId = str(uuid4())
        req.message.taskId = task_id
        store.create(TaskRecord(id=task_id, input_message=req.message.model_dump()))
        log_event(
            "a2a.task.created",
            task_id=task_id,
            locale=request.headers.get("accept-language", ""),
        )
        return task_id

    @app.post(
        "/message:send",
        response_model=SendMessageResponse,
        response_model_exclude_none=True,
        response_class=A2AJSONResponse,
        dependencies=a2a_operation,
    )
    async def message_send(
        req: SendMessageRequest,
        request: Request,
        _auth: Any = Depends(require_bearer_auth),
    ) -> SendMessageResponse:
        target = _continuation_target(req)
        _validate_part_media_types(req)
        if not req.message.contextId:
            # The A2A contract leaves context creation to the server
            # when the client starts a conversation without naming one;
            # assigning it here lets the client continue this context
            # with later messages.
            req.message.contextId = str(uuid4())
        scenario = _scenario_for(req)
        if scenario is not None and scenario.message_only and target is None:
            # A direct Message answer creates no task (A2A §3.1.1).
            return SendMessageResponse(message=_scripted_message(req, scenario))
        user_text = req.message.text_content()
        if target is not None:
            task_id = _resume_task(req, target)
        else:
            task_id = _create_task(req, request)

        runtime = TaskRuntime(
            cancel_event=asyncio.Event(),
            locale=(
                request.headers.get("accept-language", "").split(",")[0]
                or detect_lang()
            ),
        )
        store.register_runtime(task_id, runtime)

        # Execute synchronously unless returnImmediately is set. A
        # blocking send returns at completion or when the task stops
        # to ask for input (A2A §3.2.2).
        if req.return_immediately():
            runtime.asyncio_task = asyncio.create_task(
                _execute_task(
                    task_id, user_text, scenario=scenario, input_requests=True
                )
            )
            return SendMessageResponse(
                task=task_to_model(
                    store.get(task_id), history_length=req.history_length()
                )
            )  # type: ignore[arg-type]

        await _execute_task(task_id, user_text, scenario=scenario, input_requests=True)
        r = store.get(task_id)
        if not r:
            raise A2AHttpError(status_code=500, code="INTERNAL", message="Task missing")
        return SendMessageResponse(
            task=task_to_model(r, history_length=req.history_length())
        )

    @app.post("/message:stream", dependencies=a2a_operation)
    async def message_stream(
        req: SendMessageRequest,
        request: Request,
        _auth: dict[str, str] = Depends(require_bearer_auth),
    ):
        # SSE stream of StreamResponse objects (task / statusUpdate /
        # artifactUpdate).
        target = _continuation_target(req)
        _validate_part_media_types(req)
        if not req.message.contextId:
            req.message.contextId = str(uuid4())
        scenario = _scenario_for(req)
        if scenario is not None and scenario.message_only and target is None:
            message = _scripted_message(req, scenario)

            async def message_only() -> AsyncIterator[bytes]:
                # A stream answered by a single Message, then closed.
                payload = {"message": message.model_dump(exclude_none=True)}
                yield (
                    "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
                ).encode("utf-8")

            return StreamingResponse(message_only(), media_type="text/event-stream")
        user_text = req.message.text_content()
        if target is not None:
            task_id = _resume_task(req, target)
        else:
            task_id = _create_task(req, request)
        rec = store.get(task_id)
        runtime = TaskRuntime(
            cancel_event=asyncio.Event(),
            locale=(
                request.headers.get("accept-language", "").split(",")[0]
                or detect_lang()
            ),
        )
        store.register_runtime(task_id, runtime)
        runtime.asyncio_task = asyncio.create_task(
            _execute_task(task_id, user_text, scenario=scenario, input_requests=True)
        )

        async def gen() -> AsyncIterator[bytes]:
            def _emit(obj: dict[str, Any]) -> bytes:
                return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode(
                    "utf-8"
                )

            try:
                manager = get_observability_backend().attach_remote_context(_auth)
            except Exception:
                manager = nullcontext()

            with manager:
                initial = task_to_model(rec, history_length=req.history_length())
                yield _emit({"task": initial.model_dump(exclude_none=True)})
                yield _emit(
                    {
                        "statusUpdate": {
                            "taskId": task_id,
                            "contextId": initial.contextId or "",
                            "status": initial.status.model_dump(exclude_none=True),
                        }
                    }
                )

                await runtime.asyncio_task
                r = store.get(task_id)
                if not r:
                    yield _emit(
                        {
                            "statusUpdate": {
                                "taskId": task_id,
                                "contextId": initial.contextId or "",
                                "status": {
                                    "state": "TASK_STATE_FAILED",
                                    "timestamp": rec.updated_at,
                                },
                            }
                        }
                    )
                    return

                final = task_to_model(r, history_length=req.history_length())
                # Deliver the result as artifact updates BEFORE the
                # terminal status update: a standard client may stop
                # processing once it sees the terminal state and the
                # stream closes there, so the answer must not wait for
                # a Task snapshot sent after it.
                if scenario is not None and scenario.chunks and final.artifacts:
                    # TCK chunked-artifact scenario: the one artifact
                    # arrives in parts, appended, the last one marked.
                    artifact_id = final.artifacts[0].artifactId
                    for index, chunk in enumerate(scenario.chunks):
                        yield _emit(
                            {
                                "artifactUpdate": {
                                    "taskId": task_id,
                                    "contextId": final.contextId or "",
                                    "artifact": {
                                        "artifactId": artifact_id,
                                        "parts": [dict(part) for part in chunk],
                                    },
                                    "append": index > 0,
                                    "lastChunk": index == len(scenario.chunks) - 1,
                                }
                            }
                        )
                    artifacts_to_send: list[Any] = []
                else:
                    artifacts_to_send = list(final.artifacts)
                for artifact in artifacts_to_send:
                    yield _emit(
                        {
                            "artifactUpdate": {
                                "taskId": task_id,
                                "contextId": final.contextId or "",
                                "artifact": artifact.model_dump(exclude_none=True),
                                "lastChunk": True,
                            }
                        }
                    )
                yield _emit(
                    {
                        "statusUpdate": {
                            "taskId": task_id,
                            "contextId": final.contextId or "",
                            "status": final.status.model_dump(exclude_none=True),
                        }
                    }
                )

        return StreamingResponse(gen(), media_type="text/event-stream")

    # NOTE: the ":subscribe" route must be registered before the generic
    # /tasks/{task_id} route, or Starlette matches the suffix as part of
    # the task ID and subscription requests 404 instead of streaming.
    @app.get("/tasks/{task_id}:subscribe", dependencies=a2a_operation)
    @app.post("/tasks/{task_id}:subscribe", dependencies=a2a_operation)
    async def subscribe_task(
        task_id: str,
        _auth: Any = Depends(require_bearer_auth),
    ):
        # SSE: StreamResponse task events, polled until terminal.
        # (The standard binding is POST; GET stays as an alias.)
        current = store.get(task_id)
        if not current:
            raise A2AHttpError(
                status_code=404,
                code="NOT_FOUND",
                reason=TASK_NOT_FOUND,
                message="Task not found",
            )
        if current.status in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            # A2A 1.0 §3.1.6: subscribing to a task in a terminal state
            # is an UnsupportedOperationError; GetTask returns it.
            raise A2AHttpError(
                status_code=400,
                code="FAILED_PRECONDITION",
                reason=UNSUPPORTED_OPERATION,
                message="Task is already in a terminal state; use GetTask",
                details={"state": task_to_model(current).status.state},
            )

        async def gen() -> AsyncIterator[bytes]:
            def _emit(obj: dict[str, Any]) -> bytes:
                return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode(
                    "utf-8"
                )

            terminal = {"SUCCEEDED", "FAILED", "CANCELLED"}
            first = True
            last_status: dict[str, Any] | None = None
            sent_artifact_ids: set[str] = set()
            while True:
                rec = store.get(task_id)
                if not rec:
                    return

                model = task_to_model(rec)
                if first:
                    # The subscription contract opens with one Task
                    # snapshot; everything after it is delivered as
                    # status/artifact updates, not more snapshots.
                    yield _emit({"task": model.model_dump(exclude_none=True)})
                    first = False
                    last_status = model.status.model_dump(exclude_none=True)
                    sent_artifact_ids = {a.artifactId for a in model.artifacts}
                    if rec.status in terminal:
                        return
                    await asyncio.sleep(0.25)
                    continue

                status_dump = model.status.model_dump(exclude_none=True)
                new_artifacts = [
                    a for a in model.artifacts if a.artifactId not in sent_artifact_ids
                ]
                # Deliver new artifacts BEFORE the status update, as
                # /message:stream does: a standard client may stop
                # processing at the terminal status, so the result
                # must not wait for an event sent after it.
                for artifact in new_artifacts:
                    sent_artifact_ids.add(artifact.artifactId)
                    yield _emit(
                        {
                            "artifactUpdate": {
                                "taskId": task_id,
                                "contextId": model.contextId or "",
                                "artifact": artifact.model_dump(exclude_none=True),
                                "lastChunk": True,
                            }
                        }
                    )
                asked = (
                    rec.status == TaskStatus.INPUT_REQUIRED.value
                    and (last_status or {}).get("state") != "TASK_STATE_INPUT_REQUIRED"
                )
                if rec.status in terminal or asked:
                    # The stream ends at a terminal state, and when the
                    # task it followed stops to ask for input (as
                    # /message:stream does). A subscription opened on a
                    # task already waiting stays open until it changes.
                    yield _emit(
                        {
                            "statusUpdate": {
                                "taskId": task_id,
                                "contextId": model.contextId or "",
                                "status": status_dump,
                            }
                        }
                    )
                    return
                if status_dump != last_status:
                    last_status = status_dump
                    yield _emit(
                        {
                            "statusUpdate": {
                                "taskId": task_id,
                                "contextId": model.contextId or "",
                                "status": status_dump,
                            }
                        }
                    )
                await asyncio.sleep(0.25)

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get(
        "/tasks/{task_id}", dependencies=a2a_operation, response_class=A2AJSONResponse
    )
    async def get_task(
        task_id: str,
        historyLength: Optional[int] = None,
        _auth: Any = Depends(require_bearer_auth),
    ):
        rec = store.get(task_id)
        if not rec:
            raise A2AHttpError(
                status_code=404,
                code="NOT_FOUND",
                reason=TASK_NOT_FOUND,
                message="Task not found",
            )
        return task_to_model(rec, history_length=historyLength).model_dump(
            exclude_none=True
        )

    @app.get("/tasks/{task_id}/checkpoint")
    async def get_checkpoint(task_id: str, _auth: Any = Depends(require_bearer_auth)):
        if not store.get(task_id):
            raise A2AHttpError(
                status_code=404,
                code="NOT_FOUND",
                reason=TASK_NOT_FOUND,
                message="Task not found",
            )
        return {"task_id": task_id, "checkpoint": store.load_checkpoint(task_id)}

    @app.get("/tasks/{task_id}/artifacts/cleanup/report")
    async def artifact_cleanup_report(
        task_id: str, _auth: Any = Depends(require_bearer_auth)
    ):
        if not store.get(task_id):
            raise A2AHttpError(
                status_code=404,
                code="NOT_FOUND",
                reason=TASK_NOT_FOUND,
                message="Task not found",
            )
        from ..runtime.artifact_manager import ArtifactManager
        from ..runtime.session_store import SessionStore

        session_store = SessionStore.from_environment()
        if session_store is None:
            raise A2AHttpError(
                status_code=409,
                code="SESSION_STORE_DISABLED",
                message="Session store is not enabled",
            )
        try:
            session_ids = session_store.find_sessions_by_task_id(task_id)
            if len(session_ids) != 1:
                raise A2AHttpError(
                    status_code=409,
                    code="TASK_SESSION_UNRESOLVED",
                    message="Task does not map to exactly one session",
                )
            manager = ArtifactManager(os.getcwd(), store=session_store)
            try:
                records = session_store.list_tool_results(session_ids[0], limit=10_000)
                referenced = {
                    str(item.get("artifact_ref") or "").removeprefix("artifact://")
                    for item in records
                    if item.get("artifact_ref")
                }
                return manager.cleanup_report(
                    referenced_ids={item for item in referenced if item},
                    session_id=session_ids[0],
                )
            finally:
                manager.close()
        finally:
            session_store.close()

    @app.post("/tasks/{task_id}/artifacts/cleanup")
    async def artifact_cleanup(
        task_id: str,
        body: dict[str, Any],
        _auth: Any = Depends(require_bearer_auth),
    ):
        if not store.get(task_id):
            raise A2AHttpError(
                status_code=404,
                code="NOT_FOUND",
                reason=TASK_NOT_FOUND,
                message="Task not found",
            )
        if bool(body.get("execute")) and body.get("confirm") != "DELETE":
            raise A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                message="Set confirm to DELETE to execute cleanup",
            )
        from ..runtime.artifact_manager import ArtifactManager
        from ..runtime.session_store import SessionStore

        session_store = SessionStore.from_environment()
        if session_store is None:
            raise A2AHttpError(
                status_code=409,
                code="SESSION_STORE_DISABLED",
                message="Session store is not enabled",
            )
        try:
            session_ids = session_store.find_sessions_by_task_id(task_id)
            if len(session_ids) != 1:
                raise A2AHttpError(
                    status_code=409,
                    code="TASK_SESSION_UNRESOLVED",
                    message="Task does not map to exactly one session",
                )
            manager = ArtifactManager(os.getcwd(), store=session_store)
            try:
                records = session_store.list_tool_results(session_ids[0], limit=10_000)
                referenced = {
                    str(item.get("artifact_ref") or "").removeprefix("artifact://")
                    for item in records
                    if item.get("artifact_ref")
                }
                return manager.cleanup(
                    referenced_ids={item for item in referenced if item},
                    session_id=session_ids[0],
                    execute=bool(body.get("execute")),
                )
            finally:
                manager.close()
        finally:
            session_store.close()

    @app.post("/tasks/{task_id}/checkpoint")
    async def save_checkpoint(
        task_id: str, body: dict[str, Any], _auth: Any = Depends(require_bearer_auth)
    ):
        if not store.get(task_id):
            raise A2AHttpError(
                status_code=404,
                code="NOT_FOUND",
                reason=TASK_NOT_FOUND,
                message="Task not found",
            )
        checkpoint = body.get("checkpoint") if isinstance(body, dict) else None
        if not isinstance(checkpoint, dict):
            raise A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                message="checkpoint must be an object",
            )
        saved = store.save_checkpoint(task_id, checkpoint)
        return {"task_id": task_id, "checkpoint": saved.checkpoint if saved else None}

    @app.get(
        "/tasks",
        response_model=ListTasksResponse,
        response_model_exclude_none=True,
        response_class=A2AJSONResponse,
        dependencies=a2a_operation,
    )
    async def list_tasks(
        pageSize: int = 0,
        pageToken: str = "",
        limit: int = 0,
        offset: int = 0,
        contextId: str = "",
        status: str = "",
        statusTimestampAfter: str = "",
        historyLength: Optional[int] = None,
        includeArtifacts: bool = False,
        _auth: Any = Depends(require_bearer_auth),
    ) -> ListTasksResponse:
        # Standard paging is pageSize/pageToken; limit/offset are
        # still accepted for older UAG clients.
        effective_limit = pageSize or limit or 50
        effective_limit = max(1, min(int(effective_limit), 500))
        effective_offset = max(int(offset), 0)
        page_cursor = ""
        if pageToken:
            if pageToken.isdigit():
                # Page tokens minted before cursors were plain
                # numeric offsets; a client finishing a traversal
                # that started before an upgrade can still present
                # one. Honor it as the offset it was. Tokens minted
                # now are opaque cursors (see task_store).
                effective_offset = int(pageToken)
            else:
                page_cursor = pageToken
        if status and not is_known_task_state(status):
            raise A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                message="status is not a valid TaskState",
            )
        status_after: datetime | None = None
        if statusTimestampAfter:
            status_after = _parse_status_timestamp(statusTimestampAfter)
            if status_after is None:
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="statusTimestampAfter is not a valid timestamp",
                )
        # The standard contextId/status/statusTimestampAfter filters
        # apply to the whole collection before paging: the page,
        # totalSize and nextPageToken all describe the filtered
        # result, not the full store. The store applies the filters,
        # the status-timestamp ordering (most recently updated
        # first) and the count itself, working from the lightweight
        # listing fields only, and hands back just the requested
        # page's records — so a listing never loads or converts
        # every stored task's payloads. The status filter is passed
        # as the internal statuses whose standard state the response
        # carries, so it cannot drift from what clients see.
        # TASK_STATE_UNSPECIFIED filters nothing out, and the
        # statusTimestampAfter filter counts tasks whose status
        # timestamp is at or after the given instant.
        status_filter = status if status != "TASK_STATE_UNSPECIFIED" else ""
        try:
            page_records, total, next_cursor = store.list_page(
                limit=effective_limit,
                offset=effective_offset,
                context_id=contextId,
                internal_statuses=(
                    internal_statuses_for_task_state(status_filter)
                    if status_filter
                    else None
                ),
                status_after=status_after,
                cursor=page_cursor,
            )
        except ValueError:
            raise A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                message="pageToken is not valid",
            )
        # The history limit only trims each task's history.
        # includeArtifacts defaults to false in the standard
        # ListTasks contract, so status-only polling does not
        # download every task's output artifacts.
        items = [
            task_to_model(
                t,
                history_length=historyLength,
                include_artifacts=includeArtifacts,
            )
            for t in page_records
        ]
        # nextPageToken is the store's cursor for the page's last
        # task — its status timestamp plus its immutable creation
        # timestamp and id as the tie-breaker — not a numeric
        # offset, so a task updated or created between page
        # requests cannot duplicate or displace the tasks the
        # remaining pages have yet to return.
        return ListTasksResponse(
            tasks=items,
            nextPageToken=next_cursor,
            pageSize=effective_limit,
            totalSize=total,
        )

    def _push_notifications_not_supported() -> None:
        raise A2AHttpError(
            status_code=400,
            code="INVALID_ARGUMENT",
            reason=PUSH_NOTIFICATION_NOT_SUPPORTED,
            message="Push notifications are not supported by this agent",
        )

    # A2A 1.0 push notification config operations. The Agent Card
    # declares capabilities.pushNotifications = false, so each answers
    # PushNotificationNotSupportedError rather than an unknown route.
    @app.post("/tasks/{task_id}/pushNotificationConfigs", dependencies=a2a_operation)
    @app.get("/tasks/{task_id}/pushNotificationConfigs", dependencies=a2a_operation)
    async def task_push_notification_configs(
        task_id: str,
        _auth: Any = Depends(require_bearer_auth),
    ) -> None:
        _push_notifications_not_supported()

    @app.get(
        "/tasks/{task_id}/pushNotificationConfigs/{config_id}",
        dependencies=a2a_operation,
    )
    @app.delete(
        "/tasks/{task_id}/pushNotificationConfigs/{config_id}",
        dependencies=a2a_operation,
    )
    async def task_push_notification_config(
        task_id: str,
        config_id: str,
        _auth: Any = Depends(require_bearer_auth),
    ) -> None:
        _push_notifications_not_supported()

    @app.post(
        "/tasks/{task_id}:cancel",
        dependencies=a2a_operation,
        response_class=A2AJSONResponse,
    )
    async def cancel_task(
        task_id: str,
        _auth: Any = Depends(require_bearer_auth),
    ):
        rec = store.get(task_id)
        if not rec:
            raise A2AHttpError(
                status_code=404,
                code="NOT_FOUND",
                reason=TASK_NOT_FOUND,
                message="Task not found",
            )
        if rec.status in (
            TaskStatus.SUCCEEDED.value,
            TaskStatus.FAILED.value,
            TaskStatus.CANCELLED.value,
        ):
            # A2A 1.0: a task in a terminal state cannot be canceled.
            raise A2AHttpError(
                status_code=400,
                code="FAILED_PRECONDITION",
                reason=TASK_NOT_CANCELABLE,
                message="Task is already in a terminal state",
                details={"state": task_to_model(rec).status.state},
            )

        runtime = store.runtime(task_id)
        # A task waiting for input runs no turn: it is cancelled
        # directly, and the workspace parked for its next turn goes.
        # (If its answer just resumed it, the transition below cancels
        # the running turn instead.)
        if (
            store.transition(
                task_id,
                TaskStatus.INPUT_REQUIRED.value,
                TaskStatus.CANCELLED.value,
            )
            is not None
        ):
            await asyncio.to_thread(_discard_task_workspace, task_id)
        requested = store.transition(
            task_id,
            TaskStatus.IN_PROGRESS.value,
            TaskStatus.CANCEL_REQUESTED.value,
        )
        if requested is not None:
            if job_manager is not None:
                owner = _task_job_owner(task_id)
                job_manager.pause_owner(owner)
                job_manager.cancel_all(
                    owner=owner,
                    reason="parent A2A task cancelled",
                )
            if runtime:
                _lifecycle_transition(runtime, "cancel")
                if runtime.cancel_event:
                    runtime.cancel_event.set()
                if runtime.asyncio_task and not runtime.asyncio_task.done():
                    runtime.asyncio_task.cancel()
            store.transition(
                task_id,
                TaskStatus.CANCEL_REQUESTED.value,
                TaskStatus.CANCELLED.value,
            )
        rec2 = store.get(task_id)
        return task_to_model(rec2).model_dump(exclude_none=True)  # type: ignore[arg-type]

    # ------------------------------------------------------------------
    # AG-UI prototype (gated by UAGENT_A2A_AGUI_ENABLED)
    #
    # An AG-UI run wraps one A2A task: threadId is the A2A contextId,
    # so conversation continuation works unchanged.  The run's events
    # stream over SSE from the run's buffer; a client that disconnects
    # replays and follows live through GET /agui/runs/{id}/events.
    # Interrupts use UAG's native human_ask wait form: a CUSTOM event
    # goes out, the turn keeps waiting, and the answer returns through
    # POST /agui/runs/{id}/answer.  With the gate off none of these
    # routes exist and A2A behavior is untouched.
    # ------------------------------------------------------------------
    if _bool_env("UAGENT_A2A_AGUI_ENABLED", False):

        async def _agui_sse(run: AguiRun, from_seq: int) -> AsyncIterator[bytes]:
            next_seq = max(0, from_seq)
            while True:
                events = await asyncio.to_thread(run.buffer.wait_events, next_seq, 15.0)
                if not events:
                    if run.buffer.finished:
                        return
                    yield b": keep-alive\n\n"
                    continue
                for event in events:
                    seq = int(event["metadata"]["seq"])
                    next_seq = seq + 1
                    yield (
                        f"id: {seq}\ndata: "
                        + json.dumps(event, ensure_ascii=False)
                        + "\n\n"
                    ).encode("utf-8")
                    if event.get("type") in ("RUN_FINISHED", "RUN_ERROR"):
                        return

        def _agui_store_attachment_delivery(task_id: str, scope: Any) -> None:
            # Keep how each attachment reached the model with the turn's
            # stored attachment metadata, so the session history shows it.
            report = getattr(scope, "attachment_delivery", None)
            if not report:
                return
            try:
                rec = store.get(task_id)
                if rec is None:
                    return
                # A copy: the in-memory store hands out its own record.
                updated = copy.deepcopy(rec.input_message)
                meta = _stored_attachment_metadata(updated)
                if not meta:
                    return
                for item in report:
                    index = item.get("index")
                    if isinstance(index, int) and 0 <= index < len(meta):
                        meta[index]["delivery"] = str(item.get("delivery") or "")
                store.update(task_id, input_message=updated)
            except Exception as exc:
                log_event(
                    "a2a.agui.attachment_delivery_not_stored",
                    error=type(exc).__name__,
                )

        async def _agui_execute(
            task_id: str,
            user_text: str,
            run: AguiRun,
            attachments: list[Any] | None = None,
        ) -> None:
            from ..hooks_engine import bind_hook_event_observer
            from ..llm_flow_helpers import bind_tool_event_sink
            from ..runtime.display_channel import DisplayChannel, bind_stream_relay
            from ..runtime.token_ledger import TokenLedger
            from ..runtime.usage_report import UsageReport, bind_usage_report
            from ..runtime.identity_context import (
                bind_external_interrupt,
                bind_external_tool_executor,
                bind_hook_consultant,
                bind_message_boundary,
                bind_run_scope,
                bind_tool_hook_responder,
            )

            channel = DisplayChannel()
            pump_stop = threading.Event()
            run.emit_run_started()
            pump = threading.Thread(
                target=_agui_pump_channel,
                args=(channel, run, pump_stop),
                name=f"agui-pump-{run.run_id[:8]}",
                daemon=True,
            )
            pump.start()
            watcher = HumanAskWatcher(run)
            watcher.start()
            commands_scope = conversation_commands.use(run.thread_id)
            commands = commands_scope.__enter__()
            commands.attach(run.on_background_command)
            try:
                # The bindings are set in this coroutine's own context
                # so the copy_context() inside _execute_task captures
                # them for the worker thread that runs the turn.  The
                # hook responder is bound unconditionally: it returns
                # immediately for runs that declared no hooks.
                with (
                    bind_stream_relay(channel),
                    bind_tool_event_sink(run.on_tool_event),
                    bind_external_interrupt(run),
                    bind_tool_hook_responder(run.run_pre_tool_hook),
                    bind_external_tool_executor(run.run_external_tool),
                    bind_hook_consultant(run.run_consult_hook),
                    bind_hook_event_observer(run.on_hook_event),
                    bind_message_boundary(run.close_open_message),
                    bind_run_scope(run.run_scope),
                    bind_usage_report(
                        UsageReport(run.on_token_usage, ledger=TokenLedger())
                    ),
                ):
                    await _execute_task(task_id, user_text, attachments)
            except asyncio.CancelledError:
                # cancel_task already transitioned the record; the
                # terminal event below reports the cancelled outcome.
                pass
            finally:
                # The turn's worker thread outlives a cancellation of
                # this coroutine (asyncio.to_thread): wake any hook
                # wait it is parked in so it unwinds promptly instead
                # of sitting out the hook timeout.  On a normal end
                # there is no pending hook, so this is a no-op.
                run.cancel_pending_hooks()
                _agui_store_attachment_delivery(task_id, run.run_scope)
                watcher.stop()
                pump_stop.set()
                pump.join(timeout=2.0)
                # From here on the end of a command waits for the thread's
                # next run: nothing may follow the terminal event.
                run.running_commands = commands.detach(run.on_background_command)
                commands_scope.__exit__(None, None, None)
                rec = store.get(task_id)
                if rec is not None and rec.status == TaskStatus.SUCCEEDED.value:
                    result_text = ""
                    agent_msg = message_from_stored(
                        rec.output_message,
                        fallback_id=f"{task_id}:output",
                        default_role="ROLE_AGENT",
                    )
                    if agent_msg is not None:
                        result_text = agent_msg.text_content()
                    outcome = "success"
                    scope = run.run_scope
                    if scope is not None and scope.tool_call is not None:
                        # No assistant spoke: the result is toolResult.
                        result_text = ""
                    # Answers that never streamed (e.g. streaming
                    # disabled) still surface as a text message.
                    run.emit_answer_if_not_streamed(result_text)
                    if scope is not None and scope.stop_reason == "max_tool_rounds":
                        # The final turn stopped at the tool-round
                        # limit: the harder fact, reported first —
                        # the answer was cut short by the limit the
                        # client itself asked for.  (A structured
                        # match can still ride along as
                        # structuredOutput.)
                        outcome = "max_tool_rounds"
                    elif scope is not None and scope.structured_output_invalid:
                        # The run worked and its final turn ended on
                        # its own, but the answer never matched the
                        # declared output schema (one repair turn
                        # included): its own outcome, so the client
                        # can tell the structured result is missing
                        # even though the text arrived.
                        outcome = "structured_output_invalid"
                    run.emit_run_finished(outcome=outcome, result=result_text)
                elif rec is not None and rec.status == TaskStatus.CANCELLED.value:
                    run.emit_run_finished(outcome="cancelled")
                elif rec is not None and rec.status == TaskStatus.FAILED.value:
                    err = rec.error or {}
                    run.emit_run_error(
                        code=str(err.get("code") or "INTERNAL"),
                        message=str(err.get("message") or "task failed"),
                    )
                else:
                    run.emit_run_error(
                        code="INTERNAL",
                        message="task ended without a terminal record",
                    )

        def _agui_parse_hooks(
            payload: dict[str, Any],
        ) -> tuple[list[re.Pattern[str] | None] | None, frozenset[str]]:
            """Validate the run's optional hook declarations.

            Each entry names a ``point``.  ``PreToolUse`` entries may
            carry a ``matcher``: a regular expression searched
            against the tool name (an omitted matcher matches every
            tool).  ``SessionStart`` and ``UserPromptSubmit`` are
            context points — the client answers with context to
            inject.  ``Stop`` is the turn-end consultation: the
            client answers whether the run should continue, and why.
            Neither takes a matcher.  Returns the PreToolUse
            matchers (None when no PreToolUse hook was declared) and
            the set of declared non-PreToolUse points.  Malformed
            declarations reject the run (400) rather than being
            silently dropped: a client that declared a hook must not
            end up running without it.
            """
            raw = payload.get("hooks")
            if raw is None:
                return None, frozenset()
            if not isinstance(raw, list):
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="hooks must be a list",
                )
            matchers: list[re.Pattern[str] | None] = []
            points: set[str] = set()
            for entry in raw:
                if not isinstance(entry, dict):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="each hook must be an object",
                    )
                point = str(entry.get("point") or "")
                matcher = entry.get("matcher")
                if point in ("SessionStart", "UserPromptSubmit", "Stop"):
                    if matcher is not None:
                        raise A2AHttpError(
                            status_code=400,
                            code="INVALID_ARGUMENT",
                            message=(
                                "hook matcher is only supported " "for PreToolUse"
                            ),
                        )
                    points.add(point)
                    continue
                if point != "PreToolUse":
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=f"unsupported hook point: {point or '(missing)'}",
                    )
                if matcher is None:
                    matchers.append(None)
                    continue
                if not isinstance(matcher, str) or not matcher:
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="hook matcher must be a non-empty string",
                    )
                try:
                    matchers.append(re.compile(matcher))
                except re.error as exc:
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=f"invalid hook matcher: {exc}",
                    ) from exc
            return matchers or None, frozenset(points)

        _SYSTEM_PROMPT_APPEND_MAX_CHARS = 16384

        def _agui_schema_has_external_ref(node: Any) -> bool:
            # Only in-document fragment references ("#...") are
            # allowed in a client-supplied schema: an external $ref
            # could make the server process fetch that URL while the
            # schema is interpreted — a request path outside the tool
            # sandbox and its approvals.
            if isinstance(node, dict):
                for key, val in node.items():
                    if key in ("$ref", "$dynamicRef"):
                        if not (isinstance(val, str) and val.startswith("#")):
                            return True
                    elif _agui_schema_has_external_ref(val):
                        return True
            elif isinstance(node, list):
                return any(_agui_schema_has_external_ref(item) for item in node)
            return False

        # Plain names are capped so the wire name (the reserved
        # prefix plus the plain name) still fits the 64-character
        # function-name limit the providers enforce.
        _AGUI_TOOL_NAME_MAX_CHARS = 59
        _AGUI_TOOL_DESCRIPTION_MAX_CHARS = 4096
        _AGUI_MAX_TOOLS = 32

        def _agui_parse_tools(payload: dict[str, Any]) -> tuple[Any, ...]:
            """Validate the run's optional client-declared tools.

            Each entry is the Claude-shaped triple the SDK surface
            accepts: ``name``, ``description``, ``inputSchema``.
            The tools execute in the client's process; UAG only
            offers them to the model (under a reserved name prefix,
            so collisions with built-in tools are impossible) and
            routes the calls back.  Malformed declarations reject
            the run (400), the same contract as hook declarations.
            """
            from ..runtime.identity_context import (
                EXTERNAL_TOOL_PREFIX,
                ExternalTool,
            )

            raw = payload.get("tools")
            if raw is None:
                return ()
            if not isinstance(raw, list):
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="tools must be a list",
                )
            if len(raw) > _AGUI_MAX_TOOLS:
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message=f"at most {_AGUI_MAX_TOOLS} tools may be declared",
                )
            tools: list[ExternalTool] = []
            seen: set[str] = set()
            for entry in raw:
                if not isinstance(entry, dict):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="each tool must be an object",
                    )
                name = entry.get("name")
                if (
                    not isinstance(name, str)
                    or re.fullmatch(r"[A-Za-z0-9_-]+", name) is None
                    or len(name) > _AGUI_TOOL_NAME_MAX_CHARS
                    or name.startswith(EXTERNAL_TOOL_PREFIX)
                ):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=(
                            "tool name must be 1-"
                            f"{_AGUI_TOOL_NAME_MAX_CHARS} characters of "
                            "letters, digits, '_' or '-' and must not "
                            "start with the reserved prefix "
                            f"{EXTERNAL_TOOL_PREFIX!r}"
                        ),
                    )
                if name in seen:
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=f"duplicate tool name: {name}",
                    )
                seen.add(name)
                description = entry.get("description") or ""
                if (
                    not isinstance(description, str)
                    or len(description) > _AGUI_TOOL_DESCRIPTION_MAX_CHARS
                ):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="tool description must be a string of at most "
                        f"{_AGUI_TOOL_DESCRIPTION_MAX_CHARS} characters",
                    )
                schema = entry.get("inputSchema")
                if schema is None:
                    schema = {"type": "object", "properties": {}}
                if not isinstance(schema, dict):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="tool inputSchema must be an object",
                    )
                if _agui_schema_has_external_ref(schema):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=(
                            "tool inputSchema must not contain " "external references"
                        ),
                    )
                if (
                    len(json.dumps(schema, ensure_ascii=False))
                    > _SYSTEM_PROMPT_APPEND_MAX_CHARS
                ):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=(
                            "tool inputSchema exceeds "
                            f"{_SYSTEM_PROMPT_APPEND_MAX_CHARS} characters"
                        ),
                    )
                tools.append(
                    ExternalTool(name=name, description=description, parameters=schema)
                )
            return tuple(tools)

        _AGUI_MAX_AGENTS = 16
        _AGUI_AGENT_NAME_MAX_CHARS = 64
        _AGUI_AGENT_DESCRIPTION_MAX_CHARS = 1024
        _AGUI_AGENT_PROMPT_MAX_CHARS = 16384
        _AGUI_AGENT_MAX_TOOLS = 64

        def _agui_parse_agents(payload: dict[str, Any]) -> tuple[Any, ...]:
            """Validate the run's optional declared sub-agents.

            Each entry is Claude-shaped: ``name``, ``description``
            (when to use it), ``prompt`` (its system prompt), and the
            optional ``tools`` allowlist and ``model``.  The model
            calls a declared agent through the existing
            ``run_sub_agent`` tool, which resolves the name against
            the bound run scope after its built-in and file-loaded
            roles — so a declared name that collides with one of
            those roles is malformed here rather than shadowing it.
            The ``tools`` list only narrows the sub-agent tool set's
            safe read-only base; it never widens it.  Malformed
            declarations reject the run (400), the same contract as
            the other run declarations.
            """
            from ..runtime.identity_context import DeclaredSubAgent

            raw = payload.get("agents")
            if raw is None:
                return ()
            if not isinstance(raw, list):
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="agents must be a list",
                )
            if len(raw) > _AGUI_MAX_AGENTS:
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message=f"at most {_AGUI_MAX_AGENTS} agents may be declared",
                )
            reserved: set[str] | None = None
            agents: list[DeclaredSubAgent] = []
            seen: set[str] = set()
            for entry in raw:
                if not isinstance(entry, dict):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="each agent must be an object",
                    )
                name = entry.get("name")
                if (
                    not isinstance(name, str)
                    or re.fullmatch(r"[A-Za-z0-9_-]+", name) is None
                    or len(name) > _AGUI_AGENT_NAME_MAX_CHARS
                ):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=(
                            "agent name must be 1-"
                            f"{_AGUI_AGENT_NAME_MAX_CHARS} characters of "
                            "letters, digits, '_' or '-'"
                        ),
                    )
                if name in seen:
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=f"duplicate agent name: {name}",
                    )
                seen.add(name)
                if reserved is None:
                    from ..tools.sub_agent_tool import SubAgentRunner

                    reserved = set(SubAgentRunner().specs)
                if name in reserved:
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=(
                            f"agent name {name!r} collides with an "
                            "existing sub-agent role"
                        ),
                    )
                description = entry.get("description")
                if (
                    not isinstance(description, str)
                    or not description.strip()
                    or len(description) > _AGUI_AGENT_DESCRIPTION_MAX_CHARS
                ):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=(
                            "agent description must be a non-empty string "
                            f"of at most {_AGUI_AGENT_DESCRIPTION_MAX_CHARS} "
                            "characters"
                        ),
                    )
                prompt = entry.get("prompt")
                if (
                    not isinstance(prompt, str)
                    or not prompt.strip()
                    or len(prompt) > _AGUI_AGENT_PROMPT_MAX_CHARS
                ):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=(
                            "agent prompt must be a non-empty string of "
                            f"at most {_AGUI_AGENT_PROMPT_MAX_CHARS} characters"
                        ),
                    )
                raw_tools = entry.get("tools")
                agent_tools: tuple[str, ...] = ()
                if raw_tools is not None:
                    if (
                        not isinstance(raw_tools, list)
                        or len(raw_tools) > _AGUI_AGENT_MAX_TOOLS
                        or any(
                            not isinstance(item, str) or not item for item in raw_tools
                        )
                    ):
                        raise A2AHttpError(
                            status_code=400,
                            code="INVALID_ARGUMENT",
                            message=(
                                "agent tools must be a list of at most "
                                f"{_AGUI_AGENT_MAX_TOOLS} tool names"
                            ),
                        )
                    agent_tools = tuple(dict.fromkeys(raw_tools))
                agent_model = entry.get("model")
                if agent_model is not None:
                    if not isinstance(agent_model, str) or not agent_model.strip():
                        raise A2AHttpError(
                            status_code=400,
                            code="INVALID_ARGUMENT",
                            message="agent model must be a non-empty string",
                        )
                    agent_model = agent_model.strip()
                agents.append(
                    DeclaredSubAgent(
                        name=name,
                        description=description,
                        prompt=prompt,
                        tools=agent_tools,
                        model=agent_model or "",
                    )
                )
            return tuple(agents)

        def _agui_parse_run_options(
            payload: dict[str, Any],
            external_tools: tuple[Any, ...] = (),
            sub_agents: tuple[Any, ...] = (),
        ) -> Any:
            """Validate the run's optional per-run options.

            ``model`` overrides the deployment / model name for this
            run only (the provider stays the server's configured
            one), ``systemPromptAppend`` adds one system message to
            the run's initial prompt, ``maxTurns`` caps the
            turn's tool rounds, and ``outputFormat`` declares a JSON
            Schema the run's final answer must match (the validated
            value rides RUN_FINISHED as ``structuredOutput``), and
            ``permissionMode`` selects the run's permission posture
            (``"default"`` keeps the server's configured behavior;
            ``"plan"`` caps the run's tool calls at read-only).
            Modes beyond those two are not offered under names whose
            behavior would differ from what the name promises, so
            any other value is malformed here.  Declared sub-agents
            (``agents``, validated by ``_agui_parse_agents``) ride
            the scope as-is.
            Malformed values reject the run
            (400), the same contract as hook declarations: a client
            that asked for an option must not end up running without
            it.  Always returns a RunScope — empty when the payload
            carries no options — so the turn's usage and stop reason
            are recorded for every AG-UI run, not only for runs that
            happened to declare an option.
            """
            from ..runtime.identity_context import RunScope

            model = payload.get("model")
            if model is not None:
                if not isinstance(model, str) or not model.strip():
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="model must be a non-empty string",
                    )
                model = model.strip()
            append = payload.get("systemPromptAppend")
            if append is not None:
                if not isinstance(append, str):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="systemPromptAppend must be a string",
                    )
                if len(append) > _SYSTEM_PROMPT_APPEND_MAX_CHARS:
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=(
                            "systemPromptAppend exceeds "
                            f"{_SYSTEM_PROMPT_APPEND_MAX_CHARS} characters"
                        ),
                    )
                append = append or None
            max_turns = payload.get("maxTurns")
            if max_turns is not None:
                if (
                    isinstance(max_turns, bool)
                    or not isinstance(max_turns, int)
                    or max_turns < 1
                ):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="maxTurns must be a positive integer",
                    )
            output_format = payload.get("outputFormat")
            output_schema = None
            if output_format is not None:
                if not isinstance(output_format, dict):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="outputFormat must be an object",
                    )
                if output_format.get("type") != "json_schema":
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message='outputFormat.type must be "json_schema"',
                    )
                candidate = output_format.get("schema")
                if not isinstance(candidate, dict):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="outputFormat.schema must be an object",
                    )

                if _agui_schema_has_external_ref(candidate):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=(
                            "outputFormat.schema must not contain "
                            "external references"
                        ),
                    )
                if (
                    len(json.dumps(candidate, ensure_ascii=False))
                    > _SYSTEM_PROMPT_APPEND_MAX_CHARS
                ):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=(
                            "outputFormat.schema exceeds "
                            f"{_SYSTEM_PROMPT_APPEND_MAX_CHARS} characters"
                        ),
                    )
                try:
                    import jsonschema

                    jsonschema.validators.validator_for(candidate).check_schema(
                        candidate
                    )
                except ImportError:
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="outputFormat requires the jsonschema package",
                    ) from None
                except Exception:
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="outputFormat.schema is not a valid JSON Schema",
                    ) from None
                output_schema = candidate
            permission_mode = payload.get("permissionMode")
            if permission_mode is not None:
                if permission_mode not in ("default", "plan"):
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=('permissionMode must be "default" or "plan"'),
                    )
            return RunScope(
                model=model,
                system_prompt_append=append,
                max_tool_rounds=max_turns,
                output_schema=output_schema,
                external_tools=external_tools,
                sub_agents=sub_agents,
                permission_mode=permission_mode,
            )

        def _agui_parse_tool_call(payload: dict[str, Any]) -> Any:
            """Validate a direct tool call; returns its RunScope.

            Everything that shapes a conversation is rejected, so that
            no option is silently ignored.
            """
            from ..runtime.identity_context import RunScope

            def invalid(message: str) -> A2AHttpError:
                return A2AHttpError(
                    status_code=400, code="INVALID_ARGUMENT", message=message
                )

            extra = sorted(
                set(payload) - {"toolCall", "runId", "hooks", "permissionMode"}
            )
            if extra:
                raise invalid(f"{extra[0][:64]} cannot be combined with toolCall")
            call = payload["toolCall"]
            if not isinstance(call, dict) or set(call) - {"name", "args"}:
                raise invalid("toolCall must be an object with name and args")
            name = call.get("name")
            args = call.get("args", {})
            if not isinstance(name, str) or not name.strip():
                raise invalid("toolCall.name must be a non-empty string")
            if not isinstance(args, dict):
                raise invalid("toolCall.args must be an object")
            if name in CONVERSATION_ONLY_TOOLS:
                raise invalid(f"{name} only works inside a conversation")
            permission_mode = payload.get("permissionMode")
            if permission_mode not in (None, "default", "plan"):
                raise invalid('permissionMode must be "default" or "plan"')
            from .. import core as _core

            if not getattr(_core, "tools_enabled", True):
                raise A2AHttpError(
                    status_code=409,
                    code="FAILED_PRECONDITION",
                    message="Tools are disabled on this server.",
                )
            return RunScope(permission_mode=permission_mode, tool_call=(name, args))

        def _agui_start(
            rec: TaskRecord,
            run: AguiRun,
            request: Request,
            user_text: str,
            attachments: list[Any] | None = None,
        ) -> StreamingResponse:
            # Nothing here awaits: the caller's runId check still holds.
            store.create(rec)
            log_event("a2a.agui.run_created", task_id=rec.id, run_id=run.run_id)
            runtime = TaskRuntime(
                cancel_event=asyncio.Event(),
                locale=(
                    request.headers.get("accept-language", "").split(",")[0]
                    or detect_lang()
                ),
            )
            store.register_runtime(rec.id, runtime)
            _agui_register_run(run)
            runtime.asyncio_task = asyncio.create_task(
                _agui_execute(rec.id, user_text, run, attachments)
            )
            return StreamingResponse(_agui_sse(run, 0), media_type="text/event-stream")

        def _agui_start_tool_call(
            payload: dict[str, Any], request: Request
        ) -> StreamingResponse:
            run_scope = _agui_parse_tool_call(payload)
            hook_matchers, hook_points = _agui_parse_hooks(payload)
            if hook_points:
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="a direct tool call only takes PreToolUse hooks",
                )
            run_id = str(payload.get("runId") or "") or str(uuid4())
            existing_run = _agui_get_run(run_id)
            if existing_run is not None and not existing_run.buffer.finished:
                raise A2AHttpError(
                    status_code=409,
                    code="CONFLICT",
                    message="runId is already in use by an active run",
                )
            task_id = str(uuid4())
            text = f"Tool call: {run_scope.tool_call[0]}"
            # Without a contextId the task belongs to no session. The
            # arguments are not stored: they may hold secrets.
            rec = TaskRecord(
                id=task_id,
                input_message={
                    "role": "ROLE_USER",
                    "parts": [{"text": text}],
                    "messageId": str(uuid4()),
                    "taskId": task_id,
                },
            )
            run = AguiRun(
                run_id=run_id,
                # The key _execute_task uses for a task without a context.
                thread_id=f"task:{task_id}",
                task_id=task_id,
                hook_matchers=hook_matchers,
                run_scope=run_scope,
            )
            return _agui_start(rec, run, request, text)

        def _agui_user_text(payload: dict[str, Any]) -> str:
            messages = payload.get("messages")
            if isinstance(messages, list):
                for msg in reversed(messages):
                    if not isinstance(msg, dict) or msg.get("role") != "user":
                        continue
                    content = msg.get("content")
                    if isinstance(content, str):
                        return content
                    if isinstance(content, list):
                        text = "".join(
                            str(part.get("text") or "")
                            for part in content
                            if isinstance(part, dict)
                            and part.get("type") in (None, "text")
                        )
                        if text:
                            return text
            return ""

        @app.get("/agui/capabilities")
        async def agui_capabilities(
            _auth: Any = Depends(require_bearer_auth),
        ):
            # The limits this server applies to a run's attachments, so a
            # client can check before sending (they are configurable:
            # runtime/attachment_settings.py), and those of
            # POST /agui/embeddings and POST /agui/chunks.
            from ..runtime.attachment_settings import attachment_settings
            from .agui_attachments import MEDIA_TYPE_MAX_CHARS, NAME_MAX_CHARS

            settings = attachment_settings()
            return {
                "attachments": {
                    "maxCount": settings.max_count,
                    "maxTotalBytes": settings.max_total_bytes,
                    "inlineTextMaxChars": settings.inline_max_chars,
                    "nameMaxChars": NAME_MAX_CHARS,
                    "mediaTypeMaxChars": MEDIA_TYPE_MAX_CHARS,
                },
                "embeddings": embedding_capabilities(),
                "chunking": chunking_capabilities(),
            }

        @app.get("/agui/tools")
        async def agui_tools(_auth: Any = Depends(require_bearer_auth)):
            # The first listing loads the tool plugins.
            return {
                "ok": True,
                "tools": await asyncio.to_thread(
                    list_direct_tools, resolved_sandbox_mode
                ),
            }

        @app.post("/agui/run")
        async def agui_run(
            payload: dict[str, Any],
            request: Request,
            _auth: Any = Depends(require_bearer_auth),
        ):
            if "toolCall" in payload:
                return _agui_start_tool_call(payload, request)
            user_text = _agui_user_text(payload)
            try:
                attachments = _agui_parse_attachments(payload.get("attachments"))
            except _AguiAttachmentError as exc:
                raise A2AHttpError(
                    status_code=400, code="INVALID_ARGUMENT", message=str(exc)
                ) from None
            if not user_text and not attachments:
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="messages must include a user message",
                )
            hook_matchers, hook_points = _agui_parse_hooks(payload)
            external_tools = _agui_parse_tools(payload)
            sub_agents = _agui_parse_agents(payload)
            run_scope = _agui_parse_run_options(
                payload, external_tools=external_tools, sub_agents=sub_agents
            )
            thread_id = str(payload.get("threadId") or "") or str(uuid4())
            run_id = str(payload.get("runId") or "") or str(uuid4())
            existing_run = _agui_get_run(run_id)
            if existing_run is not None and not existing_run.buffer.finished:
                raise A2AHttpError(
                    status_code=409,
                    code="CONFLICT",
                    message="runId is already in use by an active run",
                )
            task_id = str(uuid4())
            if attachments:
                # Saved where the turn's tools can read them, like Web
                # UI uploads (see agui_attachments).
                try:
                    attachments = await asyncio.to_thread(
                        _agui_save_attachments,
                        attachments,
                        _agui_upload_base(os.getcwd(), store),
                        task_id,
                    )
                except OSError as exc:
                    raise A2AHttpError(
                        status_code=500,
                        code="INTERNAL",
                        message=f"attachments could not be saved: {type(exc).__name__}",
                    ) from None
                # The save yielded to the event loop: another request
                # may have taken this runId meanwhile.  From here to
                # register_run nothing awaits, so this check holds.
                existing_run = _agui_get_run(run_id)
                if existing_run is not None and not existing_run.buffer.finished:
                    await asyncio.to_thread(
                        _agui_discard_uploads,
                        _agui_upload_base(os.getcwd(), store),
                        task_id,
                    )
                    raise A2AHttpError(
                        status_code=409,
                        code="CONFLICT",
                        message="runId is already in use by an active run",
                    )
            rec = TaskRecord(
                id=task_id,
                input_message={
                    "role": "ROLE_USER",
                    "parts": [{"text": user_text}],
                    "contextId": thread_id,
                    "messageId": str(uuid4()),
                    "taskId": task_id,
                },
            )
            if attachments:
                # Metadata only: the bytes reach this turn's engine
                # call and are not persisted.
                rec.input_message["metadata"] = {
                    _AGUI_ATTACHMENTS_METADATA_KEY: _agui_attachment_metadata(
                        attachments
                    )
                }
            run = AguiRun(
                run_id=run_id,
                thread_id=thread_id,
                task_id=task_id,
                hook_matchers=hook_matchers,
                hook_points=hook_points,
                run_scope=run_scope,
                external_tools=external_tools,
            )
            return _agui_start(rec, run, request, user_text, attachments)

        @app.get("/agui/runs/{run_id}/events")
        async def agui_run_events(
            run_id: str,
            seq: int = 0,
            _auth: Any = Depends(require_bearer_auth),
        ):
            run = _agui_get_run(run_id)
            if run is None:
                raise A2AHttpError(
                    status_code=404, code="NOT_FOUND", message="Run not found"
                )
            return StreamingResponse(
                _agui_sse(run, seq), media_type="text/event-stream"
            )

        @app.post("/agui/runs/{run_id}/answer")
        async def agui_run_answer(
            run_id: str,
            payload: dict[str, Any],
            _auth: Any = Depends(require_bearer_auth),
        ):
            run = _agui_get_run(run_id)
            if run is None:
                raise A2AHttpError(
                    status_code=404, code="NOT_FOUND", message="Run not found"
                )
            tool_call_id = str(payload.get("toolCallId") or "")
            if tool_call_id:
                # A result for a client-declared tool call this run
                # emitted: exactly one of result / error, delivered
                # to the exact waiting call.  The result is never
                # logged or echoed.
                has_result = "result" in payload
                has_error = "error" in payload
                if has_result == has_error:
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message=(
                            "a tool answer must carry exactly one of " "result or error"
                        ),
                    )
                if has_error:
                    error_text = payload.get("error")
                    if not isinstance(error_text, str):
                        raise A2AHttpError(
                            status_code=400,
                            code="INVALID_ARGUMENT",
                            message="error must be a string",
                        )
                    tool_answer: Any = {"error": error_text}
                else:
                    tool_answer = {"result": payload.get("result")}
                if not run.deliver_tool_answer(tool_call_id, tool_answer):
                    raise A2AHttpError(
                        status_code=409,
                        code="CONFLICT",
                        message="No matching pending tool call for this run",
                    )
                return {"ok": True, "toolCallId": tool_call_id}
            hook_id = str(payload.get("hookId") or "")
            if hook_id:
                # A hook answer for a hook this run emitted, in one
                # of three forms: a PreToolUse decision, context for
                # a SessionStart / UserPromptSubmit consultation, or
                # a Stop verdict.  Either way the answer is delivered
                # to the exact waiting call; it is never logged or
                # echoed.
                if "additionalContext" in payload:
                    context = payload.get("additionalContext")
                    if not isinstance(context, str):
                        raise A2AHttpError(
                            status_code=400,
                            code="INVALID_ARGUMENT",
                            message="additionalContext must be a string",
                        )
                    answer: Any = {"additionalContext": context}
                elif isinstance(payload.get("decision"), str):
                    # A Stop verdict: "continue" with the reason the
                    # next turn should act on, or "stop".
                    decision_text = str(payload["decision"])
                    if decision_text == "continue":
                        reason = payload.get("reason")
                        if not isinstance(reason, str) or not reason:
                            raise A2AHttpError(
                                status_code=400,
                                code="INVALID_ARGUMENT",
                                message=(
                                    "a continue decision needs a " "reason string"
                                ),
                            )
                        answer = {"decision": "continue", "reason": reason}
                    elif decision_text == "stop":
                        answer = {"decision": "stop"}
                    else:
                        raise A2AHttpError(
                            status_code=400,
                            code="INVALID_ARGUMENT",
                            message=(f"unsupported hook decision: {decision_text}"),
                        )
                else:
                    decision = payload.get("decision")
                    if not isinstance(decision, dict) or decision.get(
                        "behavior"
                    ) not in (
                        "allow",
                        "deny",
                    ):
                        raise A2AHttpError(
                            status_code=400,
                            code="INVALID_ARGUMENT",
                            message=(
                                "decision must be an object with behavior"
                                " 'allow' or 'deny'"
                            ),
                        )
                    updated = decision.get("updatedArgs")
                    if updated is not None and not isinstance(updated, dict):
                        raise A2AHttpError(
                            status_code=400,
                            code="INVALID_ARGUMENT",
                            message="decision.updatedArgs must be an object",
                        )
                    answer = decision
                if not run.deliver_hook_answer(hook_id, answer):
                    raise A2AHttpError(
                        status_code=409,
                        code="CONFLICT",
                        message="No matching pending hook for this run",
                    )
                return {"ok": True, "hookId": hook_id}
            ask_id = str(payload.get("askId") or "")
            pending = run.pending_ask
            if pending is None or pending.get("askId") != ask_id:
                raise A2AHttpError(
                    status_code=409,
                    code="CONFLICT",
                    message="No matching pending question for this run",
                )
            # The answer goes only into the queue of the exact ask
            # this run emitted (captured when the question appeared).
            # It is never logged or echoed, which matters for secret
            # (password) questions.
            if not run.deliver_answer(ask_id, str(payload.get("answer") or "")):
                raise A2AHttpError(
                    status_code=409,
                    code="CONFLICT",
                    message="The question is no longer waiting for an answer",
                )
            return {"ok": True, "askId": ask_id}

        @app.post("/agui/runs/{run_id}/cancel")
        async def agui_run_cancel(
            run_id: str,
            _auth: Any = Depends(require_bearer_auth),
        ):
            run = _agui_get_run(run_id)
            if run is None:
                raise A2AHttpError(
                    status_code=404, code="NOT_FOUND", message="Run not found"
                )
            return await cancel_task(run.task_id)

        # Session management. A session is an A2A context (threadId ==
        # contextId); it exists as long as the store holds a task for
        # it. Resuming needs no route: a run with the same threadId
        # continues the conversation. Design:
        # docs/design/AGUI_SESSION_MANAGEMENT_DESIGN.md (G1-G7).

        def _agui_page_size(page_size: int) -> int:
            # Clamped like GET /tasks, not rejected: 0 means the default.
            return max(1, min(int(page_size or _AGUI_SESSION_PAGE_DEFAULT), 200))

        def _agui_stored_text(
            stored: Any, *, fallback_id: str, role: str
        ) -> str | None:
            message = message_from_stored(
                stored, fallback_id=fallback_id, default_role=role
            )
            text = message.text_content() if message is not None else ""
            return text or None

        def _agui_invalid_page_token() -> A2AHttpError:
            return A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                message="pageToken is not valid",
            )

        @app.get("/agui/sessions")
        async def agui_list_sessions(
            pageSize: int = 0,
            pageToken: str = "",
            _auth: Any = Depends(require_bearer_auth),
        ):
            try:
                summaries, next_token = await asyncio.to_thread(
                    store.list_contexts,
                    page_size=_agui_page_size(pageSize),
                    page_token=pageToken,
                )
            except ValueError:
                raise _agui_invalid_page_token()
            active_runs = _agui_active_runs_by_thread()
            sessions = []
            for summary in summaries:
                preview = _agui_stored_text(
                    summary.first_input_message,
                    fallback_id=f"{summary.first_task_id}:input",
                    role="ROLE_USER",
                )
                sessions.append(
                    {
                        "threadId": summary.context_id,
                        "createdAt": summary.created_at,
                        "updatedAt": summary.updated_at,
                        "turns": summary.turns,
                        "active": summary.active,
                        "activeRunId": active_runs.get(summary.context_id),
                        "title": summary.title,
                        "preview": (preview or "")[:_AGUI_SESSION_PREVIEW_CHARS],
                    }
                )
            return {"sessions": sessions, "nextPageToken": next_token}

        @app.get(
            "/agui/sessions/{thread_id:path}/messages/{task_id}/attachments/{index}"
        )
        async def agui_session_attachment(
            thread_id: str,
            task_id: str,
            index: str,
            _auth: Any = Depends(require_bearer_auth),
        ):
            # One saved attachment of one turn, by its position in that
            # turn's ``attachments`` list (0-based).  The bytes are the
            # copy saved at run start; once the turn's files are swept
            # (session deleted, retention) they are gone: 404.
            # ASCII digits only: str.isdigit() also accepts "²".
            if not (index.isascii() and index.isdigit()) or len(index) > 3:
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="index must be a non-negative integer",
                )
            rec = await asyncio.to_thread(store.get, task_id)
            stored = rec.input_message if rec is not None else None
            if not isinstance(stored, dict) or stored.get("contextId") != thread_id:
                raise A2AHttpError(
                    status_code=404, code="NOT_FOUND", message="Turn not found"
                )
            items = _stored_attachment_metadata(stored)
            position = int(index)
            if position >= len(items):
                raise A2AHttpError(
                    status_code=404, code="NOT_FOUND", message="Attachment not found"
                )
            item = items[position]
            located = await asyncio.to_thread(
                _agui_workspace_files,
                [item],
                _agui_upload_base(os.getcwd(), store),
            )
            if not located:
                raise A2AHttpError(
                    status_code=404,
                    code="NOT_FOUND",
                    message="the attachment file is no longer available",
                )
            try:
                data = await asyncio.to_thread(_read_file_bytes, located[0][1])
            except OSError:
                raise A2AHttpError(
                    status_code=404,
                    code="NOT_FOUND",
                    message="the attachment file is no longer available",
                ) from None
            # Stored before the ASCII rule? Never put it in a header.
            media_type = item.get("mediaType")
            if not _agui_is_valid_media_type(media_type):
                media_type = "application/octet-stream"
            name = str(item.get("name") or f"attachment-{position + 1}")
            return Response(
                content=data,
                media_type=media_type,
                headers={
                    # Always a download, never rendered on this origin.
                    "Content-Disposition": _content_disposition(name),
                    "X-Content-Type-Options": "nosniff",
                    "Cache-Control": "private, no-store",
                },
            )

        @app.get("/agui/sessions/{thread_id:path}/messages")
        async def agui_session_messages(
            thread_id: str,
            pageSize: int = 0,
            pageToken: str = "",
            _auth: Any = Depends(require_bearer_auth),
        ):
            try:
                page = await asyncio.to_thread(
                    store.context_turns_page,
                    thread_id,
                    page_size=_agui_page_size(pageSize),
                    page_token=pageToken,
                )
            except ValueError:
                raise _agui_invalid_page_token()
            if page is None:
                raise A2AHttpError(
                    status_code=404, code="NOT_FOUND", message="Session not found"
                )
            records, next_token = page
            # The same projection _context_history replays, complete
            # and grouped per turn; an empty side is null.
            turns = []
            for rec in records:
                turn: dict[str, Any] = {
                    "taskId": rec.id,
                    "createdAt": rec.created_at,
                    "updatedAt": rec.updated_at,
                    "user": _agui_stored_text(
                        rec.input_message,
                        fallback_id=f"{rec.id}:input",
                        role="ROLE_USER",
                    ),
                    "assistant": _agui_stored_text(
                        rec.output_message,
                        fallback_id=f"{rec.id}:output",
                        role="ROLE_AGENT",
                    ),
                }
                # Only turns that carried attachments get the field
                # (metadata: name, mediaType, size; never the bytes).
                attached = _agui_public_attachment_metadata(
                    _stored_attachment_metadata(rec.input_message)
                )
                if attached:
                    turn["attachments"] = attached
                turns.append(turn)
            return {
                "threadId": thread_id,
                "turns": turns,
                "nextPageToken": next_token,
            }

        def _agui_fork_copies(
            source: list[TaskRecord], new_thread_id: str
        ) -> list[TaskRecord]:
            """Copies of ``source`` (oldest first) under ``new_thread_id``.

            ``created_at`` is kept, so the fork's history shows when each
            turn really happened and replays in the same order;
            ``updated_at`` (when this record was written) is the fork
            time, so a fresh fork of an old conversation counts as
            recent activity: retention does not sweep it right away,
            and it sorts first in the session list (retention R8).
            Both stores break creation ties by task id, so fresh ids are
            drawn, sorted and handed out in source order: ids then
            increase along the source order and tied turns replay in
            the same order from the fork.
            """
            forked_at = _now_iso()
            new_ids = sorted(str(uuid4()) for _ in source)
            copies: list[TaskRecord] = []
            for rec, new_id in zip(source, new_ids):
                input_message = copy.deepcopy(rec.input_message or {})
                # The store finds a task's context only through this
                # field: a copy that kept it would land in the source.
                input_message["contextId"] = new_thread_id
                input_message["taskId"] = new_id
                input_message["messageId"] = str(uuid4())
                output_message = copy.deepcopy(rec.output_message)
                if isinstance(output_message, dict):
                    # Background job reports describe jobs owned by the
                    # source task; they cannot be looked up from a copy.
                    output_message.pop("background_jobs", None)
                    output_message.pop("background_jobs_truncated", None)
                    if "contextId" in output_message:
                        output_message["contextId"] = new_thread_id
                    if "taskId" in output_message:
                        output_message["taskId"] = new_id
                    if "messageId" in output_message:
                        output_message["messageId"] = str(uuid4())
                # In-task exchanges of a turn that asked for input go
                # with it, renamed into the copy like its messages.
                history = copy.deepcopy(rec.history or [])
                for exchanged in history:
                    if isinstance(exchanged, dict):
                        exchanged["contextId"] = new_thread_id
                        exchanged["taskId"] = new_id
                        exchanged["messageId"] = str(uuid4())
                copies.append(
                    TaskRecord(
                        id=new_id,
                        created_at=rec.created_at,
                        updated_at=forked_at,
                        status=TaskStatus.SUCCEEDED.value,
                        input_message=input_message,
                        output_message=output_message,
                        history=history,
                        error=None,
                        checkpoint=None,
                    )
                )
            return copies

        @app.post("/agui/sessions/{thread_id:path}/fork", status_code=201)
        async def agui_fork_session(
            thread_id: str,
            request: Request,
            _auth: Any = Depends(require_bearer_auth),
        ):
            raw = await request.body()
            try:
                payload = json.loads(raw) if raw.strip() else {}
            except (ValueError, RecursionError):
                # RecursionError: an extremely deeply nested body is
                # malformed for this endpoint, like unparseable JSON.
                payload = None
            if not isinstance(payload, dict):
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="body must be a JSON object",
                )
            through_turn = payload.get("throughTurn")
            if through_turn is not None and (
                isinstance(through_turn, bool)
                or not isinstance(through_turn, int)
                or through_turn < 1
            ):
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="throughTurn must be a positive integer",
                )
            # One read of the exact source records: turns that finish
            # meanwhile cannot change which prefix throughTurn selects.
            source = await asyncio.to_thread(
                store.context_succeeded_snapshot, thread_id
            )
            if source is None:
                raise A2AHttpError(
                    status_code=404, code="NOT_FOUND", message="Session not found"
                )
            if not source:
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="session has no completed turn to fork",
                )
            if through_turn is not None:
                if through_turn > len(source):
                    # Not clamped: a client never gets a shorter fork
                    # than it asked for without noticing.
                    raise A2AHttpError(
                        status_code=400,
                        code="INVALID_ARGUMENT",
                        message="throughTurn exceeds the session's completed turns",
                    )
                source = source[:through_turn]
            new_thread_id = str(uuid4())
            copies = _agui_fork_copies(source, new_thread_id)
            await asyncio.to_thread(store.create_many, copies)
            log_event(
                "a2a.agui.session_forked",
                source_thread_id=thread_id,
                thread_id=new_thread_id,
                turns=len(copies),
            )
            return {
                "threadId": new_thread_id,
                "sourceThreadId": thread_id,
                "turns": len(copies),
            }

        @app.post("/agui/sessions/{thread_id:path}/title")
        async def agui_set_session_title(
            thread_id: str,
            request: Request,
            _auth: Any = Depends(require_bearer_auth),
        ):
            # A mutable display title for the session, stored next to
            # the tasks; an empty (or whitespace-only) title clears it.
            raw = await request.body()
            try:
                payload = json.loads(raw) if raw.strip() else None
            except (ValueError, RecursionError):
                # RecursionError: an extremely deeply nested body is
                # malformed for this endpoint, like unparseable JSON.
                payload = None
            if not isinstance(payload, dict):
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="body must be a JSON object",
                )
            title = payload.get("title")
            if not isinstance(title, str):
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message="title must be a string",
                )
            title = title.strip()
            if len(title) > _AGUI_SESSION_TITLE_MAX_CHARS:
                raise A2AHttpError(
                    status_code=400,
                    code="INVALID_ARGUMENT",
                    message=(
                        "title must be at most "
                        f"{_AGUI_SESSION_TITLE_MAX_CHARS} characters"
                    ),
                )
            found = await asyncio.to_thread(store.set_context_title, thread_id, title)
            if not found:
                raise A2AHttpError(
                    status_code=404, code="NOT_FOUND", message="Session not found"
                )
            log_event("a2a.agui.session_titled", thread_id=thread_id)
            return {"threadId": thread_id, "title": title or None}

        @app.delete("/agui/sessions/{thread_id:path}", status_code=204)
        async def agui_delete_session(
            thread_id: str,
            _auth: Any = Depends(require_bearer_auth),
        ):
            # Every task of the session goes, atomically, unless one is
            # still running or being cancelled: its runtime, run buffer
            # and sub-agent jobs still refer to it (retention R3/R6).
            outcome = await asyncio.to_thread(store.delete_context, thread_id)
            if outcome == "missing":
                raise A2AHttpError(
                    status_code=404, code="NOT_FOUND", message="Session not found"
                )
            if outcome == "active":
                raise A2AHttpError(
                    status_code=409,
                    code="CONFLICT",
                    message="session has a running task; cancel it first",
                )
            log_event("a2a.agui.session_deleted", thread_id=thread_id)
            await asyncio.to_thread(_sweep_agui_uploads, store)
            await asyncio.to_thread(_sweep_parked_workspaces, store)
            return Response(status_code=204)

        # Settings catalog for SDK clients (Web-parity phase 1): the
        # derivation and save path are shared with the Web UI (see
        # a2a/agui_settings.py).
        register_agui_settings_routes(app, bearer_auth=require_bearer_auth)

        # Tools-enabled toggle and session-log listing for SDK
        # clients (Web-parity phase 2): the semantics mirror
        # /api/tools-enabled and /api/logs (see a2a/agui_ops.py).
        register_agui_ops_routes(app, bearer_auth=require_bearer_auth, store=store)

        # Long-term memory CRUD for SDK clients (Web-parity
        # phase 3): the semantics mirror the local-mode
        # /api/memories, addressed by memory_id (see
        # a2a/agui_memories.py).
        register_agui_memories_routes(app, bearer_auth=require_bearer_auth)

        # Personal (Memory V3) memory endpoints for SDK clients:
        # the semantics mirror /api/me/memories and its neighbours,
        # acting as the principal named by
        # UAGENT_A2A_MEMORY_PRINCIPAL; the routes are registered
        # only when that setting names one (see
        # a2a/agui_me_memories.py).
        register_agui_me_memories_routes(app, bearer_auth=require_bearer_auth)

        # Project-shared and room memory endpoints for SDK
        # clients: the semantics mirror
        # /api/projects/{project_id}/memories and
        # /api/rooms/{room_id}/memories, acting as the same
        # configured principal; the routes are registered only
        # when that setting names one (see
        # a2a/agui_shared_memories.py).
        register_agui_shared_memories_routes(app, bearer_auth=require_bearer_auth)

        # User profile endpoints for SDK clients (Web-parity
        # phase 4): the semantics mirror /api/profile (read,
        # fromlog rebuild, clear) with the /api/me/profile keying --
        # the configured principal's profile, else the local one
        # (see a2a/agui_profile.py).
        register_agui_profile_routes(app, bearer_auth=require_bearer_auth)

        # Text embeddings for SDK clients, with the provider the
        # semantic-search tools use (see a2a/agui_embeddings.py).
        register_agui_embeddings_routes(app, bearer_auth=require_bearer_auth)

        # Splitting long texts before embedding them (see
        # a2a/agui_chunks.py).
        register_agui_chunks_routes(app, bearer_auth=require_bearer_auth)

    shutdown_callback = _shutdown_job_manager
    return app


def _listen_addresses(host: str) -> list[tuple[int, tuple]]:
    """Every (family, sockaddr) the HTTP server will bind for ``host``.

    A hostname such as ``localhost`` can resolve to several
    addresses (typically both 127.0.0.1 and ::1), and uvicorn binds
    them all, so a port is only free when it is free on every one
    of them.  An unresolvable host yields an empty list and the
    caller falls back to probing the name directly.
    """
    import socket as _socket

    try:
        infos = _socket.getaddrinfo(host, None, 0, _socket.SOCK_STREAM)
    except OSError:
        return []
    targets: list[tuple[int, tuple]] = []
    seen: set[tuple] = set()
    for family, _type, _proto, _canon, sockaddr in infos:
        key = (family, sockaddr)
        if key in seen:
            continue
        seen.add(key)
        targets.append((family, sockaddr))
    return targets


def _port_free_everywhere(
    targets: list[tuple[int, tuple]], host: str, port: int
) -> bool:
    """Probe-bind ``port`` on every local address in ``targets``.

    A resolved address that is not assigned to this machine fails
    with EADDRNOTAVAIL; the HTTP server skips those and serves on
    the rest, so the probe skips them too.  The port counts as
    free only when at least one local address binds and every
    local address is free.
    """
    import errno as _errno
    import socket as _socket

    if targets:
        bind_list = []
        for family, sockaddr in targets:
            if family == _socket.AF_INET6:
                bind_list.append(
                    (family, (sockaddr[0], port, sockaddr[2], sockaddr[3]))
                )
            else:
                bind_list.append((family, (sockaddr[0], port)))
    else:
        family = _socket.AF_INET6 if ":" in host else _socket.AF_INET
        bind_list = [(family, (host, port))]
    probes: list[_socket.socket] = []
    bound = 0
    try:
        for family, address in bind_list:
            try:
                probe = _socket.socket(family, _socket.SOCK_STREAM)
            except OSError:
                # Family unsupported on this machine (e.g. IPv6
                # disabled): the server skips it the same way.
                continue
            probes.append(probe)
            probe.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
            if family == _socket.AF_INET6:
                try:
                    probe.setsockopt(_socket.IPPROTO_IPV6, _socket.IPV6_V6ONLY, 1)
                except OSError:
                    pass
            try:
                probe.bind(address)
            except OSError as exc:
                if exc.errno == _errno.EADDRNOTAVAIL:
                    continue
                return False
            bound += 1
        return bound > 0
    finally:
        for probe in probes:
            probe.close()


def _pick_listen_port(host: str, port: int) -> int:
    """Return a port the server can bind, starting from ``port``.

    When the requested port is already in use, the next free port
    is used instead, so a second server on the same machine still
    comes up (and advertises the port it actually bound).  Callers
    skip this when a public base URL is configured: that URL pins
    the advertised address, so silently moving ports would break
    it.  If no port in the scanned range is free, the requested
    port is returned and the bind error surfaces as before.
    """
    if port <= 0:
        return port
    targets = _listen_addresses(host)
    for candidate in range(port, port + 100):
        if _port_free_everywhere(targets, host, candidate):
            return candidate
    return port


def _print_confirmation_code(host: str, port: int) -> None:
    """Show the discovery confirmation code for this server's card.

    The code is derived from the exact card bytes a registering
    client fetches (see a2a/discover.py), so once the listener is
    up the server fetches its own card and prints the code next to
    the other startup lines.  Best effort: the code is a comparison
    aid for the user, so any failure stays silent.
    """
    import threading
    import time as _time

    def _run() -> None:
        import sys

        from .advertise import CARD_PATH
        from .discover import card_fingerprint, confirmation_code, fetch_card

        fetch_host = host
        if fetch_host in ("", "0.0.0.0"):
            fetch_host = "127.0.0.1"
        elif fetch_host == "::":
            # An IPv6 wildcard listener may be IPv6-only; the IPv4
            # loopback would never reach it.
            fetch_host = "[::1]"
        elif ":" in fetch_host and not fetch_host.startswith("["):
            fetch_host = f"[{fetch_host}]"
        url = f"http://{fetch_host}:{port}{CARD_PATH}"
        deadline = _time.monotonic() + 15.0
        while _time.monotonic() < deadline:
            try:
                raw, _card = fetch_card(url, timeout_s=2.0)
            except Exception:
                _time.sleep(0.5)
                continue
            code = confirmation_code(card_fingerprint(raw))
            print(f"[a2a] confirmation_code={code}", file=sys.stderr, flush=True)
            return

    threading.Thread(target=_run, name="a2a-confirmation-code", daemon=True).start()


def _print_pairing_code() -> None:
    """Show the one-time token pairing code on the server console.

    Printed only while discovery advertisement is opted in (pairing
    is part of that opt-in). The operator reads the code here and the
    person registering this agent types it into the register call;
    the code is claimed once and then never works again.
    """
    import sys

    if not pairing_supported():
        return
    print(
        f"[a2a] pairing_code={pairing_gate().code}",
        file=sys.stderr,
        flush=True,
    )


def _run_prune_tasks(args: argparse.Namespace) -> int:
    """`uaga --prune-tasks`: sweep this listener's task store once.

    Prints counts and the activity range of what was (or, with
    --dry-run, would be) deleted — never message text. Returns the
    process exit code.
    """
    store = _build_task_store()
    if not isinstance(store, SQLiteTaskStore):
        print(
            _(
                "[a2a] The task store for this listener keeps tasks in memory "
                "(UAGENT_TASK_STORE=memory or --port 0); nothing is stored "
                "to prune."
            )
        )
        return 0
    days = args.older_than_days or _task_store_retention_days()
    if days <= 0:
        print(
            _(
                "[a2a] Retention is disabled (UAGENT_TASK_STORE_RETENTION_DAYS=0); "
                "pass --older-than-days N to prune."
            ),
            file=sys.stderr,
        )
        return 2
    result = _sweep_task_store(store, days, trigger="manual", dry_run=args.dry_run)
    if result is None:  # days > 0 here, so a sweep always runs
        return 0
    print(_("[a2a] Task store: %(path)s") % {"path": store.path})
    print(
        _(
            "[a2a] Inactive for more than %(days)d days: %(contexts)d "
            "conversation(s), %(tasks)d task(s)"
        )
        % {"days": days, "contexts": result.contexts, "tasks": result.tasks}
    )
    if result.oldest_activity:
        print(
            _("[a2a] Last activity between %(oldest)s and %(newest)s")
            % {
                "oldest": result.oldest_activity,
                "newest": result.newest_activity,
            }
        )
    if args.dry_run:
        print(_("[a2a] Dry run; nothing deleted."))
        return 0
    if args.vacuum:
        store.vacuum()
        print(_("[a2a] Compacted the database file."))
    return 0


def main(argv: Optional[list[str]] = None) -> None:
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="uaga", add_help=True)
    add_decision_provider_argument(parser)
    parser.add_argument(
        "--host",
        default=(env_get("UAGENT_A2A_HOST", "0.0.0.0") or "0.0.0.0"),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(env_get("UAGENT_A2A_PORT", "8765") or "8765"),
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        default=_bool_env("UAGENT_A2A_RELOAD", False),
    )
    parser.add_argument(
        "--use-tool",
        dest="use_tool",
        action="store_true",
        default=None,
        help=_("Enable tool sending to LLM (overrides UAGENT_USE_TOOL env var)."),
    )
    parser.add_argument(
        "--no-use-tool",
        dest="use_tool",
        action="store_false",
        default=None,
        help=_("Disable tool sending to LLM (overrides UAGENT_USE_TOOL env var)."),
    )
    parser.add_argument(
        "--sandbox",
        choices=("off", "auto", "mxc"),
        default=None,
        help=_(
            "Tool execution isolation: off (default; tools run on the host), "
            "auto, or mxc (MXC sandbox backend). "
            "Overrides UAGENT_SANDBOX_MODE env var."
        ),
    )
    parser.add_argument(
        "--computer-use",
        dest="computer_use",
        action="store_true",
        default=None,
        help=_("Enable Computer Use (overrides UAGENT_COMPUTER_USE env var)."),
    )
    parser.add_argument(
        "--no-computer-use",
        dest="computer_use",
        action="store_false",
        default=None,
        help=_("Disable Computer Use (overrides UAGENT_COMPUTER_USE env var)."),
    )
    parser.add_argument(
        "--embedded",
        dest="embedded",
        action="store_true",
        default=False,
        help=_(
            "Embedded mode: disables the session store (UAGENT_SESSION_STORE=0) "
            "and hides tool management tools (tool_catalog, tool_load, unload_tool)."
        ),
    )
    parser.add_argument(
        "--otel",
        dest="otel_enabled",
        action="store_true",
        default=None,
        help=_("Enable OpenTelemetry observability for this process."),
    )
    parser.add_argument(
        "--no-otel",
        dest="otel_enabled",
        action="store_false",
        default=None,
        help=_("Disable OpenTelemetry observability for this process."),
    )
    parser.add_argument(
        "--otel-content",
        action="store_true",
        default=False,
        help=_("Capture reviewed conversation and tool content (requires OTel)."),
    )
    parser.add_argument(
        "--prune-tasks",
        action="store_true",
        default=False,
        help=_(
            "Delete stored conversations inactive for the retention period "
            "from the task store this server would use, then exit "
            "without serving."
        ),
    )
    parser.add_argument(
        "--older-than-days",
        type=int,
        default=None,
        help=_(
            "With --prune-tasks: days of inactivity to prune "
            "(default: UAGENT_TASK_STORE_RETENTION_DAYS, 30)."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help=_("With --prune-tasks: report what would be deleted, delete nothing."),
    )
    parser.add_argument(
        "--tck-scenarios",
        action="store_true",
        default=False,
        help=_(
            "Answer A2A TCK scripted messages (messageId prefixes such as "
            "tck-artifact-text) from the script instead of the model. For "
            "A2A TCK runs only; never enable on a server used by real users."
        ),
    )
    parser.add_argument(
        "--vacuum",
        action="store_true",
        default=False,
        help=_("With --prune-tasks: compact the SQLite file afterwards."),
    )

    from ..runtime.attachment_settings import (
        add_attachment_arguments,
        apply_attachment_arguments,
    )

    add_attachment_arguments(parser)
    args = parser.parse_args(argv)
    # Before the first .env load, so the values join the startup snapshot
    # that wins over .env and survives later reloads.
    apply_attachment_arguments(args)
    if not args.prune_tasks and (
        args.older_than_days is not None or args.dry_run or args.vacuum
    ):
        parser.error(_("--older-than-days, --dry-run and --vacuum need --prune-tasks"))
    if args.older_than_days is not None and args.older_than_days < 1:
        parser.error(_("--older-than-days must be at least 1"))

    if getattr(args, "otel_enabled", None) is not None:
        from ..runtime.observability.settings import (
            set_observability_entrypoint_override,
        )

        set_observability_entrypoint_override(bool(args.otel_enabled))
    if args.otel_content:
        from ..runtime.observability.settings import (
            set_observability_content_entrypoint_override,
        )

        set_observability_content_entrypoint_override(True)

    # Keep env in sync with runtime arguments (helps agent card URL calculation).
    try:
        import os

        os.environ["UAGENT_A2A_HOST"] = str(args.host)
        os.environ["UAGENT_A2A_PORT"] = str(args.port)
    except Exception:
        pass

    if getattr(args, "embedded", False):
        os.environ["UAGENT_SESSION_STORE"] = "0"
        os.environ["UAGENT_EMBEDDED"] = "1"

    # Decide and capture the workdir before the first .env load, as
    # the other entry points do: the .env files are the workdir's,
    # and the Memory V3 workspace-project fallback reads the captured
    # startup workdir, which stays empty until apply_workdir runs.
    apply_workdir(decide_workdir(env_workdir=env_get("UAGENT_WORKDIR")))
    reload_dotenv_custom()
    if args.prune_tasks:
        # One-shot maintenance: no provider settings are needed, and the
        # requested host/port are used as given (no in-use fallback, which
        # would point at another listener's file while a server runs).
        os.environ["UAGENT_A2A_HOST"] = str(args.host)
        os.environ["UAGENT_A2A_PORT"] = str(args.port)
        raise SystemExit(_run_prune_tasks(args))
    if getattr(args, "computer_use", None) is not None:
        os.environ["UAGENT_COMPUTER_USE"] = "1" if args.computer_use else "0"
    configure_decision_settings(cli_provider=getattr(args, "decision_provider", None))
    validate_or_exit_startup_env(context="a2a")

    # Port fallback: when the requested port is taken and no public
    # base URL pins the advertised address, move to the next free
    # port so a second server on this machine still starts.  The
    # Agent Card URL and the SSDP announcements follow the actual
    # port through the synced environment variable.
    public_base_url = (env_get("UAGENT_A2A_PUBLIC_BASE_URL", "") or "").strip()
    if not public_base_url:
        chosen_port = _pick_listen_port(str(args.host), int(args.port))
        if chosen_port != int(args.port):
            print(
                f"[a2a] port {int(args.port)} is in use; "
                f"using {chosen_port} instead",
                file=sys.stderr,
            )
            args.port = chosen_port
            try:
                os.environ["UAGENT_A2A_PORT"] = str(chosen_port)
            except Exception:
                pass

    # Record this server start for the discovery extension: the agent
    # UUID persists across starts, the boot ID increases (see
    # a2a/discovery.py). Failures here must not block the server.
    identity: AgentIdentity | None = None
    try:
        # Persist the actual listen port (after the fallback above)
        # and bind host with the identity, so same-machine discovery
        # in a separate client process probes the address and port
        # this server really bound, not the client's own
        # UAGENT_A2A_PORT or an assumed 127.0.0.1.
        identity = note_agent_start(port=int(args.port), host=str(args.host))
        print(
            f"[a2a] agent_uuid={identity.agent_uuid} boot_id={identity.boot_id}",
            file=sys.stderr,
        )
    except Exception as exc:
        print(
            f"[a2a] agent identity unavailable: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )

    # Repair a stale llmcapa before the first capability lookup
    # (see llmcapa_util.ensure_llmcapa_version).
    from ..llmcapa_util import ensure_llmcapa_version

    ensure_llmcapa_version()

    # Initialize runtime tools_enabled flag.
    # Priority: --use-tool / --no-use-tool CLI arg > UAGENT_USE_TOOL env var > default ON.
    from .. import core as _core_module

    _use_tool_arg = getattr(args, "use_tool", None)
    if _use_tool_arg is not None:
        _core_module.tools_enabled = bool(_use_tool_arg)
    else:
        _use_tool_env = (env_get("UAGENT_USE_TOOL") or "").strip().lower()
        _core_module.tools_enabled = _use_tool_env not in (
            "0",
            "false",
            "no",
            "off",
        )

    from ..tools import configure_default_confirmation

    configure_default_confirmation()
    if args.tck_scenarios:
        print(
            "[a2a] WARNING: --tck-scenarios is on: messages whose messageId "
            "starts with a TCK scenario prefix get scripted answers instead "
            "of the model. Use only for A2A TCK runs, never for real users.",
            file=sys.stderr,
        )
    app = build_app(
        recover_tasks=True,
        sandbox_mode=getattr(args, "sandbox", None),
        tck_scenarios_enabled=bool(args.tck_scenarios),
    )
    _resolved_sandbox_mode = str(
        getattr(getattr(app, "state", None), "a2a_sandbox_mode", "off") or "off"
    )
    _host_execution_note = (
        "; tools run on the host"
        if _resolved_sandbox_mode == "off"
        and bool(getattr(_core_module, "tools_enabled", True))
        else ""
    )
    print(
        f"[a2a] sandbox mode: {_resolved_sandbox_mode}{_host_execution_note}",
        file=sys.stderr,
    )

    # SSDP advertisement (opt-in): announce this agent on the local
    # network while the server runs, and withdraw the announcement
    # when it stops.  Advertisement failures never block the server.
    advertiser = None
    if identity is not None and advertise_enabled():
        if int(args.port) <= 0 and not public_base_url:
            # Uvicorn binds an OS-assigned ephemeral port for
            # --port 0, which the advertiser cannot know when it
            # starts; announcing port 0 would point clients
            # nowhere, so advertisement is skipped instead.  A
            # public base URL pins the advertised address and is
            # unaffected.
            print(
                "[a2a] SSDP advertisement skipped: --port 0 lets "
                "the OS assign the port, so there is no fixed "
                "port to announce (configure a public base URL "
                "to advertise anyway)",
                file=sys.stderr,
            )
        else:
            try:
                from .advertise import SsdpAdvertiser

                advertiser = SsdpAdvertiser(
                    identity,
                    agent_port=int(args.port),
                    bind_host=str(args.host),
                    public_base_url=public_base_url,
                    version=_UAG_VERSION,
                    interfaces=advertise_interfaces(),
                    subnets=advertise_subnets(),
                )
                announced = advertiser.start()
                if announced:
                    print(
                        f"[a2a] SSDP advertisement on ({announced} interface(s))",
                        file=sys.stderr,
                    )
                else:
                    print(
                        "[a2a] SSDP advertisement found no usable interface",
                        file=sys.stderr,
                    )
                    advertiser = None
            except Exception as exc:
                print(
                    f"[a2a] SSDP advertisement unavailable: "
                    f"{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                advertiser = None

    if int(args.port) > 0:
        _print_confirmation_code(str(args.host), int(args.port))
    # The pairing code does not depend on the listen port (the
    # operator reads it here and it is typed into the register call),
    # so print it even for --port 0, where the Agent Card still
    # declares tokenPairing and /pairing/claim stays enabled.
    _print_pairing_code()

    from ..runtime.process_registry import tracked_process

    try:
        with tracked_process("a2a"):
            # A2A never runs the CLI/GUI startup reclaim pass, which
            # also prunes the owner records exited processes leave.
            from ..scheduler import prune_scheduler_owner_records

            prune_scheduler_owner_records()
            uvicorn.run(
                app,
                host=str(args.host),
                port=int(args.port),
                reload=bool(args.reload),
            )
    finally:
        if advertiser is not None:
            advertiser.stop()


if __name__ == "__main__":
    main()
