"""Classify provider failures before retry policy makes a decision.

Adapters may supply structured HTTP metadata; the classifier retains a narrow
text fallback for legacy SDK exceptions during migration.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from .round_runtime import RetryReason, RetryRequest

# Structured values that name a context overflow directly: OpenAI's error
# ``code`` and llama.cpp's error ``type``.
_CONTEXT_OVERFLOW_CODES = frozenset(
    {"context_length_exceeded", "exceed_context_size_error"}
)

ErrorKind = Literal[
    "context_overflow",
    "stale_continuation",
    "unsupported_feature",
    "transport",
    "unknown",
]


@dataclass(frozen=True)
class LLMErrorClassification:
    kind: ErrorKind
    status_code: int | None
    error_type: str
    headers: dict[str, str]
    detail: str

    def retry_request(self) -> RetryRequest | None:
        reason: RetryReason | None = {
            "context_overflow": "context_overflow",
            "stale_continuation": "stale_continuation",
            "unsupported_feature": "feature_fallback",
            "transport": "transport",
        }.get(self.kind)
        return RetryRequest(reason, self.detail) if reason is not None else None


def is_context_overflow_error(exc: BaseException) -> bool:
    """Return whether a provider exception indicates context overflow."""
    return LLMErrorClassifier().classify(exc).kind == "context_overflow"


class LLMErrorClassifier:
    """Provider-agnostic error classification with safe metadata extraction."""

    def classify(self, error: BaseException) -> LLMErrorClassification:
        status = self._status_code(error)
        headers = self._headers(error)
        detail = self._detail(error)
        lowered = detail.lower()
        kind: ErrorKind
        # A structured provider code/type names the failure directly and
        # wins over the message text. The text fallback does not apply to
        # 429 responses: a rate-limit error may quote an overflow-shaped
        # message, but trimming history cannot fix a rate limit.
        if self._structured_codes(error) & _CONTEXT_OVERFLOW_CODES or (
            status != 429 and self._is_context_overflow(lowered)
        ):
            kind = "context_overflow"
        elif self._is_stale_continuation(lowered):
            kind = "stale_continuation"
        elif self._is_unsupported_feature(lowered):
            kind = "unsupported_feature"
        elif self._is_transport(error, status, lowered):
            kind = "transport"
        else:
            kind = "unknown"
        return LLMErrorClassification(
            kind=kind,
            status_code=status,
            error_type=type(error).__name__,
            headers=headers,
            detail=detail[:800],
        )

    @staticmethod
    def _status_code(error: BaseException) -> int | None:
        value = getattr(error, "status_code", None) or getattr(error, "status", None)
        if value is None:
            response = getattr(error, "response", None)
            if isinstance(response, Mapping):
                # boto3/botocore ClientError: response is a dict whose
                # status lives under ResponseMetadata.HTTPStatusCode.
                metadata = response.get("ResponseMetadata")
                if isinstance(metadata, Mapping):
                    value = metadata.get("HTTPStatusCode")
                if value is None:
                    value = response.get("status_code") or response.get("status")
            else:
                value = getattr(response, "status_code", None) or getattr(
                    response, "status", None
                )
        try:
            if value is not None:
                return int(value)
        except (TypeError, ValueError):
            pass
        # google-genai: ``status`` is a name such as INVALID_ARGUMENT and the
        # number is in ``code``. Other SDKs keep text or a method there.
        code = getattr(error, "code", None)
        return code if type(code) is int else None

    @staticmethod
    def _headers(error: BaseException) -> dict[str, str]:
        result: dict[str, str] = {}
        response = getattr(error, "response", None)
        sources: list[object] = [
            getattr(error, "headers", None),
            getattr(response, "headers", None),
        ]
        if isinstance(response, Mapping):
            metadata = response.get("ResponseMetadata")
            if isinstance(metadata, Mapping):
                sources.append(metadata.get("HTTPHeaders"))
        for source in sources:
            if not source:
                continue
            try:
                items = source.items()  # type: ignore[attr-defined]
            except AttributeError:
                continue
            for key, value in items:
                result[str(key).lower()] = str(value)
        return result

    @staticmethod
    def _detail(error: BaseException) -> str:
        parts = [str(error)]
        body = getattr(error, "body", None)
        if body is not None:
            parts.append(str(body))
        response = getattr(error, "response", None)
        if isinstance(response, Mapping):
            boto_error = response.get("Error")
            if boto_error is not None:
                parts.append(str(boto_error))
        text = getattr(response, "text", None)
        if text:
            parts.append(str(text))
        return "\n".join(part for part in parts if part)

    @staticmethod
    def _structured_codes(error: BaseException) -> set[str]:
        """Collect provider error ``code``/``type`` fields without reading prose.

        A provider that names the failure in a structured field (OpenAI's
        ``context_length_exceeded`` code, llama.cpp's
        ``exceed_context_size_error`` type) is classified by that field even
        when its human-readable message is reworded or localized. Sources
        are the exception's own ``code`` attribute, its ``body`` payload,
        and the JSON body of an attached HTTP response.
        """
        codes: set[str] = set()

        def _collect(node: object, depth: int) -> None:
            if depth > 4:
                return
            if isinstance(node, Mapping):
                for key, value in node.items():
                    if str(key).lower() in ("code", "type") and isinstance(value, str):
                        codes.add(value.strip().lower())
                    else:
                        _collect(value, depth + 1)
            elif isinstance(node, (list, tuple)):
                for item in node:
                    _collect(item, depth + 1)

        direct = getattr(error, "code", None)
        if isinstance(direct, str):
            codes.add(direct.strip().lower())
        body = getattr(error, "body", None)
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except ValueError:
                body = None
        _collect(body, 0)
        response = getattr(error, "response", None)
        if isinstance(response, Mapping):
            # boto3/botocore ClientError carries its Error.Code inline.
            _collect(response, 0)
        response_json = getattr(response, "json", None)
        if callable(response_json):
            try:
                _collect(response_json(), 0)
            except Exception:
                pass
        return codes

    @staticmethod
    def _is_context_overflow(text: str) -> bool:
        # Most providers return only a generic 400 for an over-long prompt,
        # so the message wording is the only signal. The phrases below are
        # the documented wordings per provider family: OpenAI and
        # compatibles ("maximum context length"), Gemini ("input token
        # count exceeds", plus its "Unable to submit request" variant),
        # Anthropic ("prompt is too long", plus "context limit" variants),
        # Bedrock ("Input is too long for requested model"), Meta ("maximum
        # input length"), and llama.cpp servers ("available context size").
        return (
            "context_length_exceeded" in text
            or "context length exceeded" in text
            or "maximum context length" in text
            or "input token count exceeds" in text
            or "maximum number of tokens allowed" in text
            or "unable to submit request because the input token count" in text
            or "prompt is too long" in text
            or "input is too long" in text
            or "maximum input length" in text
            or "exceeds the available context size" in text
            or ("context window" in text and ("exceed" in text or "maximum" in text))
            or ("context limit" in text and "exceed" in text)
        )

    @staticmethod
    def _is_stale_continuation(text: str) -> bool:
        return any(
            marker in text
            for marker in (
                "previous_response_id",
                "no tool call found",
                "no tool output found",
                "referenced response not found",
                "response not found or expired",
            )
        ) or ("response with id" in text and "not found" in text)

    @staticmethod
    def _is_unsupported_feature(text: str) -> bool:
        return any(
            marker in text
            for marker in (
                "does not support tools",
                "does not support thinking",
                "reasoning.effort",
                "unsupported feature",
            )
        )

    @staticmethod
    def _is_transport(error: BaseException, status: int | None, text: str) -> bool:
        if isinstance(error, (TimeoutError, ConnectionError)):
            return True
        if status == 429 or status is not None and 500 <= status <= 599:
            return True
        return any(
            marker in text
            for marker in (
                "rate limit",
                "too many requests",
                "too many tokens",
                "throttl",
                "connection error",
                "service unavailable",
                "gateway timeout",
            )
        )
