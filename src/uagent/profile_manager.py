"""User profiling and smart merge manager for scheck_profile.jsonl."""

from __future__ import annotations

import json
import os
import threading
import hashlib
from functools import lru_cache
from typing import Any

from .env_utils import env_get
from .i18n import _


def _get_profile_int_env(name: str, default: int) -> int:
    try:
        return max(1, int(env_get(name, str(default))))
    except Exception:
        return default


PROFILE_MAX_ITEMS = _get_profile_int_env("UAGENT_PROFILE_MAX_ITEMS", 20)
PROFILE_MAX_TEXT_CHARS = _get_profile_int_env("UAGENT_PROFILE_MAX_TEXT_CHARS", 160)
PROFILE_SUMMARY_TRIGGER_CHARS = _get_profile_int_env(
    "UAGENT_PROFILE_SUMMARY_TRIGGER_CHARS", 160
)
PROFILE_ENV_KEYS = ("os", "shell", "editor")
# A thinking model spends part of this on its reasoning before the answer.
_PROFILE_ANSWER_TOKENS = 8000
# One rebuild request: enough for many turns, within a small context window.
_REBUILD_CHUNK_CHARS = 60_000
_REBUILD_USER_CHARS = 2_000
_REBUILD_REPLY_CHARS = 300


# Environment variable to control the profiling feature
# UAGENT_ENABLE_PROFILING=1 (default: 1 / enabled)
def is_profiling_enabled() -> bool:
    return env_get("UAGENT_ENABLE_PROFILING", "1").lower() in ("1", "true", "yes", "on")


def _get_base_log_dir() -> str:
    from uagent.utils.paths import get_log_dir

    return str(get_log_dir())


def get_profile_file_path(principal_id: str = "") -> str:
    base_log_dir = _get_base_log_dir()
    if principal_id:
        digest = hashlib.sha256(principal_id.encode("utf-8")).hexdigest()
        return os.path.join(base_log_dir, "profiles", f"{digest}.jsonl")
    return env_get("UAGENT_PROFILE_FILE") or os.path.join(
        base_log_dir, "scheck_profile.jsonl"
    )


def load_profile(principal_id: str = "") -> dict[str, Any]:
    """Load the latest profile from scheck_profile.jsonl.

    If the file is entirely corrupted (all lines fail to parse), auto-repair
    by overwriting it with the default profile.
    """
    profile_file = get_profile_file_path(principal_id)
    default_profile = {"environment": {}, "preferences": [], "constraints": []}
    if not os.path.exists(profile_file):
        return default_profile

    try:
        with open(profile_file, "r", encoding="utf-8") as f:
            lines = f.readlines()
            if not lines:
                return default_profile

            found_valid = False
            # Read the last valid line as the latest profile state
            for line in reversed(lines):
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    if isinstance(data, dict):
                        found_valid = True
                        # Ensure basic structure exists
                        for key in ("environment", "preferences", "constraints"):
                            if key not in data:
                                data[key] = [] if key != "environment" else {}
                        return _normalize_profile_snapshot(data)
                except Exception:
                    continue

            # All lines failed to parse -> file is corrupted, overwrite with default
            if not found_valid:
                try:
                    with open(profile_file, "w", encoding="utf-8") as f:
                        f.write(
                            json.dumps(
                                default_profile,
                                ensure_ascii=False,
                                separators=(",", ":"),
                            )
                            + "\n"
                        )
                except Exception:
                    pass
    except Exception:
        pass
    return default_profile


def save_profile(profile: dict[str, Any], principal_id: str = "") -> None:
    """Write the latest compact profile snapshot to scheck_profile.jsonl."""
    profile_file = get_profile_file_path(principal_id)
    try:
        dirpath = os.path.dirname(profile_file)
        if dirpath:
            os.makedirs(dirpath, exist_ok=True)
        compact_profile = _normalize_profile_snapshot(profile)
        with open(profile_file, "w", encoding="utf-8") as f:
            f.write(
                json.dumps(compact_profile, ensure_ascii=False, separators=(",", ":"))
                + "\n"
            )
    except Exception:
        pass


def _normalize_for_similarity(text: str) -> str:
    """Normalize text for fuzzy comparison: strip backticks/quotes, collapse spaces, lowercase."""
    import re

    s = re.sub(r"[`'\"「」『』]", "", text)
    s = " ".join(s.split()).lower()
    return s


