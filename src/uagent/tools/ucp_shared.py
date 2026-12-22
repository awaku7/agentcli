"""UCP shared resources: client, discovery, signing, caching, and AP2.

Universal Commerce Protocol (UCP) Platform client implementation.
Handles business discovery, capability negotiation, HTTP Message Signatures,
REST API communication, and AP2 (Agent Payments Protocol) integration.
"""

from __future__ import annotations

import copy
import json
import os
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator
from urllib.error import HTTPError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from .i18n_helper import make_tool_translator

_ = make_tool_translator(__file__)

_CACHE: dict[str, tuple[Any, float]] = {}
_CACHE_TTL = int(os.getenv("UCP_CACHE_TTL", "300"))


# ---------------------------------------------------------------------------
# AP2 key management (lazy-loaded)
# ---------------------------------------------------------------------------

_AP2_PRIVATE_KEY: Any = None
_AP2_PUBLIC_KEY: Any = None


def _ensure_cryptography() -> None:
    """Import cryptography lazily and report a useful dependency error."""
    try:
        import cryptography  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            _(
                "error.cryptography_required",
                default="cryptography is required for AP2 signing; install cryptography",
            )
        ) from exc


def _load_ap2_keys():
    """Load or generate AP2 signing keys."""
    global _AP2_PRIVATE_KEY, _AP2_PUBLIC_KEY
    _ensure_cryptography()
    if _AP2_PRIVATE_KEY is not None:
        return

    key_file = os.getenv("UCP_AP2_KEY_FILE") or os.getenv("UCP_DEFAULT_KEY_FILE")
    if key_file and os.path.isfile(key_file):
        from cryptography.hazmat.primitives import serialization

        with open(key_file, "rb") as f:
            _AP2_PRIVATE_KEY = serialization.load_pem_private_key(
                f.read(), password=None
            )
        _AP2_PUBLIC_KEY = _AP2_PRIVATE_KEY.public_key()
    else:
        # Generate ephemeral key pair for testing
        from cryptography.hazmat.primitives.asymmetric import rsa

        _AP2_PRIVATE_KEY = rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
        _AP2_PUBLIC_KEY = _AP2_PRIVATE_KEY.public_key()


def _ap2_sign_jwt(payload: dict[str, Any], expires_in: int = 3600) -> str:
    """Sign a JWT payload with the AP2 private key using RS256.

    Args:
        payload: JWT payload claims.
        expires_in: Token TTL in seconds.

    Returns:
        Signed JWT string.
    """
    _load_ap2_keys()
    import jwt as pyjwt
    from cryptography.hazmat.primitives import serialization

    now = int(time.time())
    payload.setdefault("iat", now)
    payload.setdefault("exp", now + expires_in)
    payload.setdefault("jti", str(uuid.uuid4()))
    private_pem = _AP2_PRIVATE_KEY.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return pyjwt.encode(payload, private_pem, algorithm="RS256")


def _ap2_verify_jwt(token: str) -> dict[str, Any] | None:
    """Verify an AP2 JWT and return the payload.

    Args:
        token: Signed JWT string.

    Returns:
        Decoded payload dict, or None if verification fails.
    """
    try:
        _load_ap2_keys()
        import jwt as pyjwt
        from cryptography.hazmat.primitives import serialization

        public_pem = _AP2_PUBLIC_KEY.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        return pyjwt.decode(token, public_pem, algorithms=["RS256"])
    except Exception:
        return None


def _ap2_get_public_jwk() -> dict[str, Any]:
    """Get the AP2 public key in JWK format."""
    _load_ap2_keys()
    nums = _AP2_PUBLIC_KEY.public_numbers()
    import base64

    def _b64(n: int) -> str:
        length = (n.bit_length() + 7) // 8
        return base64.urlsafe_b64encode(n.to_bytes(length, "big")).rstrip(b"=").decode()

    return {
        "kty": "RSA",
        "n": _b64(nums.n),
        "e": _b64(nums.e),
        "alg": "RS256",
        "use": "sig",
        "kid": "ap2-key-1",
    }


# ---------------------------------------------------------------------------
# AP2 Mandate helpers
# ---------------------------------------------------------------------------


def ap2_create_payment_mandate(
    merchant_name: str,
    merchant_url: str,
    max_amount: int,
    currency: str = "USD",
    constraints: list[dict[str, Any]] | None = None,
    expires_in: int = 86400 * 30,  # 30 days
) -> dict[str, Any]:
    """Create an open Payment Mandate for autonomous shopping.

    This is the 'open mandate' concept from AP2: the user pre-authorizes
    the agent to make purchases up to certain limits.

    Args:
        merchant_name: Allowed merchant name.
        merchant_url: Allowed merchant URL.
        max_amount: Maximum payment amount in minor units (cents).
        currency: ISO 4217 currency code.
        constraints: Additional AP2 constraints.
        expires_in: Mandate TTL in seconds.

    Returns:
        Mandate dict with id, status, and signed JWT content.
    """
    mandate_id = "mnt_" + str(uuid.uuid4())[:8]
    now = int(time.time())

    mandate_payload = {
        "vct": "mandate.payment.open.1",
        "mandate_id": mandate_id,
        "constraints": constraints
        or [
            {
                "type": "payment.allowed_merchants",
                "allowed": [{"name": merchant_name, "website": merchant_url}],
            },
            {
                "type": "payment.max_amount",
                "max_amount": max_amount,
                "currency": currency,
            },
        ],
        "iat": now,
        "exp": now + expires_in,
    }
    signed_jwt = _ap2_sign_jwt(mandate_payload, expires_in)

    return {
        "id": mandate_id,
        "type": "payment.open",
        "status": "active",
        "vct": "mandate.payment.open.1",
        "merchant": {"name": merchant_name, "url": merchant_url},
        "max_amount": max_amount,
        "currency": currency,
        "expires_at": now + expires_in,
        "signed_jwt": signed_jwt,
    }


