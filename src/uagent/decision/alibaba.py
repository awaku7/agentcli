"""Alibaba Cloud Model Studio decision-model adapter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .settings import DecisionSettings
from .typesafe import TypeSafeDecisionProvider


class AlibabaDecisionProvider(TypeSafeDecisionProvider):
    """Use Alibaba's System One-compatible Decision Model API."""

    def __init__(
        self,
        *,
        settings: DecisionSettings,
        environ: Mapping[str, str] | None = None,
        client: Any = None,
    ) -> None:
        if settings.provider != "alibaba":
            raise ValueError("AlibabaDecisionProvider requires provider='alibaba'.")
        super().__init__(settings=settings, environ=environ, client=client)
