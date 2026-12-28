"""Authentication and response of the read-only policy integration API.

Independent of the Web framework, so every Web host answers identically.
"""

from __future__ import annotations

import hmac
import os
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from .instance_identity import get_instance_id
from .logging_setup import log_event
from .policy_view import build_policy_view

POLICY_READ_CAPABILITY = "policy.read"
_TOKEN_ENV = "UAGENT_MANAGEMENT_POLICY_READ_TOKEN"
_MIN_TOKEN_LENGTH = 32
_MAX_TOKEN_LENGTH = 4096


def policy_read_token(other_tokens: Iterable[str]) -> str | None:
    """Return the configured token, or ``None`` when the API is off.

    The environment wins over the token of ``uag admin export --policy``.
    Raises ``ValueError`` for a weak token or one that also grants another
    management permission.
    """
    token = (os.environ.get(_TOKEN_ENV) or "").strip()
    if not token:
        from ..admin_pairing import get_policy_pairing_token

        token = get_policy_pairing_token() or ""
    if not token:
        return None
    if not _MIN_TOKEN_LENGTH <= len(token) <= _MAX_TOKEN_LENGTH or any(
        not 33 <= ord(char) <= 126 for char in token
    ):
        raise ValueError("invalid policy read credential")
    if any(
        hmac.compare_digest(token.encode("ascii"), other.encode("utf-8"))
        for other in other_tokens
        if other
    ):
        raise ValueError("policy read credential is used for another purpose")
    return token


def _bearer_matches(authorization: str | None, token: str) -> bool:
    scheme, separator, offered = (authorization or "").strip().partition(" ")
    offered = offered.strip()
    if scheme.lower() != "bearer" or not separator or len(offered) > _MAX_TOKEN_LENGTH:
        return False
    return hmac.compare_digest(offered.encode("utf-8"), token.encode("ascii"))


def policy_read_response(
    authorization: str | None, token: str | None
) -> tuple[int, dict[str, Any]]:
    """Return the HTTP status and body for one policy read."""
    if token is None:
        return 404, {"error": "not supported"}
    if not _bearer_matches(authorization, token):
        return 401, {"error": "invalid credential"}
    try:
        instance_id = get_instance_id()
        view = build_policy_view()
    except Exception as exc:
        log_event("management.policy_read_failed", error=type(exc).__name__)
        return 503, {"error": "policy unavailable"}
    log_event("management.policy_read", state=view["state"])
    observed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return 200, {
        "api_version": "1",
        "instance_id": instance_id,
        "observed_at": observed_at.replace("+00:00", "Z"),
        # Other processes can run with a different file, level, or role.
        "entrypoint": "web",
        **view,
    }


__all__ = ["POLICY_READ_CAPABILITY", "policy_read_response", "policy_read_token"]
