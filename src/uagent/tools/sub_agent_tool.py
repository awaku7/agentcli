"""Sub-Agent Tool Plugin for uag
Run safe specialist sub-agents under parent-agent control.
Operate through the client-generation utilities in util_providers.py without importing the core system.
"""

from __future__ import annotations
import dataclasses
import datetime
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from dataclasses import dataclass, field
from enum import Enum
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, Lock
from typing import Any, Dict, List, Optional
from uuid import uuid4

from .context import (
    get_callbacks,
    mark_span_cancelled,
    reset_active_sub_agent,
    set_active_sub_agent,
)
from ..auth.provider_credentials import (
    get_provider_api_key,
    require_provider_key_allowed,
)
from ..env_utils import env_get
from ..providers.util_providers import make_client
from ..runtime.provider_usage import (
    anthropic_usage_to_dict,
    gemini_usage_to_dict,
    openai_compatible_usage_to_dict,
    xai_usage_to_dict,
)
from ..utils.paths import get_state_dir
from ..utils.secret_mask import _mask_inline_secrets
from ..runtime.agent_loop import run_agent_loop
from ..runtime.sub_agent_handoff import SubAgentDispatch
from ..runtime.sub_agent_jobs import (
    SubAgentJobCancelled,
    SubAgentJobDeadlineExceeded,
    current_sub_agent_job_mode,
    get_current_sub_agent_job,
)
from ..runtime.sub_agent_autonomy import (
    SUB_AGENT_SENTINEL_INSTRUCTION,
    SubAgentCompletionJudge,
    SubAgentJudgeEvent,
    build_followup_prompt,
    build_llm_review_prompt,
    build_sub_agent_completion_state,
    completion_regex_matches,
    parse_reviewer_judgment,
    strip_sentinel,
)
from ..runtime.workspace_context import (
    current_workspace_context,
    resolve_workspace_path,
)
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Keep Sub-Agent read access deliberately narrower than the full tool catalog.
# In particular, do not expose environment/memory secrets or arbitrary network
# access merely because those tools are classified as read-only globally.
_SUB_AGENT_READ_ONLY_TOOLS = frozenset(
    {
        "code_map",
        "file_exists",
        "file_grep",
        "file_hash",
        "file_type",
        "read_file",
        "search_files",
    }
)
_SUB_AGENT_PROPOSAL_TOOLS = frozenset({"create_file"})
# Only for "worktree_write". No shell: a command could leave the worktree.
_SUB_AGENT_WORKTREE_TOOLS = frozenset({"apply_patch", "create_file", "replace_in_file"})
# Reading for "worktree_write": code_map writes result files on its own.
_SUB_AGENT_WORKTREE_READ_TOOLS = _SUB_AGENT_READ_ONLY_TOOLS - {"code_map"}
_INVALID_TOOL_CALL = "invalid_tool_call"
# The role behind ``parallel_edits``. Not offered to the model by name.
_EDITOR_ROLE = "parallel_editor"
_EDITOR_PROMPT = """You make one change in the files of a project. Other agents make other changes at the same time, each in a copy of its own. Do only your task, and leave everything else as it is.
Read what you need first, then edit the files. Follow the style of the code around your change. Files that Git ignores are missing in your copy.
When the change is complete, answer in plain text, in the language of the task: what you changed in which file, what should be tested, and what you could not do."""
_EDITOR_STOP: ContextVar[Optional[Event]] = ContextVar("uag_editor_stop", default=None)
_DEFAULT_CACHE_DIR = get_state_dir() / "subagent_cache"
_SUB_AGENT_LOG_DIR = get_state_dir() / "subagent_logs"
_SUB_AGENT_ROLES_DIR = get_state_dir() / "subagent_roles"
_SUB_AGENT_CALL_CHAIN: ContextVar[tuple[str, ...]] = ContextVar(
    "uag_sub_agent_call_chain",
    default=(),
)
_SUB_AGENT_STATUS_LOCK = Lock()
_SUB_AGENT_ACTIVE_RUNS = 0
_MAX_PENDING_HANDOFF_RESULTS = 32


def _set_sub_agent_status(cb: Any, agent_name: str, *, entering: bool) -> None:
    """Keep the host busy until the last concurrently running Sub-Agent exits."""
    if current_sub_agent_job_mode() == "background":
        return
    if not cb or not hasattr(cb, "set_status") or not cb.set_status:
        return

    global _SUB_AGENT_ACTIVE_RUNS
    with _SUB_AGENT_STATUS_LOCK:
        if entering:
            _SUB_AGENT_ACTIVE_RUNS += 1
            cb.set_status(True, f"Sub-Agent ({agent_name})")
            return

        _SUB_AGENT_ACTIVE_RUNS = max(0, _SUB_AGENT_ACTIVE_RUNS - 1)
        if _SUB_AGENT_ACTIVE_RUNS == 0:
            cb.set_status(False, "")


@contextmanager
def sub_agent_status_lease(cb: Any, label: str):
    """Hold host BUSY across orchestration gaps between Sub-Agent calls."""
    _set_sub_agent_status(cb, label, entering=True)
    try:
        yield
    finally:
        _set_sub_agent_status(cb, label, entering=False)


def _print_sub_agent_judge_event(message: str) -> None:
    """Clear the CLI spinner before printing a synchronous judge event."""
    from ..runtime.spinner import stop_quietly

    stop_quietly()
    print(message, flush=True)


@contextmanager
def _sub_agent_chat_span(provider: str, model: str):
    """Open a best-effort ``chat`` span for one sub-agent LLM round.

    Sub-agent rounds call provider SDKs directly, bypassing the round
    orchestrator that owns the canonical chat span on the main path, so
    without this they are invisible in traces and in the parent agent
    span's inference counts. The span parents under the active
    ``invoke_agent`` span opened by ``set_active_sub_agent``. Retries
    inside one logical round stay inside the one span. Observability
    failures never break the LLM call.
    """
    span = None
    span_manager = None
    try:
        from ..runtime.observability.bootstrap import get_observability_backend
        from ..runtime.observability.runtime import current_conversation_id

        attributes: Dict[str, Any] = {
            "uag.llm.provider": str(provider or "").strip(),
            "uag.llm.model": str(model or "").strip(),
        }
        conversation_id = current_conversation_id()
        if conversation_id:
            attributes["gen_ai.conversation.id"] = conversation_id
        span_manager = get_observability_backend().start_span(
            "chat", attributes=attributes
        )
        span = span_manager.__enter__()
    except Exception:
        span = None
        span_manager = None
    try:
        yield span
    except BaseException as exc:
        mark_span_cancelled(span, type(exc))
        if span_manager is not None:
            span_manager.__exit__(*sys.exc_info())
        raise
    else:
        if span_manager is not None:
            span_manager.__exit__(None, None, None)


def _cached_part(counts: Dict[str, int]) -> Dict[str, int]:
    """The cached part of the input, from ``provider_usage``; {} if not reported."""
    cached = counts.get("cache_read_input_tokens")
    return {} if cached is None else {"cached_tokens": cached}


def _add_round_usage(total: Dict[str, int], usage: Dict[str, int]) -> None:
    for key, value in usage.items():
        total[key] = total.get(key, 0) + int(value or 0)


def _record_round_usage(span: Any, usage: Dict[str, int]) -> None:
    """Book the tokens of one round: on its span and in the session's totals."""
    _record_sub_agent_span_usage(span, usage)
    try:
        from ..core_impl.display import book_sub_agent_tokens

        book_sub_agent_tokens(usage)
    except Exception:
        pass


def _record_sub_agent_span_usage(span: Any, usage: Dict[str, int]) -> None:
    """Attach a sub-agent round's token usage to its chat span."""
    if span is None or not usage:
        return
    try:
        input_tokens = int(usage.get("prompt_tokens") or 0)
        output_tokens = int(usage.get("completion_tokens") or 0)
    except (TypeError, ValueError):
        return
    try:
        if input_tokens:
            span.set_attribute("uag.tokens.reported.input", input_tokens)
        if output_tokens:
            span.set_attribute("uag.tokens.reported.output", output_tokens)
        if "cached_tokens" in usage:
            span.set_attribute(
                "gen_ai.usage.cache_read.input_tokens", usage["cached_tokens"]
            )
    except Exception:
        pass


def _messages_api_enabled(provider: str | None) -> bool:
    """Whether ``make_client`` returned an Anthropic Messages client
    for this provider (Bedrock / OpenRouter / DeepSeek opt into that
    transport via ``UAGENT_<PROVIDER>_API=messages``). The call
    surface follows the transport, so the sub-agent dispatchers ask
    the same helper the client factory consulted."""
    try:
        from ..runtime.tool_discovery import provider_messages_api_enabled

        return bool(provider_messages_api_enabled(provider))
    except Exception:
        return False


def _converse_api_enabled(provider: str | None) -> bool:
    """Whether ``make_client`` returned a boto3 Converse client for
    this provider (the default Bedrock route)."""
    try:
        from ..runtime.tool_discovery import provider_converse_api_enabled

        return bool(provider_converse_api_enabled(provider))
    except Exception:
        return False


def _record_sub_agent_span_response(span: Any, response: Any) -> None:
    """Attach a sub-agent round's response metadata to its chat span."""
    if span is None or response is None:
        return
    try:
        from ..runtime.observability.runtime import response_metadata_attributes

        for key, value in response_metadata_attributes(response).items():
            span.set_attribute(key, value)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Enums / Data classes
# ---------------------------------------------------------------------------


class PermissionLevel(str, Enum):
    NONE = "none"
    READ_ONLY = "read_only"
    PROPOSE_ONLY = "propose_only"
    # Only for ``parallel_edits``, which binds a worktree first.
    WORKTREE_WRITE = "worktree_write"


@dataclass
class ContextPack:
    current_goal: str
    current_state: str
    constraints: List[str] = field(default_factory=list)
    relevant_snippets: List[str] = field(default_factory=list)
    recent_errors: List[str] = field(default_factory=list)
    shared_context: Dict[str, Any] = field(default_factory=dict)
    structured_handoff: Optional[str] = None

    def to_json(self) -> str:
        if self.structured_handoff is not None:
            return self.structured_handoff
        value = dataclasses.asdict(self)
        value.pop("structured_handoff")
        return json.dumps(value, ensure_ascii=False, indent=2)


@dataclass
class SubAgentTask:
    run_id: str
    task_id: str
    agent_name: str
    parent_goal: str
    task: str
    context_pack: ContextPack
    scope_files: List[str] = field(default_factory=list)
    handoff_dispatch_id: Optional[str] = None


@dataclass
class AgentSpec:
    name: str
    description: str
    system_prompt: str
    permission_level: PermissionLevel = PermissionLevel.NONE
    allowed_tools: List[str] = field(default_factory=list)
    default_required_fields: List[str] = field(default_factory=list)
    default_response_mode: str = "json"
    default_model: str = ""
    # Whether the agent gets the user's and the project's instruction files.
    project_instructions: bool = True


def _instruction_files_prompt(scope_files: List[str]) -> str:
    """The instruction files a sub-agent starts with, for its system prompt.

    Those of the working directory, and what goes with the files it was asked
    to look at: an agent without tools never reads a file itself.
    """
    try:
        from ..runtime.nested_instructions import SubAgentInstructions
        from ..runtime.runtime_instructions import instructions_for_sub_agent

        text = instructions_for_sub_agent()
        given = SubAgentInstructions(text)
        for path in scope_files:
            text += given.for_call("read_file", {"filename": path})
    except Exception:
        return ""
    text = text.strip()
    if not text:
        return ""
    return (
        f"\n\n{text}\n\n# Your role\n\nThe instruction files say how to work here. "
        "Your role and the form of your answer stay as described in this prompt."
    )


def _run_scope_key() -> str:
    """The bound run scope's unique id, or "" outside a hosted run."""
    try:
        from ..runtime.identity_context import current_run_scope

        scope = current_run_scope()
    except Exception:
        return ""
    return scope.scope_id if scope is not None else ""


def _declared_agent_spec(agent_name: str) -> Optional[AgentSpec]:
    """Resolve a run-declared sub-agent (AG-UI ``agents``) to a spec.

    Declared definitions ride the bound run scope and are consulted
    only after the built-in and file-loaded roles.  The definition's
    tool list becomes the role allowlist — it narrows the safe
    read-only base set, it never widens it — its prompt is the
    system prompt, its model is the call's default model, and its
    answer comes back as plain text: the Claude shape, where the
    sub-agent's final message is the result.
    """
    try:
        from ..runtime.identity_context import current_run_scope

        scope = current_run_scope()
    except Exception:
        return None
    if scope is None:
        return None
    for declared in scope.sub_agents:
        if declared.name == agent_name:
            return AgentSpec(
                name=declared.name,
                description=declared.description,
                system_prompt=declared.prompt,
                permission_level=PermissionLevel.READ_ONLY,
                allowed_tools=list(declared.tools),
                default_response_mode="text",
                default_model=declared.model,
            )
    return None


# ---------------------------------------------------------------------------
# Duplicate-call guard and result cache
# ---------------------------------------------------------------------------


