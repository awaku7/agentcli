"""vLLM-backed OpenAI Decisions API adapter."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import urlsplit

from .models import DecisionRequest, DecisionResult
from .openai import (
    OpenAIDecisionError,
    OpenAIDecisionProvider,
)
from .settings import DecisionSettings


class VLLMDecisionError(RuntimeError):
    """Base error raised by the vLLM decision-provider adapter."""


class VLLMDecisionConfigurationError(VLLMDecisionError):
    """Raised when vLLM Decisions API configuration is incomplete or invalid."""


@dataclass(frozen=True)
class VLLMDecisionConfig:
    """Configuration for a vLLM server exposing OpenAI Decisions API."""

    model: str
    base_url: str
    api_key: str = field(default="", repr=False)

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str] | None = None,
    ) -> "VLLMDecisionConfig":
        env = os.environ if environ is None else environ
        model = str(env.get("UAGENT_DECISION_VLLM_DEPNAME") or "").strip()
        if not model:
            raise VLLMDecisionConfigurationError(
                "UAGENT_DECISION_VLLM_DEPNAME is required when "
                "UAGENT_DECISION_PROVIDER=vllm."
            )

        base_url = str(
            env.get("UAGENT_DECISION_VLLM_BASE_URL")
            or env.get("UAGENT_VLLM_BASE_URL")
            or ""
        ).strip()
        if not base_url:
            raise VLLMDecisionConfigurationError(
                "UAGENT_DECISION_VLLM_BASE_URL is required when "
                "UAGENT_DECISION_PROVIDER=vllm."
            )
        base_url = base_url.rstrip("/")
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise VLLMDecisionConfigurationError(
                "UAGENT_DECISION_VLLM_BASE_URL must be an HTTP(S) URL without "
                "embedded credentials, query, or fragment."
            )

        api_key = str(env.get("UAGENT_DECISION_VLLM_API_KEY") or "").strip()
        return cls(model=model, base_url=base_url, api_key=api_key)

    def to_openai_environ(self) -> dict[str, str]:
        """Map vLLM-specific settings to the shared OpenAI Decisions adapter."""
        environ = {
            "UAGENT_DECISION_OPENAI_DEPNAME": self.model,
            "UAGENT_DECISION_OPENAI_BASE_URL": self.base_url,
        }
        if self.api_key:
            environ["UAGENT_DECISION_OPENAI_API_KEY"] = self.api_key
        return environ


class VLLMDecisionProvider:
    """Decision provider for vLLM servers exposing ``POST /v1/decisions``."""

    def __init__(
        self,
        *,
        settings: DecisionSettings,
        environ: Mapping[str, str] | None = None,
        client: Any = None,
    ) -> None:
        if settings.provider != "vllm":
            raise VLLMDecisionConfigurationError(
                "VLLMDecisionProvider requires provider='vllm'."
            )
        self._config = VLLMDecisionConfig.from_environment(environ)
        try:
            self._inner = OpenAIDecisionProvider(
                settings=DecisionSettings(provider="openai", source=settings.source),
                environ=self._config.to_openai_environ(),
                client=client,
            )
        except OpenAIDecisionError as exc:
            raise VLLMDecisionConfigurationError(str(exc)) from exc

    @property
    def name(self) -> str:
        return "vllm"

    @property
    def model(self) -> str:
        return self._inner.model

    def decide(self, request: DecisionRequest) -> DecisionResult:
        try:
            result = self._inner.decide(request)
        except OpenAIDecisionError as exc:
            raise VLLMDecisionError(str(exc).replace("OpenAI", "vLLM")) from exc
        return replace(result, provider="vllm")

    def close(self) -> None:
        self._inner.close()
