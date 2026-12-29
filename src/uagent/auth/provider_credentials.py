from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping

from ..i18n import _
from ..runtime.logging_setup import log_event
from .credential_store import Credential, CredentialKind, CredentialStore

_PROVIDER_KEY_ENV_RE = re.compile(r"UAGENT_([A-Z0-9_]+)_API_KEY")
# Keys of one provider for one feature, such as UAGENT_GROK_IMG_GENERATE_API_KEY.
_FEATURE_SUFFIX_RE = re.compile(r"_(?:IMG_[A-Z]+|EMBEDDING)$")


class CredentialDeniedError(RuntimeError):
    """A configured provider credential is refused by the enterprise policy.

    Raised instead of returning no key: provider SDKs read their own
    environment variables when no key is passed, which would bypass the
    refusal.
    """


_PROVIDER_ENV_NAMES: dict[str, tuple[str, ...]] = {
    "openai": ("UAGENT_OPENAI_API_KEY", "OPENAI_API_KEY"),
    "meta": ("UAGENT_META_API_KEY", "META_API_KEY"),
    "azure": ("UAGENT_AZURE_API_KEY", "AZURE_OPENAI_API_KEY"),
    "grok": ("UAGENT_GROK_API_KEY", "UAGENT_XAI_API_KEY", "XAI_API_KEY"),
    "xai": ("UAGENT_XAI_API_KEY", "UAGENT_GROK_API_KEY", "XAI_API_KEY"),
    "gemini": ("UAGENT_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "vertexai": ("UAGENT_VERTEXAI_API_KEY", "VERTEXAI_API_KEY"),
    "vertex": ("UAGENT_VERTEXAI_API_KEY", "VERTEXAI_API_KEY"),
    "google": (
        "UAGENT_GEMINI_API_KEY",
        "UAGENT_GOOGLE_API_KEY",
        "UAGENT_VERTEXAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "VERTEXAI_API_KEY",
    ),
    "deepseek": ("UAGENT_DEEPSEEK_API_KEY",),
    "zai": ("UAGENT_ZAI_API_KEY",),
    "nvidia": ("UAGENT_NVIDIA_API_KEY",),
    "openrouter": ("UAGENT_OPENROUTER_API_KEY", "OPENROUTER_API_KEY"),
    "perplexity": ("UAGENT_PERPLEXITY_API_KEY", "PERPLEXITY_API_KEY"),
    "typesafe": (
        "UAGENT_DECISION_TYPESAFE_API_KEY",
        "UAGENT_TYPESAFE_API_KEY",
        "TYPESAFE_API_KEY",
    ),
    "anthropic": ("UAGENT_CLAUDE_API_KEY", "ANTHROPIC_API_KEY"),
    "claude": ("UAGENT_CLAUDE_API_KEY", "ANTHROPIC_API_KEY"),
    "sarashina": ("UAGENT_SARASHINA_API_KEY", "SARASHINA_API_KEY"),
    # Ollama is local and the key is optional; keep the explicit name for
    # credential lookup while the client falls back to a dummy value.
    "ollama": ("UAGENT_OLLAMA_API_KEY",),
    # vLLM's OpenAI-compatible server may be configured with --api-key.
    "vllm": ("UAGENT_VLLM_API_KEY", "VLLM_API_KEY"),
    "muse_inference": ("UAGENT_MUSE_INFERENCE_API_KEY",),
    "inception": ("UAGENT_INCEPTION_API_KEY", "INCEPTION_API_KEY"),
}


def _refusal_reason(name: str, env_name: str | None = None) -> str | None:
    """Return why the policy refuses a found credential, or ``None``.

    One environment variable can serve several provider names (for
    example ``grok`` and ``xai``), so a denial of any of them applies.
    """
    names = {name}
    if env_name is not None:
        names.update(
            f"provider/{provider}"
            for provider, env_names in _PROVIDER_ENV_NAMES.items()
            if env_name in env_names
        )
    try:
        from ..tools.enterprise_policy import get_enterprise_policy

        policy = get_enterprise_policy()
        denied = any(policy.decide_credential(item).denied for item in names)
    except Exception:
        # The rules are unknown, so a configured denial must be assumed.
        return "policy_unavailable"
    return "denied" if denied else None


def _require_allowed(name: str, env_name: str | None = None) -> None:
    reason = _refusal_reason(name, env_name)
    if reason is None:
        return
    log_event("credential.refused", credential_name=name, reason=reason)
    if reason == "denied":
        message = _("The enterprise policy denies the credential %(name)s.", name=name)
    else:
        message = _(
            "The credential %(name)s is refused because the enterprise policy "
            "cannot be read.",
            name=name,
        )
    raise CredentialDeniedError(message)


def require_env_key_allowed(env_name: str) -> None:
    """Refuse a provider key that a caller read from ``env_name`` itself.

    Names that do not hold a provider API key pass unchecked, so generic
    environment lookups can call this for every name.
    """
    match = _PROVIDER_KEY_ENV_RE.fullmatch(env_name)
    owners = [
        provider
        for provider, env_names in _PROVIDER_ENV_NAMES.items()
        if env_name in env_names
    ]
    if match is not None:
        _require_allowed(f"provider/{match.group(1).lower()}", env_name)
        provider = _FEATURE_SUFFIX_RE.sub("", match.group(1))
        if provider != match.group(1):
            require_provider_key_allowed(provider)
    elif owners:
        _require_allowed(f"provider/{owners[0]}", env_name)


def require_provider_key_allowed(provider: str) -> None:
    """Refuse a key that is not named after ``provider`` but is sent to it.

    ``UAGENT_TRANSLATE_API_KEY`` and similar names do not tell which provider
    receives the key, so the caller that resolved the provider has to ask.
    """
    normalized = str(provider or "").strip().lower()
    if not normalized:
        return
    # The main variable also names the aliases, for example grok and xai.
    env_names = _PROVIDER_ENV_NAMES.get(normalized)
    _require_allowed(f"provider/{normalized}", env_names[0] if env_names else None)


def get_provider_credential(
    provider: str,
    *,
    store: CredentialStore | None = None,
    environ: Mapping[str, str] | None = None,
    env_getter: Callable[[str], str | None] | None = None,
) -> Credential | None:
    """Resolve a provider API key from CredentialStore, then environment.

    Raises ``CredentialDeniedError`` when a key exists but the enterprise
    policy refuses it.
    """
    normalized = str(provider or "").strip().lower()
    if not normalized:
        return None

    name = f"provider/{normalized}"
    if store is not None:
        try:
            credential = store.get(name)
        except Exception:
            credential = None
        if (
            credential is not None
            and credential.kind is CredentialKind.API_KEY
            and credential.secret
        ):
            _require_allowed(name)
            return credential

    env = environ if environ is not None else os.environ
    names = _PROVIDER_ENV_NAMES.get(
        normalized,
        (f"UAGENT_{normalized.upper()}_API_KEY",),
    )
    for env_name in names:
        if env_getter is not None:
            try:
                value = str(env_getter(env_name) or "").strip()
            except (KeyError, ValueError):
                # Some host getters are strict and raise for an unset
                # variable. Credential lookup treats an absent optional key
                # as a miss so local providers (LM Studio/Ollama) can use
                # their dummy SDK key without requiring configuration.
                value = ""
        else:
            value = str(env.get(env_name, "") or "").strip()
        if value:
            _require_allowed(name, env_name)
            return Credential(
                name=name,
                kind=CredentialKind.API_KEY,
                secret=value,
                metadata={"source": "environment", "environment": env_name},
            )
    return None


def get_provider_credential_source(
    provider: str,
    *,
    store: CredentialStore | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Return the non-secret source of a provider credential.

    ``credential_store`` is preferred over environment variables. UAGENT_*
    variables are treated as explicitly configured; generic provider
    variables are reported separately so callers do not silently auto-select
    them for routing or billing decisions.
    """
    normalized = str(provider or "").strip().lower()
    if not normalized:
        return "none"
    name = f"provider/{normalized}"
    if store is not None:
        try:
            credential = store.get(name)
        except Exception:
            credential = None
        if (
            credential is not None
            and credential.kind is CredentialKind.API_KEY
            and credential.secret
        ):
            if _refusal_reason(name) is not None:
                return "none"
            return "credential_store"

    env = environ if environ is not None else os.environ
    names = _PROVIDER_ENV_NAMES.get(
        normalized,
        (f"UAGENT_{normalized.upper()}_API_KEY",),
    )
    for env_name in names:
        if str(env.get(env_name, "") or "").strip():
            if _refusal_reason(name, env_name) is not None:
                return "none"
            return (
                "explicit_environment"
                if env_name.startswith("UAGENT_")
                else "environment"
            )
    return "none"


def get_provider_api_key(
    provider: str,
    *,
    store: CredentialStore | None = None,
    environ: Mapping[str, str] | None = None,
    env_getter: Callable[[str], str | None] | None = None,
) -> str | None:
    credential = get_provider_credential(
        provider,
        store=store,
        environ=environ,
        env_getter=env_getter,
    )
    return credential.secret if credential is not None else None