@lru_cache(maxsize=None)
def _char_bigram_jaccard(a: str, b: str) -> float:
    """Compute character bigram Jaccard similarity between two strings."""

    def _bigrams(s: str) -> set[str]:
        return {s[i : i + 2] for i in range(len(s) - 1)}

    big_a = _bigrams(a)
    big_b = _bigrams(b)
    if not big_a or not big_b:
        return 0.0
    intersection = len(big_a & big_b)
    union = len(big_a | big_b)
    return intersection / union if union > 0 else 0.0


def _longest_common_substring_ratio(a: str, b: str) -> float:
    """Compute the ratio of longest common substring length to the shorter string length."""
    if not a or not b:
        return 0.0
    shorter_len = min(len(a), len(b))
    if shorter_len < 4:
        return 0.0

    # Dynamic programming for LCS (substring, not subsequence)
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    longest = 0
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            if a[i - 1] == b[j - 1]:
                dp[i][j] = dp[i - 1][j - 1] + 1
                if dp[i][j] > longest:
                    longest = dp[i][j]
            else:
                dp[i][j] = 0
    return longest / shorter_len


def _is_similar_phrase(a: str, b: str) -> bool:
    """Check if two phrases are semantically or textually very similar to avoid redundancy.

    Uses multiple strategies:
    1. Exact match (case-insensitive)
    2. Normalized match (strip backticks/quotes, collapse spaces)
    3. Containment check for medium+ strings
    4. Character bigram Jaccard similarity (threshold: 0.55)
    5. Longest common substring ratio (threshold: 0.5)
    6. Concept-domain matching via keyword pairs
    """
    a_lower = a.lower()
    b_lower = b.lower()
    if a_lower == b_lower:
        return True

    # Normalize: strip backticks, quotes, normalize whitespace
    na = _normalize_for_similarity(a)
    nb = _normalize_for_similarity(b)
    if na == nb:
        return True

    # Containment check: if the shorter string (>= 8 chars) is contained in the longer one
    if len(na) >= 8 and len(nb) >= 8:
        if na in nb or nb in na:
            return True

    # Character bigram Jaccard similarity (threshold: 0.55)
    if len(na) >= 5 and len(nb) >= 5:
        similarity = _char_bigram_jaccard(na, nb)
        if similarity >= 0.55:
            return True

    # Longest common substring ratio (threshold: 0.5)
    if len(na) >= 8 and len(nb) >= 8:
        lcs_ratio = _longest_common_substring_ratio(na, nb)
        if lcs_ratio >= 0.5:
            return True

    # Concept-domain matching: detect shared semantic domain via keyword pairs
    # Each domain is defined by a set of keywords; if both strings match the same
    # domain with sufficient coverage, treat as similar.
    domain_sets = [
        # Dangerous operation confirmation
        {"危険", "確認", "事前", "前に確認"},
        # Secret/password management (negative form)
        {"秘密情報", "しない", "保存しない", "記憶しない", "記録しない"},
        # Offline/local environment
        {"ローカル", "オフライン", "オフライン/ローカル", "ローカル/オフライン"},
        # I18N / internationalization
        {"I18N", "国際化"},
        # Conciseness preference
        {"簡潔"},
        # Markdown-first workflow
        {"Markdown", "要件"},
        # Dynamic commands
        {":skills", "コマンド", "動的"},
    ]

    for domain_kws in domain_sets:
        hits_a = sum(1 for kw in domain_kws if kw in na)
        hits_b = sum(1 for kw in domain_kws if kw in nb)
        # Both strings must hit at least one keyword in the domain
        if hits_a >= 1 and hits_b >= 1:
            # Require a minimum of 2 total hits across both strings
            if hits_a + hits_b >= 2:
                return True

    return False


def _compact_profile_text(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split()).strip()


def _messages_api_enabled(provider: str | None) -> bool:
    """Whether ``make_client`` returned an Anthropic Messages client
    for this provider (Bedrock / OpenRouter / DeepSeek opt into that
    transport via ``UAGENT_<PROVIDER>_API=messages``). The call
    surface follows the transport, so this auxiliary dispatcher asks
    the same helper the client factory consulted."""
    try:
        from .runtime.tool_discovery import provider_messages_api_enabled

        return bool(provider_messages_api_enabled(provider))
    except Exception:
        return False


