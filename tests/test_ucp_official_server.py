"""The UCP tools against the official sample business server.

The other UCP tests run against a mock that was written together with the
tools, so both can share one mistake. This one needs the server from
https://github.com/Universal-Commerce-Protocol/samples (``rest/python/server``)
and is skipped without it. ``.github/workflows/ucp-official-server.yml`` starts
the server and sets ``UCP_OFFICIAL_SERVER``.
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from uagent.tools import (
    ucp_cart_tool,
    ucp_catalog_tool,
    ucp_checkout_tool,
    ucp_discover_tool,
    ucp_identity_tool,
    ucp_order_tool,
    ucp_shared,
)

SERVER = os.environ.get("UCP_OFFICIAL_SERVER", "")
pytestmark = pytest.mark.skipif(not SERVER, reason="needs the official UCP server")

ADDRESS = {
    "street_address": "123 Main St",
    "address_locality": "Springfield",
    "address_region": "IL",
    "postal_code": "62701",
    "address_country": "US",
}


@pytest.fixture(autouse=True)
def platform_profile(monkeypatch):
    """Publish UAG's profile: the server reads the version from it."""
    profile = json.dumps(ucp_shared.build_platform_profile(version="2026-04-08"))
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            body = profile.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv(
        "UCP_AGENT_PROFILE_URL", f"http://127.0.0.1:{server.server_port}/ucp.json"
    )
    monkeypatch.delenv("UCP_PAYMENT_CREDENTIAL_TOKEN", raising=False)
    ucp_shared._CACHE.clear()
    yield asked
    server.shutdown()
    server.server_close()


def call(tool: Any, **args: Any) -> dict[str, Any]:
    return json.loads(tool.run_tool({"business_url": SERVER, **args}))


def done(tool: Any, **args: Any) -> dict[str, Any]:
    out = call(tool, **args)
    assert out["ok"], out
    return out["d"]["result"]


def total(resource: dict[str, Any]) -> int:
    (amount,) = [
        entry["amount"] for entry in resource["totals"] if entry["type"] == "total"
    ]
    return amount


def quantities(resource: dict[str, Any]) -> dict[str, int]:
    return {line["item"]["id"]: line["quantity"] for line in resource["line_items"]}


def test_discovery() -> None:
    out = call(ucp_discover_tool)
    assert out["ok"], out
    text = json.dumps(out)
    assert "2026-04-08" in text and "mock_payment_handler" in text


def test_what_is_not_offered() -> None:
    """The server has no catalog and no accounts; the tools say so."""
    out = call(ucp_identity_tool)
    assert out["ok"] and out["d"]["offered_by_business"] is False
    for args in (
        {"mode": "search", "query": "rose"},
        {"mode": "lookup", "item_ids": ["bouquet_roses"]},
    ):
        out = call(ucp_catalog_tool, **args)
        assert not out["ok"]
        assert out["d"]["error"]["code"] == "capability_not_supported"


def test_from_the_cart_to_the_order(platform_profile) -> None:
    cart = done(
        ucp_cart_tool,
        mode="create",
        line_items=[{"item_id": "bouquet_roses", "quantity": 1}],
    )
    assert quantities(cart) == {"bouquet_roses": 1}
    rose_line = cart["line_items"][0]["id"]
    cart = done(
        ucp_cart_tool,
        mode="update",
        cart_id=cart["id"],
        line_items=[
            {"item_id": "bouquet_roses", "quantity": 1},
            {"item_id": "pot_ceramic", "quantity": 2},
        ],
    )
    assert quantities(cart) == {"bouquet_roses": 1, "pot_ceramic": 2}
    assert cart["line_items"][0]["id"] == rose_line
    assert done(ucp_cart_tool, mode="get", cart_id=cart["id"])["id"] == cart["id"]
    # The server read the profile that UAG points to.
    assert platform_profile

    buyer = {"email": "buyer@example.com", "first_name": "Taro", "last_name": "Yamada"}
    checkout = done(
        ucp_checkout_tool,
        mode="create",
        cart_id=cart["id"],
        buyer=buyer,
        shipping_address=ADDRESS,
    )
    assert quantities(checkout) == {"bouquet_roses": 1, "pot_ceramic": 2}
    (method,) = checkout["fulfillment"]["methods"]
    assert method["selected_destination_id"]
    options = [option["id"] for option in method["groups"][0]["options"]]
    before = total(checkout)
    checkout = done(
        ucp_checkout_tool,
        mode="update",
        checkout_id=checkout["id"],
        selected_option_id="exp-ship-us",
    )
    assert "exp-ship-us" in options
    assert total(checkout) > before
    # A later change keeps the address, the buyer and the choice.
    checkout = done(
        ucp_checkout_tool,
        mode="update",
        checkout_id=checkout["id"],
        line_items=[
            {"item_id": "bouquet_roses", "quantity": 2},
            {"item_id": "pot_ceramic", "quantity": 2},
        ],
    )
    assert checkout["buyer"]["email"] == buyer["email"]
    (group,) = checkout["fulfillment"]["methods"][0]["groups"]
    assert group["selected_option_id"] == "exp-ship-us"
    assert checkout["status"] == "ready_for_complete", checkout

    checkout = done(
        ucp_checkout_tool,
        mode="complete",
        checkout_id=checkout["id"],
        payment_handler_id="mock_payment_handler",
        payment_token="success_token",
    )
    assert checkout["status"] == "completed"
    order = done(ucp_order_tool, order_id=checkout["order"]["id"])
    assert order["checkout_id"] == checkout["id"]
    assert total(order) == total(checkout)


def test_the_reason_of_an_error_arrives() -> None:
    """The first attempts showed "HTTP 422" and nothing else."""
    out = call(
        ucp_checkout_tool,
        mode="create",
        line_items=[{"item_id": "no_such_flower", "quantity": 1}],
    )
    assert not out["ok"] and "no_such_flower" in out["msg"], out

    checkout = done(
        ucp_checkout_tool,
        mode="create",
        line_items=[{"item_id": "orchid_white", "quantity": 1}],
        buyer={"email": "buyer@example.com"},
        shipping_address=ADDRESS,
    )
    done(
        ucp_checkout_tool,
        mode="update",
        checkout_id=checkout["id"],
        selected_option_id="std-ship",
    )
    out = call(
        ucp_checkout_tool,
        mode="complete",
        checkout_id=checkout["id"],
        payment_handler_id="mock_payment_handler",
        payment_token="fail_token",
    )
    assert not out["ok"] and "HTTP" not in out["msg"], out
    # The buyer can try again with another payment.
    again = done(ucp_checkout_tool, mode="get", checkout_id=checkout["id"])
    assert again["status"] != "completed"
