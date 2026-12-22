"""UCP calls carry no client credential, whatever the environment holds.

``business_url`` is chosen in the conversation, so a page the model
read can point it at any host.
"""

from __future__ import annotations

import pytest

from uagent.tools import ucp_mcp, ucp_shared

SHOP = "https://shop.example"


@pytest.fixture(autouse=True)
def _former_settings(monkeypatch):
    monkeypatch.setenv("UCP_DEFAULT_CLIENT_ID", "former-client-id")
    monkeypatch.setenv("UCP_DEFAULT_CLIENT_SECRET", "former-client-secret")
    monkeypatch.setenv("UCP_AGENT_PROFILE_URL", "https://me.example/profile")


def _profile(transport: str) -> dict:
    return {
        "ucp": {
            "version": "2026-08-25",
            "services": {
                "dev.ucp.shopping": [
                    {"transport": transport, "endpoint": SHOP + "/api"}
                ]
            },
        }
    }


def test_rest_call_sends_no_credentials(monkeypatch):
    calls = []

    def fake_request(method, url, headers=None, body=None, timeout=15):
        calls.append((url, dict(headers or {}), body))
        return 200, {"products": []}, {}

    monkeypatch.setattr(ucp_shared, "_request", fake_request)
    ucp_shared.ucp_request(SHOP, "catalog/search", body={}, profile=_profile("rest"))

    assert [url for url, _headers, _body in calls] == [SHOP + "/api/catalog/search"]
    assert set(calls[0][1]) == {"UCP-Agent", "Request-Id"}
    assert "former-client" not in repr(calls)


def test_mcp_call_sends_no_credentials(monkeypatch):
    requests = []

    class _Response:
        status = 200
        headers = {"Content-Type": "application/json"}

        def read(self):
            return b'{"jsonrpc": "2.0", "id": 1, "result": {}}'

    def fake_urlopen(request, timeout):
        requests.append((request.full_url, request.header_items(), request.data))
        return _Response()

    monkeypatch.setattr(ucp_mcp, "urlopen", fake_urlopen)
    ucp_shared.ucp_request(SHOP, "catalog/search", body={}, profile=_profile("mcp"))

    assert {url for url, _headers, _data in requests} == {SHOP + "/api"}
    assert "former-client" not in repr(requests)
    names = {name.lower() for _url, headers, _data in requests for name, _ in headers}
    assert not names & {"authorization", "x-api-key"}