def _converse_api_enabled(provider: str | None) -> bool:
    """Whether ``make_client`` returned a boto3 Converse client for
    this provider (the default Bedrock route)."""
    try:
        from .runtime.tool_discovery import provider_converse_api_enabled

        return bool(provider_converse_api_enabled(provider))
    except Exception:
        return False


def _llm_simple_text(
    *,
    provider: str | None,
    client: Any,
    model_name: str,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 1024,
    temperature: float = 0.0,
) -> str:
    """Provider-agnostic simple text completion (no tools)."""
    if not provider or client is None or not model_name:
        return ""

    try:
        from .llmcapa_util import clamp_max_tokens

        max_tokens = clamp_max_tokens(max_tokens, model_name, provider)
    except Exception:
        pass

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    if provider in ("gemini", "vertexai"):
        from google.genai import types as gemini_types

        cfg_kw: dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": temperature,
            "max_output_tokens": max_tokens,
        }
        try:
            afc_cls = getattr(gemini_types, "AutomaticFunctionCallingConfig", None)
            if afc_cls is not None:
                cfg_kw["automatic_function_calling"] = afc_cls(disable=True)
        except Exception:
            pass

        response = client.models.generate_content(
            model=model_name,
            contents=user_prompt,
            config=gemini_types.GenerateContentConfig(**cfg_kw),
        )
        return (response.text or "") if response is not None else ""

    if _converse_api_enabled(provider):
        from .providers.llm_bedrock_converse import bedrock_converse_simple_text

        text, _usage = bedrock_converse_simple_text(
            client,
            model_name,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        return text

    if provider == "claude" or _messages_api_enabled(provider):
        messages_kwargs: dict[str, Any] = {
            "model": model_name,
            "max_tokens": max_tokens,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        # Anthropic SDK 2.x (incl. AnthropicBedrock) removed the sampling
        # parameters from Messages.create; pass temperature only when the
        # client's signature still accepts it, matching the
        # signature-aware omission in providers/llm_claude.py.
        try:
            from .providers.llm_claude import _messages_create_accepts

            accepts_temperature = _messages_create_accepts(client, "temperature")
        except Exception:
            accepts_temperature = True
        if accepts_temperature:
            messages_kwargs["temperature"] = temperature
        response = client.messages.create(**messages_kwargs)
        # A thinking model puts its reasoning in front of the text blocks.
        try:
            return "".join(
                text
                for block in response.content
                if isinstance(text := getattr(block, "text", None), str)
            )
        except Exception:
            return ""

    # xai_sdk (gRPC client has chat.create but no chat.completions)
    if (
        hasattr(client, "chat")
        and hasattr(client.chat, "create")
        and not hasattr(client.chat, "completions")
    ):
        from .providers.llm_grok import simple_xai_chat

        return simple_xai_chat(
            client,
            model_name,
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
        )

    # OpenAI-compatible clients (incl. Grok fallback)
    if hasattr(client, "chat") and hasattr(client.chat, "completions"):
        chat_kwargs: dict[str, Any] = {}
        if provider == "deepseek":
            # Thinking is on by default there and counts against max_tokens: it
            # could use all of them and leave an empty answer.
            chat_kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        from .providers.simple_chat import create_simple_chat

        response = create_simple_chat(
            client,
            provider=provider,
            model=model_name,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **chat_kwargs,
        )
        try:
            return response.choices[0].message.content or ""
        except Exception:
            return ""

    return ""


def _summarize_profile_text(
    text: str,
    *,
    provider: str | None = None,
    client: Any = None,
    model_name: str = "",
    kind: str = "item",
) -> str:
    compact = _compact_profile_text(text)
    if not compact:
        return ""
    if len(compact) <= PROFILE_SUMMARY_TRIGGER_CHARS:
        return compact[:PROFILE_MAX_TEXT_CHARS]
    if not provider or client is None or not model_name:
        return compact[:PROFILE_MAX_TEXT_CHARS]

    prompt = (
        f"Shorten the following user {kind} into a concise phrase. "
        f"Keep the meaning, remove examples and filler, and return only the summary. "
        f"Limit it to {PROFILE_MAX_TEXT_CHARS} characters.\n\n"
        f"TEXT: {compact}"
    )

    try:
        raw = _llm_simple_text(
            provider=provider,
            client=client,
            model_name=model_name,
            system_prompt=_(
                "profile.summary_only", default="Return only the summary text."
            ),
            user_prompt=prompt,
            max_tokens=128,
            temperature=0.0,
        )
    except Exception:
        return compact[:PROFILE_MAX_TEXT_CHARS]

    cleaned = raw.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    cleaned = _compact_profile_text(cleaned)
    return (cleaned or compact)[:PROFILE_MAX_TEXT_CHARS]


def _normalize_profile_snapshot(
    profile: dict[str, Any],
    *,
    provider: str | None = None,
    client: Any = None,
    model_name: str = "",
) -> dict[str, Any]:
    normalized = {"environment": {}, "preferences": [], "constraints": []}

    env_data = profile.get("environment")
    if isinstance(env_data, dict):
        env_clean: dict[str, Any] = {}
        for key in PROFILE_ENV_KEYS:
            value = env_data.get(key)
            if value is None:
                continue
            text = _compact_profile_text(value)
            # Earlier versions stored a missing value as the text "None".
            if text and text != "None":
                env_clean[str(key)] = text[:PROFILE_MAX_TEXT_CHARS]
        normalized["environment"] = env_clean

    for field in ("preferences", "constraints"):
        raw_items = profile.get(field)
        if not isinstance(raw_items, list):
            continue

        items: list[str] = []
        for item in raw_items:
            text = _compact_profile_text(item)
            if not text:
                continue
            text = _summarize_profile_text(
                text,
                provider=provider,
                client=client,
                model_name=model_name,
                kind=field[:-1],
            )
            if not text:
                continue
            if not any(_is_similar_phrase(text, existing) for existing in items):
                items.append(text[:PROFILE_MAX_TEXT_CHARS])

        normalized[field] = items[-PROFILE_MAX_ITEMS:]

    return normalized


def _deduplicate_profile_with_llm(
    profile: dict[str, Any],
    *,
    provider: str | None = None,
    client: Any = None,
    model_name: str = "",
) -> dict[str, Any]:
    """Use LLM to deduplicate and clean up preferences and constraints lists."""
    if not provider or client is None or not model_name:
        return profile

    preferences = profile.get("preferences") or []
    constraints = profile.get("constraints") or []
    if not preferences and not constraints:
        return profile

    prompt = (
        "You are a user profiling assistant. Clean up and deduplicate the following user profile lists.\n"
        "Merge highly similar, redundant, or overlapping items into single concise phrases.\n"
        "Keep the meaning, remove examples and filler, and return ONLY a valid JSON object matching this schema:\n"
        "{\n"
        '  "preferences": ["string"],\n'
        '  "constraints": ["string"]\n'
        "}\n\n"
        f"CURRENT PROFILE:\n"
        f"Preferences:\n{json.dumps(preferences, ensure_ascii=False, indent=2)}\n\n"
        f"Constraints:\n{json.dumps(constraints, ensure_ascii=False, indent=2)}"
    )

    try:
        raw = _llm_simple_text(
            provider=provider,
            client=client,
            model_name=model_name,
            system_prompt=_(
                "profile.cleaned_json_only",
                default="Return only the cleaned JSON object.",
            ),
            user_prompt=prompt,
            max_tokens=1000,
            temperature=0.0,
        )

        cleaned = raw.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].startswith("```"):
                lines = lines[:-1]
            cleaned = "\n".join(lines).strip()

        data = json.loads(cleaned)
        if isinstance(data, dict):
            new_profile = dict(profile)
            if "preferences" in data and isinstance(data["preferences"], list):
                new_profile["preferences"] = [
                    _compact_profile_text(x)[:PROFILE_MAX_TEXT_CHARS]
                    for x in data["preferences"]
                    if _compact_profile_text(x)
                ]
            if "constraints" in data and isinstance(data["constraints"], list):
                new_profile["constraints"] = [
                    _compact_profile_text(x)[:PROFILE_MAX_TEXT_CHARS]
                    for x in data["constraints"]
                    if _compact_profile_text(x)
                ]
            return new_profile
    except Exception:
        pass

    return profile


def smart_merge_profiles(
    old_profile: dict[str, Any],
    new_profile: dict[str, Any],
    *,
    provider: str | None = None,
    client: Any = None,
    model_name: str = "",
    skip_llm_dedup: bool = False,
) -> dict[str, Any]:
    """Merge new profile findings into the old profile with size limits."""
    old_profile = _normalize_profile_snapshot(old_profile)
    new_profile = _normalize_profile_snapshot(
        new_profile, provider=provider, client=client, model_name=model_name
    )

    merged = {
        "environment": dict(old_profile.get("environment") or {}),
        "preferences": list(old_profile.get("preferences") or []),
        "constraints": list(old_profile.get("constraints") or []),
    }

    new_env = new_profile.get("environment")
    if isinstance(new_env, dict):
        for k in PROFILE_ENV_KEYS:
            v = new_env.get(k)
            text = _compact_profile_text(v)
            if text:
                merged["environment"][str(k)] = text[:PROFILE_MAX_TEXT_CHARS]

    def _append_limited(dst: list[str], items: Any) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            text = _compact_profile_text(item)
            if not text:
                continue
            text = _summarize_profile_text(
                text,
                provider=provider,
                client=client,
                model_name=model_name,
                kind="item",
            )
            if not text:
                continue
            if not any(_is_similar_phrase(text, existing) for existing in dst):
                dst.append(text[:PROFILE_MAX_TEXT_CHARS])
                if len(dst) >= PROFILE_MAX_ITEMS:
                    break

    _append_limited(merged["preferences"], new_profile.get("preferences"))
    _append_limited(merged["constraints"], new_profile.get("constraints"))

    merged["preferences"] = merged["preferences"][-PROFILE_MAX_ITEMS:]
    merged["constraints"] = merged["constraints"][-PROFILE_MAX_ITEMS:]

    # LLMによる重複排除と整理（skip_llm_dedup=True の場合はスキップ）
    if not skip_llm_dedup:
        merged = _deduplicate_profile_with_llm(
            merged,
            provider=provider,
            client=client,
            model_name=model_name,
        )

    return merged


def _sanitize_log_for_profiling(
    messages: list[dict[str, Any]],
    max_content_chars: int = 5000,
) -> str:
    """Clean up conversation log to remove potential secrets before sending to LLM."""
    import re

    cleaned_lines = []

    # Simple regex to mask potential API keys or passwords in logs
    secret_re = re.compile(
        r"(password|passwd|secret|private_key|token|api_key)\s*[:=]\s*['\" \t]*([a-zA-Z0-9_\-]{8,})['\" \t]*",
        re.IGNORECASE,
    )
    key_re = re.compile(
        r"(AIzaSy[a-zA-Z0-9_\-]{33}|sk-[a-zA-Z0-9]{48}|ghp_[a-zA-Z0-9]{36})"
    )

    for m in messages:
        role = m.get("role", "")
        content = m.get("content", "")
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)

        # Mask secrets
        content = secret_re.sub(r"\1=********", content)
        content = key_re.sub("********", content)

        # Trim oversized messages (e.g. image data)
        if max_content_chars > 0 and len(content) > max_content_chars:
            content = content[:max_content_chars] + " ... [TRUNCATED]"

        cleaned_lines.append(f"{role.upper()}: {content}")

    return "\n".join(cleaned_lines)


