"""uagent.translate

Lightweight, optional translation helpers.

Design goals:
- Off by default: if env vars are not set, do nothing.
- Stateless per call (no session/history).
- Safe failure: on errors, return original text and a diagnostic string.

Env vars
--------
Enable translation by setting these:
- UAGENT_TRANSLATE_PROVIDER:
    - openai / azure / openrouter / openai_compat -> OpenAI-compatible HTTP providers
    - gemini -> google-genai
    - claude -> anthropic
- UAGENT_TRANSLATE_TO_LLM: e.g. 'en'
- UAGENT_TRANSLATE_FROM_LLM: e.g. 'ja'

Translation settings:
- UAGENT_TRANSLATE_DEPNAME: model name for translation (optional; falls back per provider)
- UAGENT_TRANSLATE_API_KEY: optional (falls back per provider)
- UAGENT_TRANSLATE_BASE_URL: optional (OpenAI-compatible providers only)

Notes:
- Gemini / Claude are implemented with lazy imports and best-effort fallbacks.
- If a provider is unavailable or translation fails, the original text is returned.
"""

from __future__ import annotations

import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Optional

from .auth.provider_credentials import (
    CredentialDeniedError,
    get_provider_api_key,
    require_env_key_allowed,
    require_provider_key_allowed,
)
from .env_utils import env_get
from .i18n import _

_LANG_RE = re.compile(r"^[a-zA-Z]{2,3}([_-][a-zA-Z0-9]{2,8})*$")


def _norm_lang(tag: str) -> str:
    t = (tag or "").strip().lower().replace("-", "_")
    if not t:
        return ""
    if not _LANG_RE.match(t):
        return ""
    return t


def _looks_english(text: str) -> bool:
    # Conservative heuristic: if mostly ASCII and contains common English letters.
    if not text:
        return True
    sample = text[:4000]
    ascii_count = sum(1 for ch in sample if ord(ch) < 128)
    ratio = ascii_count / max(1, len(sample))
    if ratio < 0.92:
        return False
    letters = sum(1 for ch in sample if "a" <= ch.lower() <= "z")
    return letters >= 10


def _translate_api_key(provider: str, *env_names: str) -> str:
    specific = _env_first(*env_names)
    if specific:
        require_provider_key_allowed(provider)
        return specific
    # Both generic names are among ``env_names``.
    return get_provider_api_key(provider) or ""


def _env_first(*names: str) -> str:
    for name in names:
        v = (env_get(name) or "").strip()
        if v:
            require_env_key_allowed(name)
            return v
    return ""


@dataclass
class TranslateConfig:
    provider: str
    to_llm: str
    from_llm: str
    depname: str
    api_key: str
    base_url: str


def load_translate_config() -> Optional[TranslateConfig]:
    """The translation settings; None when unset or its key is refused."""
    try:
        return _load_translate_config()
    except CredentialDeniedError:
        return None