def _ap2_check_mandate_constraints(
    open_mandate: dict[str, Any],
    amount: int,
    currency: str,
    merchant_url: str,
) -> dict[str, Any] | None:
    """Check a payment against the mandate's constraints.

    Returns an error response dict on the first violated constraint,
    or None when every constraint present in the mandate is satisfied.
    """
    constraints = open_mandate.get("constraints")
    if not isinstance(constraints, list):
        return None
    for constraint in constraints:
        if not isinstance(constraint, dict):
            continue
        ctype = constraint.get("type")
        if ctype == "payment.max_amount":
            limit = constraint.get("max_amount")
            if isinstance(limit, (int, float)) and amount > limit:
                return {
                    "status": "error",
                    "code": "amount_exceeds_mandate",
                    "message": (
                        f"Amount {amount} exceeds the mandate " f"maximum of {limit}"
                    ),
                }
            mandated_currency = constraint.get("currency")
            if mandated_currency and currency != mandated_currency:
                return {
                    "status": "error",
                    "code": "mandate_currency_mismatch",
                    "message": (
                        f"Currency {currency} does not match the "
                        f"mandate currency {mandated_currency}"
                    ),
                }
        elif ctype == "payment.allowed_merchants":
            allowed = constraint.get("allowed")
            if not isinstance(allowed, list):
                continue
            allowed_urls = {
                str(entry.get("website") or "").rstrip("/")
                for entry in allowed
                if isinstance(entry, dict) and entry.get("website")
            }
            if merchant_url.rstrip("/") not in allowed_urls:
                return {
                    "status": "error",
                    "code": "merchant_not_allowed",
                    "message": ("Merchant is not in the mandate's allowed merchants"),
                }
    return None


def ap2_execute_token(
    mandate_signed_jwt: str,
    checkout_id: str,
    amount: int,
    currency: str = "USD",
    merchant_url: str = "",
) -> dict[str, Any]:
    """Execute an AP2 payment token using an existing mandate.

    Creates a 'closed' payment mandate bound to a specific checkout,
    simulating the Credential Provider flow.

    The mandate's constraints are enforced before a token is issued:
    a ``payment.max_amount`` constraint caps the amount and (when it
    carries a currency) fixes the currency, and a
    ``payment.allowed_merchants`` constraint requires the payment's
    merchant (identified by ``merchant_url``) to be listed. A mandate
    without a given constraint leaves that aspect unchecked.

    Args:
        mandate_signed_jwt: The signed open mandate JWT.
        checkout_id: Target checkout session ID.
        amount: Payment amount in minor units.
        currency: ISO 4217 currency code.
        merchant_url: Website URL of the merchant being paid.

    Returns:
        AP2 token response dict with status and signed token.
    """
    open_mandate = _ap2_verify_jwt(mandate_signed_jwt)

    if not open_mandate:
        return {
            "status": "error",
            "code": "invalid_mandate",
            "message": "Mandate JWT verification failed",
        }

    if open_mandate.get("exp", 0) < time.time():
        return {
            "status": "error",
            "code": "mandate_expired",
            "message": "Mandate has expired",
        }

    constraint_error = _ap2_check_mandate_constraints(
        open_mandate, amount, currency, merchant_url
    )
    if constraint_error is not None:
        return constraint_error

    token_id = "tok_" + str(uuid.uuid4())[:8]
    now = int(time.time())

    token_payload = {
        "vct": "payment.token.1",
        "token_id": token_id,
        "checkout_id": checkout_id,
        "mandate_id": open_mandate.get("mandate_id"),
        "amount": amount,
        "currency": currency,
        "iat": now,
        "exp": now + 300,  # 5 min token validity
    }
    signed_token = _ap2_sign_jwt(token_payload, 300)

    return {
        "status": "active",
        "token_id": token_id,
        "signed_token": signed_token,
        "mandate_id": open_mandate.get("mandate_id"),
        "amount": amount,
        "currency": currency,
        "expires_at": now + 300,
    }