def _update_profile_in_messages(
    profile: dict[str, Any], live_messages: list[dict[str, Any]]
) -> None:
    """Find and replace the [USER PROFILE] system message in a live messages list."""
    try:
        from .runtime.runtime_memory import _format_profile

        new_content = _format_profile(profile)
        for i, msg in enumerate(live_messages):
            if (
                isinstance(msg, dict)
                and msg.get("role") == "system"
                and isinstance(msg.get("content"), str)
                and msg["content"].startswith("[USER PROFILE]")
            ):
                live_messages[i] = {"role": "system", "content": new_content}
                return
    except Exception:
        pass


def _drop_forgotten_profile_items(
    profile: dict[str, Any], principal_id: str = ""
) -> dict[str, Any]:
    """Remove extracted profile items that match forgotten memory notes.

    Profile learning re-reads conversation logs, so without this check
    it would quietly re-create content the user deleted from long-term
    memory. Matching uses the same normalized note key as memory
    duplicate detection. The boundary comes from the LOCAL memory
    store, so it applies only to local profile learning: a Web
    principal's profile must not be filtered by the server-local
    user's forgets (and the scoped store keeps no tombstones to build
    a principal-specific boundary from).
    """
    if principal_id:
        return profile
    try:
        from .tools.long_memory import forgotten_note_keys, note_key_for

        forgotten = forgotten_note_keys()
    except Exception:
        return profile
    if not forgotten:
        return profile
    cleaned = dict(profile)
    for field in ("preferences", "constraints"):
        items = cleaned.get(field)
        if isinstance(items, list):
            cleaned[field] = [
                item
                for item in items
                if not (isinstance(item, str) and note_key_for(item) in forgotten)
            ]
    return cleaned