class DuplicateCallGuard:
    def __init__(self, max_repeats: int = 1, cache_dir: Optional[Path] = None) -> None:
        self.max_repeats = max_repeats
        self.counts: Dict[str, int] = {}
        self.cache_dir = cache_dir

    def fingerprint(
        self, agent_name: str, task: SubAgentTask, scope_key: str = ""
    ) -> str:
        if task.handoff_dispatch_id is not None:
            return self.dispatch_fingerprint(task.handoff_dispatch_id)
        payload: Dict[str, Any] = {
            "agent_name": agent_name,
            "parent_goal": task.parent_goal,
            "task": task.task,
            "scope_files": sorted(task.scope_files),
        }
        if scope_key:
            # Run-scoped calls (AG-UI declared agents): the guard is
            # shared process-wide, so without the run's key a later
            # run declaring the same name with the same task would
            # be blocked by an earlier run's identical call.
            payload["scope_key"] = scope_key
        normalized = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    @staticmethod
    def dispatch_fingerprint(dispatch_id: str) -> str:
        normalized = json.dumps(
            {"handoff_dispatch_id": dispatch_id},
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    def check_and_record(
        self, agent_name: str, task: SubAgentTask, scope_key: str = ""
    ) -> bool:
        fp = self.fingerprint(agent_name, task, scope_key)
        current = self.counts.get(fp, 0)
        if current >= self.max_repeats:
            return False
        self.counts[fp] = current + 1
        return True

    def release(self, agent_name: str, task: SubAgentTask, scope_key: str = "") -> None:
        fp = self.fingerprint(agent_name, task, scope_key)
        current = self.counts.get(fp, 0)
        if current > 1:
            self.counts[fp] = current - 1
        elif current == 1:
            self.counts.pop(fp, None)

    def get_cached(
        self, agent_name: str, task: SubAgentTask, scope_key: str = ""
    ) -> Optional[str]:
        if not self.cache_dir:
            return None
        fp = self.fingerprint(agent_name, task, scope_key)
        cache_file = self.cache_dir / f"{fp}.json"
        if cache_file.exists():
            try:
                return cache_file.read_text(encoding="utf-8")
            except Exception:
                return None
        return None

    def store_cache(
        self, agent_name: str, task: SubAgentTask, result: str, scope_key: str = ""
    ) -> None:
        if not self.cache_dir:
            return
        fp = self.fingerprint(agent_name, task, scope_key)
        cache_file = self.cache_dir / f"{fp}.json"
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(result, encoding="utf-8")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# TOOL_SPEC
# ---------------------------------------------------------------------------

TOOL_SPEC: Dict[str, Any] = {
    "load_order": 50,
    "type": "function",
    "x_parallel_safe": True,
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "run_sub_agent",
        "description": _(
            "tool.description",
            default="Execute a specialized or general-purpose sub-agent (planner, reviewer, summarizer, patch_designer, error_analyst, translator, or general) under the control of the parent orchestrator.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "sub-agent",
                "planner",
                "reviewer",
                "summarizer",
                "patch_designer",
                "patch",
                "code patch",
                "error_analyst",
                "debug",
                "error analysis",
                "debugging",
                "orchestrate",
                "translator",
                "translation",
                "localization",
                "general",
            ],
        ),
        "x_search_terms_en": [
            "sub-agent",
            "planner",
            "reviewer",
            "summarizer",
            "patch_designer",
            "patch",
            "code patch",
            "error_analyst",
            "debug",
            "error analysis",
            "debugging",
            "orchestrate",
            "translator",
            "translation",
            "localization",
            "general",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "agent_name": {
                    "type": "string",
                    "description": _(
                        "param.agent_name.description",
                        default="The name of the sub-agent to run. Built-in: planner, reviewer, summarizer, patch_designer, error_analyst, translator, general. Custom roles can be loaded from UAGENT_SUB_AGENT_ROLES_DIR.",
                    ),
                },
                "provider": {
                    "type": "string",
                    "description": _(
                        "param.provider.description",
                        default="Optional LLM provider override for this sub-agent (for example: openai, claude, gemini, deepseek).",
                    ),
                },
                "model": {
                    "type": "string",
                    "description": _(
                        "param.model.description",
                        default="Optional model/deployment override for this sub-agent provider.",
                    ),
                },
                "reasoning": {
                    "type": "string",
                    "enum": ["minimal", "low", "medium", "high", "xhigh", "max"],
                    "description": _(
                        "param.reasoning.description",
                        default="Optional unified reasoning level. Provider/model-specific parameters are normalized internally.",
                    ),
                },
                "task": {
                    "type": "string",
                    "description": _(
                        "param.task.description",
                        default="Specific instruction/task for the sub-agent to process.",
                    ),
                },
                "current_file": {
                    "type": "string",
                    "description": _(
                        "param.current_file.description",
                        default="(Optional) Limit the sub-agent's reasoning scope to this specific file.",
                    ),
                },
                "response_mode": {
                    "type": "string",
                    "enum": ["json", "text"],
                    "description": _(
                        "param.response_mode.description",
                        default="Output mode for the sub-agent.",
                    ),
                },
                "response_schema": {
                    "type": "object",
                    "description": _(
                        "param.response_schema.description",
                        default="Optional JSON Schema object for the expected response.",
                    ),
                },
                "required_fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": _(
                        "param.required_fields.description",
                        default="List of required fields in the JSON response.",
                    ),
                },
                "strict_output": {
                    "type": "boolean",
                    "description": _(
                        "param.strict_output.description",
                        default="Treat missing required fields or schema mismatch as errors.",
                    ),
                },
                "evidence_required": {
                    "type": "boolean",
                    "description": _(
                        "param.evidence_required.description",
                        default="Require evidence.",
                    ),
                },
                "evidence_min_items": {
                    "type": "integer",
                    "minimum": 0,
                    "description": _(
                        "param.evidence_min_items.description",
                        default="Minimum number of evidence items required.",
                    ),
                },
                "permission_level": {
                    "type": "string",
                    "enum": ["none", "read_only", "propose_only"],
                    "description": _(
                        "param.permission_level.description",
                        default="Sub-agent tool access. 'read_only' permits a limited local-read allowlist; 'propose_only' also returns a create_file proposal without creating or overwriting a file.",
                    ),
                },
                "cache_ttl": {
                    "type": "integer",
                    "minimum": 0,
                    "description": _(
                        "param.cache_ttl.description",
                        default="Cache TTL in seconds. 0 = no cache. Default 0.",
                    ),
                },
                "store_key": {
                    "type": "string",
                    "description": _(
                        "param.store_key.description",
                        default="Key to store this sub-agent's result in the shared context store for use by subsequent sub-agents.",
                    ),
                },
                "load_keys": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": _(
                        "param.load_keys.description",
                        default="List of keys to load from the shared context store. The corresponding values are injected into the sub-agent's ContextPack.",
                    ),
                },
                "parent_goal": {
                    "type": "string",
                    "description": _(
                        "param.parent_goal.description",
                        default="Override the parent agent's goal for this sub-agent invocation.",
                    ),
                },
                "timeout": {
                    "type": "integer",
                    "minimum": 0,
                    "description": _(
                        "param.timeout.description",
                        default="LLM call timeout in seconds. 0 = no timeout. Default 120.",
                    ),
                },
                "max_retries": {
                    "type": "integer",
                    "minimum": 0,
                    "description": _(
                        "param.max_retries.description",
                        default="Maximum number of retries on JSON parse or provider errors. Default 2.",
                    ),
                },
                "max_tool_turns": {
                    "type": "integer",
                    "minimum": 2,
                    "description": _(
                        "param.max_tool_turns.description",
                        default="Maximum LLM/tool turns inside one autonomous Sub-Agent round. Default 3.",
                    ),
                },
                "max_agent_rounds": {
                    "type": "integer",
                    "minimum": 1,
                    "description": _(
                        "param.max_agent_rounds.description",
                        default="Maximum autonomous work rounds including the initial round. Each round is completion-judged before another round is started. Default 3.",
                    ),
                },
                "completion_sentinel": {
                    "type": "boolean",
                    "description": _(
                        "param.completion_sentinel.description",
                        default="Use the Sub-Agent completion sentinel as the exclusive completion judge for each agent round. Default false; UAGENT_SUB_AGENT_SENTINEL can also enable it.",
                    ),
                },
                "completion_regex": {
                    "type": "string",
                    "description": _(
                        "param.completion_regex.description",
                        default="Optional regular expression checked against the latest Sub-Agent output before sentinel/Decision Provider/LLM judgment.",
                    ),
                },
            },
            "required": ["agent_name", "task"],
            "additionalProperties": False,
        },
    },
}

# Thread lock for parallel-safe os.environ manipulation in sub-agent
_SUB_AGENT_ENV_LOCK = Lock()
_SUB_AGENT_REASONING_OVERRIDE: ContextVar[str | None] = ContextVar(
    "sub_agent_reasoning_override", default=None
)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _max_output_tokens(model_name: str, provider: str, clamp: bool = False) -> int:
    """The output limit of one request; an agent with a worktree writes files."""
    in_worktree = current_workspace_context() is not None
    limit = 16000 if in_worktree else 4000
    if clamp or in_worktree:
        try:
            from uagent.llmcapa_util import clamp_max_tokens

            return clamp_max_tokens(limit, model_name, provider)
        except Exception:
            pass
    return limit


def _unloaded_tool_spec(name: str) -> Optional[dict[str, Any]]:
    """The schema of a file tool that the parent has not loaded.

    Reads this one module only: looking through all tools takes seconds, and
    this runs before every request.
    """
    from importlib import import_module

    from ._tool_load_util import is_tool_loadable

    module = import_module(f"{__package__}.{name}_tool")
    if not is_tool_loadable(module.TOOL_SPEC, module):
        return None
    function = module.TOOL_SPEC["function"]
    # Strict providers refuse the internal keys of a raw spec.
    keys = ("name", "description", "parameters")
    return {
        "type": "function",
        "function": {key: function[key] for key in keys if key in function},
    }


class EditorStopped(BaseException):
    """The user stopped the turn. No handler for failures may keep this."""


def _is_git_data(name: str) -> bool:
    """Whether a file or folder name is Git's own (also as a Windows short name)."""
    return re.fullmatch(r"\.git|git~\d+", name.rstrip(" ."), re.IGNORECASE) is not None


