"""Lazy decision-provider factory."""

from __future__ import annotations

import importlib
import os
from collections.abc import Mapping
from typing import Any

from ..auth.provider_credentials import require_provider_key_allowed
from .base import DecisionProvider
from .settings import DecisionSettings, get_decision_settings

_ADAPTERS: dict[str, tuple[str, str]] = {
    "auto": ("uagent.decision.catalog", "CatalogDecisionProvider"),
    "cloudflare": ("uagent.decision.cloudflare", "CloudflareDecisionProvider"),
    "typesafe": ("uagent.decision.typesafe", "TypeSafeDecisionProvider"),
    "alibaba": ("uagent.decision.alibaba", "AlibabaDecisionProvider"),
    "openrouter": ("uagent.decision.openrouter", "OpenRouterDecisionProvider"),
    "openai": ("uagent.decision.openai", "OpenAIDecisionProvider"),
    "google": ("uagent.decision.google", "GoogleDecisionProvider"),
    "laya": ("uagent.decision.laya", "LayaDecisionProvider"),
    "vllm": ("uagent.decision.vllm", "VLLMDecisionProvider"),
}

# Keys that an adapter reads itself, besides UAGENT_DECISION_<PROVIDER>_API_KEY.
_OWN_KEYS: dict[str, tuple[str, ...]] = {
    "cloudflare": ("UAGENT_DECISION_CLOUDFLARE_API_TOKEN", "CLOUDFLARE_API_TOKEN"),
    "alibaba": ("UAGENT_ALIBABA_API_KEY", "DASHSCOPE_API_KEY"),
}


def _require_key_allowed(provider: str, environ: Mapping[str, str]) -> None:
    """Apply the credential policy to the key that the adapter will read.

    Checked here and not in the adapters: some of them wrap another one and
    hand over their key under its name. ``auto`` checks the resolved provider.
    """
    names = (f"UAGENT_DECISION_{provider.upper()}_API_KEY",)
    if any(
        str(environ.get(name) or "").strip()
        for name in names + _OWN_KEYS.get(provider, ())
    ):
        require_provider_key_allowed(provider)


class DecisionProviderUnavailableError(RuntimeError):
    """Raised when an explicitly selected adapter cannot be created."""


def create_decision_provider(
    settings: DecisionSettings | None = None,
    **adapter_kwargs: Any,
) -> DecisionProvider | None:
    """Create the selected adapter lazily.

    The none provider is represented by absence of an active provider so the
    default path does not import or initialize provider-specific code.
    """

    resolved = settings or get_decision_settings()
    if resolved.provider == "none":
        return None

    module_name, class_name = _ADAPTERS[resolved.provider]
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        raise DecisionProviderUnavailableError(
            f"Decision provider '{resolved.provider}' is selected but its adapter "
            f"is unavailable: {exc.name or module_name}."
        ) from exc

    provider_class = getattr(module, class_name, None)
    if provider_class is None:
        raise DecisionProviderUnavailableError(
            f"Decision provider '{resolved.provider}' adapter does not expose "
            f"{class_name}."
        )

    if resolved.provider != "auto":
        environ = adapter_kwargs.get("environ")
        _require_key_allowed(
            resolved.provider, os.environ if environ is None else environ
        )
    return provider_class(settings=resolved, **adapter_kwargs)
