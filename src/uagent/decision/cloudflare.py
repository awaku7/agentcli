"""Cloudflare Workers AI Clef decision-provider adapter."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..providers.util_providers import make_httpx_client
from ..utils.secret_mask import _mask_inline_secrets
from .models import DecisionAnswer, DecisionRequest, DecisionResult
from .settings import DecisionSettings
from .typesafe import (
    TypeSafeDecisionError,
    _translate_answer,
    _translate_question,
)


class CloudflareDecisionError(RuntimeError):
    """Base error raised by the Cloudflare Clef adapter."""


class CloudflareDecisionConfigurationError(CloudflareDecisionError):
    """Raised when Cloudflare Workers AI configuration is incomplete or invalid."""


_MODEL_ID_RE = re.compile(r"^@cf/cloudflare/clef(?:-[A-Za-z0-9_.-]+)?$")
_QUESTION_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")


@dataclass(frozen=True)
class CloudflareDecisionConfig:
    """Resolved Cloudflare Workers AI configuration."""

    model: str = "@cf/cloudflare/clef"
    account_id: str = ""
    base_url: str = "https://api.cloudflare.com/client/v4"
    api_token: str = field(default="", repr=False)

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str] | None = None,
    ) -> "CloudflareDecisionConfig":
        env = os.environ if environ is None else environ
        model = (
            str(
                env.get("UAGENT_DECISION_CLOUDFLARE_MODEL") or "@cf/cloudflare/clef"
            ).strip()
            or "@cf/cloudflare/clef"
        )
        if not _MODEL_ID_RE.fullmatch(model):
            raise CloudflareDecisionConfigurationError(
                "UAGENT_DECISION_CLOUDFLARE_MODEL must be a Cloudflare Clef model ID "
                "such as '@cf/cloudflare/clef' or '@cf/cloudflare/clef-flash'."
            )

        account_id = str(
            env.get("UAGENT_DECISION_CLOUDFLARE_ACCOUNT_ID")
            or env.get("CLOUDFLARE_ACCOUNT_ID")
            or ""
        ).strip()
        if not re.fullmatch(r"[A-Fa-f0-9]{32}", account_id):
            raise CloudflareDecisionConfigurationError(
                "Cloudflare Decision Provider requires a 32-character account ID "
                "in UAGENT_DECISION_CLOUDFLARE_ACCOUNT_ID or CLOUDFLARE_ACCOUNT_ID."
            )

        api_token = str(
            env.get("UAGENT_DECISION_CLOUDFLARE_API_TOKEN")
            or env.get("CLOUDFLARE_API_TOKEN")
            or ""
        ).strip()
        if not api_token:
            raise CloudflareDecisionConfigurationError(
                "Cloudflare Decision Provider requires an API token in "
                "UAGENT_DECISION_CLOUDFLARE_API_TOKEN or CLOUDFLARE_API_TOKEN."
            )

        base_url = (
            str(
                env.get("UAGENT_DECISION_CLOUDFLARE_BASE_URL")
                or "https://api.cloudflare.com/client/v4"
            ).strip()
            or "https://api.cloudflare.com/client/v4"
        ).rstrip("/")
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise CloudflareDecisionConfigurationError(
                "UAGENT_DECISION_CLOUDFLARE_BASE_URL must be an HTTP(S) URL "
                "without embedded credentials, query, or fragment."
            )

        return cls(
            model=model,
            account_id=account_id,
            base_url=base_url,
            api_token=api_token,
        )

    @property
    def endpoint(self) -> str:
        return f"{self.base_url}/accounts/{self.account_id}/ai/run/{self.model}"

    @property
    def request_model(self) -> str:
        """Return the short selector required by the Clef request schema."""
        return self.model.rsplit("/", 1)[-1]


def _safe_error_detail(response: Any, *, secret: str) -> str:
    try:
        data = response.json()
    except Exception:
        data = None
    value: Any = ""
    if isinstance(data, Mapping):
        value = data.get("detail") or data.get("message") or data.get("error") or ""
        if not value:
            errors = data.get("errors")
            if isinstance(errors, list):
                value = "; ".join(
                    str(error.get("message") or "")
                    for error in errors
                    if isinstance(error, Mapping) and error.get("message")
                )
        if isinstance(value, Mapping):
            value = value.get("message") or value.get("detail") or value
        if isinstance(value, (Mapping, list)):
            try:
                value = json.dumps(value, ensure_ascii=False)
            except Exception:
                value = str(value)
    if not value:
        try:
            value = getattr(response, "text", "") or ""
        except Exception:
            value = ""
    detail = " ".join(str(value or "").split())
    if secret:
        detail = detail.replace(secret, "********")
    return _mask_inline_secrets(detail)[:300] if detail else ""


def _validated_request_payload(
    request: DecisionRequest,
    config: CloudflareDecisionConfig,
) -> dict[str, Any]:
    if not request.questions:
        raise CloudflareDecisionError(
            "Cloudflare decision request requires at least one question."
        )
    if len(request.questions) > 64:
        raise CloudflareDecisionError(
            "Cloudflare Clef supports at most 64 questions per request."
        )
    if not isinstance(request.state, (str, Mapping, list)):
        raise CloudflareDecisionError(
            "Cloudflare decision state must be a string, mapping, or list."
        )
    try:
        json.dumps(request.state, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise CloudflareDecisionError(
            "Cloudflare decision state must be JSON-serializable."
        ) from exc

    ids = [question.id for question in request.questions]
    invalid_ids = [
        question_id
        for question_id in ids
        if not isinstance(question_id, str)
        or not _QUESTION_ID_RE.fullmatch(question_id)
    ]
    if invalid_ids:
        raise CloudflareDecisionError(
            "Cloudflare decision question IDs must be 1-100 characters using only "
            "letters, digits, '_', '.', or '-'."
        )
    if len(set(ids)) != len(ids):
        raise CloudflareDecisionError(
            "Cloudflare decision request contains duplicate question ids."
        )

    try:
        questions = {
            question.id: _translate_question(question) for question in request.questions
        }
    except TypeSafeDecisionError as exc:
        raise CloudflareDecisionError(
            str(exc).replace("TypeSafe", "Cloudflare")
        ) from exc

    return {
        "model": config.request_model,
        "state": request.state,
        "questions": questions,
    }


class CloudflareDecisionProvider:
    """Decision provider backed by Cloudflare Workers AI's Clef REST API."""

    def __init__(
        self,
        *,
        settings: DecisionSettings,
        environ: Mapping[str, str] | None = None,
        client: Any = None,
    ) -> None:
        if settings.provider != "cloudflare":
            raise CloudflareDecisionConfigurationError(
                "CloudflareDecisionProvider requires provider='cloudflare'."
            )
        self._config = CloudflareDecisionConfig.from_environment(environ)
        self._owns_client = client is None
        self._client = (
            client
            if client is not None
            else make_httpx_client() or httpx.Client(timeout=30.0)
        )
        self._closed = False

    @property
    def name(self) -> str:
        return "cloudflare"

    @property
    def model(self) -> str:
        return self._config.model

    def decide(self, request: DecisionRequest) -> DecisionResult:
        if self._closed:
            raise CloudflareDecisionError("Cloudflare decision provider is closed.")
        payload = _validated_request_payload(request, self._config)
        headers = {
            "Authorization": f"Bearer {self._config.api_token}",
            "Content-Type": "application/json",
        }

        started = time.perf_counter()
        try:
            response = self._client.post(
                self._config.endpoint,
                headers=headers,
                json=payload,
            )
        except httpx.HTTPError as exc:
            raise CloudflareDecisionError(
                f"Cloudflare decision request failed: {type(exc).__name__}."
            ) from exc

        status_code = int(getattr(response, "status_code", 0) or 0)
        if not 200 <= status_code < 300:
            detail = _safe_error_detail(response, secret=self._config.api_token)
            suffix = f": {detail}" if detail else "."
            raise CloudflareDecisionError(
                "Cloudflare decision request failed with HTTP " f"{status_code}{suffix}"
            )

        try:
            data = response.json()
        except (TypeError, ValueError) as exc:
            raise CloudflareDecisionError(
                "Cloudflare decision response was not valid JSON."
            ) from exc
        if not isinstance(data, Mapping):
            raise CloudflareDecisionError(
                "Cloudflare decision response is not an object."
            )
        if data.get("success") is False:
            detail = _safe_error_detail(response, secret=self._config.api_token)
            suffix = f": {detail}" if detail else "."
            raise CloudflareDecisionError(
                "Cloudflare decision request was rejected" + suffix
            )

        result_data = data.get("result", data)
        if not isinstance(result_data, Mapping):
            raise CloudflareDecisionError(
                "Cloudflare decision response result is not an object."
            )
        raw_answers = result_data.get("answers")
        if not isinstance(raw_answers, Mapping):
            raise CloudflareDecisionError(
                "Cloudflare decision response is missing an answers object."
            )

        answers: dict[str, DecisionAnswer] = {}
        for question in request.questions:
            if question.id not in raw_answers:
                raise CloudflareDecisionError(
                    f"Cloudflare decision response is missing answer '{question.id}'."
                )
            try:
                answers[question.id] = _translate_answer(
                    question,
                    raw_answers[question.id],
                    calibrated_confidence=False,
                )
            except TypeSafeDecisionError as exc:
                raise CloudflareDecisionError(
                    str(exc).replace("TypeSafe", "Cloudflare")
                ) from exc

        latency_ms = (time.perf_counter() - started) * 1000.0
        response_model = str(result_data.get("model") or self._config.model)
        return DecisionResult(
            provider="cloudflare",
            model=response_model,
            answers=answers,
            latency_ms=latency_ms,
            skipped=False,
            raw=dict(result_data),
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._owns_client:
            self._client.close()