class SubAgentRunner:
    def __init__(self) -> None:
        self.duplicate_guard = DuplicateCallGuard(
            max_repeats=1, cache_dir=_DEFAULT_CACHE_DIR
        )
        self.specs: Dict[str, AgentSpec] = {
            "planner": AgentSpec(
                name="planner",
                description="Planning agent",
                permission_level=PermissionLevel.NONE,
                system_prompt=(
                    _(
                        "auto.6cb7e91442d0aa96",
                        default='You are a sub-agent specialized in planning. First understand the overall task, then analyze dependencies, and finally break it into executable steps.\n[Output format] Output must be JSON and strictly include these fields:\n  - status: always "completed"\n  - role: "planner"\n  - summary: Plan summary (1–2 sentences)\n  - assumptions: List of assumptions; explicitly state assumptions made due to missing information\n  - risks: List of risks and cautions\n  - next_actions: List of concrete next steps, each at an executable level\n[Edge cases] If information is insufficient, state that in assumptions and list the required additional information specifically. If the task is already complete, return an empty next_actions list.\n[Self-evaluation] Before output, check whether this plan can really complete the task; add missing items to assumptions or risks.\n[Token efficiency] Keep each field to the minimum necessary information and avoid verbose explanations.',
                    )
                ),
            ),
            "reviewer": AgentSpec(
                name="reviewer",
                description="Review agent",
                permission_level=PermissionLevel.NONE,
                system_prompt=(
                    _(
                        "auto.238f691c6304d301",
                        default='You are a sub-agent specialized in review. First understand the overall structure of the input, then inspect it across four axes—omissions, logical contradictions, risks, and opportunities for improvement—and finally report findings in priority order.\n[Output format] Strictly output JSON with:\n  - status: "completed" / "error" if the problem is fatal\n  - role: "reviewer"\n  - summary: Overall review (2–3 sentences)\n  - findings: List of discovered issues, each including severity: high/medium/low\n  - risks: Areas that may become problems in the future\n  - recommended_actions: List of proposed fixes\n[Edge cases] If there are no problems, return an empty findings list. If the input is empty or meaningless, set status to "error" and explain why in the message field.\n[Self-evaluation] For each finding, check whether it is truly a problem and not a false positive; move low-confidence items to risks.\n[Token efficiency] Group similar issues and list them in descending order of importance.',
                    )
                ),
            ),
            "summarizer": AgentSpec(
                name="summarizer",
                project_instructions=False,
                description="Summarization agent",
                permission_level=PermissionLevel.NONE,
                system_prompt=(
                    _(
                        "auto.da98c4c06ff99472",
                        default='You are a sub-agent specialized in summarization. First read the entire input, select information by importance, and finally output it in a structured form.\n[Output format] Strictly output JSON with:\n  - status: "completed"\n  - role: "summarizer"\n  - summary: Overall summary (1–3 sentences)\n  - key_points: List of important points, keeping each item specific and focused on one piece of information\n  - open_questions: Unresolved questions or items requiring confirmation\n[Edge cases] If the input is extremely short (such as one sentence), summary alone is sufficient and key_points may be omitted. Preserve technical terms as written.\n[Self-evaluation] Confirm that the summary accurately reflects the original intent and does not omit important information.\n[Token efficiency] Avoid verbosity; keep each key_point within 20 words.',
                    )
                ),
            ),
            "patch_designer": AgentSpec(
                name="patch_designer",
                description="Patch design agent",
                permission_level=PermissionLevel.NONE,
                system_prompt=(
                    _(
                        "auto.417eea12dad04caa",
                        default='You are a sub-agent specialized in designing code changes. First understand the current code, then design the smallest change that achieves the goal, and finally verify the scope of the change.\n[Output format] Strictly output JSON with:\n  - status: "completed"\n  - role: "patch_designer"\n  - summary: Change summary\n  - files: List of files to change\n  - changes: Specific changes for each file, clearly identifying additions, deletions, and modifications\n  - risks: Side effects and risks caused by the change\n  - validation_steps: Validation steps to run after the change\n[Edge cases] If no change is needed, set changes to an empty list and explain why in summary. If multiple approaches exist, list them in recommended order.\n[Self-evaluation] Check whether each change is truly necessary and whether a safer alternative exists.\n[Token efficiency] Explain the intent and location of changes concisely in natural language rather than unified diff format.',
                    )
                ),
            ),
            "error_analyst": AgentSpec(
                name="error_analyst",
                description="Error analysis agent",
                permission_level=PermissionLevel.NONE,
                system_prompt=(
                    _(
                        "auto.4651eaae39b1dbbb",
                        default='You are a sub-agent specialized in error analysis. First collect the error message and context, then isolate the cause (direct cause to root cause), and finally organize reproduction conditions and remedies.\n[Output format] Strictly output JSON with:\n  - status: "completed"\n  - role: "error_analyst"\n  - summary: Error summary\n  - root_cause: Explanation of the root cause\n  - evidence: List of facts supporting the judgment, such as error messages, logs, and stack traces\n  - proposed_actions: List of remedies, including concrete operating steps for each item\n[Edge cases] If the cause cannot be identified, set root_cause to "unknown" and list the additional information needed for investigation. If multiple causes are possible, list them in order of likelihood.\n[Self-evaluation] Confirm whether this analysis can reproduce the error and whether the proposed remedies will actually resolve it.\n[Token efficiency] Include only relevant excerpts in evidence; do not paste the full text.',
                    )
                ),
            ),
            "translator": AgentSpec(
                name="translator",
                project_instructions=False,
                description="Translation agent",
                permission_level=PermissionLevel.NONE,
                system_prompt=(
                    _(
                        "auto.c30a5aed7a2d7578",
                        default='You are a sub-agent specialized in translation. First understand the intent, terminology, and style of the source, then convert it into natural expressions in the target language, and finally check terminology consistency and placeholder preservation.\n[Output format] Strictly output JSON with:\n  - status: "completed"\n  - role: "translator"\n  - summary: Summary of the translation result\n  - source_lang: Source language (ISO 639-1, etc.)\n  - target_lang: Target language (ISO 639-1, etc.)\n  - translation: Translated text\n  - notes: Notes on terminology choices, ambiguity, or untranslated portions, only when needed\n[Edge cases] If the source mixes multiple languages, use the primary language as source_lang and describe mixed portions in notes. If a fragment cannot be translated, put the possible result in translation and explain why in notes.\n[Self-evaluation] Before output, confirm fidelity, naturalness, terminology consistency, and preservation of placeholders ({...} / __UAG_PROTECTED_0__, etc.).\n[Token efficiency] Do not duplicate the full source text outside translation.',
                    )
                ),
            ),
            "general": AgentSpec(
                name="general",
                description="General-purpose agent",
                permission_level=PermissionLevel.NONE,
                system_prompt=(
                    _(
                        "auto.924901d00f734fac",
                        default='You are a general-purpose task-processing agent. Process the given task flexibly without being constrained to a specific role.\n[Step-by-step reasoning] First understand the task objective and requirements, then determine the necessary information and tools, and finally output a structured result.\n[Output format] Output JSON containing:\n  - status: "completed"\n  - role: "general"\n  - summary: Summary of the processing result\n  - details: Detailed result, structured as appropriate for the task\n  - notes: Additional information or assumptions, only when needed\n[Edge cases] If the requirements are unclear, state that in notes and make the assumptions explicit. If the task cannot be performed, set status to "error" and explain why in summary.\n[Self-evaluation] Confirm that the output meets the task requirements and fill in any omissions before output.\n[Token efficiency] Keep details to the necessary information and avoid verbosity.',
                    )
                ),
            ),
        }
        ext_specs = self._load_external_roles()
        self.specs.update(ext_specs)
        self.specs[_EDITOR_ROLE] = AgentSpec(
            name=_EDITOR_ROLE,
            description="Makes one of several changes",
            system_prompt=_EDITOR_PROMPT,
            default_response_mode="text",
        )
        self._shared_store: Dict[str, Any] = {}
        self._pending_handoff_results: Dict[str, tuple[str, Dict[str, int], int]] = {}
        self._handoff_result_slots: set[str] = set()
        self._store_lock = Lock()
        self._total_usage: Dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        self._usage_by_model: Dict[tuple[str, str], Dict[str, int]] = {}
        self._usage_lock = Lock()

    def discard_pending_handoff_result(self, dispatch: SubAgentDispatch) -> bool:
        """Let the trusted host abandon an inactive, terminally failed dispatch.

        This is not a tool argument/action. Active calls cannot be discarded;
        abandoned IDs stay blocked so finished provider work is not repeated.
        """
        if not isinstance(dispatch, SubAgentDispatch):
            raise TypeError("dispatch must be trusted runtime input")
        dispatch_id = dispatch.dispatch_id
        fingerprint = self.duplicate_guard.dispatch_fingerprint(dispatch_id)
        with _SUB_AGENT_ENV_LOCK:
            if self.duplicate_guard.counts.get(fingerprint, 0):
                return False
            if dispatch_id not in self._pending_handoff_results:
                return False
            self._pending_handoff_results.pop(dispatch_id)
            self._handoff_result_slots.discard(dispatch_id)
            self.duplicate_guard.counts[fingerprint] = max(
                1, self.duplicate_guard.max_repeats
            )
            return True

    def publish_shared_result(self, store_key: str, result: str) -> None:
        """Publish an already-approved result to the shared Sub-Agent store."""
        if not store_key:
            return
        with self._store_lock:
            self._shared_store[store_key] = result

    # ------------------------------------------------------------------
    # Dynamic role generation
    # ------------------------------------------------------------------

    @staticmethod
    def _load_external_roles() -> Dict[str, AgentSpec]:
        dir_str = os.environ.get("UAGENT_SUB_AGENT_ROLES_DIR", "")
        roles_dir = Path(dir_str) if dir_str else _SUB_AGENT_ROLES_DIR
        specs: Dict[str, AgentSpec] = {}
        if not roles_dir.is_dir():
            return specs
        for json_file in sorted(roles_dir.glob("*.json")):
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                name = data.get("name", "")
                if not name:
                    continue
                spec = AgentSpec(
                    name=name,
                    description=data.get("description", ""),
                    system_prompt=data.get("system_prompt", ""),
                    permission_level=PermissionLevel.NONE,
                    allowed_tools=data.get("allowed_tools", []),
                    default_required_fields=data.get("default_required_fields", []),
                    default_response_mode=data.get("default_response_mode", "json"),
                    project_instructions=data.get("project_instructions") is not False,
                )
                specs[name] = spec
            except Exception:
                continue
        return specs

    # ------------------------------------------------------------------
    # Cost tracking
    # ------------------------------------------------------------------

    def _accumulate_usage(
        self,
        usage: Dict[str, int],
        *,
        provider: str = "",
        model_name: str = "",
    ) -> None:
        with self._usage_lock:
            for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                self._total_usage[k] += int(usage.get(k, 0) or 0)
            key = (str(provider or ""), str(model_name or ""))
            bucket = self._usage_by_model.setdefault(
                key,
                {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            )
            for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                bucket[k] += int(usage.get(k, 0) or 0)

    def get_total_usage(self) -> Dict[str, int]:
        with self._usage_lock:
            return dict(self._total_usage)

    def get_usage_by_model(self) -> Dict[tuple[str, str], Dict[str, int]]:
        """Cumulative usage split by (provider, model)."""
        with self._usage_lock:
            return {key: dict(bucket) for key, bucket in self._usage_by_model.items()}

    def get_total_cost_estimate(
        self,
        *,
        provider: str | None = None,
        model_name: str | None = None,
    ) -> Dict[str, Any] | None:
        """Estimate cumulative cost from tracked usage via llmcapa pricing.

        Each model's usage is priced at that model's rates: with
        ``model_name``, only that model's usage is priced; without it,
        every model's subtotal is priced separately and summed, so a
        multi-model history is never priced as a single model.
        """
        try:
            from uagent.llmcapa_util import estimate_cost
        except Exception:
            return None
        by_model = self.get_usage_by_model()
        selected = [
            (key, bucket)
            for key, bucket in by_model.items()
            if (not model_name or key[1] == model_name)
            and (not provider or key[0] == provider)
        ]
        if not selected:
            if model_name or provider:
                # A filter was given but no usage bucket matches it:
                # that model has no usage, so there is no cost to
                # report. Falling back to the cumulative totals would
                # price other models' usage at this model's rates.
                return None
            usage = self.get_total_usage()
            try:
                return estimate_cost(
                    int(usage.get("prompt_tokens", 0) or 0),
                    int(usage.get("completion_tokens", 0) or 0),
                    model_name,
                    provider,
                )
            except Exception:
                return None
        estimates: list[Dict[str, Any]] = []
        for (bucket_provider, bucket_model), bucket in selected:
            try:
                est = estimate_cost(
                    int(bucket.get("prompt_tokens", 0) or 0),
                    int(bucket.get("completion_tokens", 0) or 0),
                    bucket_model or model_name,
                    bucket_provider or provider,
                )
            except Exception:
                est = None
            if est:
                estimates.append(est)
        if not estimates:
            return None
        if len(estimates) == 1:
            return estimates[0]
        return {
            "cost": sum(float(est.get("cost") or 0) for est in estimates),
            "currency": estimates[0].get("currency", "USD"),
        }

    @staticmethod
    def _usage_with_cost(
        usage: Dict[str, int],
        *,
        provider: str | None = None,
        model_name: str | None = None,
    ) -> Dict[str, Any]:
        out: Dict[str, Any] = dict(usage or {})
        try:
            from uagent.llmcapa_util import estimate_cost

            est = estimate_cost(
                int(out.get("prompt_tokens", 0) or 0),
                int(out.get("completion_tokens", 0) or 0),
                model_name,
                provider,
            )
            if est:
                out["estimated_cost"] = est.get("cost")
                out["currency"] = est.get("currency", "USD")
        except Exception:
            pass
        return out

    def reset_usage(self) -> None:
        with self._usage_lock:
            for k in self._total_usage:
                self._total_usage[k] = 0
            self._usage_by_model.clear()

    # ------------------------------------------------------------------
    # Persistent log
    # ------------------------------------------------------------------

    def _write_log(
        self,
        agent_name: str,
        task: Optional[SubAgentTask],
        result: str,
        status: str,
        *,
        retries: int = 0,
        error: str = "",
        usage: Optional[Dict[str, int]] = None,
    ) -> None:
        log_dir_str = os.environ.get("UAGENT_SUB_AGENT_LOG_DIR", "")
        log_dir = Path(log_dir_str) if log_dir_str else _SUB_AGENT_LOG_DIR
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            today = now_utc.strftime("%Y%m%d")
            log_file = log_dir / f"subagent_{today}.jsonl"
            entry: Dict[str, Any] = {
                "timestamp": now_utc.isoformat(),
                "agent_name": agent_name,
                "status": status,
                "retries": retries,
            }
            if error:
                entry["error"] = error[:500]
            if usage:
                entry["usage"] = usage
            if task is not None:
                entry["run_id"] = task.run_id
                if task.handoff_dispatch_id is not None:
                    entry["dispatch_id"] = task.handoff_dispatch_id
                else:
                    entry["parent_goal"] = task.parent_goal
                    entry["task_preview"] = task.task[:300]
            if result and (task is None or task.handoff_dispatch_id is None):
                entry["result_preview"] = result[:1000]
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _infer_status(self, result: str) -> str:
        if result.startswith('{"status":"error"'):
            return _("status.error", default="error")
        if result.startswith('{"status":"blocked"'):
            return _("status.blocked", default="blocked")
        if result.startswith('{"status":"completed"'):
            return "completed"
        try:
            obj = json.loads(result)
            if isinstance(obj, dict):
                return obj.get("status", "completed")
        except Exception:
            pass
        return "completed"

    # ------------------------------------------------------------------
    # PermissionLevel support (shared)
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_permission_level(permission_level: Any) -> str:
        if isinstance(permission_level, PermissionLevel):
            return permission_level.value
        try:
            return PermissionLevel(
                str(permission_level or "none").strip().lower()
            ).value
        except ValueError:
            # Unknown values fail closed; they must never widen tool access.
            return PermissionLevel.NONE.value

    @staticmethod
    def _permission_visible_tool_names(
        permission_level: str, spec: Optional[AgentSpec] = None
    ) -> set[str]:
        level = SubAgentRunner._normalize_permission_level(permission_level)
        if level == PermissionLevel.NONE.value:
            return set()

        names = set(_SUB_AGENT_READ_ONLY_TOOLS)
        if level == PermissionLevel.PROPOSE_ONLY.value:
            names.update(_SUB_AGENT_PROPOSAL_TOOLS)
        elif level == PermissionLevel.WORKTREE_WRITE.value:
            names = set(_SUB_AGENT_WORKTREE_READ_TOOLS | _SUB_AGENT_WORKTREE_TOOLS)
        role_allowlist = (
            {str(name) for name in (spec.allowed_tools or []) if name}
            if spec
            else set()
        )
        if role_allowlist:
            names.intersection_update(role_allowlist)
        return names

    def _tool_permission_decision(
        self,
        tool_name: str,
        args: Dict[str, Any],
        permission_level: str,
        spec: Optional[AgentSpec] = None,
    ) -> tuple[str, str]:
        """Return (allow|proposal|deny, explanation), failing closed."""
        level = self._normalize_permission_level(permission_level)
        if level == PermissionLevel.NONE.value:
            return "deny", "tool execution is disabled"

        role_allowlist = (
            {str(name) for name in (spec.allowed_tools or []) if name}
            if spec
            else set()
        )
        if role_allowlist and tool_name not in role_allowlist:
            return "deny", "tool is not in this role's allowlist"

        try:
            from .tool_policy import SideEffect, policy_for

            policy = policy_for(tool_name, args)
        except Exception:
            return "deny", "tool policy could not be determined"

        if level == PermissionLevel.WORKTREE_WRITE.value:
            return self._worktree_decision(tool_name, args)

        if (
            tool_name in _SUB_AGENT_READ_ONLY_TOOLS
            and policy.side_effect is SideEffect.READ_ONLY
        ):
            return "allow", "read-only tool"

        if (
            level == PermissionLevel.PROPOSE_ONLY.value
            and tool_name in _SUB_AGENT_PROPOSAL_TOOLS
        ):
            if bool(args.get("overwrite", False)):
                return "deny", "file-overwrite proposals are not permitted"
            if not str(args.get("filename") or "").strip():
                return "deny", "a proposed new file requires a filename"
            if "content" not in args:
                return "deny", "a proposed new file requires content"
            # Proposal mode records intent for the Sub-Agent only. It never
            # invokes create_file or writes to the filesystem.
            return "proposal", "new-file proposal; not executed"

        return "deny", f"{level} does not permit this tool operation"

    @staticmethod
    def _worktree_decision(tool_name: str, args: Dict[str, Any]) -> tuple[str, str]:
        """Keep a "worktree_write" agent inside its worktree, failing closed."""
        from .path_alias_shared import _WORKDIR_FIELD_NAMES

        context = current_workspace_context()
        if context is None or context.mode != "worktree":
            return "deny", "this permission level needs a worktree"
        writes = tool_name in _SUB_AGENT_WORKTREE_TOOLS
        if not writes and tool_name not in _SUB_AGENT_WORKTREE_READ_TOOLS:
            return "deny", "worktree_write does not permit this tool operation"

        paths: list[str] = []
        for key, value in args.items():
            if key in _WORKDIR_FIELD_NAMES:
                paths += [
                    str(v) for v in (value if isinstance(value, list) else [value])
                ]
        if tool_name == "apply_patch":
            from .apply_patch_tool import patch_targets

            try:
                paths += patch_targets(args)
            except Exception as exc:
                return "deny", f"the patch could not be read: {exc}"
        for path in paths:
            if not path or path == "None":
                continue
            try:
                resolved = Path(resolve_workspace_path(path)).resolve()
                inside = resolved.relative_to(context.root)
            except (OSError, RuntimeError, ValueError):
                return "deny", (
                    f"{path} is outside your worktree; use a path relative to "
                    f"{context.root}"
                )
            if any(_is_git_data(part) for part in inside.parts):
                return "deny", "Git's own data must not be used"
            if tool_name == "replace_in_file" and resolved.is_dir():
                return "deny", "replace_in_file needs one file, not a folder"
        return "allow", "inside the worktree"

    def _build_tool_list_prompt(
        self,
        permission_level: str,
        spec: Optional[AgentSpec] = None,
        *,
        text_calls: bool = False,
    ) -> str:
        names = self._permission_visible_tool_names(permission_level, spec)
        if not names:
            return ""
        listed = ", ".join(f"`{name}`" for name in sorted(names))
        prompt = (
            "\n\n[Available tools]\n"
            f"Only these tools may be used: {listed}.\n"
            'Request a tool with {tool_name}(arg1="value", arg2=123). '
            "All other tools and side effects are denied."
        )
        level = self._normalize_permission_level(permission_level)
        if level == PermissionLevel.WORKTREE_WRITE.value:
            return self._worktree_prompt(
                self._native_tool_specs(spec, permission_level), text_calls
            )
        if (
            self._normalize_permission_level(permission_level)
            == PermissionLevel.PROPOSE_ONLY.value
            and "create_file" in names
        ):
            prompt += (
                " A `create_file` call is only a proposal returned to you; it is "
                "not executed and does not create or overwrite a file."
            )
        return prompt

    @staticmethod
    def _worktree_prompt(tool_specs: list[dict[str, Any]], text_calls: bool) -> str:
        """Tools and rules of a "worktree_write" agent.

        The providers without native tool calls get the schemas here, and a
        JSON form: file contents do not fit into ``tool(arg="value")``.
        """
        context = current_workspace_context()
        root = str(context.root) if context is not None else ""
        listed = ", ".join(f"`{item['function']['name']}`" for item in tool_specs)
        prompt = (
            "\n\n[Your worktree]\n"
            f"You work in a Git worktree of your own: {root}\n"
            "Create and edit the files there; do not only describe the changes. "
            "Use paths relative to it. Paths outside it are refused.\n"
            "`replace_in_file` only previews unless you pass preview=false, and "
            "`apply_patch` only checks unless you pass dry_run=false.\n"
            "You cannot run commands or tests. Say in your answer what you "
            "changed and what should be tested. Do not claim that you tested it.\n"
            f"\n[Available tools]\nOnly these tools may be used: {listed}."
        )
        if not text_calls:
            return prompt
        schemas = [
            {
                "name": item["function"]["name"],
                "description": item["function"].get("description", ""),
                "parameters": item["function"].get("parameters", {}),
            }
            for item in tool_specs
        ]
        return (
            prompt + "\nTo call a tool, write one JSON object between these tags. "
            "You can write several calls in one answer; they run in order.\n"
            "<tool_call>\n"
            '{"name": "create_file", "arguments": {"filename": "a.txt", '
            '"content": "line 1\\nline 2\\n"}}\n'
            "</tool_call>\n"
            "Schemas:\n" + json.dumps(schemas, ensure_ascii=False)
        )

    def _run_permissioned_tool(
        self,
        tool_name: str,
        args: Dict[str, Any],
        permission_level: str,
        agent_name: str = "",
        spec: Optional[AgentSpec] = None,
    ) -> tuple[str, str]:
        self._check_job_active()
        if tool_name == _INVALID_TOOL_CALL:
            return str(args.get("message") or "invalid tool call"), "failed"
        level = self._normalize_permission_level(permission_level)
        if level == PermissionLevel.WORKTREE_WRITE.value:
            # Judge the paths that the tool will really get.
            from .path_alias_shared import resolve_tool_args

            args = resolve_tool_args(args)
        decision, reason = self._tool_permission_decision(
            tool_name, args, permission_level, spec
        )
        if decision == "deny":
            return (
                json.dumps(
                    {
                        "status": "blocked",
                        "reason": "permission_denied",
                        "message": reason,
                    },
                    ensure_ascii=False,
                ),
                "blocked",
            )
        if decision == "proposal":
            return (
                json.dumps(
                    {
                        "status": "proposed",
                        "executed": False,
                        "tool": tool_name,
                        "message": reason,
                        "arguments": args,
                    },
                    ensure_ascii=False,
                    default=str,
                ),
                "proposed",
            )

        from . import run_tool

        cb = get_callbacks()
        if cb and getattr(cb, "set_status", None):
            cb.set_status(True, f"sub-agent:{agent_name}:tool:{tool_name}")
        try:
            result = run_tool(tool_name, args)
        finally:
            if cb and getattr(cb, "set_status", None):
                cb.set_status(True, f"Sub-Agent ({agent_name})")
        self._check_job_active()
        result_text = str(result)
        if (
            result_text.startswith("[tool error]")
            or result_text.startswith("[tool policy]")
            or result_text.startswith("[tool runtime error]")
            or '"status":"blocked"' in result_text
        ):
            return result_text, "failed"
        return result_text, "success"

    def _annotate_human_ask(
        self, tool_name: str, args: Dict[str, Any], agent_name: str
    ) -> Dict[str, Any]:
        """Identify confirmation prompts originating from a sub-agent."""
        if tool_name != "human_ask" or not agent_name:
            return args
        out = dict(args)
        message = str(out.get("message") or "")
        prefix = _(
            "subagent.human_ask_prefix",
            default="[Sub-agent %(agent)s] Human confirmation request:\n",
        ) % {"agent": agent_name}
        if not message.startswith(prefix):
            out["message"] = prefix + message
        return out

    @staticmethod
    def _check_job_active() -> None:
        """Cooperatively enforce cancellation and absolute deadlines."""
        stop = _EDITOR_STOP.get()
        if stop is not None and stop.is_set():
            raise EditorStopped
        job_context = get_current_sub_agent_job()
        if job_context is not None:
            job_context.raise_if_cancelled()

    @staticmethod
    def _job_call_timeout(timeout: int | float) -> float:
        """Clamp one provider request to the background Job's remaining deadline."""
        job_context = get_current_sub_agent_job()
        normal_timeout = float(timeout)
        if job_context is None:
            return normal_timeout
        job_context.raise_if_cancelled()
        remaining = job_context.remaining
        if remaining is None:
            return normal_timeout
        if remaining <= 0:
            job_context.raise_if_cancelled()
        return min(normal_timeout, remaining) if normal_timeout > 0 else remaining

    def _execute_tool_calls(
        self,
        text: str,
        permission_level: str,
        agent_name: str = "",
        spec: Optional[AgentSpec] = None,
    ) -> List[str]:
        """Parse tool call patterns and execute them, returning result strings."""
        if (
            self._normalize_permission_level(permission_level)
            == PermissionLevel.NONE.value
        ):
            return []
        results: List[str] = []
        for tool_name, args in self._parse_text_tool_calls(text, permission_level):
            self._check_job_active()
            try:
                result, status = self._run_permissioned_tool(
                    tool_name, args, permission_level, agent_name, spec
                )
                results.append(f"[tool:{tool_name} {status}]\n{result}")
            except Exception as exc:
                results.append(f"[tool:{tool_name} error: {exc}]")
        return results

    def _parse_text_tool_calls(
        self, text: str, permission_level: str
    ) -> list[tuple[str, Dict[str, Any]]]:
        """Parse the calls in an answer, in the form this permission level uses."""
        if (
            self._normalize_permission_level(permission_level)
            != PermissionLevel.WORKTREE_WRITE.value
        ):
            return self._parse_compat_tool_calls(text)
        parsed: list[tuple[str, Dict[str, Any]]] = []
        decoder = json.JSONDecoder(strict=False)
        tag = "<tool_call>"
        position = text.find(tag)
        while position >= 0:
            start = position + len(tag)
            while start < len(text) and text[start].isspace():
                start += 1
            try:
                call, start = decoder.raw_decode(text, start)
                name, args = str(call["name"]), call.get("arguments") or {}
                if not isinstance(args, dict):
                    raise ValueError("arguments must be an object")
                parsed.append((name, args))
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                message = (
                    "The call was not run: it is not one complete JSON object "
                    f"({exc}). If it was cut off, write less in one call."
                )
                parsed.append((_INVALID_TOOL_CALL, {"message": message}))
            # Continue after the JSON: file contents may hold the tag, too.
            position = text.find(tag, start)
        return parsed

    def _parse_compat_tool_calls(self, text: str) -> list[tuple[str, Dict[str, Any]]]:
        """Parse compatibility-format calls without executing them."""
        pattern = r"(\w+)\s*\(\s*([^)]*)\s*\)"
        seen_signatures: set[str] = set()
        parsed: list[tuple[str, Dict[str, Any]]] = []
        for match in re.finditer(pattern, text):
            self._check_job_active()
            tool_name = match.group(1)
            args_str = match.group(2)
            signature = f"{tool_name}({args_str.strip()})"
            if signature in seen_signatures:
                continue
            seen_signatures.add(signature)
            args: Dict[str, Any] = {}
            for arg_match in re.finditer(
                r'(\w+)\s*=\s*(?:"([^"]*)"|(\d+(?:\.\d+)?)|(True|False)|(None))',
                args_str,
            ):
                key = arg_match.group(1)
                raw = arg_match.group(2)
                if raw is not None:
                    args[key] = raw
                elif arg_match.group(3) is not None:
                    raw_num = arg_match.group(3)
                    args[key] = int(raw_num) if "." not in raw_num else float(raw_num)
                elif arg_match.group(4) is not None:
                    args[key] = arg_match.group(4) == "True"
                elif arg_match.group(5) is not None:
                    args[key] = None
            parsed.append((tool_name, args))
        return parsed

    def _parse_and_execute_tools(
        self,
        text: str,
        permission_level: str,
        agent_name: str = "",
        spec: Optional[AgentSpec] = None,
    ) -> str:
        """Compatibility execution for providers without native tool calls."""
        results = self._execute_tool_calls(text, permission_level, agent_name, spec)
        if results:
            return text + "\n\n---\nTool execution result:\n" + "\n\n".join(results)
        return text

    def _native_tool_specs(
        self, spec: Optional[AgentSpec], permission_level: str
    ) -> list[dict[str, Any]]:
        """The schemas of the allowed tools, loaded by the parent or not.

        With a tool catalog the parent starts with a few tools only, and a
        sub-agent has no catalog to load the others from.
        """
        from . import get_tool_specs
        from ..runtime.execution_broker import current_sandbox_enabled

        allowed = self._permission_visible_tool_names(permission_level, spec)
        visible = [
            item
            for item in get_tool_specs()
            if str(item.get("function", {}).get("name", "")) in allowed
        ]
        if current_sandbox_enabled():
            # Only the tools of the sandbox worker can run.
            return visible
        missing = allowed - {item["function"]["name"] for item in visible}
        added = [_unloaded_tool_spec(name) for name in sorted(missing)]
        return visible + [item for item in added if item is not None]

    def _call_responses_with_tools(
        self,
        client: Any,
        model_name: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tool_specs: list[dict[str, Any]],
        timeout: int,
        provider: str,
    ) -> tuple[str, list[dict[str, Any]], Dict[str, int]]:
        """Call the OpenAI/Azure Responses API with native tools."""
        from ..providers.llm_openai_responses import build_responses_request
        from ..providers.responses_common import parse_responses_response

        instructions, input_items, response_tools = build_responses_request(
            [{"role": "system", "content": system_prompt}] + messages,
            send_tools_this_round=bool(tool_specs),
            provider=provider,
            tool_specs=tool_specs,
        )
        reasoning = (
            str(
                _SUB_AGENT_REASONING_OVERRIDE.get()
                or os.environ.get("UAGENT_REASONING", "")
                or ""
            )
            .strip()
            .lower()
        )
        kwargs: Dict[str, Any] = {
            "model": model_name,
            "instructions": instructions or system_prompt,
            "input": input_items,
            "tools": response_tools or [],
        }
        if reasoning in {"minimal", "low", "medium", "high", "xhigh", "max"}:
            try:
                from ..llmcapa_util import get_reasoning_effort_values

                valid = get_reasoning_effort_values(model_name, provider) or []
                if valid:
                    order = ["minimal", "low", "medium", "high", "xhigh", "max"]
                    requested_index = order.index(reasoning)
                    effort = min(
                        valid,
                        key=lambda value: abs(
                            order.index(str(value).lower())
                            if str(value).lower() in order
                            else requested_index - requested_index
                        ),
                    )
                    kwargs["reasoning"] = {"effort": effort}
            except Exception:
                pass
        if timeout > 0:
            kwargs["timeout"] = timeout
        with _sub_agent_chat_span(provider, model_name) as span:
            response = client.responses.create(**kwargs)
            text, _reasoning, calls, _response_id, _items = parse_responses_response(
                response
            )
            usage_obj = getattr(response, "usage", None)
            usage = {
                "prompt_tokens": getattr(usage_obj, "input_tokens", 0) or 0,
                "completion_tokens": getattr(usage_obj, "output_tokens", 0) or 0,
                "total_tokens": getattr(usage_obj, "total_tokens", 0) or 0,
                **_cached_part(
                    openai_compatible_usage_to_dict(
                        usage_obj, responses=True, provider=provider
                    )
                ),
            }
            _record_round_usage(span, usage)
            _record_sub_agent_span_response(span, response)
            return text or "", calls, usage

    def _call_openai_with_tools(
        self,
        client: Any,
        model_name: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tool_specs: list[dict[str, Any]],
        timeout: int,
        provider: str = "",
    ) -> tuple[str, list[dict[str, Any]], Dict[str, int]]:
        """Make one OpenAI-compatible native function-calling request."""
        kwargs: Dict[str, Any] = {
            "model": model_name,
            "messages": [{"role": "system", "content": system_prompt}] + messages,
        }
        if tool_specs:
            kwargs["tools"] = tool_specs
            kwargs["tool_choice"] = "auto"
        model_lower = str(model_name or "").lower()
        modern = model_lower.startswith("gpt-5") or re.match(
            r"^o[1-4](?:[-.]|$)", model_lower
        )
        kwargs["max_completion_tokens" if modern else "max_tokens"] = (
            _max_output_tokens(model_name, provider)
        )
        if not modern:
            kwargs["temperature"] = 0.2
        if timeout > 0:
            kwargs["timeout"] = timeout
        with _sub_agent_chat_span(provider, model_name) as span:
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
            usage_obj = getattr(response, "usage", None)
            usage = {
                "prompt_tokens": getattr(usage_obj, "prompt_tokens", 0) or 0,
                "completion_tokens": getattr(usage_obj, "completion_tokens", 0) or 0,
                "total_tokens": getattr(usage_obj, "total_tokens", 0) or 0,
                **_cached_part(
                    openai_compatible_usage_to_dict(
                        usage_obj, responses=False, provider=provider
                    )
                ),
            }
            _record_round_usage(span, usage)
            _record_sub_agent_span_response(span, response)
            return getattr(message, "content", None) or "", calls, usage

    # ------------------------------------------------------------------
    # Prompt building
    # ------------------------------------------------------------------

    def _build_structured_prompt(
        self,
        base_prompt: str,
        response_mode: Optional[str],
        response_schema: Optional[Dict[str, Any]],
        required_fields: Optional[List[str]],
        strict_output: bool,
        evidence_required: bool,
        evidence_min_items: int,
    ) -> str:
        parts = [base_prompt]
        if response_mode:
            parts.append("\n\nresponse_mode: " + response_mode)
        if response_schema:
            parts.append(
                "\n\nresponse_schema:\n"
                + json.dumps(response_schema, ensure_ascii=False, indent=2)
            )
        if required_fields:
            parts.append("\n\nrequired_fields: " + ", ".join(required_fields))
        if strict_output:
            parts.append("\n\nstrict_output: true")
        if evidence_required:
            parts.append(
                f"\n\nevidence_required: true (min_items={evidence_min_items})"
            )
        return "".join(parts)

    def _validate_structured_output(
        self,
        result_obj: Dict[str, Any],
        required_fields: Optional[List[str]],
        strict_output: bool,
        evidence_required: bool,
        evidence_min_items: int,
    ) -> Optional[str]:
        if required_fields:
            missing = [f for f in required_fields if f not in result_obj]
            if missing and strict_output:
                return f"Missing required fields: {', '.join(missing)}"
        if evidence_required:
            evidence = result_obj.get("evidence")
            if not isinstance(evidence, list) or len(evidence) < evidence_min_items:
                return f"Evidence must contain at least {evidence_min_items} items."
        return None

    def _wrap_error(self, message: str) -> str:
        return json.dumps({"status": "error", "message": message}, ensure_ascii=False)

    def _wrap_incomplete(
        self,
        *,
        reason: str,
        agent_rounds: int,
        partial_result: str,
    ) -> str:
        messages = {
            "max_rounds": "Sub-Agent reached max_agent_rounds before completion.",
            "tool_budget_exhausted": "Sub-Agent requested a tool on its final turn and could not produce a final answer.",
            "empty_output": "Sub-Agent returned no content; stopping before another completion check.",
            "no_progress": "Sub-Agent repeated the same result without new tool evidence.",
            "sentinel_invalid": (
                "Sub-Agent completion sentinel was missing or invalid."
            ),
            "stopped": "Sub-Agent stopped before completion.",
            "user_exit": "Sub-Agent was stopped by the user before completion.",
        }
        partial: Any = partial_result
        try:
            partial = json.loads(partial_result)
        except Exception:
            pass
        return json.dumps(
            {
                "status": "blocked",
                "reason": reason,
                "message": messages.get(
                    reason,
                    f"Sub-Agent stopped before completion: {reason}",
                ),
                "agent_rounds": int(agent_rounds),
                "partial_result": partial,
            },
            ensure_ascii=False,
        )

    def _load_current_file_snippets(
        self,
        current_file: Optional[str],
        *,
        max_chars: int = 20000,
    ) -> List[str]:
        if not current_file:
            return []
        try:
            text = Path(current_file).read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            return [
                f"current_file: {current_file}",
                f"[failed to read file: {exc}]",
            ]
        if len(text) > max_chars:
            text = text[:max_chars] + "\n...[truncated]"
        return [
            f"current_file: {current_file}\n{text}",
        ]

    def _build_user_prompt(
        self,
        task_text: str,
        context_pack: ContextPack,
        scope_files: List[str],
    ) -> str:
        if context_pack.structured_handoff is not None:
            return "[context_pack]\n" + context_pack.to_json()
        parts = [task_text.strip(), "[context_pack]\n" + context_pack.to_json()]
        if scope_files:
            parts.append(
                "[scope_files]\n" + "\n".join(f"- {path}" for path in scope_files)
            )
        return "\n\n".join(part for part in parts if part)

    # ------------------------------------------------------------------
    # LLM call
    # ------------------------------------------------------------------

    def _call_llm_single_round(
        self,
        provider: str,
        client: Any,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        timeout: int = 120,
    ) -> tuple[str, Dict[str, int]]:
        from ..providers.llm_grok import is_xai_sdk_client

        max_tokens = _max_output_tokens(model_name, provider, clamp=True)

        if provider == "grok" and is_xai_sdk_client(client):
            # The default Grok client is the xAI SDK (gRPC), which has no
            # chat.completions. It carries its own timeout; one cannot be
            # passed per request.
            from ..providers.llm_grok import simple_xai_response

            response = simple_xai_response(
                client,
                model_name,
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=max_tokens,
                temperature=0.2,
            )
            counts = xai_usage_to_dict(getattr(response, "usage", None))
            usage: Dict[str, int] = {}
            if counts:
                pt = counts.get("input_tokens", 0)
                ct = counts.get("output_tokens", 0)
                usage = {
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "total_tokens": counts.get("total_tokens", pt + ct),
                    **_cached_part(counts),
                }
            return (getattr(response, "content", None) or "", usage)

        if provider in ("gemini", "vertexai"):
            from google.genai import types as gemini_types

            config_kw: Dict[str, Any] = dict(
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
                config_kw["timeout"] = timeout
            response = client.models.generate_content(
                model=model_name,
                contents=user_prompt,
                config=gemini_types.GenerateContentConfig(**config_kw),
            )
            usage: Dict[str, int] = {}
            if hasattr(response, "usage_metadata") and response.usage_metadata:
                meta = response.usage_metadata
                pt = getattr(meta, "prompt_token_count", 0) or 0
                ct = getattr(meta, "candidates_token_count", 0) or 0
                # Thoughts tokens are generated output but are not part of
                # candidates_token_count; the reported total includes them.
                thoughts = getattr(meta, "thoughts_token_count", 0) or 0
                reported_total = getattr(meta, "total_token_count", 0) or 0
                usage = {
                    "prompt_tokens": pt,
                    "completion_tokens": ct + thoughts,
                    "total_tokens": reported_total or (pt + ct + thoughts),
                    **_cached_part(gemini_usage_to_dict(meta)),
                }
            return (response.text or "", usage)

        elif _converse_api_enabled(provider):
            from ..providers.llm_bedrock_converse import (
                bedrock_converse_simple_text,
            )

            return bedrock_converse_simple_text(
                client,
                model_name,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                max_tokens=max_tokens,
                temperature=0.2,
            )

        elif provider == "claude" or _messages_api_enabled(provider):
            kwargs: Dict[str, Any] = dict(
                model=model_name,
                max_tokens=max_tokens,
                system=system_prompt,
                messages=[{"role": "user", "content": user_prompt}],
            )
            # Anthropic SDK 2.x (incl. AnthropicBedrock) removed the
            # sampling parameters from Messages.create; pass temperature
            # only when the client's signature still accepts it, matching
            # the signature-aware omission in providers/llm_claude.py.
            try:
                from ..providers.llm_claude import _messages_create_accepts

                accepts_temperature = _messages_create_accepts(client, "temperature")
            except Exception:
                accepts_temperature = True
            if accepts_temperature:
                kwargs["temperature"] = 0.2
            if timeout > 0:
                kwargs["timeout"] = timeout
            response = client.messages.create(**kwargs)
            usage: Dict[str, int] = {}
            if hasattr(response, "usage") and response.usage:
                it = getattr(response.usage, "input_tokens", 0) or 0
                # Cache reads/creations are input tokens billed separately;
                # input_tokens alone excludes them.
                it += getattr(response.usage, "cache_read_input_tokens", 0) or 0
                it += getattr(response.usage, "cache_creation_input_tokens", 0) or 0
                ot = getattr(response.usage, "output_tokens", 0) or 0
                usage = {
                    "prompt_tokens": it,
                    "completion_tokens": ot,
                    "total_tokens": it + ot,
                    **_cached_part(anthropic_usage_to_dict(response.usage)),
                }
            return (response.content[0].text or "", usage)

        else:
            kwargs: Dict[str, Any] = dict(
                model=model_name,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
            # Keep token-parameter selection separate from reasoning-model
            # temperature compatibility: recent non-reasoning GPT models also
            # accept max_completion_tokens.
            from ..llmcapa_util import (
                openai_is_reasoning_model,
                openai_uses_max_completion_tokens,
            )

            _modern_openai_model = openai_uses_max_completion_tokens(
                model_name, provider
            )
            if not openai_is_reasoning_model(model_name, provider):
                kwargs["temperature"] = 0.2
            # Recent OpenAI GPT/o-series models use ``max_completion_tokens``.
            # Keep the legacy name for older chat-completions models and other
            # OpenAI-compatible providers.
            if _modern_openai_model:
                kwargs["max_completion_tokens"] = max_tokens
            else:
                kwargs["max_tokens"] = max_tokens
            if timeout > 0:
                kwargs["timeout"] = timeout
            response = client.chat.completions.create(**kwargs)
            usage: Dict[str, int] = {}
            if hasattr(response, "usage") and response.usage:
                usage = {
                    "prompt_tokens": getattr(response.usage, "prompt_tokens", 0) or 0,
                    "completion_tokens": getattr(response.usage, "completion_tokens", 0)
                    or 0,
                    "total_tokens": getattr(response.usage, "total_tokens", 0) or 0,
                    **_cached_part(
                        openai_compatible_usage_to_dict(
                            response.usage, responses=False, provider=provider
                        )
                    ),
                }
            return (response.choices[0].message.content or "", usage)

    # ------------------------------------------------------------------
    # Main execution
    # ------------------------------------------------------------------

    def run(
        self,
        agent_name: str,
        task_text: str,
        provider: Optional[str] = None,
        model_name: Optional[str] = None,
        current_file: Optional[str] = None,
        response_mode: Optional[str] = None,
        response_schema: Optional[Dict[str, Any]] = None,
        required_fields: Optional[List[str]] = None,
        strict_output: bool = False,
        evidence_required: bool = False,
        evidence_min_items: int = 0,
        permission_level: str = "none",
        cache_ttl: int = 0,
        store_key: Optional[str] = None,
        load_keys: Optional[List[str]] = None,
        parent_goal: Optional[str] = None,
        timeout: int = 120,
        max_retries: int = 2,
        max_tool_turns: int = 3,
        max_agent_rounds: int = 3,
        completion_sentinel: bool = False,
        completion_regex: str = "",
        shared_context: Optional[Dict[str, Any]] = None,
        handoff_dispatch: Optional[SubAgentDispatch] = None,
    ) -> str:
        self._check_job_active()
        if handoff_dispatch is not None:
            if not isinstance(handoff_dispatch, SubAgentDispatch):
                raise TypeError("handoff_dispatch must be trusted runtime input")
            if task_text != handoff_dispatch.objective:
                raise ValueError("task must match the captured dispatch objective")
        permission_level = self._normalize_permission_level(permission_level)
        in_worktree = permission_level == PermissionLevel.WORKTREE_WRITE.value
        workspace = current_workspace_context() if in_worktree else None
        if in_worktree and workspace is None:
            return self._wrap_error("worktree_write needs a worktree of its own")
        spec = self.specs.get(agent_name)
        guard_scope_key = ""
        if spec is None:
            spec = _declared_agent_spec(agent_name)
            if spec is not None:
                # Declared agents belong to one run: scope the
                # duplicate guard (and its result cache) to that
                # run, so another run's identical call is not
                # blocked by this run's.
                guard_scope_key = _run_scope_key()
        if not spec:
            if handoff_dispatch is not None:
                result = json.dumps(
                    {
                        "status": "error",
                        "message": "Requested Sub-Agent role is unavailable.",
                    },
                    ensure_ascii=False,
                )
                self._write_log("structured", None, result, "error")
                return result
            result = json.dumps(
                {"status": "error", "message": f"Agent {agent_name} not found."},
                ensure_ascii=False,
            )
            self._write_log(agent_name, None, result, "error")
            return result

        if workspace is not None:
            # Each worktree is new, so an earlier answer cannot stand for it.
            guard_scope_key += f"worktree:{workspace.workspace_id}"
            cache_ttl = 0

        if (
            handoff_dispatch is None
            and current_file
            and not os.path.isfile(current_file)
        ):
            result = json.dumps(
                {
                    "status": "error",
                    "message": f"Access Denied: File '{current_file}' not found.",
                },
                ensure_ascii=False,
            )
            self._write_log(agent_name, None, result, "error")
            return result

        if not model_name and spec.default_model:
            # A declared definition's model is the default for its
            # calls; an explicit model argument from the caller wins.
            model_name = spec.default_model

        goal = (
            handoff_dispatch.objective
            if handoff_dispatch is not None
            else parent_goal or task_text
        )
        pack = ContextPack(
            current_goal=goal,
            current_state="PROCESSING",
            constraints=[
                (
                    "Side effects are allowed only on files of your worktree"
                    if in_worktree
                    else "Direct operations with side effects are prohibited"
                ),
                (
                    "Answer in plain text"
                    if in_worktree
                    else "Reliable return in JSON format"
                ),
            ],
            relevant_snippets=(
                []
                if handoff_dispatch
                else self._load_current_file_snippets(current_file)
            ),
            shared_context={} if handoff_dispatch else dict(shared_context or {}),
            structured_handoff=(
                handoff_dispatch.render_context() if handoff_dispatch else None
            ),
        )

        if load_keys and handoff_dispatch is None:
            with self._store_lock:
                for key in load_keys:
                    if key in self._shared_store:
                        pack.shared_context[key] = self._shared_store[key]

        task = SubAgentTask(
            run_id="run_" + hashlib.md5(task_text.encode("utf-8")).hexdigest()[:10],
            task_id="task_01",
            agent_name=agent_name,
            parent_goal=goal,
            task=task_text,
            context_pack=pack,
            scope_files=(
                []
                if handoff_dispatch is not None
                else [current_file] if current_file else []
            ),
            handoff_dispatch_id=(
                handoff_dispatch.dispatch_id if handoff_dispatch else None
            ),
        )

        with _SUB_AGENT_ENV_LOCK:
            if not self.duplicate_guard.check_and_record(
                agent_name, task, guard_scope_key
            ):
                result = json.dumps(
                    {
                        "status": "blocked",
                        "message": f"Duplicate call blocked for agent: {agent_name} with same arguments.",
                    },
                    ensure_ascii=False,
                )
                self._write_log(agent_name, task, result, "blocked")
                return result

        # A structured dispatch needs output from this execution, not an older
        # cached response with unrelated provenance/revision.
        if cache_ttl > 0 and handoff_dispatch is None:
            cached = self.duplicate_guard.get_cached(agent_name, task, guard_scope_key)
            if cached is not None:
                self._write_log(agent_name, task, cached, "cache_hit")
                return cached

        call_chain = _SUB_AGENT_CALL_CHAIN.get()
        if agent_name in call_chain:
            if handoff_dispatch is not None:
                with _SUB_AGENT_ENV_LOCK:
                    self.duplicate_guard.release(agent_name, task, guard_scope_key)
            result = json.dumps(
                {
                    "status": "error",
                    "message": f"Circular sub-agent call detected: {agent_name} is already in the call chain.",
                },
                ensure_ascii=False,
            )
            self._write_log(agent_name, task, result, "error")
            return result

        call_chain_token = _SUB_AGENT_CALL_CHAIN.set(call_chain + (agent_name,))
        result_recorded = False
        try:
            if handoff_dispatch is not None:
                # Reserve bounded retention capacity before provider work. Keep
                # occupied slots across storage failures so existing results
                # remain retryable without admitting unbounded new work.
                with _SUB_AGENT_ENV_LOCK:
                    dispatch_id = handoff_dispatch.dispatch_id
                    if (
                        dispatch_id not in self._handoff_result_slots
                        and len(self._handoff_result_slots)
                        >= _MAX_PENDING_HANDOFF_RESULTS
                    ):
                        raise RuntimeError("pending handoff result capacity exhausted")
                    self._handoff_result_slots.add(dispatch_id)
                # Recheck after guards, immediately before provider execution.
                pack.structured_handoff = handoff_dispatch.render_context()
            outcome = (
                self._pending_handoff_results.get(handoff_dispatch.dispatch_id)
                if handoff_dispatch is not None
                else None
            )
            if outcome is None:
                outcome = self._run_llm(
                    agent_name=agent_name,
                    spec=spec,
                    task=task,
                    pack=pack,
                    provider=None if handoff_dispatch else provider,
                    model_name=None if handoff_dispatch else model_name,
                    response_mode=None if handoff_dispatch else response_mode,
                    response_schema=None if handoff_dispatch else response_schema,
                    required_fields=None if handoff_dispatch else required_fields,
                    strict_output=strict_output,
                    evidence_required=(
                        False if handoff_dispatch else evidence_required
                    ),
                    evidence_min_items=(0 if handoff_dispatch else evidence_min_items),
                    permission_level="none" if handoff_dispatch else permission_level,
                    cache_ttl=0 if handoff_dispatch else cache_ttl,
                    store_key=None if handoff_dispatch else store_key,
                    timeout=timeout,
                    max_retries=max_retries,
                    max_tool_turns=max_tool_turns,
                    max_agent_rounds=max_agent_rounds,
                    completion_sentinel=completion_sentinel,
                    completion_regex=completion_regex,
                    guard_scope_key=guard_scope_key,
                )
                if handoff_dispatch is not None:
                    # Keep finished output private while persistence is retried;
                    # do not execute provider work again after a storage error.
                    self._pending_handoff_results[handoff_dispatch.dispatch_id] = (
                        outcome
                    )
            result, llm_usage, total_retries = outcome
            if handoff_dispatch is not None:
                # The Job manager serializes persistence with cancellation and
                # deadline transitions. Direct runner calls still check the
                # cooperative Job context before writing.
                job_context = get_current_sub_agent_job()
                result_sink = getattr(job_context, "record_handoff_result", None)
                if callable(result_sink):
                    result_sink(handoff_dispatch, result)
                else:
                    self._check_job_active()
                    handoff_dispatch.record_result(result)
                result_recorded = True
                with _SUB_AGENT_ENV_LOCK:
                    self._pending_handoff_results.pop(
                        handoff_dispatch.dispatch_id, None
                    )
                    self._handoff_result_slots.discard(handoff_dispatch.dispatch_id)
            status = self._infer_status(result)
            self._write_log(
                agent_name, task, result, status, retries=total_retries, usage=llm_usage
            )
            return result
        except BaseException as exc:
            if handoff_dispatch is not None and not result_recorded:
                with _SUB_AGENT_ENV_LOCK:
                    self.duplicate_guard.release(agent_name, task, guard_scope_key)
                    dispatch_id = handoff_dispatch.dispatch_id
                    if isinstance(
                        exc, (SubAgentJobCancelled, SubAgentJobDeadlineExceeded)
                    ):
                        self._pending_handoff_results.pop(dispatch_id, None)
                        self._handoff_result_slots.discard(dispatch_id)
                    elif dispatch_id not in self._pending_handoff_results:
                        self._handoff_result_slots.discard(handoff_dispatch.dispatch_id)
            raise
        finally:
            _SUB_AGENT_CALL_CHAIN.reset(call_chain_token)

    def _run_llm(
        self,
        agent_name: str,
        spec: AgentSpec,
        task: SubAgentTask,
        pack: ContextPack,
        provider: Optional[str],
        model_name: Optional[str],
        response_mode: Optional[str],
        response_schema: Optional[Dict[str, Any]],
        required_fields: Optional[List[str]],
        strict_output: bool,
        evidence_required: bool,
        evidence_min_items: int,
        permission_level: str,
        cache_ttl: int,
        store_key: Optional[str],
        timeout: int,
        max_retries: int,
        max_tool_turns: int = 3,
        max_agent_rounds: int = 3,
        completion_sentinel: bool = False,
        completion_regex: str = "",
        guard_scope_key: str = "",
    ) -> tuple[str, Dict[str, int], int]:
        cb = get_callbacks()
        agent_upper = agent_name.upper()
        sub_provider = (
            (
                provider
                or env_get(f"UAGENT_SUB_AGENT_{agent_upper}_PROVIDER")
                or env_get("UAGENT_SUB_AGENT_PROVIDER")
                or ""
            )
            .strip()
            .lower()
        )
        sub_depname = (
            model_name
            or env_get(f"UAGENT_SUB_AGENT_{agent_upper}_DEPNAME")
            or env_get("UAGENT_SUB_AGENT_DEPNAME")
            or ""
        ).strip()
        explicit_sub_api_key = (
            env_get(f"UAGENT_SUB_AGENT_{agent_upper}_API_KEY")
            or env_get("UAGENT_SUB_AGENT_API_KEY")
            or ""
        ).strip()

        try:
            if sub_provider:
                if explicit_sub_api_key:
                    require_provider_key_allowed(sub_provider)
                with _SUB_AGENT_ENV_LOCK:
                    sub_api_key = (
                        explicit_sub_api_key or get_provider_api_key(sub_provider) or ""
                    ).strip()
                    orig_provider = os.environ.get("UAGENT_PROVIDER")
                    os.environ["UAGENT_PROVIDER"] = sub_provider
                    orig_depname = None
                    orig_api_key = None
                    p_upper = sub_provider.upper()
                    dep_key = f"UAGENT_{p_upper}_DEPNAME"
                    key_key = f"UAGENT_{p_upper}_API_KEY"
                    if sub_depname:
                        orig_depname = os.environ.get(dep_key)
                        os.environ[dep_key] = sub_depname
                    if sub_api_key:
                        orig_api_key = os.environ.get(key_key)
                        os.environ[key_key] = sub_api_key
                    try:
                        provider, client, model_name = make_client(cb)
                    finally:
                        if orig_provider is not None:
                            os.environ["UAGENT_PROVIDER"] = orig_provider
                        else:
                            os.environ.pop("UAGENT_PROVIDER", None)
                        if sub_depname:
                            if orig_depname is not None:
                                os.environ[dep_key] = orig_depname
                            else:
                                os.environ.pop(dep_key, None)
                        if sub_api_key:
                            if orig_api_key is not None:
                                os.environ[key_key] = orig_api_key
                            else:
                                os.environ.pop(key_key, None)
            else:
                with _SUB_AGENT_ENV_LOCK:
                    if sub_depname:
                        # No provider override: the client inherits
                        # the server's provider, but a requested
                        # model (a call argument, an env depname, or
                        # a declared definition's model) must still
                        # apply — set the depname env for the
                        # provider client construction will detect,
                        # mirroring the explicit-provider branch,
                        # instead of letting make_client silently
                        # fall back to the configured model.
                        from ..providers.util_providers import detect_provider

                        dep_key = f"UAGENT_{detect_provider().upper()}_DEPNAME"
                        orig_depname = os.environ.get(dep_key)
                        os.environ[dep_key] = sub_depname
                        try:
                            provider, client, model_name = make_client(cb)
                        finally:
                            if orig_depname is not None:
                                os.environ[dep_key] = orig_depname
                            else:
                                os.environ.pop(dep_key, None)
                    else:
                        provider, client, model_name = make_client(cb)
        except Exception as exc:
            return (
                json.dumps(
                    {"status": "error", "message": f"Failed to create client: {exc}"},
                    ensure_ascii=False,
                ),
                {},
                0,
            )

        # Structured output must not be logged into the receiving Main session.
        # Client creation above may still use the host callbacks for setup.
        if task.handoff_dispatch_id is not None:
            cb = None

        if response_mode is None:
            if spec.default_response_mode:
                response_mode = spec.default_response_mode
            else:
                response_mode = "json" if spec.name != "summarizer" else "text"

        if required_fields is None and spec.default_required_fields:
            required_fields = list(spec.default_required_fields)

        base_prompt = spec.system_prompt
        if spec.project_instructions:
            base_prompt += _instruction_files_prompt(task.scope_files)
        if permission_level != "none":
            base_prompt += self._build_tool_list_prompt(
                permission_level, spec, text_calls=self._uses_text_tool_calls(provider)
            )
            base_prompt += (
                f"\n\nWithin each autonomous work round, you can use tools for up to "
                f"{max(2, int(max_tool_turns))} LLM/tool turns. After gathering "
                "evidence, produce a final answer for that round."
            )

        if response_mode == "json":
            system_prompt = self._build_structured_prompt(
                base_prompt,
                response_mode,
                response_schema,
                required_fields,
                strict_output,
                evidence_required,
                evidence_min_items,
            )
        else:
            system_prompt = base_prompt

        if completion_sentinel:
            system_prompt += SUB_AGENT_SENTINEL_INSTRUCTION

        initial_prompt = self._build_user_prompt(task.task, pack, task.scope_files)

        if cb and getattr(cb, "log_message", None):
            try:
                cb.log_message(
                    {
                        "role": "assistant",
                        "content": (
                            f"[Sub-Agent: {agent_name}] Autonomous processing started...\n"
                            f"Task: {task.task}"
                        ),
                    }
                )
            except Exception:
                pass

        total_retries = 0
        total_usage: Dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }

        work_response_mode = "" if completion_sentinel else (response_mode or "")

        def execute_work_round(
            prompt: str,
        ) -> tuple[str, list[dict[str, str]]]:
            nonlocal total_retries
            if permission_level != "none":
                raw, retries, usage, tool_evidence = self._run_llm_multi_turn(
                    cb=cb,
                    provider=provider,
                    client=client,
                    model_name=model_name,
                    system_prompt=system_prompt,
                    user_prompt=prompt,
                    timeout=timeout,
                    max_retries=max_retries,
                    response_mode=work_response_mode,
                    permission_level=permission_level,
                    max_turns=max(2, int(max_tool_turns)),
                    agent_spec=spec,
                    agent_name=agent_name,
                )
            else:
                raw, retries, usage = self._call_with_retry(
                    provider=provider,
                    client=client,
                    model_name=model_name,
                    system_prompt=system_prompt,
                    user_prompt=prompt,
                    timeout=timeout,
                    max_retries=max_retries,
                    response_mode=work_response_mode,
                )
                tool_evidence = []
            total_retries += retries
            _add_round_usage(total_usage, usage)
            return raw, tool_evidence

        latest_raw, latest_tool_evidence = execute_work_round(initial_prompt)
        prior_outputs: list[str] = []
        prior_tool_evidence: list[list[dict[str, str]]] = []
        agent_round = 1

        def review_with_llm(state: dict[str, Any]) -> tuple[str, str]:
            nonlocal total_retries
            review_system, review_prompt = build_llm_review_prompt(state)
            raw, retries, usage = self._call_with_retry(
                provider=provider,
                client=client,
                model_name=model_name,
                system_prompt=review_system,
                user_prompt=review_prompt,
                timeout=timeout,
                max_retries=max_retries,
                response_mode="",
            )
            total_retries += retries
            _add_round_usage(total_usage, usage)
            return parse_reviewer_judgment(raw)

        def record_judge_event(event: SubAgentJudgeEvent) -> None:
            parts = [f"[SUBAGENT:judge] source={event.source}"]
            if event.provider:
                parts.append(f"provider={event.provider}")
            if event.model:
                parts.append(f"model={event.model}")
            if event.judgment:
                parts.append(f"judgment={event.judgment}")
            if event.detail:
                parts.append(
                    "detail="
                    + _mask_inline_secrets(" ".join(str(event.detail).split()))[:300]
                )
            message = " ".join(parts)
            background_job = (
                get_current_sub_agent_job()
                if current_sub_agent_job_mode() == "background"
                else None
            )
            if background_job is not None:
                background_job.log("judge", message)
            elif permission_level != PermissionLevel.WORKTREE_WRITE.value:
                # Several editors at once would fill the screen with these.
                _print_sub_agent_judge_event(message)
            if background_job is None and cb and getattr(cb, "log_message", None):
                try:
                    cb.log_message({"role": "assistant", "content": message})
                except Exception:
                    pass

        judge = SubAgentCompletionJudge(
            reviewer=review_with_llm,
            sentinel_enabled=completion_sentinel,
            event_callback=record_judge_event,
        )

        def deterministic_completion() -> str | None:
            if any(
                item.get("status") == "budget_exhausted"
                for item in latest_tool_evidence
            ):
                return "tool_budget_exhausted"
            if completion_regex_matches(latest_raw, completion_regex):
                return "completion_regex"
            # Do not spend another completion-judge request on an empty or
            # unchanged result. Preserve the partial answer as blocked rather
            # than treating lack of progress as successful completion.
            if completion_sentinel:
                return None
            normalized_output = strip_sentinel(latest_raw).strip()
            if not normalized_output:
                return "empty_output"
            if prior_outputs and prior_tool_evidence:
                previous_output = strip_sentinel(prior_outputs[-1]).strip()
                if (
                    normalized_output == previous_output
                    and latest_tool_evidence == prior_tool_evidence[-1]
                ):
                    return "no_progress"
            return None

        def judge_once():
            self._check_job_active()
            state = build_sub_agent_completion_state(
                task.task,
                latest_raw,
                prior_answers=prior_outputs,
                tool_evidence=latest_tool_evidence,
            )
            return judge.judge(state, raw_output=latest_raw)

        def advance_round() -> int:
            nonlocal agent_round
            agent_round += 1
            return agent_round

        def run_followup(
            feedback: str,
            round_number: int,
            max_rounds: int | None,
        ) -> None:
            nonlocal latest_raw
            nonlocal latest_tool_evidence
            self._check_job_active()
            prior_outputs.append(latest_raw)
            prior_tool_evidence.append(list(latest_tool_evidence))
            followup = build_followup_prompt(task.task, latest_raw, feedback)
            followup += "\n\n[Original context]\n" + initial_prompt
            if cb and getattr(cb, "set_status", None):
                cb.set_status(
                    True,
                    f"Sub-Agent ({agent_name}) round {round_number}/{max_rounds}",
                )
            latest_raw, latest_tool_evidence = execute_work_round(followup)

        def take_job_inbox_request() -> str | None:
            job_context = get_current_sub_agent_job()
            if job_context is None:
                return None
            self._check_job_active()
            messages = job_context.drain_messages()
            if not messages:
                return None
            return "\n".join(
                f"Main Agent instruction (message {item['sequence']}): {item['message']}"
                for item in messages
            )

        try:
            outcome = run_agent_loop(
                is_active=lambda: True,
                consume_exit_request=lambda: False,
                deterministic_completion=deterministic_completion,
                judge=judge_once,
                advance_round=advance_round,
                get_max_rounds=lambda: max(1, int(max_agent_rounds)),
                run_followup=run_followup,
                take_followup_request=(
                    None
                    if task.handoff_dispatch_id is not None
                    else take_job_inbox_request
                ),
            )
        finally:
            judge.close()

        raw_output = strip_sentinel(latest_raw) if completion_sentinel else latest_raw
        executed_agent_rounds = 1 + int(outcome.followup_rounds)

        self._accumulate_usage(total_usage, provider=provider, model_name=model_name)
        llm_usage = self._usage_with_cost(
            total_usage,
            provider=provider,
            model_name=model_name,
        )

        successful_outcomes = {"complete", "completion_regex"}
        if outcome.reason not in successful_outcomes:
            blocked_result = self._wrap_incomplete(
                reason=outcome.reason,
                agent_rounds=executed_agent_rounds,
                partial_result=raw_output,
            )
            if cb and getattr(cb, "log_message", None):
                try:
                    cb.log_message(
                        {
                            "role": "assistant",
                            "content": (
                                f"[Sub-Agent: {agent_name}] Processing stopped "
                                f"before completion. reason={outcome.reason} "
                                f"rounds={executed_agent_rounds}\n"
                                f"Partial result:\n{raw_output}"
                            ),
                        }
                    )
                except Exception:
                    pass
            return blocked_result, llm_usage, total_retries

        if cb and getattr(cb, "log_message", None):
            try:
                cb.log_message(
                    {
                        "role": "assistant",
                        "content": (
                            f"[Sub-Agent: {agent_name}] Processing completed. "
                            f"reason={outcome.reason} rounds={executed_agent_rounds}\n"
                            f"Result:\n{raw_output}"
                        ),
                    }
                )
            except Exception:
                pass

        if response_mode == "json":
            try:
                result_obj = json.loads(raw_output)
            except Exception as exc:
                return (
                    self._wrap_error(f"Invalid JSON output: {exc}"),
                    llm_usage,
                    total_retries,
                )
            validation_error = self._validate_structured_output(
                result_obj,
                required_fields,
                strict_output,
                evidence_required,
                evidence_min_items,
            )
            if validation_error:
                return (self._wrap_error(validation_error), llm_usage, total_retries)
            result_str = json.dumps(result_obj, ensure_ascii=False)
        else:
            result_str = raw_output

        if store_key:
            with self._store_lock:
                self._shared_store[store_key] = result_str

        if cache_ttl > 0:
            self.duplicate_guard.store_cache(
                agent_name, task, result_str, guard_scope_key
            )

        return (result_str, llm_usage, total_retries)

    # ------------------------------------------------------------------
    # Multi-turn execution
    # ------------------------------------------------------------------

    @staticmethod
    def _uses_text_tool_calls(provider: str) -> bool:
        """Whether tools are called in the answer's text, not natively.

        A Messages-transport client (Bedrock / OpenRouter / DeepSeek opt-in)
        has no Chat Completions surface, so it follows the compatibility path
        even though its provider name differs.
        """
        return provider in {"gemini", "vertexai", "claude", "grok"} or bool(
            _messages_api_enabled(provider) or _converse_api_enabled(provider)
        )

    def _run_llm_multi_turn(
        self,
        cb: Any,
        provider: str,
        client: Any,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        timeout: int,
        max_retries: int,
        response_mode: str,
        permission_level: str,
        max_turns: int,
        agent_spec: Optional[AgentSpec] = None,
        agent_name: str = "",
    ) -> tuple[str, int, Dict[str, int], list[dict[str, str]]]:
        """Run one autonomous work round, including its bounded tool-use loop."""

        permission_level = self._normalize_permission_level(permission_level)
        compatibility_tools = self._uses_text_tool_calls(provider)
        native_tools = (
            permission_level != PermissionLevel.NONE.value and not compatibility_tools
        )
        tool_specs = (
            self._native_tool_specs(agent_spec, permission_level)
            if native_tools and agent_spec
            else []
        )
        reasoning_mode = (
            str(
                _SUB_AGENT_REASONING_OVERRIDE.get()
                or os.environ.get("UAGENT_REASONING", "")
                or ""
            )
            .strip()
            .lower()
        )
        responses_env = (
            str(os.environ.get("UAGENT_RESPONSES", "") or "").strip().lower()
        )
        use_responses_tools = bool(
            native_tools
            and provider in ("openai", "azure")
            and hasattr(client, "responses")
            and (responses_env in {"1", "true", "yes", "on"} or reasoning_mode != "")
        )
        from ..runtime.nested_instructions import SubAgentInstructions

        instructions = (
            SubAgentInstructions(system_prompt)
            if agent_spec is not None and agent_spec.project_instructions
            else None
        )
        conversation = user_prompt
        conversation_messages: list[dict[str, Any]] = [
            {"role": "user", "content": user_prompt}
        ]
        total_retries = 0
        total_usage: Dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        tool_evidence: list[dict[str, str]] = []
        last_raw = ""

        def add_tool_evidence(
            *,
            tool_name: str,
            result: Any,
            status: str = "observed",
        ) -> None:
            summary = _mask_inline_secrets(" ".join(str(result or "").split()))[:400]
            tool_evidence.append(
                {
                    "tool": _mask_inline_secrets(str(tool_name or "tool"))[:100],
                    "status": status,
                    "summary": summary,
                }
            )

        for turn in range(max_turns):
            self._check_job_active()
            is_last = turn == max_turns - 1

            if cb and getattr(cb, "log_message", None) and not is_last:
                try:
                    cb.log_message(
                        {
                            "role": "assistant",
                            "content": (
                                f"[Sub-Agent] Tool turn {turn + 1}/{max_turns} - "
                                "reflect on tool evidence and continue."
                            ),
                        }
                    )
                except Exception:
                    pass

            current_response_mode = response_mode if is_last else ""
            current_tool_specs = [] if is_last else tool_specs
            current_system_prompt = system_prompt
            if is_last and permission_level != PermissionLevel.NONE.value:
                current_system_prompt += (
                    "This is the final response turn. No tools are available; "
                    "return your final answer now and do not request or emit tool calls."
                )

            if use_responses_tools:
                raw, native_calls, usage = self._call_responses_with_tools(
                    client,
                    model_name,
                    current_system_prompt,
                    conversation_messages,
                    current_tool_specs,
                    self._job_call_timeout(timeout),
                    provider,
                )
                retries = 0
            elif native_tools:
                raw, native_calls, usage = self._call_openai_with_tools(
                    client,
                    model_name,
                    current_system_prompt,
                    conversation_messages,
                    current_tool_specs,
                    self._job_call_timeout(timeout),
                    provider,
                )
                retries = 0
            else:
                raw, retries, usage = self._call_with_retry(
                    provider,
                    client,
                    model_name,
                    current_system_prompt,
                    conversation,
                    self._job_call_timeout(timeout),
                    max_retries,
                    current_response_mode,
                )
                native_calls = []

            total_retries += retries
            _add_round_usage(total_usage, usage)

            last_raw = raw

            # No tools are offered on the final turn. If a provider nevertheless
            # emits a tool call, report the exhausted budget instead of returning
            # an empty answer that would trigger another completion round.
            if is_last:
                if native_calls:
                    for call in native_calls:
                        fn_data = call.get("function", {})
                        add_tool_evidence(
                            tool_name=fn_data.get("name", "tool"),
                            result=(
                                "Final-turn tool request was not executed because "
                                "the Sub-Agent tool-turn budget is exhausted."
                            ),
                            status="budget_exhausted",
                        )
                    raw = raw or (
                        "[Sub-Agent tool-turn budget exhausted before a final answer; "
                        "the final-turn tool request was not executed.]"
                    )
                elif (
                    permission_level != PermissionLevel.NONE.value
                    and compatibility_tools
                    and agent_spec is not None
                ):
                    visible_tool_names = self._permission_visible_tool_names(
                        permission_level, agent_spec
                    )
                    for tool_name, _args in self._parse_text_tool_calls(
                        raw, permission_level
                    ):
                        if tool_name not in visible_tool_names:
                            continue
                        add_tool_evidence(
                            tool_name=tool_name,
                            result=(
                                "Final-turn tool request was not executed because "
                                "the Sub-Agent tool-turn budget is exhausted."
                            ),
                            status="budget_exhausted",
                        )
                return raw, total_retries, total_usage, tool_evidence

            if native_tools and native_calls:
                conversation_messages.append(
                    {
                        "role": "assistant",
                        "content": raw or None,
                        "tool_calls": native_calls,
                    }
                )
                for call in native_calls:
                    fn_data = call.get("function", {})
                    try:
                        args = json.loads(fn_data.get("arguments") or "{}")
                    except (TypeError, json.JSONDecodeError):
                        args = {}
                    tool_name = str(fn_data.get("name") or "")
                    try:
                        result, status = self._run_permissioned_tool(
                            tool_name,
                            args,
                            permission_level,
                            agent_name,
                            agent_spec,
                        )
                    except Exception as exc:
                        result = f"[tool:{tool_name} error: {exc}]"
                        status = "failed"

                    add_tool_evidence(
                        tool_name=tool_name,
                        result=result,
                        status=status,
                    )
                    came_along = (
                        instructions.for_call(tool_name, args)
                        if instructions is not None and status == "success"
                        else ""
                    )
                    conversation_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id", ""),
                            "content": str(result) + came_along,
                        }
                    )
                tool_specs = (
                    self._native_tool_specs(agent_spec, permission_level)
                    if agent_spec
                    else tool_specs
                )
                continue

            conversation += f"\n\n[Your Response Tool Turn {turn + 1}]:\n{raw}\n"

            tool_results = self._execute_tool_calls(
                raw, permission_level, agent_name, agent_spec
            )
            if tool_results:
                calls = self._parse_text_tool_calls(raw, permission_level)
                for index, tool_result in enumerate(tool_results):
                    match = re.match(r"\[tool:([^\]\s]+)", str(tool_result))
                    tool_name = match.group(1) if match else "tool"
                    if " blocked]" in str(tool_result):
                        status = "blocked"
                    elif " proposal]" in str(tool_result):
                        status = "proposed"
                    elif " error:" in str(tool_result):
                        status = "failed"
                    else:
                        status = "success"
                    add_tool_evidence(
                        tool_name=tool_name,
                        result=tool_result,
                        status=status,
                    )
                    conversation += f"\n{tool_result}\n"
                    if (
                        instructions is not None
                        and status == "success"
                        and index < len(calls)
                    ):
                        conversation += instructions.for_call(*calls[index])
                continue

            return raw, total_retries, total_usage, tool_evidence

        return last_raw, total_retries, total_usage, tool_evidence

    def _call_with_retry(
        self,
        provider: str,
        client: Any,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        timeout: int,
        max_retries: int,
        response_mode: str,
    ) -> tuple[str, int, Dict[str, int]]:
        # One chat span covers the whole logical round, retries included;
        # the accumulated usage is attached when the round settles.
        with _sub_agent_chat_span(provider, model_name) as span:
            raw, total_retries, total_usage, failed = self._call_with_retry_inner(
                provider,
                client,
                model_name,
                system_prompt,
                user_prompt,
                timeout,
                max_retries,
                response_mode,
            )
            _record_round_usage(span, total_usage)
            if failed and span is not None:
                # The inner call converts exhausted retries into an error
                # result instead of raising; mark the span explicitly so a
                # failed round does not read as a successful call.
                try:
                    span.set_status("error", "llm call failed after retries")
                except Exception:
                    pass
            return raw, total_retries, total_usage

    def _call_with_retry_inner(
        self,
        provider: str,
        client: Any,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        timeout: int,
        max_retries: int,
        response_mode: str,
    ) -> tuple[str, int, Dict[str, int], bool]:
        last_error = ""
        total_retries = 0
        total_usage: Dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        for attempt in range(max_retries + 1):
            try:
                self._check_job_active()
                raw, usage = self._call_llm_single_round(
                    provider,
                    client,
                    model_name,
                    system_prompt,
                    user_prompt,
                    self._job_call_timeout(timeout),
                )
                _add_round_usage(total_usage, usage)
                if response_mode == "json":
                    try:
                        json.loads(raw)
                    except json.JSONDecodeError:
                        if attempt < max_retries:
                            total_retries += 1
                            last_error = f"Invalid JSON on attempt {attempt + 1}"
                            system_prompt += "\n\n[The previous output was not valid JSON. Output valid JSON only.]"
                            self._wait_for_retry(1)
                            continue
                return raw, total_retries, total_usage, False
            except Exception as exc:
                last_error = str(exc)
                if attempt < max_retries:
                    total_retries += 1
                    self._wait_for_retry(2**attempt)
                    continue
                break
        return (
            self._wrap_error(
                f"LLM call failed after {max_retries + 1} attempts: {last_error}"
            ),
            total_retries,
            total_usage,
            True,
        )

    @staticmethod
    def _wait_for_retry(seconds: float) -> None:
        job_context = get_current_sub_agent_job()
        if job_context is None:
            import time

            time.sleep(seconds)
            return
        job_context.raise_if_cancelled()
        remaining = job_context.remaining
        delay = seconds if remaining is None else min(seconds, remaining)
        job_context.cancel_event.wait(max(0.0, delay))
        job_context.raise_if_cancelled()