def ap2_verify_payment_token(signed_token: str) -> dict[str, Any] | None:
    """Verify an AP2 payment token.

    Args:
        signed_token: Signed payment token JWT.

    Returns:
        Decoded payload dict, or None if invalid.
    """
    return _ap2_verify_jwt(signed_token)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class UCPError(Exception):
    """Base UCP error."""

    def __init__(self, message: str, status_code: int | None = None, body: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class UCPRecoverableError(UCPError):
    """Business indicated a recoverable error — platform should retry with fixes."""


class UCPBuyerInputError(UCPError):
    """Business requires buyer input — hand off via continue_url."""


class UCPUnrecoverableError(UCPError):
    """Business indicated an unrecoverable error — start a new session."""


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------


def _cache_get(key: str) -> Any | None:
    entry = _CACHE.get(key)
    if entry is None:
        return None
    value, expire = entry
    if time.monotonic() > expire:
        del _CACHE[key]
        return None
    return value


def _cache_set(key: str, value: Any, ttl: int | None = None) -> None:
    _CACHE[key] = (value, time.monotonic() + (ttl or _CACHE_TTL))


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------


def _get_key_file() -> str | None:
    return os.getenv("UCP_DEFAULT_KEY_FILE")


def _get_client_id() -> str | None:
    return os.getenv("UCP_DEFAULT_CLIENT_ID")


def _get_client_secret() -> str | None:
    return os.getenv("UCP_DEFAULT_CLIENT_SECRET")


def _url_origin(url: str) -> tuple[str, str, int | None]:
    """Return ``(scheme, host, port)`` with the scheme's default port."""
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return "", "", None
    scheme = parsed.scheme.lower()
    if port is None:
        port = {"https": 443, "http": 80}.get(scheme)
    return scheme, (parsed.hostname or "").lower(), port


def _is_confidential_url(url: str) -> bool:
    """Whether credentials may travel to *url*: HTTPS, or this machine."""
    scheme, host, _port = _url_origin(url)
    if scheme == "https":
        return bool(host)
    return scheme == "http" and host in {"localhost", "127.0.0.1", "::1"}


def _credentials_allowed_for(business_url: str) -> bool:
    """Whether the configured client credentials belong to this business.

    ``business_url`` comes from the conversation, so it can point
    anywhere. Only hosts the operator listed in ``UCP_CREDENTIAL_HOSTS``
    (comma separated, ``host`` or ``host:port``, exact match) receive
    the credentials; an unset list means none do.
    """
    if not _is_confidential_url(business_url):
        return False
    _scheme, host, port = _url_origin(business_url)
    for entry in (os.getenv("UCP_CREDENTIAL_HOSTS") or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        _entry_scheme, entry_host, _default = _url_origin(f"https://{entry}")
        try:
            entry_port = urlparse(f"https://{entry}").port
        except ValueError:
            continue
        if entry_host == host and entry_port in (None, port):
            return True
    return False


def _get_agent_profile_url() -> str | None:
    """Return the platform profile URL advertised in the UCP-Agent header.

    The 2026-04-08 specification requires every API request to carry a
    ``UCP-Agent: profile="<url>"`` header identifying the platform, and
    businesses MUST fetch and validate that profile for capability
    negotiation: an unresolvable profile URL is a discovery failure
    (``invalid_profile_url`` / ``profile_unreachable``), not a graceful
    fallback. There is therefore no placeholder default — the operator
    must configure a publicly reachable URL hosting the platform
    profile via ``UCP_AGENT_PROFILE_URL``.
    """
    return os.getenv("UCP_AGENT_PROFILE_URL") or None


def require_agent_profile_url() -> str:
    """Return the configured platform profile URL, failing closed.

    Both bindings advertise this URL to the business (the REST
    ``UCP-Agent`` header, the MCP request metadata) and businesses
    must be able to fetch and validate it, so an unconfigured URL is
    a configuration error, never a fallback.

    Raises:
        UCPUnrecoverableError: If ``UCP_AGENT_PROFILE_URL`` is not set.
    """
    url = _get_agent_profile_url()
    if not url:
        raise UCPUnrecoverableError(
            _(
                "ucp.profile_url_not_configured",
                default=(
                    "UCP_AGENT_PROFILE_URL is not set. Businesses must fetch "
                    "and validate the platform profile advertised in the "
                    "UCP-Agent header, so set UCP_AGENT_PROFILE_URL to a "
                    "publicly reachable URL hosting your platform profile "
                    "before making UCP requests."
                ),
            )
        )
    return url


def ucp_agent_header() -> str:
    """Build the UCP-Agent header value required by the specification.

    Raises:
        UCPUnrecoverableError: If ``UCP_AGENT_PROFILE_URL`` is not set,
            so no request is sent advertising an unresolvable profile.
    """
    return 'profile="{url}"'.format(url=require_agent_profile_url())


def _get_payment_credential_token() -> str | None:
    """Return the configured payment credential token, if any.

    Real payment credentials must not travel through the LLM context,
    so the token is read from ``UCP_PAYMENT_CREDENTIAL_TOKEN`` (kept
    in .env.sec). A caller may still pass a token explicitly for
    non-secret tokens (e.g. a test business's ``success_token``).
    """
    return os.getenv("UCP_PAYMENT_CREDENTIAL_TOKEN") or None


def build_payment_instrument(
    handler_id: str | None,
    token: str | None = None,
    instrument_type: str = "card",
    credential_type: str = "token",
) -> dict[str, Any]:
    """Build a Selected Payment Instrument for checkout completion.

    The 2026-04-08 specification requires Complete Checkout to carry
    ``payment.instruments``; each instrument names the payment handler
    (chosen from the handlers the business advertises in its profile)
    and carries the payment credential. The instrument ``id`` is
    assigned by the platform.

    Args:
        handler_id: Payment handler ID from the business profile.
        token: Credential token. Only non-secret tokens should be
            passed this way; when omitted, the token is read from
            ``UCP_PAYMENT_CREDENTIAL_TOKEN``.
        instrument_type: Instrument type (defaults to ``"card"``).
        credential_type: Credential type discriminator (``"token"``).

    Returns:
        The instrument dictionary for ``payment.instruments``.

    Raises:
        UCPUnrecoverableError: If the handler ID or the credential
            token is missing, so no completion request is sent with
            an unusable payment payload.
    """
    handler_id = (handler_id or "").strip()
    if not handler_id:
        raise UCPUnrecoverableError(
            _(
                "ucp.payment_handler_not_configured",
                default=(
                    "No payment handler was selected. Choose a "
                    "payment_handler_id from the payment handlers the "
                    "business advertises in its profile (see discover) "
                    "before completing a checkout."
                ),
            )
        )
    token = (token or "").strip() or _get_payment_credential_token()
    if not token:
        raise UCPUnrecoverableError(
            _(
                "ucp.payment_token_not_configured",
                default=(
                    "No payment credential token is available. Set "
                    "UCP_PAYMENT_CREDENTIAL_TOKEN to the payment "
                    "credential token (real credentials must not be "
                    "passed through the conversation), or pass a "
                    "non-secret token explicitly, before completing "
                    "a checkout."
                ),
            )
        )
    return {
        "id": "instr_" + str(uuid.uuid4())[:8],
        "handler_id": handler_id,
        "type": instrument_type,
        "credential": {"type": credential_type, "token": token},
    }


def has_capability(business_profile: dict[str, Any], capability: str) -> bool:
    """Check whether a business profile advertises a capability."""
    caps = business_profile.get("ucp", {}).get("capabilities", {})
    return capability in caps


def convert_line_items(line_items: Any) -> Any:
    """Convert tool line items to the UCP wire shape.

    Tool arguments use the flat shape ``{"item_id": ..., "quantity": ...}``
    while the 2026-04-08 schemas nest the item reference:
    ``{"item": {"id": ...}, "quantity": ...}``. Items already in wire
    shape (or not dicts) pass through unchanged.
    """
    if not isinstance(line_items, list):
        return line_items
    converted = []
    for item in line_items:
        if isinstance(item, dict) and "item_id" in item:
            wire: dict[str, Any] = {
                "item": {"id": item.get("item_id")},
                "quantity": item.get("quantity", 1),
            }
            converted.append(wire)
        else:
            converted.append(item)
    return converted


# ---------------------------------------------------------------------------
# HTTP helper
# ---------------------------------------------------------------------------


def _request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: Any = None,
    timeout: int = 15,
) -> tuple[int, Any, dict[str, str]]:
    """Make an HTTP request and return (status_code, parsed_json, response_headers)."""
    hdrs: dict[str, str] = {
        "User-Agent": "uag-ucp/0.6.0",
        "Accept": "application/json",
    }
    if headers:
        hdrs.update(headers)

    data: bytes | None = None
    if body is not None:
        hdrs["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")

    req = Request(url, data=data, headers=hdrs, method=method)
    try:
        resp = urlopen(req, timeout=timeout)
        status = resp.status
        resp_headers = dict(resp.headers.items())
        raw = resp.read()
        if raw:
            parsed = json.loads(raw.decode("utf-8"))
        else:
            parsed = None
        return status, parsed, resp_headers
    except HTTPError as e:
        status = e.code
        resp_headers = dict(e.headers.items())
        raw = e.read()
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except json.JSONDecodeError:
            parsed = None
        _raise_for_error(status, parsed, resp_headers)
        return status, parsed, resp_headers  # unreachable


def _raise_for_error(status: int, body: Any, headers: dict[str, str]) -> None:
    """Raise typed UCPError based on status code and UCP error structure."""
    if status < 400:
        return

    messages = []
    if isinstance(body, dict):
        ucp_field = body.get("ucp")
        ucp_messages = (
            ucp_field.get("messages") if isinstance(ucp_field, dict) else None
        )
        msgs = body.get("messages") or ucp_messages or []
        for m in msgs:
            if isinstance(m, dict):
                messages.append(m)

    # Rate limiting
    if status == 429:
        retry_after = headers.get("Retry-After", "5")
        raise UCPRecoverableError(
            _("ucp.rate_limited", default=f"Rate limited. Retry after {retry_after}s"),
            status_code=status,
            body=body,
        )

    if messages:
        severities = {m.get("severity") for m in messages if m.get("severity")}
        if "unrecoverable" in severities:
            raise UCPUnrecoverableError(
                _format_messages(messages), status_code=status, body=body
            )
        if (
            "requires_buyer_input" in severities
            or "requires_buyer_review" in severities
        ):
            raise UCPBuyerInputError(
                _format_messages(messages), status_code=status, body=body
            )
        if "recoverable" in severities:
            raise UCPRecoverableError(
                _format_messages(messages), status_code=status, body=body
            )

    raise UCPError(
        _("ucp.http_error", default=f"HTTP {status}: {body}"),
        status_code=status,
        body=body,
    )


def _format_messages(messages: list[dict[str, Any]]) -> str:
    parts = []
    for m in messages:
        sev = m.get("severity", "unknown")
        code = m.get("code", "")
        # The specification's message shape carries the human-readable
        # text in ``content``; older payloads use ``detail``/``message``.
        detail = m.get("detail") or m.get("content") or m.get("message") or ""
        parts.append(f"[{sev}] {code}: {detail}")
    return " | ".join(parts)


# ---------------------------------------------------------------------------
# UCP Profile discovery
# ---------------------------------------------------------------------------

# Protocol versions this platform can negotiate, oldest first. The
# platform keeps one single-version profile per supported version: a
# profile whose ``ucp.version`` is ``D`` must declare version ``D`` on
# every ``dev.ucp.*`` entry (the release-snapshot rule), so versions
# are never mixed inside one profile document. Dual-version support
# means selecting the profile that matches the business's version,
# not merging versions into a single profile.
SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = ("2026-04-08", "2026-08-25")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[-1]

_DEFAULT_PLATFORM_PROFILE: dict[str, Any] = {
    "ucp": {
        "version": "2026-04-08",
        "capabilities": {
            "dev.ucp.shopping.checkout": [
                {
                    "version": "2026-04-08",
                    "spec": "https://ucp.dev/2026-04-08/specification/checkout",
                    "schema": "https://ucp.dev/2026-04-08/schemas/shopping/checkout.json",
                }
            ],
            "dev.ucp.shopping.cart": [
                {
                    "version": "2026-04-08",
                    "spec": "https://ucp.dev/2026-04-08/specification/cart",
                    "schema": "https://ucp.dev/2026-04-08/schemas/shopping/cart.json",
                }
            ],
            "dev.ucp.shopping.catalog.search": [
                {
                    "version": "2026-04-08",
                    "spec": "https://ucp.dev/2026-04-08/specification/catalog",
                    "schema": "https://ucp.dev/2026-04-08/schemas/shopping/catalog.json",
                }
            ],
            "dev.ucp.shopping.catalog.lookup": [
                {
                    "version": "2026-04-08",
                    "spec": "https://ucp.dev/2026-04-08/specification/catalog",
                    "schema": "https://ucp.dev/2026-04-08/schemas/shopping/catalog.json",
                }
            ],
            "dev.ucp.shopping.order": [
                {
                    "version": "2026-04-08",
                    "spec": "https://ucp.dev/2026-04-08/specification/order",
                    "schema": "https://ucp.dev/2026-04-08/schemas/shopping/order.json",
                }
            ],
        },
        "payment_handlers": {},
    }
}

# The 2026-08-25 snapshot of the same platform capabilities. Spec and
# schema URLs follow the 2026-08-25 layout (``/specification/shopping/``
# and ``/schemas/shopping/``), as in the specification's own profile
# examples for that release.
_PLATFORM_PROFILE_2026_08_25: dict[str, Any] = {
    "ucp": {
        "version": "2026-08-25",
        "capabilities": {
            "dev.ucp.shopping.checkout": [
                {
                    "version": "2026-08-25",
                    "spec": "https://ucp.dev/2026-08-25/specification/shopping/checkout",
                    "schema": "https://ucp.dev/2026-08-25/schemas/shopping/checkout.json",
                }
            ],
            "dev.ucp.shopping.cart": [
                {
                    "version": "2026-08-25",
                    "spec": "https://ucp.dev/2026-08-25/specification/shopping/cart",
                    "schema": "https://ucp.dev/2026-08-25/schemas/shopping/cart.json",
                }
            ],
            "dev.ucp.shopping.catalog.search": [
                {
                    "version": "2026-08-25",
                    "spec": "https://ucp.dev/2026-08-25/specification/shopping/catalog",
                    "schema": "https://ucp.dev/2026-08-25/schemas/shopping/catalog.json",
                }
            ],
            "dev.ucp.shopping.catalog.lookup": [
                {
                    "version": "2026-08-25",
                    "spec": "https://ucp.dev/2026-08-25/specification/shopping/catalog",
                    "schema": "https://ucp.dev/2026-08-25/schemas/shopping/catalog.json",
                }
            ],
            "dev.ucp.shopping.order": [
                {
                    "version": "2026-08-25",
                    "spec": "https://ucp.dev/2026-08-25/specification/shopping/order",
                    "schema": "https://ucp.dev/2026-08-25/schemas/shopping/order.json",
                }
            ],
        },
        "payment_handlers": {},
    }
}

# Single-version platform profile per supported protocol version.
_PLATFORM_PROFILES: dict[str, dict[str, Any]] = {
    "2026-04-08": _DEFAULT_PLATFORM_PROFILE,
    "2026-08-25": _PLATFORM_PROFILE_2026_08_25,
}


def discover_business(business_url: str) -> dict[str, Any]:
    """Fetch and parse a business's UCP profile from /.well-known/ucp.

    Args:
        business_url: Base URL of the business (e.g. 'https://example.shop').

    Returns:
        Parsed UCP profile dictionary.

    Raises:
        UCPUnrecoverableError: If the business does not support UCP.
    """
    cache_key = f"profile:{business_url}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    profile_url = business_url.rstrip("/") + "/.well-known/ucp"
    try:
        status, body, _resp_headers = _request("GET", profile_url, timeout=10)
    except UCPError:
        raise
    except Exception as exc:
        raise UCPUnrecoverableError(
            _(
                "ucp.fetch_failed",
                default=f"Failed to fetch UCP profile from {profile_url}: {exc}",
            )
        )

    if status != 200 or body is None:
        raise UCPUnrecoverableError(
            _(
                "ucp.not_supported",
                default=f"Business at {business_url} does not support UCP (HTTP {status})",
            )
        )

    _cache_set(cache_key, body)
    return body


def select_protocol_version(
    business_profile: dict[str, Any],
    platform_versions: tuple[str, ...] = SUPPORTED_PROTOCOL_VERSIONS,
) -> str | None:
    """Select the protocol version to negotiate with a business.

    Implements the specification's version selection: the candidates
    are the business's current ``ucp.version`` plus the keys of its
    ``supported_versions`` map, and the platform picks the most recent
    candidate it also supports.

    Args:
        business_profile: Business root profile from discover_business().
        platform_versions: Protocol versions the platform supports.

    Returns:
        The selected version string, or None when no version is
        mutually supported.
    """
    ucp = business_profile.get("ucp", {}) if isinstance(business_profile, dict) else {}
    candidates: list[str] = []
    root_version = ucp.get("version")
    if isinstance(root_version, str):
        candidates.append(root_version)
    supported = ucp.get("supported_versions")
    if isinstance(supported, dict):
        candidates.extend(key for key in supported if isinstance(key, str))
    mutual = [version for version in candidates if version in platform_versions]
    if not mutual:
        return None
    # Versions are YYYY-MM-DD dates, so the latest date sorts last.
    return max(mutual)


def _as_unrecoverable(exc: UCPError) -> UCPUnrecoverableError:
    """Normalize a typed UCP error to the discovery failure type.

    Profile fetching is part of discovery / version resolution, whose
    contract is fail-closed with ``UCPUnrecoverableError`` only: an
    HTTP error from ``_request`` (404, 429, 500, a recoverable or
    buyer-input severity, ...) must not leak its API-call error type
    to callers that handle discovery failures.
    """
    if isinstance(exc, UCPUnrecoverableError):
        return exc
    return UCPUnrecoverableError(str(exc), status_code=exc.status_code, body=exc.body)


def _fetch_profile_document(profile_url: str) -> dict[str, Any]:
    """Fetch a complete UCP profile document (e.g. a version leaf).

    Raises:
        UCPUnrecoverableError: If the document cannot be fetched.
    """
    cache_key = f"profile-doc:{profile_url}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    try:
        status, body, _resp_headers = _request("GET", profile_url, timeout=10)
    except UCPError as exc:
        raise _as_unrecoverable(exc) from exc
    except Exception as exc:
        raise UCPUnrecoverableError(
            _(
                "ucp.fetch_failed",
                default=f"Failed to fetch UCP profile from {profile_url}: {exc}",
            )
        )
    if status != 200 or not isinstance(body, dict):
        raise UCPUnrecoverableError(
            _(
                "ucp.not_supported",
                default=f"Business at {profile_url} does not support UCP (HTTP {status})",
            )
        )
    _cache_set(cache_key, body)
    return body


def resolve_business_profile(
    business_url: str,
    business_profile: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    """Resolve the business profile to negotiate against, by version.

    Selects the most recent mutually supported protocol version (see
    select_protocol_version). When the selected version is the
    business's current version the root profile is used directly;
    otherwise the version's leaf profile is fetched from the URI in
    ``supported_versions`` and verified to declare the selected
    version, as the specification requires. The leaf URI must stay on
    the business's own origin: the leaf's endpoints receive later
    (possibly credentialed) calls, so a leaf on another host or port,
    or downgraded to plain HTTP, is rejected instead of adopted.

    Args:
        business_url: Base URL of the business.
        business_profile: Root profile, if already fetched.

    Returns:
        ``(profile, version)``: the selected profile document and the
        protocol version it represents.

    Raises:
        UCPUnrecoverableError: If no protocol version is mutually
            supported, or the leaf profile cannot be fetched or does
            not declare the selected version.
    """
    if business_profile is not None:
        root = business_profile
    else:
        try:
            root = discover_business(business_url)
        except UCPError as exc:
            raise _as_unrecoverable(exc) from exc
    version = select_protocol_version(root)
    if version is None:
        ucp = root.get("ucp", {}) if isinstance(root, dict) else {}
        advertised = [ucp.get("version")]
        supported = ucp.get("supported_versions")
        if isinstance(supported, dict):
            advertised.extend(supported.keys())
        raise UCPUnrecoverableError(
            _(
                "ucp.version_unsupported",
                default=(
                    "Business at {business_url} does not support any UCP "
                    "protocol version this platform supports "
                    "({supported}); the business advertises: {advertised}."
                ),
                business_url=business_url,
                supported=", ".join(SUPPORTED_PROTOCOL_VERSIONS),
                advertised=", ".join(str(v) for v in advertised if v),
            )
        )
    ucp = root.get("ucp", {})
    if version == ucp.get("version"):
        return root, version
    leaf_uri = str((ucp.get("supported_versions") or {}).get(version) or "")
    if not leaf_uri:
        raise UCPUnrecoverableError(
            _(
                "ucp.version_leaf_missing",
                default=(
                    "Business at {business_url} lists UCP version "
                    "{version} in supported_versions but gives no "
                    "profile URI for it."
                ),
                business_url=business_url,
                version=version,
            )
        )
    leaf_url = urljoin(business_url.rstrip("/") + "/", leaf_uri)
    business_origin = _url_origin(business_url)
    leaf_origin = _url_origin(leaf_url)
    # An upgrade to HTTPS on the same host is the only origin change
    # accepted: a leaf on plain HTTP or on another port could be served
    # by someone else.
    upgraded = (
        business_origin[0] == "http"
        and leaf_origin[0] == "https"
        and leaf_origin[1] == business_origin[1]
    )
    if leaf_origin != business_origin and not upgraded:
        raise UCPUnrecoverableError(
            _(
                "ucp.version_leaf_cross_host",
                default=(
                    "The UCP profile URI for version {version} points "
                    "to {leaf_url}, a different origin (scheme, host, or "
                    "port) than the business at {business_url}; it must "
                    "not be used."
                ),
                leaf_url=leaf_url,
                version=version,
                business_url=business_url,
            )
        )
    try:
        leaf = _fetch_profile_document(leaf_url)
    except UCPError as exc:
        raise _as_unrecoverable(exc) from exc
    leaf_version = leaf.get("ucp", {}).get("version")
    if leaf_version != version:
        raise UCPUnrecoverableError(
            _(
                "ucp.version_leaf_mismatch",
                default=(
                    "The UCP profile for version {version} fetched from "
                    "{leaf_url} declares version {actual} instead; it "
                    "must not be used."
                ),
                leaf_url=leaf_url,
                version=version,
                actual=leaf_version,
            )
        )
    return leaf, version


def _capability_entries(raw: Any) -> list[dict[str, Any]]:
    """Normalize a capability registry value to a list of entries."""
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list):
        return [entry for entry in raw if isinstance(entry, dict)]
    return []


def _version_matched_entries(
    cap_name: str,
    entries: list[dict[str, Any]],
    profile_version: Any,
) -> list[dict[str, Any]]:
    """Apply the release-snapshot version-match rule to one capability.

    A profile whose ``ucp.version`` is ``D`` declares version ``D`` on
    every ``dev.ucp.*`` entry; an entry whose version differs must be
    rejected (treated as not present). Third-party capabilities
    version independently of ``ucp.version`` and pass through.
    """
    if not cap_name.startswith("dev.ucp.") or not isinstance(profile_version, str):
        return entries
    return [entry for entry in entries if entry.get("version") == profile_version]


def _declared_parents(*entry_groups: list[dict[str, Any]]) -> list[str]:
    """Collect the ``extends`` parents declared by capability entries."""
    for entries in entry_groups:
        for entry in entries:
            extends = entry.get("extends")
            if isinstance(extends, str) and extends:
                return [extends]
            if isinstance(extends, list):
                parents = [p for p in extends if isinstance(p, str) and p]
                if parents:
                    return parents
    return []


def negotiate_capabilities(
    business_profile: dict[str, Any],
    platform_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Negotiate capabilities between platform and business.

    Implements the specification's intersection algorithm:

    1. ``dev.ucp.*`` entries whose version differs from their own
       profile's ``ucp.version`` are rejected first (the
       release-snapshot version-match rule).
    2. A capability is included when both parties declare its name,
       and the selected version is the latest version string present
       in both parties' entry arrays; with no shared version the
       capability is excluded (exact-version intersection).
    3. Extensions whose ``extends`` parents are all absent from the
       intersection are pruned, repeatedly, until none remain.

    Args:
        business_profile: Business UCP profile (a single-version
            profile, e.g. from resolve_business_profile()).
        platform_profile: Platform capability declaration for the same
            protocol version. Defaults to this platform's profile for
            the business profile's ``ucp.version``.

    Returns:
        Negotiated capabilities dictionary mapping each active
        capability name to the business's entries at the selected
        version.
    """
    business_ucp = (
        business_profile.get("ucp", {}) if isinstance(business_profile, dict) else {}
    )
    if platform_profile is None:
        platform_profile = (
            _PLATFORM_PROFILES.get(business_ucp.get("version"))
            or _PLATFORM_PROFILES[LATEST_PROTOCOL_VERSION]
        )
    platform_ucp = (
        platform_profile.get("ucp", {}) if isinstance(platform_profile, dict) else {}
    )

    business_caps = business_ucp.get("capabilities", {}) or {}
    platform_caps = platform_ucp.get("capabilities", {}) or {}
    business_version = business_ucp.get("version")
    platform_version = platform_ucp.get("version")

    negotiated: dict[str, list[dict[str, Any]]] = {}
    platform_selected: dict[str, list[dict[str, Any]]] = {}
    for cap_name, business_raw in business_caps.items():
        if cap_name not in platform_caps:
            continue
        business_entries = _version_matched_entries(
            cap_name, _capability_entries(business_raw), business_version
        )
        platform_entries = _version_matched_entries(
            cap_name, _capability_entries(platform_caps[cap_name]), platform_version
        )
        business_versions = {
            entry.get("version")
            for entry in business_entries
            if isinstance(entry.get("version"), str)
        }
        platform_versions = {
            entry.get("version")
            for entry in platform_entries
            if isinstance(entry.get("version"), str)
        }
        shared = business_versions & platform_versions
        if not shared:
            continue
        # Versions are YYYY-MM-DD dates, so the latest date sorts last.
        selected = max(shared)
        negotiated[cap_name] = [
            entry for entry in business_entries if entry.get("version") == selected
        ]
        platform_selected[cap_name] = [
            entry for entry in platform_entries if entry.get("version") == selected
        ]

    # Prune orphaned extensions until the set is stable: an extension
    # is active only while at least one of its parents is negotiated.
    changed = True
    while changed:
        changed = False
        for cap_name in list(negotiated):
            parents = _declared_parents(
                negotiated[cap_name], platform_selected.get(cap_name, [])
            )
            if parents and not any(parent in negotiated for parent in parents):
                del negotiated[cap_name]
                platform_selected.pop(cap_name, None)
                changed = True

    return negotiated


def resolve_endpoint(
    business_profile: dict[str, Any],
    service: str = "dev.ucp.shopping",
) -> str | None:
    """Resolve the REST API endpoint from a business profile.

    Args:
        business_profile: Business UCP profile.
        service: Service name to resolve.

    Returns:
        Endpoint URL string, or None if not found.
    """
    services = business_profile.get("ucp", {}).get("services", {})
    svc = services.get(service, {})
    if isinstance(svc, list):
        for s in svc:
            if isinstance(s, dict) and s.get("transport") == "rest":
                return s.get("endpoint")
        return None
    if isinstance(svc, dict):
        transports = svc.get("transports") or [svc]
        for t in transports if isinstance(transports, list) else [transports]:
            if isinstance(t, dict) and t.get("transport") == "rest":
                return t.get("endpoint")
        return None
    return None


def resolve_mcp_endpoint(
    business_profile: dict[str, Any],
    service: str = "dev.ucp.shopping",
) -> str | None:
    """Resolve the MCP endpoint from a business profile.

    Args:
        business_profile: Business UCP profile.
        service: Service name to resolve.

    Returns:
        MCP endpoint URL string, or None if not found.
    """
    services = business_profile.get("ucp", {}).get("services", {})
    svc = services.get(service, {})
    if isinstance(svc, list):
        for s in svc:
            if isinstance(s, dict) and s.get("transport") == "mcp":
                return s.get("endpoint")
        return None
    if isinstance(svc, dict):
        transports = svc.get("transports") or [svc]
        for t in transports if isinstance(transports, list) else [transports]:
            if isinstance(t, dict) and t.get("transport") == "mcp":
                return t.get("endpoint")
        return None
    return None


def resolve_schema(capability_def: dict[str, Any]) -> str | None:
    """Resolve the JSON Schema URL from a capability definition.

    Fetches and caches the schema if available.

    Args:
        capability_def: Capability definition dict from the business profile.

    Returns:
        Schema URL string, or None if not defined.
    """
    schema_url = capability_def.get("schema")
    if schema_url:
        return str(schema_url)
    # Fall back to spec URL convention
    spec = capability_def.get("spec", "")
    if spec and "/specification/" in spec:
        return spec.replace("/specification/", "/schemas/") + ".json"
    return None


def get_payment_handlers(business_profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract payment handler definitions from business profile."""
    handlers = business_profile.get("ucp", {}).get("payment_handlers", {})
    result = []
    for handler_id, handler_defs in handlers.items():
        if isinstance(handler_defs, list):
            for h in handler_defs:
                if isinstance(h, dict):
                    # Copy before stamping the id: the profile is a
                    # shared (cached) document and must not change.
                    entry = dict(h)
                    entry["id"] = handler_id
                    result.append(entry)
        elif isinstance(handler_defs, dict):
            entry = dict(handler_defs)
            entry["id"] = handler_id
            result.append(entry)
    return result


# ---------------------------------------------------------------------------
# UCP API caller (REST, with MCP binding fallback)
# ---------------------------------------------------------------------------


def _make_idempotency_key() -> str:
    return str(uuid.uuid4())


def _credentials_withheld(business_url: str) -> bool:
    """Whether credentials are configured but not for this business."""
    return bool(_get_client_id()) and not _credentials_allowed_for(business_url)


@contextmanager
def _explain_withheld_credentials(business_url: str) -> Iterator[None]:
    """Say why a business refused a call that went out unauthenticated."""
    try:
        yield
    except UCPError as exc:
        if exc.status_code in (401, 403) and _credentials_withheld(business_url):
            hint = _(
                "ucp.credentials_withheld",
                default=(
                    "The configured UCP client credentials were not sent "
                    "to {business_url}: its host is not listed in "
                    "UCP_CREDENTIAL_HOSTS, or the URL is not HTTPS. Only "
                    "the operator should add a host to that setting."
                ),
                business_url=business_url,
            )
            exc.args = (f"{exc} {hint}",)
        raise


def _credential_headers(business_url: str, endpoint: str) -> dict[str, str]:
    """Build the credential headers for a business call, if configured.

    Nothing is sent to a business outside ``UCP_CREDENTIAL_HOSTS``, or
    to an endpoint reached over plain HTTP: the call then goes out
    unauthenticated.

    Shared by both bindings: OAuth 2.0 Client Credentials when a
    client id and secret are configured, an API key header when only
    the id is.
    """
    headers: dict[str, str] = {}
    if not _credentials_allowed_for(business_url) or not _is_confidential_url(endpoint):
        return headers
    client_id = _get_client_id()
    client_secret = _get_client_secret()

    if client_id and client_secret:
        # OAuth 2.0 Client Credentials
        token = _get_oauth_token(business_url, client_id, client_secret)
        if token:
            headers["Authorization"] = f"Bearer {token}"

    if client_id and not client_secret:
        headers["x-api-key"] = client_id

    return headers


def ucp_request(
    business_url: str,
    path: str,
    method: str = "POST",
    body: Any = None,
    idempotent: bool = False,
    profile: dict[str, Any] | None = None,
) -> Any:
    """Make a UCP API call to a business endpoint.

    Resolves the endpoint from the business profile at the selected
    protocol version, applies authentication, and returns the parsed
    response.

    The endpoint always comes from the version-selected profile (see
    resolve_business_profile): a caller may pass the business's root
    profile, and when the selected version is an older
    ``supported_versions`` leaf, the leaf's endpoint is used, not the
    root's. Passing an already-resolved profile is fine: resolution
    is idempotent for a single-version profile.

    Transport selection: REST is used whenever the selected profile
    advertises a REST endpoint (the historical behaviour). When it
    does not but an MCP endpoint is advertised, the operation runs
    over the MCP binding instead (see ucp_mcp); a business offering
    neither transport fails as before.

    Args:
        business_url: Base URL of the business.
        path: API path (e.g. '/checkout-sessions').
        method: HTTP method.
        body: Request body (dict, will be JSON-serialized).
        idempotent: If True, include Idempotency-Key header.
        profile: Business profile (root or version-resolved).
            If None, fetches fresh.

    Returns:
        Parsed JSON response body.

    Raises:
        UCPError subclasses for typed error handling.
    """
    profile, _version = resolve_business_profile(business_url, profile)

    endpoint = resolve_endpoint(profile)
    if not endpoint:
        mcp_endpoint = resolve_mcp_endpoint(profile)
        if mcp_endpoint:
            from .ucp_mcp import ucp_mcp_request

            with _explain_withheld_credentials(business_url):
                return ucp_mcp_request(
                    mcp_endpoint,
                    method,
                    path,
                    body=body,
                    idempotent=idempotent,
                    headers=_credential_headers(business_url, mcp_endpoint),
                )
        raise UCPUnrecoverableError(
            _(
                "ucp.no_endpoint",
                default=f"Business at {business_url} has no REST or MCP endpoint for shopping service",
            )
        )

    url = endpoint.rstrip("/") + "/" + path.lstrip("/")

    headers: dict[str, str] = {}
    # Required by the 2026-04-08 specification on every API request:
    # UCP-Agent identifies the platform profile, Request-Id correlates
    # the request. Businesses reject requests without them (HTTP 422).
    headers["UCP-Agent"] = ucp_agent_header()
    headers["Request-Id"] = str(uuid.uuid4())
    headers.update(_credential_headers(business_url, endpoint))

    if idempotent:
        headers["Idempotency-Key"] = _make_idempotency_key()

    with _explain_withheld_credentials(business_url):
        _status, body_resp, _resp_headers = _request(
            method, url, headers=headers, body=body
        )

    return body_resp


_OAUTH_TOKEN_CACHE: dict[str, tuple[str, float]] = {}


def _get_oauth_token(token_url: str, client_id: str, client_secret: str) -> str | None:
    """Obtain an OAuth 2.0 Client Credentials token.

    Uses the business's token endpoint discovered from
    .well-known/oauth-authorization-server or a standard path.
    """
    cache_key = f"oauth:{token_url}"
    cached = _OAUTH_TOKEN_CACHE.get(cache_key)
    if cached:
        token, expire = cached
        if time.monotonic() < expire:
            return token

    # Try RFC 8414 discovery first
    oauth_config_url = token_url.rstrip("/") + "/.well-known/oauth-authorization-server"
    try:
        status, oauth_config, _resp_headers = _request(
            "GET", oauth_config_url, timeout=10
        )
        if status == 200 and isinstance(oauth_config, dict):
            token_endpoint = oauth_config.get("token_endpoint")
        else:
            token_endpoint = None
    except Exception:
        token_endpoint = None

    if not token_endpoint:
        # Fall back to standard path
        token_endpoint = token_url.rstrip("/") + "/oauth/token"

    # The client secret must not follow a discovery document to plain HTTP.
    if not _is_confidential_url(str(token_endpoint)):
        return None

    try:
        token_data = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }
        status, resp, _resp_headers = _request(
            "POST",
            token_endpoint,
            headers={"Content-Type": "application/json"},
            body=token_data,
            timeout=15,
        )
        if status == 200 and isinstance(resp, dict):
            access_token = resp.get("access_token")
            expires_in = resp.get("expires_in", 3600)
            if access_token:
                _OAUTH_TOKEN_CACHE[cache_key] = (
                    access_token,
                    time.monotonic() + expires_in - 60,
                )
                return access_token
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Platform profile builder (for LLM-generated tool calls)
# ---------------------------------------------------------------------------