def run_profiling_async(messages: list[dict[str, Any]], core: Any) -> None:
    """Run the profiling process in a background thread to avoid blocking the user."""
    if not is_profiling_enabled():
        return

    if not messages:
        return

    principal_id = ""
    try:
        from .runtime.identity_context import get_current_turn_context

        turn = get_current_turn_context()
        if turn is not None and turn.authn_kind != "local":
            principal_id = turn.principal_id
            messages = [
                message
                for message in messages
                if isinstance(message, dict)
                and message.get("role") == "user"
                and message.get("actor_id") == principal_id
            ]
            if not messages:
                return
    except Exception:
        return

    # Deep copy messages to avoid thread-safety issues with the main loop
    try:
        messages_copy = json.loads(json.dumps(messages))
    except Exception:
        return

    thread = threading.Thread(
        target=_profile_worker,
        args=(messages_copy, core, messages, principal_id),
        daemon=True,
    )
    thread.start()


def _profile_worker(
    messages: list[dict[str, Any]],
    core: Any,
    live_messages: list[dict[str, Any]] | None = None,
    principal_id: str = "",
) -> None:
    """Background worker to analyze log, extract profile, and merge."""
    try:
        # 1) Initialize LLM Client
        from .providers import util_providers

        provider, client, model_name = util_providers.make_client(core)
        if not client:
            return

        # 2) Sanitize conversation log
        sanitized_log = _sanitize_log_for_profiling(messages)

        # 3) Call LLM to extract profile
        system_prompt = _(
            "You are a user profiling agent. Analyze the conversation log and extract the user's:\n"
            "1. Environment (OS, shell, editor, etc.)\n"
            "2. Preferences (coding style, preferred tools, verbosity preference, etc.)\n"
            "3. Constraints (security rules, offline requirements, etc.)\n\n"
            "Do NOT include temporary questions, chit-chat, or sensitive credentials.\n"
            "Do NOT extract temporary technical limitations, tool availability issues, or one-time constraints.\n"
            "Only extract rules the user explicitly stated and that apply long-term.\n"
            "Record preferences and constraints in the same language as the conversation (matching the user locale).\n"
            "You MUST respond ONLY with a valid JSON object matching this schema:\n"
            "{\n"
            '  "environment": {"os": "string", "shell": "string", "editor": "string"},\n'
            '  "preferences": ["string"],\n'
            '  "constraints": ["string"]\n'
            "}"
        )

        user_prompt = f"CONVERSATION LOG:\n{sanitized_log}"

        # Call LLM based on provider
        raw_response = _llm_simple_text(
            provider=provider,
            client=client,
            model_name=model_name,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=_PROFILE_ANSWER_TOKENS,
            temperature=0.0,
        )

        # Cleanup JSON markdown blocks if any
        cleaned = raw_response.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].startswith("```"):
                lines = lines[:-1]
            cleaned = "\n".join(lines).strip()

        # Parse extracted profile
        new_profile = json.loads(cleaned)
        if not isinstance(new_profile, dict):
            return
        # Forget boundary: never re-learn items the user deliberately
        # forgot from long-term memory.
        new_profile = _drop_forgotten_profile_items(new_profile, principal_id)

        # 4) Smart Merge and Save
        old_profile = load_profile(principal_id)
        merged_profile = smart_merge_profiles(
            old_profile,
            new_profile,
            provider=provider,
            client=client,
            model_name=model_name,
        )
        save_profile(merged_profile, principal_id)

        # 5) Update in-memory messages with the new profile
        if live_messages is not None and not principal_id:
            _update_profile_in_messages(merged_profile, live_messages)

    except Exception:
        # Fail silently in background thread to avoid interrupting the user
        pass