# ---------------------------------------------------------------------------
# Module-level runner instance
# ---------------------------------------------------------------------------

_runner = SubAgentRunner()


def publish_shared_result(store_key: str, result: str) -> None:
    """Publish an approved result to the shared Sub-Agent context store."""
    _runner.publish_shared_result(store_key, result)


def _fire_subagent_lifecycle(
    event_name: str,
    *,
    subagent_run_id: str,
    agent_name: str,
    status: str = "",
    message: str = "",
    result: Any = None,
) -> None:
    """Fire a SubagentStart / SubagentStop hook with the call's identity.

    The identity rides ``observer_extra``: plugin hooks keep the
    payload they have always had, while the bound event observer
    (the AG-UI bridge) receives the call id and agent name it needs
    to publish the dedicated AG-UI sub-agent lifecycle events, plus
    the outcome at stop time.  Fires even with an empty registry so
    the observer sees the lifecycle event.

    Inside a background Sub-Agent Job the identity is withheld: the
    job worker inherits the parent run's observer through the
    context snapshot captured at spawn time, so attaching a fresh
    id here would publish a second, unrelated lifecycle alongside
    the job-id lifecycle the job manager already reports.  The
    hook itself still fires, without an identity, exactly as it
    did before the dedicated events existed.
    """
    try:
        from uagent.hooks_engine import (
            fire_event,
            get_default_registry_path,
            load_hooks_registry,
        )

        hooks = load_hooks_registry(get_default_registry_path())
        extra: Dict[str, Any] = {}
        if current_sub_agent_job_mode() != "background":
            extra["subagentRunId"] = subagent_run_id
            extra["agentName"] = str(agent_name)
        if status:
            extra["status"] = status
        if message:
            extra["message"] = message
        if isinstance(result, dict):
            extra["result"] = result
        fire_event(event_name, hooks, observer_extra=extra)
    except Exception:
        pass