def _load_translate_config() -> Optional[TranslateConfig]:
    provider = (env_get("UAGENT_TRANSLATE_PROVIDER") or "").strip().lower()
    if not provider:
        return None

    to_llm = _norm_lang(env_get("UAGENT_TRANSLATE_TO_LLM") or "")
    from_llm = _norm_lang(env_get("UAGENT_TRANSLATE_FROM_LLM") or "")

    if provider in ("openai", "openai_compat"):
        depname = _env_first("UAGENT_TRANSLATE_DEPNAME", "UAGENT_OPENAI_DEPNAME")
        api_key = _translate_api_key(
            provider,
            "UAGENT_TRANSLATE_API_KEY",
            "UAGENT_OPENAI_API_KEY",
            "UAGENT_API_KEY",
        )
        base_url = _env_first(
            "UAGENT_TRANSLATE_BASE_URL", "UAGENT_OPENAI_BASE_URL", "UAGENT_BASE_URL"
        )
    elif provider == "azure":
        depname = _env_first("UAGENT_TRANSLATE_DEPNAME", "UAGENT_AZURE_DEPNAME")
        api_key = _translate_api_key(
            provider,
            "UAGENT_TRANSLATE_API_KEY",
            "UAGENT_AZURE_API_KEY",
            "UAGENT_API_KEY",
        )
        base_url = _env_first(
            "UAGENT_TRANSLATE_BASE_URL", "UAGENT_AZURE_BASE_URL", "UAGENT_BASE_URL"
        )
    elif provider == "openrouter":
        depname = _env_first("UAGENT_TRANSLATE_DEPNAME", "UAGENT_OPENROUTER_DEPNAME")
        api_key = _translate_api_key(
            provider,
            "UAGENT_TRANSLATE_API_KEY",
            "UAGENT_OPENROUTER_API_KEY",
            "UAGENT_API_KEY",
        )
        base_url = _env_first(
            "UAGENT_TRANSLATE_BASE_URL",
            "UAGENT_OPENROUTER_BASE_URL",
            "UAGENT_BASE_URL",
        )
    elif provider == "gemini":
        depname = _env_first("UAGENT_TRANSLATE_DEPNAME", "UAGENT_GEMINI_DEPNAME")
        api_key = _translate_api_key(
            provider,
            "UAGENT_TRANSLATE_API_KEY",
            "UAGENT_GEMINI_API_KEY",
            "UAGENT_API_KEY",
        )
        base_url = _env_first("UAGENT_TRANSLATE_BASE_URL", "UAGENT_BASE_URL")
    elif provider == "claude":
        depname = _env_first("UAGENT_TRANSLATE_DEPNAME", "UAGENT_CLAUDE_DEPNAME")
        api_key = _translate_api_key(
            provider,
            "UAGENT_TRANSLATE_API_KEY",
            "UAGENT_CLAUDE_API_KEY",
            "UAGENT_API_KEY",
        )
        base_url = _env_first("UAGENT_TRANSLATE_BASE_URL", "UAGENT_BASE_URL")
    else:
        depname = _env_first("UAGENT_TRANSLATE_DEPNAME")
        api_key = _translate_api_key(
            provider, "UAGENT_TRANSLATE_API_KEY", "UAGENT_API_KEY"
        )
        base_url = _env_first("UAGENT_TRANSLATE_BASE_URL", "UAGENT_BASE_URL")

    return TranslateConfig(
        provider=provider,
        to_llm=to_llm,
        from_llm=from_llm,
        depname=depname,
        api_key=api_key,
        base_url=base_url,
    )


def _translation_prompts(src_lang: str, dst_lang: str, text: str) -> tuple[str, str]:
    system = _(
        "translate.engine_system_prompt",
        default=(
            "You are a translation engine. "
            "Translate the user's text faithfully. "
            "Do not add explanations. "
            "Preserve code blocks, inline code, JSON, file paths, and URLs verbatim."
        ),
    )
    user = (
        f"Translate from {src_lang or 'auto'} to {dst_lang}.\n\n"
        "Return only the translated text.\n\n"
        f"TEXT:\n{text}"
    )
    return system, user


