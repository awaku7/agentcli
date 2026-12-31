"""Bedrock route helpers shared by client creation and env validation."""

from __future__ import annotations

import configparser
import os
import re
from urllib.parse import urlparse

from ..env_utils import env_get

_REGION_ENV_NAMES = ("UAGENT_BEDROCK_REGION", "AWS_REGION", "AWS_DEFAULT_REGION")
_PROFILE_ENV_NAMES = ("UAGENT_BEDROCK_PROFILE", "AWS_PROFILE", "AWS_DEFAULT_PROFILE")

_MESSAGES_API_VALUES = frozenset({"messages", "anthropic", "anthropic_messages"})
_GATEWAY_API_VALUES = frozenset(
    {"gateway", "responses", "openai", "chat", "chat_completions"}
)

#: Every UAGENT_BEDROCK_API value with a defined meaning. Anything else is
#: unknown and falls back to the Converse route with a startup warning.
BEDROCK_API_KNOWN_VALUES = frozenset(
    {"converse"} | _MESSAGES_API_VALUES | _GATEWAY_API_VALUES
)


def bedrock_api_mode() -> str:
    """Resolve the active Bedrock route: "converse", "messages", or "gateway".

    ``UAGENT_BEDROCK_API`` selects the route. The Converse API is the
    default: it applies when the variable is unset, set to ``converse``,
    or set to an unknown value (startup validation warns about unknown
    values). The InvokeModel Messages route stays opt-in through
    ``messages`` / ``anthropic`` / ``anthropic_messages``, and the
    OpenAI-compatible gateway route (including its Responses surface) is
    selected with ``gateway`` / ``responses`` / ``openai`` / ``chat`` /
    ``chat_completions``.
    """
    raw = (env_get("UAGENT_BEDROCK_API") or "").strip().lower()
    if raw in _MESSAGES_API_VALUES:
        return "messages"
    if raw in _GATEWAY_API_VALUES:
        return "gateway"
    return "converse"


def bedrock_profile() -> str:
    """Return the AWS profile configured for Bedrock in UAG, or "".

    ``AWS_PROFILE`` is not read here: the AWS SDKs apply it themselves.
    """
    return (env_get("UAGENT_BEDROCK_PROFILE") or "").strip()


def bedrock_region(profile: str = "") -> str:
    """Resolve the AWS region for Bedrock's AWS-native routes.

    Used by the Converse route (boto3) and the InvokeModel (Messages)
    route (AnthropicBedrock). Resolution mirrors what the AWS SDKs do
    when no region is passed: UAG's own setting wins, then the standard AWS variables,
    then the region configured for the active AWS profile (through the
    boto3 session when boto3 is installed, otherwise by reading the
    shared AWS config/credentials files directly, so startup validation
    also works before the SDK dependencies are installed). An empty
    result means no region was configured anywhere the SDK would look.
    ``profile`` replaces the active profile, so setup can check a profile
    that is not saved yet.
    """
    for name in _REGION_ENV_NAMES:
        value = (env_get(name) or "").strip()
        if value:
            return value
    return _profile_region(profile)


def _profile_region(profile: str = "") -> str:
    profile = profile or bedrock_profile()
    try:
        import boto3

        session = boto3.Session(profile_name=profile) if profile else boto3.Session()
        region = (session.region_name or "").strip()
        if region:
            return region
    except Exception:
        pass
    return _shared_config_region(profile)


def _shared_config_region(profile: str = "") -> str:
    for name in _PROFILE_ENV_NAMES:
        if profile:
            break
        profile = (env_get(name) or "").strip()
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


_OFFICIAL_RESPONSES_HOST_RE = re.compile(
    r"^(?:bedrock-runtime(?:-fips)?\.[a-z0-9-]+\.amazonaws\.com"
    r"|bedrock-mantle\.[a-z0-9-]+\.api\.aws)$"
)


def bedrock_official_responses_endpoint(base_url: str | None = None) -> bool:
    """Return True when the gateway base URL is Bedrock's official endpoint.

    The default Bedrock route accepts any OpenAI-compatible base URL, so
    the route alone does not prove the peer implements Bedrock's
    Responses tool search. The configured host is the identity signal:
    AWS owns ``bedrock-runtime.<region>.amazonaws.com`` (and its FIPS
    variant) and ``bedrock-mantle.<region>.api.aws``, and reaching those
    hosts means talking to the official endpoint directly. A proxy in
    front of the official endpoint hides that host, so
    ``UAGENT_BEDROCK_OFFICIAL_ENDPOINT=1`` is the explicit opt-in for
    that case. Anything else stays unidentified and callers fail closed.
    """
    if (env_get("UAGENT_BEDROCK_OFFICIAL_ENDPOINT") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return True
    resolved = base_url
    if resolved is None:
        resolved = env_get("UAGENT_BEDROCK_BASE_URL")
    host = urlparse((resolved or "").strip()).hostname or ""
    return bool(_OFFICIAL_RESPONSES_HOST_RE.match(host.strip().lower()))


def normalize_gateway_base_url(base_url: str | None) -> str:
    """Normalize UAGENT_BEDROCK_BASE_URL for the OpenAI-compatible gateway route.

    The gateway route hands the value to the OpenAI client unchanged, so
    a bedrock-runtime endpoint carried over from a Converse setup (the
    bare host, with no path) makes the client post to ``/responses`` on
    a host whose OpenAI-compatible surface lives under ``/openai/v1``;
    nothing usable comes back and the run degrades to empty assistant
    messages. When the host is one of AWS's official Bedrock hosts,
    complete the ``/openai/v1`` suffix on a bare host only, reducing a
    full request URL copied from the docs to the base form first (the
    mirror of what the Converse route strips). A base URL that already
    carries an explicit valid path is preserved: on bedrock-mantle the
    prefix varies by model, with most models served under ``/v1`` and
    some under ``/openai/v1``, so appending ``/openai/v1`` to a
    configured ``/v1`` base would break a working configuration. Any
    other host (a proxy or a third-party gateway) is returned
    unchanged.
    """
    url = (base_url or "").strip().rstrip("/")
    if not url:
        return url
    host = urlparse(url).hostname or ""
    if not _OFFICIAL_RESPONSES_HOST_RE.match(host.strip().lower()):
        return url
    # Only official hosts are rewritten, so a query or fragment copied
    # along with an official URL is dropped here, after the host check:
    # a proxy or third-party gateway URL above keeps its query, which
    # may carry authentication or routing parameters.
    url = url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    for suffix, base in (
        ("/openai/v1/responses", "/openai/v1"),
        ("/openai/v1/chat/completions", "/openai/v1"),
        ("/v1/responses", "/v1"),
        ("/v1/chat/completions", "/v1"),
    ):
        if url.endswith(suffix):
            url = url[: -len(suffix)] + base
            break
    if url.endswith("/openai/v1") or url.endswith("/v1"):
        return url
    url += "/openai/v1"
    return url


__all__ = [
    "BEDROCK_API_KNOWN_VALUES",
    "bedrock_api_mode",
    "bedrock_official_responses_endpoint",
    "bedrock_profile",
    "bedrock_region",
    "normalize_gateway_base_url",
]
