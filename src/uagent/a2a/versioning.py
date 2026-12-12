"""A2A protocol version negotiation (``A2A-Version`` service parameter).

Clients name the ``Major.Minor`` version they speak in the ``A2A-Version``
header on every operation request. Per the specification a server treats
an absent or empty value as ``0.3`` and answers a version it cannot serve
with ``VersionNotSupportedError``. This server serves A2A 1.0 only.

The Agent Card (``/.well-known/agent-card.json``) is not negotiated: it is
how a client learns which versions an interface supports in the first
place.
"""

from __future__ import annotations

from typing import Optional

from .discovery import A2A_PROTOCOL_VERSION
from .errors import VERSION_NOT_SUPPORTED, A2AHttpError

A2A_VERSION_HEADER = "A2A-Version"
SUPPORTED_A2A_VERSIONS = frozenset({A2A_PROTOCOL_VERSION})
_DEFAULT_VERSION = "0.3"


def _major_minor(value: str) -> str:
    # Patch versions MUST NOT be considered when negotiating (§3.6).
    parts = value.split(".")
    if len(parts) >= 2 and all(part.isdigit() for part in parts[:2]):
        return f"{int(parts[0])}.{int(parts[1])}"
    return value


def negotiate_a2a_version(value: Optional[str]) -> str:
    """Return the negotiated ``Major.Minor``, or raise VersionNotSupportedError.

    ``value`` is the ``A2A-Version`` header or, when the header is absent,
    the ``A2A-Version`` request parameter (both allowed by §3.6.1). An empty
    value means 0.3 (§3.6.2).
    """
    requested = (value or "").strip() or _DEFAULT_VERSION
    negotiated = _major_minor(requested)
    if negotiated in SUPPORTED_A2A_VERSIONS:
        return negotiated
    raise A2AHttpError(
        status_code=400,
        code="FAILED_PRECONDITION",
        reason=VERSION_NOT_SUPPORTED,
        message=(
            f"A2A version {requested} is not supported; send "
            f"{A2A_VERSION_HEADER}: {A2A_PROTOCOL_VERSION}"
        ),
        details={
            "requestedVersion": requested,
            "supportedVersions": ",".join(sorted(SUPPORTED_A2A_VERSIONS)),
        },
    )
