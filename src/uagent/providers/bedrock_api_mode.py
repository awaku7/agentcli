"""Bedrock route helpers shared by client creation and env validation."""

from __future__ import annotations

import configparser
import os

from ..env_utils import env_get

_REGION_ENV_NAMES = ("UAGENT_BEDROCK_REGION", "AWS_REGION", "AWS_DEFAULT_REGION")
_PROFILE_ENV_NAMES = ("AWS_PROFILE", "AWS_DEFAULT_PROFILE")


def bedrock_region() -> str:
    """Resolve the AWS region for Bedrock's InvokeModel (Messages) route.

    Resolution mirrors what AnthropicBedrock does when no region is
    passed: UAG's own setting wins, then the standard AWS variables,
    then the region configured for the active AWS profile (through the
    boto3 session when boto3 is installed, otherwise by reading the
    shared AWS config/credentials files directly, so startup validation
    also works before the SDK dependencies are installed). An empty
    result means no region was configured anywhere the SDK would look.
    """
    for name in _REGION_ENV_NAMES:
        value = (env_get(name) or "").strip()
        if value:
            return value
    return _profile_region()


def _profile_region() -> str:
    try:
        import boto3

        session = boto3.Session()
        region = (session.region_name or "").strip()
        if region:
            return region
    except Exception:
        pass
    return _shared_config_region()


def _shared_config_region() -> str:
    profile = ""
    for name in _PROFILE_ENV_NAMES:
        profile = (env_get(name) or "").strip()
        if profile:
            break
    profile = profile or "default"

    config_file = os.path.expanduser(
        (env_get("AWS_CONFIG_FILE") or "").strip() or "~/.aws/config"
    )
    if profile == "default":
        config_sections: tuple[str, ...] = ("default",)
    else:
        config_sections = (f"profile {profile}", profile)
    region = _region_from_ini(config_file, config_sections)
    if region:
        return region

    credentials_file = os.path.expanduser(
        (env_get("AWS_SHARED_CREDENTIALS_FILE") or "").strip() or "~/.aws/credentials"
    )
    return _region_from_ini(credentials_file, (profile,))


def _region_from_ini(path: str, sections: tuple[str, ...]) -> str:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(path, encoding="utf-8")
    except Exception:
        return ""
    for section in sections:
        if parser.has_section(section):
            value = (parser.get(section, "region", fallback="") or "").strip()
            if value:
                return value
    return ""


__all__ = ["bedrock_region"]
