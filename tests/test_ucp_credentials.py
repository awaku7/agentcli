"""Client credentials only reach businesses the operator listed.

``business_url`` is chosen in the conversation, so a page the model
read can point it at any host.
"""

from __future__ import annotations

import pytest

from uagent.tools import ucp_mcp, ucp_shared
from uagent.tools.ucp_shared import UCPError

SHOP = "https://shop.example"
SECRET = "client-secret-value"


@pytest.fixture
def calls(monkeypatch):
    """Record every request; answer the token endpoint with a token."""
    monkeypatch.setenv("UCP_DEFAULT_CLIENT_ID", "client")
    monkeypatch.setenv("UCP_DEFAULT_CLIENT_SECRET", SECRET)
    monkeypatch.setenv("UCP_AGENT_PROFILE_URL", "https://me.example/profile")
    monkeypatch.delenv("UCP_CREDENTIAL_HOSTS", raising=False)
    monkeypatch.setattr(ucp_shared, "_OAUTH_TOKEN_CACHE", {})
    recorded: list[tuple[str, dict, object]] = []

    def fake_request(method, url, headers=None, body=None, timeout=15):
        recorded.append((url, dict(headers or {}), body))
        if url.endswith("/.well-known/oauth-authorization-server"):
            return 200, {"token_endpoint": SHOP + "/token"}, {}
        if url.endswith("/token"):
            return 200, {"access_token": "token"}, {}
        return 200, {"products": []}, {}

    monkeypatch.setattr(ucp_shared, "_request", fake_request)
    return recorded


def _profile(endpoint: str, transport: str = "rest") -> dict:
    return {
        "ucp": {
            "version": "2026-08-25",
            "services": {
                "dev.ucp.shopping": [{"transport": transport, "endpoint": endpoint}]
            },
        }
    }


def _search(business_url: str, endpoint: str | None = None):
    return ucp_shared.ucp_request(
        business_url,
        "catalog/search",
        body={"query": "x"},
        profile=_profile(endpoint or business_url + "/api"),
    )


@pytest.mark.parametrize("hosts", ["", "other.example", "*.example", "example"])
def test_unlisted_business_gets_no_credentials(calls, monkeypatch, hosts):
    monkeypatch.setenv("UCP_CREDENTIAL_HOSTS", hosts)
    _search(SHOP)
    # Only the call itself, unauthenticated: no token request either.
    assert [url for url, _headers, _body in calls] == [SHOP + "/api/catalog/search"]
    assert "Authorization" not in calls[0][1]
    assert SECRET not in repr(calls)


@pytest.mark.parametrize("hosts", ["shop.example", "a.example, SHOP.example:443"])
def test_listed_business_gets_credentials(calls, monkeypatch, hosts):
    monkeypatch.setenv("UCP_CREDENTIAL_HOSTS", hosts)
    _search(SHOP)
    assert calls[-1][1]["Authorization"] == "Bearer token"


def test_port_in_the_list_must_match(calls, monkeypatch):
    monkeypatch.setenv("UCP_CREDENTIAL_HOSTS", "shop.example:8443")
    _search(SHOP)
    assert SECRET not in repr(calls)


def test_api_key_follows_the_same_list(calls, monkeypatch):
    monkeypatch.delenv("UCP_DEFAULT_CLIENT_SECRET")
    _search(SHOP)
    assert "x-api-key" not in calls[-1][1]
    monkeypatch.setenv("UCP_CREDENTIAL_HOSTS", "shop.example")
    _search(SHOP)
    assert calls[-1][1]["x-api-key"] == "client"


def test_credentials_never_travel_over_plain_http(calls, monkeypatch):
    monkeypatch.setenv("UCP_CREDENTIAL_HOSTS", "shop.example")
    _search("http://shop.example")
    _search(SHOP, "http://shop.example/api")
    assert SECRET not in repr(calls)
    assert all("Authorization" not in headers for _url, headers, _body in calls)


def test_token_endpoint_on_plain_http_is_refused(monkeypatch, calls):
    monkeypatch.setenv("UCP_CREDENTIAL_HOSTS", "shop.example")
    original = ucp_shared._request

    def downgraded(method, url, **kwargs):
        if url.endswith("/.well-known/oauth-authorization-server"):
            return 200, {"token_endpoint": "http://shop.example/token"}, {}
        return original(method, url, **kwargs)

    monkeypatch.setattr(ucp_shared, "_request", downgraded)
    _search(SHOP)
    assert SECRET not in repr(calls)


def test_mcp_binding_follows_the_same_list(calls, monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(
        ucp_mcp, "ucp_mcp_request", lambda *a, headers, **k: seen.append(headers)
    )
    profile = _profile(SHOP + "/mcp", "mcp")
    ucp_shared.ucp_request(SHOP, "catalog/search", profile=profile)
    monkeypatch.setenv("UCP_CREDENTIAL_HOSTS", "shop.example")
    ucp_shared.ucp_request(SHOP, "catalog/search", profile=profile)
    assert seen == [{}, {"Authorization": "Bearer token"}]


def test_refusal_names_the_setting(calls, monkeypatch):
    def refuse(*args, **kwargs):
        raise UCPError("HTTP 401", status_code=401)

    monkeypatch.setattr(ucp_shared, "_request", refuse)
    with pytest.raises(UCPError, match="UCP_CREDENTIAL_HOSTS"):
        _search(SHOP)