@contextmanager
def _translation_chat_span(cfg: TranslateConfig):
    """Open a best-effort ``chat`` span for one translation call.

    Translation calls provider SDKs directly, bypassing the round
    orchestrator that owns the canonical chat span, so without this
    they are invisible in traces. Observability failures never break
    the translation call.
    """
    span = None
    span_manager = None
    try:
        from .runtime.observability.bootstrap import get_observability_backend
        from .runtime.observability.runtime import current_conversation_id

        attributes: dict[str, Any] = {
            "uag.llm.provider": str(cfg.provider or "").strip(),
            "uag.llm.model": str(cfg.depname or "").strip(),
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
    except BaseException:
        if span_manager is not None:
            span_manager.__exit__(*sys.exc_info())
        raise
    else:
        if span_manager is not None:
            span_manager.__exit__(None, None, None)


def _translation_response_attributes(response: Any) -> dict[str, Any]:
    """Extract reported response metadata in internal ``uag.llm.*`` names.

    Mirrors the response shapes the three translation providers
    return: Chat Completions (``choices[].finish_reason``), Gemini
    (``model_version``, ``response_id``, ``candidates[].finish_reason``)
    and Claude (top-level ``stop_reason``). Only values the provider
    actually reported are returned.
    """

    def _field(value: Any, name: str) -> Any:
        if isinstance(value, dict):
            return value.get(name)
        return getattr(value, name, None)

    attributes: dict[str, Any] = {}
    model = _field(response, "model") or _field(response, "model_version")
    if isinstance(model, str) and model.strip():
        attributes["uag.llm.response_model"] = model.strip()
    response_id = _field(response, "id") or _field(response, "response_id")
    if isinstance(response_id, str) and response_id.strip():
        attributes["uag.llm.response_id"] = response_id.strip()
    choices = _field(response, "choices")
    if not isinstance(choices, (list, tuple)):
        choices = _field(response, "candidates")
    if isinstance(choices, (list, tuple)):
        reasons: list[str] = []
        for choice in choices:
            reason = _field(choice, "finish_reason")
            if isinstance(reason, str) and reason.strip():
                reasons.append(reason.strip())
        if reasons:
            attributes["uag.llm.finish_reasons"] = reasons
    else:
        stop_reason = _field(response, "stop_reason")
        if isinstance(stop_reason, str) and stop_reason.strip():
            attributes["uag.llm.finish_reasons"] = [stop_reason.strip()]
    return attributes


def _record_translation_span(
    span: Any,
    response: Any,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    """Attach a translation response's reported usage and metadata.

    Only values the provider actually reported are recorded; the
    counts stay on this span and never enter the conversation's own
    usage accounting.
    """
    if span is None:
        return
    try:
        if input_tokens:
            span.set_attribute("uag.tokens.reported.input", int(input_tokens))
        if output_tokens:
            span.set_attribute("uag.tokens.reported.output", int(output_tokens))
        for key, value in _translation_response_attributes(response).items():
            span.set_attribute(key, value)
    except Exception:
        pass


def _record_translation_failure(
    span: Any,
    *,
    core: Any,
    cfg: TranslateConfig,
    error: BaseException,
    messages: Any,
) -> None:
    """Mark the span failed and record the error for diagnosis.

    Recording is best-effort (``record_llm_error`` swallows its own
    failures and no-ops without an attached session); the caller still
    returns the original text exactly as before.
    """
    if span is not None:
        try:
            span.set_attribute("uag.error.type", type(error).__name__)
        except Exception:
            pass
        try:
            # The provider exception is caught inside the span, so the
            # backend never sees it; mark the span failed explicitly or
            # its duration metric carries no error dimension.
            span.set_status("error", type(error).__name__)
        except Exception:
            pass
    try:
        from .runtime.llm_error_log import record_llm_error

        record_llm_error(
            core=core,
            provider=cfg.provider,
            model=cfg.depname,
            error=error,
            messages=messages,
        )
    except Exception:
        pass


def _usage_int(usage: Any, name: str) -> int:
    try:
        return int(getattr(usage, name, 0) or 0)
    except (TypeError, ValueError):
        return 0


def _translate_openai_compat(
    text: str,
    *,
    src_lang: str,
    dst_lang: str,
    cfg: TranslateConfig,
    core: Any = None,
) -> tuple[str, str]:
    try:
        from openai import OpenAI  # lazy
    except Exception:
        OpenAI = None
    if OpenAI is None:
        return text, "openai package is not installed."
    if not cfg.depname:
        return text, "UAGENT_TRANSLATE_DEPNAME is not set (skip translation)."

    request_messages: list[dict[str, Any]] = []
    with _translation_chat_span(cfg) as span:
        try:
            kwargs: dict[str, Any] = {}
            if cfg.api_key:
                kwargs["api_key"] = cfg.api_key
            if cfg.base_url:
                kwargs["base_url"] = cfg.base_url

            client = OpenAI(**kwargs)
            system, user = _translation_prompts(src_lang, dst_lang, text)
            request_messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ]

            max_tokens = 4096
            try:
                from .llmcapa_util import clamp_max_tokens

                max_tokens = clamp_max_tokens(max_tokens, cfg.depname, cfg.provider)
            except Exception:
                pass

            from .providers.simple_chat import create_simple_chat

            resp = create_simple_chat(
                client,
                provider=cfg.provider,
                model=cfg.depname,
                messages=request_messages,
                temperature=0,
                max_tokens=max_tokens,
            )
            usage = getattr(resp, "usage", None)
            _record_translation_span(
                span,
                resp,
                input_tokens=_usage_int(usage, "prompt_tokens"),
                output_tokens=_usage_int(usage, "completion_tokens"),
            )
            out = (resp.choices[0].message.content or "").strip()
            if not out:
                return text, "translation model returned empty text"
            return out, ""
        except Exception as e:
            _record_translation_failure(
                span, core=core, cfg=cfg, error=e, messages=request_messages
            )
            return text, f"openai_compat translate error: {type(e).__name__}: {e}"


def _extract_gemini_text(resp: Any) -> str:
    out = getattr(resp, "text", None)
    if isinstance(out, str) and out.strip():
        return out.strip()

    parts_out: list[str] = []
    try:
        candidates = getattr(resp, "candidates", None)
        if candidates:
            candidate = candidates[0]
            content = getattr(candidate, "content", None)
            parts = getattr(content, "parts", None)
            if parts:
                for part in parts:
                    t = getattr(part, "text", None)
                    if isinstance(t, str) and t.strip():
                        parts_out.append(t)
    except Exception:
        pass
    return "".join(parts_out).strip()


def _translate_gemini(
    text: str,
    *,
    src_lang: str,
    dst_lang: str,
    cfg: TranslateConfig,
    core: Any = None,
) -> tuple[str, str]:
    try:
        from google import genai  # lazy
        from google.genai import types as gemini_types
    except Exception:
        genai = None
        gemini_types = None
    if genai is None:
        return text, "google-genai package is not installed."
    if not cfg.depname:
        return text, "UAGENT_TRANSLATE_DEPNAME is not set (skip translation)."

    request_messages: list[dict[str, Any]] = []
    with _translation_chat_span(cfg) as span:
        try:
            kwargs: dict[str, Any] = {}
            if cfg.api_key:
                kwargs["api_key"] = cfg.api_key
            client = genai.Client(**kwargs)

            system, user = _translation_prompts(src_lang, dst_lang, text)
            prompt = f"{system}\n\n{user}"
            request_messages = [{"role": "user", "content": prompt}]

            gen_config: Any = None
            if gemini_types is not None:
                try:
                    max_out = 4096
                    try:
                        from .llmcapa_util import clamp_max_tokens

                        max_out = clamp_max_tokens(
                            max_out, cfg.depname, cfg.provider or "gemini"
                        )
                    except Exception:
                        pass
                    gen_config = gemini_types.GenerateContentConfig(
                        temperature=0,
                        max_output_tokens=max_out,
                        automatic_function_calling=gemini_types.AutomaticFunctionCallingConfig(
                            disable=True
                        ),
                    )
                except Exception:
                    try:
                        gen_config = gemini_types.GenerateContentConfig(
                            temperature=0,
                            automatic_function_calling=gemini_types.AutomaticFunctionCallingConfig(
                                disable=True
                            ),
                        )
                    except Exception:
                        gen_config = None

            try:
                if gen_config is not None:
                    resp = client.models.generate_content(
                        model=cfg.depname,
                        contents=prompt,
                        config=gen_config,
                    )
                else:
                    resp = client.models.generate_content(
                        model=cfg.depname,
                        contents=prompt,
                    )
            except TypeError:
                if gen_config is not None:
                    resp = client.models.generate_content(
                        model=cfg.depname,
                        contents=[{"role": "user", "parts": [{"text": prompt}]}],
                        config=gen_config,
                    )
                else:
                    resp = client.models.generate_content(
                        model=cfg.depname,
                        contents=[{"role": "user", "parts": [{"text": prompt}]}],
                    )

            usage = getattr(resp, "usage_metadata", None)
            _record_translation_span(
                span,
                resp,
                input_tokens=_usage_int(usage, "prompt_token_count"),
                output_tokens=_usage_int(usage, "candidates_token_count")
                + _usage_int(usage, "thoughts_token_count"),
            )
            out = _extract_gemini_text(resp)
            if not out:
                return text, "translation model returned empty text"
            return out, ""
        except Exception as e:
            _record_translation_failure(
                span, core=core, cfg=cfg, error=e, messages=request_messages
            )
            return text, f"gemini translate error: {type(e).__name__}: {e}"


def _translate_claude(
    text: str,
    *,
    src_lang: str,
    dst_lang: str,
    cfg: TranslateConfig,
    core: Any = None,
) -> tuple[str, str]:
    try:
        from anthropic import Anthropic  # lazy
    except Exception:
        Anthropic = None
    if Anthropic is None:
        return text, "anthropic package is not installed."
    if not cfg.depname:
        return text, "UAGENT_TRANSLATE_DEPNAME is not set (skip translation)."

    request_messages: list[dict[str, Any]] = []
    with _translation_chat_span(cfg) as span:
        try:
            kwargs: dict[str, Any] = {}
            if cfg.api_key:
                kwargs["api_key"] = cfg.api_key
            client = Anthropic(**kwargs)

            system, user = _translation_prompts(src_lang, dst_lang, text)
            request_messages = [{"role": "user", "content": user}]
            max_tokens = 4096
            try:
                from .llmcapa_util import clamp_max_tokens

                max_tokens = clamp_max_tokens(
                    max_tokens, cfg.depname, cfg.provider or "claude"
                )
            except Exception:
                pass

            response = client.messages.create(
                model=cfg.depname,
                max_tokens=max_tokens,
                temperature=0,
                system=system,
                messages=request_messages,
            )
            usage = getattr(response, "usage", None)
            _record_translation_span(
                span,
                response,
                input_tokens=_usage_int(usage, "input_tokens")
                + _usage_int(usage, "cache_read_input_tokens")
                + _usage_int(usage, "cache_creation_input_tokens"),
                output_tokens=_usage_int(usage, "output_tokens"),
            )

            parts_out: list[str] = []
            content = getattr(response, "content", None)
            if content:
                for block in content:
                    btype = (
                        block.get("type")
                        if isinstance(block, dict)
                        else getattr(block, "type", None)
                    )
                    if btype != "text":
                        continue
                    txt = (
                        block.get("text")
                        if isinstance(block, dict)
                        else getattr(block, "text", None)
                    )
                    if isinstance(txt, str) and txt.strip():
                        parts_out.append(txt)

            out = "".join(parts_out).strip()
            if not out:
                return text, "translation model returned empty text"
            return out, ""
        except Exception as e:
            _record_translation_failure(
                span, core=core, cfg=cfg, error=e, messages=request_messages
            )
            return text, f"claude translate error: {type(e).__name__}: {e}"


def translate_text(
    text: str,
    *,
    direction: str,
    src_lang: str,
    cfg: Optional[TranslateConfig] = None,
    core: Any = None,
) -> tuple[str, str]:
    """Translate text in one direction.

    direction:
      - 'to_llm': translate into cfg.to_llm
      - 'from_llm': translate into cfg.from_llm

    Returns: (translated_text, diagnostic_message)
    - diagnostic_message is '' on success or when translation is skipped.

    Each provider call is observed with a chat span (reported usage and
    response metadata only; nothing enters the conversation's usage
    accounting), and a provider failure is recorded for diagnosis when
    ``core`` carries an attached session. Neither changes the returned
    text: failures still return the original text.
    """

    cfg = cfg or load_translate_config()
    if cfg is None:
        return text, ""

    if not isinstance(text, str) or not text.strip():
        return text, ""

    if direction == "to_llm":
        dst_lang = cfg.to_llm
    elif direction == "from_llm":
        dst_lang = cfg.from_llm
    else:
        return text, f"invalid translate direction: {direction!r}"

    if not dst_lang:
        return text, ""

    if dst_lang.split("_", 1)[0] == "en" and _looks_english(text):
        return text, ""

    if cfg.provider in ("openai", "azure", "openrouter", "openai_compat"):
        return _translate_openai_compat(
            text, src_lang=src_lang, dst_lang=dst_lang, cfg=cfg, core=core
        )
    if cfg.provider == "gemini":
        return _translate_gemini(
            text, src_lang=src_lang, dst_lang=dst_lang, cfg=cfg, core=core
        )
    if cfg.provider == "claude":
        return _translate_claude(
            text, src_lang=src_lang, dst_lang=dst_lang, cfg=cfg, core=core
        )

    return (
        text,
        f"translate provider not implemented: {cfg.provider!r} (set to an OpenAI-compatible provider, gemini, or claude)",
    )
