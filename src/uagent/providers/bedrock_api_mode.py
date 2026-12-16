"""Bedrock route helpers shared by client creation and env validation."""

from __future__ import annotations

from ..env_utils import env_get

_REGION_ENV_NAMES = ("UAGENT_BEDROCK_REGION", "AWS_REGION", "AWS_DEFAULT_REGION")


def bedrock_region() -> str:
    """Resolve the AWS region for Bedrock's InvokeModel (Messages) route.

    UAG's own setting wins; the standard AWS variables are the fallback.
    An empty result means no region was configured anywhere: the
    AnthropicBedrock SDK then applies its own boto3 region resolution.
    """
    for name in _REGION_ENV_NAMES:
        value = (env_get(name) or "").strip()
        if value:
            return value
    return ""


__all__ = ["bedrock_region"]