def build_platform_profile(
    capabilities: list[str] | None = None,
    version: str | None = None,
) -> dict[str, Any]:
    """Build a platform profile for capability negotiation.

    The returned profile is a single-version document: every
    ``dev.ucp.*`` entry declares the profile's ``ucp.version``, as
    the release-snapshot rule requires. To negotiate at another
    supported version, build that version's profile instead of
    mixing versions into one document.

    Args:
        capabilities: List of capability names to include.
                      If None, includes all default capabilities.
        version: Protocol version for the profile. Defaults to the
                 latest supported version.

    Returns:
        Platform profile dict.

    Raises:
        UCPUnrecoverableError: If the requested version is not one
            this platform supports.
    """
    if version is None:
        version = LATEST_PROTOCOL_VERSION
    base = _PLATFORM_PROFILES.get(version)
    if base is None:
        raise UCPUnrecoverableError(
            _(
                "ucp.platform_version_unsupported",
                default=(
                    "UCP protocol version {version} is not supported by "
                    "this platform (supported: {supported})."
                ),
                version=version,
                supported=", ".join(SUPPORTED_PROTOCOL_VERSIONS),
            )
        )
    if capabilities is None:
        # Return a copy: the stored profiles are shared snapshots and
        # callers must not be able to mutate them.
        return copy.deepcopy(base)

    profile = {
        "ucp": {
            "version": version,
            "capabilities": {},
            "payment_handlers": {},
        }
    }
    base_capabilities = base.get("ucp", {}).get("capabilities", {})
    for cap in capabilities:
        if cap in base_capabilities:
            # Deep-copy for the same reason as the full profile
            # above: the stored profiles are shared snapshots.
            profile["ucp"]["capabilities"][cap] = copy.deepcopy(base_capabilities[cap])
    return profile