def run_editor(title: str, instructions: str, *, stop: Event) -> dict[str, Any]:
    """Run one task of ``parallel_edits`` in the worktree that is bound.

    ``stop`` ends it before its next request or tool call, with ``EditorStopped``.
    """
    token = _EDITOR_STOP.set(stop)
    try:
        response = run_tool(
            {
                "agent_name": _EDITOR_ROLE,
                "_label": title,
                "task": instructions,
                "permission_level": PermissionLevel.WORKTREE_WRITE.value,
                "response_mode": "text",
                # Writing files takes more and longer turns than an answer.
                "max_tool_turns": 25,
                "timeout": 300,
            }
        )
    finally:
        _EDITOR_STOP.reset(token)
    return json.loads(response)


def run_tool(
    args: Dict[str, Any], *, handoff_dispatch: Optional[SubAgentDispatch] = None
) -> str:
    cb = get_callbacks()
    agent_name = args["agent_name"]
    # One id per call, shared by the call's SubagentStart and
    # SubagentStop observer notifications (the AG-UI bridge turns
    # them into the dedicated sub-agent lifecycle events).
    subagent_run_id = uuid4().hex
    task = args["task"]
    provider = args.get("provider")
    model_name = args.get("model")
    reasoning = args.get("reasoning")
    reasoning_token = _SUB_AGENT_REASONING_OVERRIDE.set(reasoning)
    # What the user sees of it: the title of its task, for an editor.
    label = str(args.get("_label") or agent_name)
    sub_agent_token = set_active_sub_agent(
        label, role=agent_name if "_label" in args else None
    )
    try:
        current_file = args.get("current_file")
        if isinstance(current_file, str):
            # sub_agent_chain passes the file of a step without the dispatcher.
            current_file = resolve_workspace_path(current_file)
        response_mode = args.get("response_mode")
        response_schema = args.get("response_schema")
        required_fields = args.get("required_fields")
        strict_output = args.get("strict_output", False)
        evidence_required = args.get("evidence_required", False)
        evidence_min_items = args.get("evidence_min_items", 0)
        permission_level = args.get("permission_level", "none")
        if (
            "permission_level" not in args
            and _declared_agent_spec(agent_name) is not None
        ):
            # A declared definition's tool list is its working set:
            # with no explicit level from the caller, run at
            # read_only so the list takes effect (the allowlist
            # intersection still narrows it to the safe base set).
            permission_level = "read_only"
        cache_ttl = args.get("cache_ttl", 0)
        store_key = args.get("store_key")
        load_keys = args.get("load_keys")
        parent_goal = args.get("parent_goal")
        timeout = args.get("timeout", 120)
        max_retries = args.get("max_retries", 2)
        max_tool_turns = args.get("max_tool_turns", 3)
        max_agent_rounds = args.get("max_agent_rounds", 3)
        sentinel_arg = args.get("completion_sentinel")
        if sentinel_arg is None:
            completion_sentinel = str(
                env_get("UAGENT_SUB_AGENT_SENTINEL", "0") or "0"
            ).strip().lower() in {"1", "true", "yes", "on"}
        else:
            completion_sentinel = bool(sentinel_arg)
        completion_regex = str(args.get("completion_regex") or "")
        shared_context = args.get("_shared_context")

        _set_sub_agent_status(cb, label, entering=True)

        # Fire SubagentStart hook
        _fire_subagent_lifecycle(
            "SubagentStart",
            subagent_run_id=subagent_run_id,
            agent_name=agent_name,
        )

        try:
            result = _runner.run(
                agent_name,
                task,
                provider=provider,
                model_name=model_name,
                current_file=current_file,
                response_mode=response_mode,
                response_schema=response_schema,
                required_fields=required_fields,
                strict_output=strict_output,
                evidence_required=evidence_required,
                evidence_min_items=evidence_min_items,
                permission_level=permission_level,
                cache_ttl=cache_ttl,
                store_key=store_key,
                load_keys=load_keys,
                parent_goal=parent_goal,
                timeout=timeout,
                max_retries=max_retries,
                max_tool_turns=max_tool_turns,
                max_agent_rounds=max_agent_rounds,
                completion_sentinel=completion_sentinel,
                completion_regex=completion_regex,
                shared_context=shared_context,
                handoff_dispatch=handoff_dispatch,
            )
        except Exception as exc:
            # The call raised instead of returning a result: the
            # observer still gets its stop notification, as an error.
            _fire_subagent_lifecycle(
                "SubagentStop",
                subagent_run_id=subagent_run_id,
                agent_name=agent_name,
                status="error",
                message=str(exc),
            )
            raise
    finally:
        reset_active_sub_agent(sub_agent_token)
        _SUB_AGENT_REASONING_OVERRIDE.reset(reasoning_token)
        _set_sub_agent_status(cb, label, entering=False)

    try:
        _obj = json.loads(result)
    except (ValueError, TypeError):
        _obj = None

    # Fire SubagentStop hook, with the call's outcome for the bound
    # event observer (the AG-UI bridge).
    _status = str(_obj.get("status") or "") if isinstance(_obj, dict) else ""
    _message = ""
    if isinstance(_obj, dict):
        _message = str(_obj.get("message") or _obj.get("summary") or "")
    _fire_subagent_lifecycle(
        "SubagentStop",
        subagent_run_id=subagent_run_id,
        agent_name=agent_name,
        status=_status,
        message=_message,
        result=_obj,
    )

    if isinstance(_obj, dict) and str(_obj.get("status") or "") in (
        "error",
        "blocked",
        "failed",
    ):
        return make_std_response(
            False,
            str(_obj.get("message") or _obj.get("summary") or "sub-agent failed"),
            {"result": _obj, "text": result},
        )
    _data: dict[str, Any] = {"text": result}
    if isinstance(_obj, dict):
        # Structured sub-agent outputs stay readable as data as well.
        _data["result"] = _obj
    return make_std_response(
        True,
        result.splitlines()[0] if result else "",
        _data,
    )