def _profiling_turns(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The user's messages, each after the start of the reply it answers.

    Tool results and long replies say little about the user, and made one
    request millions of characters long.
    """

    def clip(message: dict[str, Any], limit: int) -> dict[str, Any]:
        content = message.get("content")
        if isinstance(content, list):
            # Attached images and files are not text about the user.
            content = "\n".join(
                part["text"]
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
        text = content if isinstance(content, str) else ""
        return {
            "role": message["role"],
            "content": text if len(text) <= limit else text[:limit] + "…",
        }

    turns: list[dict[str, Any]] = []
    reply: dict[str, Any] | None = None
    for message in messages:
        role = message.get("role")
        if role == "assistant":
            clipped = clip(message, _REBUILD_REPLY_CHARS)
            if clipped["content"].strip():
                reply = clipped
        elif role == "user":
            clipped = clip(message, _REBUILD_USER_CHARS)
            if not clipped["content"].strip():
                continue
            if reply is not None:
                turns.append(reply)
                reply = None
            turns.append(clipped)
    return turns


def profile_from_logs(
    core: Any,
    max_log_files: int | None = None,
) -> dict[str, Any] | None:
    """Synchronously analyze past logs, extract profile, merge, and save."""
    # 1) Gather messages from past logs
    from uagent.utils.paths import get_log_dir
    from uagent.runtime.identity_context import get_current_turn_context

    log_dir = get_log_dir()
    turn_context = get_current_turn_context()
    principal_id = ""
    if turn_context is not None and turn_context.authn_kind != "local":
        principal_id = turn_context.principal_id
    sqlite_sources: list[tuple[str, list[dict[str, Any]]]] = []
    use_sqlite = (
        os.environ.get("UAGENT_SESSION_BACKEND", "sqlite").strip().lower() == "sqlite"
        and getattr(core, "session_store", None) is not None
    )
    if use_sqlite:
        store = core.session_store
        list_kwargs = {"principal_id": principal_id} if principal_id else {}
        # Newest first, so that only the sessions in use are read.
        for row in store.list_sessions(**list_kwargs):
            # Child objectives and generated findings are not user preferences.
            # Exclude them before retrieval and the max_log_files selection.
            if row.get("entry_point") == "sub-agent":
                continue
            session_id = str(row["session_id"])
            messages = store.list_messages(session_id)
            if principal_id:
                messages = [
                    message
                    for message in messages
                    if message.get("role") != "user"
                    or message.get("actor_id") == principal_id
                ]
            messages = _profiling_turns(messages)
            if messages:
                sqlite_sources.append((session_id, messages))
                if len(sqlite_sources) == max_log_files:
                    break
        sqlite_sources.reverse()
        if not sqlite_sources:
            return None
    else:
        if principal_id:
            return None
        if not os.path.exists(log_dir):
            return None
        log_files = sorted(
            [
                f
                for f in os.listdir(log_dir)
                if f.startswith("scheck_log_") and f.endswith(".jsonl")
            ]
        )
        if not log_files:
            return None
        # Limit to most recent N files if max_log_files is set
        if max_log_files is not None and max_log_files > 0:
            log_files = log_files[-max_log_files:]

    # 2) Initialize LLM Client
    from .providers import util_providers

    provider, client, model_name = util_providers.make_client(core)
    if not client:
        raise RuntimeError(_("Failed to initialize LLM client."))

    # 3) Process logs in chunks chronologically (oldest to newest)
    total_files = len(sqlite_sources) if use_sqlite else len(log_files)
    print(
        _("Found %(total_files)d log files. Starting incremental profiling...")
        % {"total_files": total_files}
    )

    current_profile = {"environment": {}, "preferences": [], "constraints": []}
    message_buffer: list[dict[str, Any]] = []
    answered = False
    last_error = ""

    system_prompt = _(
        "You are a user profiling agent. Analyze the conversation log and extract:\n"
        "1. Environment (OS, shell, editor) — only if clearly evident from the log.\n"
        "2. Preferences — specific, actionable traits observed from the user's actual requests and corrections:\n"
        "   - Response style: concise or verbose? Code-heavy or prose-heavy? Bullet points or paragraphs?\n"
        "   - Language: prefers Japanese, English, or mixed?\n"
        "   - Tool usage: which tools/commands does the user frequently reach for?\n"
        "   - Quality standard: tolerates quick workarounds or insists on proper solutions?\n"
        "   - Confirmation: wants explicit approval before file operations, or prefers to skip prompts?\n"
        "   - Any other recurring pattern in how the user gives instructions.\n"
        "3. Constraints — explicit rules the user stated (e.g. 'must be offline', 'no external APIs', 'keep it simple', 'no extra dependencies').\n\n"
        "Do NOT infer preferences from a single request; only extract patterns that appear repeatedly.\n"
        "Do NOT include temporary questions, chit-chat, or sensitive credentials.\n"
        "Do NOT extract temporary technical limitations, tool availability issues, or one-time constraints.\n"
        "Only extract rules the user explicitly stated and that apply long-term.\n"
        "Record preferences and constraints in the same language as the conversation (matching the user locale).\n"
        "You MUST respond ONLY with a valid JSON object matching this schema:\n"
        "{\n"
        '  "environment": {"os": "string", "shell": "string", "editor": "string"},\n'
        '  "preferences": ["string"],\n'
        '  "constraints": ["string"]\n'
        "}"
    )

    def process_chunk(
        messages_chunk: list[dict[str, Any]], step_info: str
    ) -> dict[str, Any] | None:
        nonlocal last_error
        if not messages_chunk:
            return None
        sanitized_log = _sanitize_log_for_profiling(messages_chunk)
        user_prompt = f"CONVERSATION LOG:\n{sanitized_log}"

        raw_response = ""
        try:
            raw_response = _llm_simple_text(
                provider=provider,
                client=client,
                model_name=model_name,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                max_tokens=_PROFILE_ANSWER_TOKENS,
                temperature=0.0,
            )

            cleaned = raw_response.strip()
            if not cleaned:
                raise ValueError("empty answer")
            if cleaned.startswith("```"):
                lines = cleaned.splitlines()
                if lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].startswith("```"):
                    lines = lines[:-1]
                cleaned = "\n".join(lines).strip()

            new_prof = json.loads(cleaned)
            if isinstance(new_prof, dict):
                return new_prof
            raise ValueError("not a JSON object")
        except Exception as e:
            last_error = f"{type(e).__name__}: {e}"
            print(
                "  "
                + _("[Warning] Failed to process chunk (%(step)s): %(err)s")
                % {"step": step_info, "err": e}
            )
        return None

    def process_buffer(idx: int) -> None:
        nonlocal answered, current_profile, message_buffer
        if not message_buffer:
            return
        progress = int((idx + 1) / total_files * 100)
        step_info = f"File {idx + 1}/{total_files} ({progress}%)"
        print(
            _("Processing chunk up to %(step)s (messages: %(n)d)...")
            % {"step": step_info, "n": len(message_buffer)}
        )
        extracted_prof = process_chunk(message_buffer, step_info)
        message_buffer = []
        if extracted_prof is None:
            return
        answered = True
        current_profile = smart_merge_profiles(
            current_profile,
            extracted_prof,
            provider=provider,
            client=client,
            model_name=model_name,
            skip_llm_dedup=True,
        )

    # Iterate through all files in chronological order
    sources = sqlite_sources if use_sqlite else [(lf, None) for lf in log_files]
    for idx, (source_name, source_messages) in enumerate(sources):
        if use_sqlite:
            file_messages = source_messages or []
        else:
            p = os.path.join(log_dir, source_name)
            file_messages = []
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        try:
                            data = json.loads(line)
                            if "role" in data and "content" in data:
                                file_messages.append(data)
                        except Exception:
                            pass
            except Exception:
                continue

            file_messages = _profiling_turns(file_messages)

        for position, message in enumerate(file_messages):
            message_buffer.append(message)
            size = sum(len(item["content"]) for item in message_buffer)
            if size >= _REBUILD_CHUNK_CHARS and position < len(file_messages) - 1:
                process_buffer(idx)
        # Sessions share a request until it is full, or the last one is reached.
        if idx == total_files - 1 or (
            sum(len(item["content"]) for item in message_buffer) >= _REBUILD_CHUNK_CHARS
        ):
            process_buffer(idx)

    # A failed rebuild must not replace the profile with an empty one.
    if not answered or not any(current_profile.values()):
        raise RuntimeError(
            _(
                "The profile was not changed: the model returned no usable answer (%(err)s)."
            )
            % {"err": last_error or "empty profile"}
        )
    # What the logs do not show does not replace a known value.
    current_profile["environment"] = {
        **load_profile(principal_id)["environment"],
        **current_profile["environment"],
    }

    # Final LLM dedup: run once on the complete merged profile
    if provider and client is not None and model_name:
        current_profile = _deduplicate_profile_with_llm(
            current_profile,
            provider=provider,
            client=client,
            model_name=model_name,
        )

    # Save the final merged profile
    save_profile(current_profile, principal_id)
    return current_profile
