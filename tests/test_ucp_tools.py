"""Behavioral tests for the UCP tools against the in-repo mock business.

Pins the 2026-04-08 alignment (Issue #758):

- catalog preflight accepts the dotted capability names
  (``dev.ucp.shopping.catalog.search`` / ``.lookup``) and rejects a
  business that only advertises the old underscore spellings;
- cart / checkout PUT updates are full replacements on the server, and
  the tools' GET-merge-PUT preserves fields an update call does not
  mention (cart context/buyer, checkout buyer/fulfillment);
- a shipping address is written into the fulfillment extension's
  ``methods[]`` shipping destination (there is no
  ``fulfillment.shipping`` object in the 2026-04-08 structure), and an
  update preserves the existing methods/groups while replacing the
  selected destination;
- fulfillment ``line_item_ids`` are the business-assigned line IDs
  (``line_items[].id``), never product IDs: the mock assigns line IDs
  distinct from ``item.id``, and a create with a shipping address
  applies the destination in a follow-up update once those IDs exist
  (including for cart-based creates);
- a checkout update that supplies ``line_items`` preserves the line
  IDs of retained items (matched by product) and prunes fulfillment
  references to removed lines from ``methods[]``, their ``groups[]``
  and ``available_methods[]``, so no dangling line references remain;
- the mock itself drops writable fields a raw PUT omits (replacement
  semantics), so the preservation tests cannot pass vacuously;
- requests require a configured ``UCP_AGENT_PROFILE_URL`` (businesses
  must fetch the advertised platform profile, so there is no
  placeholder default);
- the MCP server dispatches catalog/order calls to the same spec
  endpoints as the native tools, and its cart/checkout creates send
  an Idempotency-Key like the native creates;
- checkout complete sends the spec's ``payment.instruments`` (the
  proprietary ``ap2_token`` field is gone): the handler comes from a
  tool argument, the credential token from the argument (non-secret
  tokens only) or ``UCP_PAYMENT_CREDENTIAL_TOKEN``, and a missing
  handler or token fails closed before any request is sent. The mock
  validates the payment shape (422) and decides the outcome from the
  credential token, and the MCP checkout-complete dispatch sends the
  same body as the native tool;
- a checkout update can select a fulfillment option through the
  ``selected_option_id`` argument: the choice lands on the group
  offering that option (in ``methods[]`` and ``available_methods[]``
  alike) while destinations, line references and buyer survive, and
  an option the checkout does not offer fails before any PUT is
  sent.
- the AP2 tool no longer hands callers to checkout completion: its
  description and the execute result's ``usage_tip`` state that the
  proprietary signed token is not accepted by ``ucp_checkout``
  (there is no ``ap2_token`` argument on complete anymore).

The 2026-08-25 follow-up (dual-version support) additionally pins:

- requests are sent to the endpoint of the version-selected
  profile: a business whose root advertises an unsupported version
  and an April ``supported_versions`` leaf with a different endpoint
  receives its catalog/cart traffic at the leaf endpoint (the
  fallback app itself has no commerce routes, so root-endpoint
  traffic would 404);
- the Aug mock serves a full discover -> catalog -> cart ->
  checkout -> order flow at 2026-08-25;
- the cart update body carries the cart ``id`` only when
  negotiating 2026-04-08 (required there, omit in 2026-08-25), and
  the response-only ``policies`` / ``links`` fields a cart GET
  returns are never resent on an update; the Aug mock rejects
  either in a PUT body with 422, so the flow tests cannot pass
  vacuously.

The MCP binding follow-up additionally pins:

- a business advertising only the MCP transport is served end to
  end over MCP (discover -> catalog -> cart -> checkout -> order):
  operations map to the binding's tool names, the agent profile
  rides in ``arguments.meta``, payloads are wrapped in the
  capability container, and resource ids travel as top-level
  arguments — the MCP mock requires the profile and rejects a
  wrapped object repeating the id, so the flow cannot pass
  vacuously;
- REST keeps priority: the REST-backed flows above run unchanged.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time
import urllib.request
import uuid

import pytest
import uvicorn

from uagent.tools import (
    ucp_ap2_tool,
    ucp_cart_tool,
    ucp_catalog_tool,
    ucp_checkout_tool,
    ucp_discover_tool,
    ucp_order_tool,
    ucp_shared,
)


def _load_mock_server():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent / "ucp_mock_server.py"
    spec = importlib.util.spec_from_file_location("ucp_mock_server", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mock_server = _load_mock_server()

_HEADERS = {
    "UCP-Agent": 'profile="https://uag.example/.well-known/ucp"',
    "Request-Id": "test-request",
    "Content-Type": "application/json",
}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def business_url():
    # ucp_request now requires a configured platform profile URL (the
    # business must be able to fetch it, so there is no placeholder
    # default). The mock never fetches it, so any configured URL works.
    previous_profile_url = os.environ.get("UCP_AGENT_PROFILE_URL")
    os.environ["UCP_AGENT_PROFILE_URL"] = "https://platform.example/.well-known/ucp"
    port = _free_port()
    base = "http://127.0.0.1:{port}".format(port=port)
    # ucp_request resolves the API endpoint from the business profile,
    # so point the mock's advertised endpoint at this server instance.
    mock_server.PROFILE["ucp"]["services"]["dev.ucp.shopping"][0]["endpoint"] = base
    server = uvicorn.Server(
        uvicorn.Config(mock_server.app, host="127.0.0.1", port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(base + "/.well-known/ucp", timeout=2) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.1)
    else:
        raise RuntimeError("mock UCP server did not start")
    yield base
    server.should_exit = True
    thread.join(timeout=5)
    if previous_profile_url is None:
        os.environ.pop("UCP_AGENT_PROFILE_URL", None)
    else:
        os.environ["UCP_AGENT_PROFILE_URL"] = previous_profile_url


def _start_mock(app):
    """Start one of the mock's FastAPI apps on a free port."""
    port = _free_port()
    base = "http://127.0.0.1:{port}".format(port=port)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(base + "/.well-known/ucp", timeout=2) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.1)
    else:
        raise RuntimeError("mock UCP server did not start")
    return base, server, thread


@pytest.fixture(scope="module")
def aug_business_url(business_url):
    # Depends on business_url for the UCP_AGENT_PROFILE_URL setup.
    base, server, thread = _start_mock(mock_server.aug_app)
    mock_server.AUG_PROFILE["ucp"]["services"]["dev.ucp.shopping"][0]["endpoint"] = base
    yield base
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def mcp_business_url(business_url):
    # Depends on business_url for the UCP_AGENT_PROFILE_URL setup.
    # The MCP mock advertises only the MCP transport, so every call
    # below exercises the MCP binding fallback in ucp_request.
    base, server, thread = _start_mock(mock_server.mcp_app)
    mock_server.MCP_PROFILE["ucp"]["services"]["dev.ucp.shopping"][0]["endpoint"] = (
        base + "/mcp"
    )
    yield base
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def dual_business_url(business_url):
    # The fallback business's root endpoint is its own app (no
    # commerce routes); its April leaf points at the April mock.
    base, server, thread = _start_mock(mock_server.dual_app)
    mock_server.DUAL_PROFILE["ucp"]["services"]["dev.ucp.shopping"][0][
        "endpoint"
    ] = base
    mock_server.DUAL_LEAF_PROFILE["ucp"]["services"]["dev.ucp.shopping"][0][
        "endpoint"
    ] = business_url
    yield base
    server.should_exit = True
    thread.join(timeout=5)


def _run_ok(tool, args) -> dict:
    payload = json.loads(tool.run_tool(args))
    assert payload["ok"] is True, payload
    return payload["d"]


def _raw(base: str, method: str, path: str, body: dict | None = None) -> dict:
    headers = dict(_HEADERS)
    headers["Request-Id"] = str(uuid.uuid4())
    headers["Idempotency-Key"] = str(uuid.uuid4())
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def test_catalog_search_and_lookup_accept_dotted_capabilities(business_url):
    data = _run_ok(
        ucp_catalog_tool,
        {"mode": "search", "business_url": business_url, "query": "coffee"},
    )
    result_ids = [r["id"] for r in data["results"]["results"]]
    assert "item_010" in result_ids

    data = _run_ok(
        ucp_catalog_tool,
        {"mode": "lookup", "business_url": business_url, "item_ids": ["item_001"]},
    )
    result_ids = [r["id"] for r in data["results"]["results"]]
    assert result_ids == ["item_001"]


def test_catalog_preflight_rejects_underscore_only_profile(monkeypatch):
    # A business advertising only the pre-2026-04-08 underscore spellings
    # must not satisfy the preflight: capability names are dotted.
    profile = {
        "ucp": {
            "capabilities": {
                "dev.ucp.shopping.catalog_search": [{"version": "2026-04-08"}],
                "dev.ucp.shopping.catalog_lookup": [{"version": "2026-04-08"}],
            }
        }
    }
    monkeypatch.setattr(ucp_catalog_tool, "discover_business", lambda url: profile)
    monkeypatch.setattr(
        ucp_catalog_tool,
        "resolve_business_profile",
        lambda url, root=None: (root, "2026-04-08"),
    )
    payload = json.loads(
        ucp_catalog_tool.run_tool(
            {
                "mode": "search",
                "business_url": "http://business.invalid",
                "query": "coffee",
            }
        )
    )
    assert payload["ok"] is False
    assert payload["d"]["error"]["code"] == "capability_not_supported"
    assert "dev.ucp.shopping.catalog.search" in payload["d"]["error"]["message"]


def test_cart_update_preserves_context_and_buyer(business_url):
    created = _raw(
        business_url,
        "POST",
        "/carts",
        {
            "line_items": [{"item": {"id": "item_001"}, "quantity": 1}],
            "currency": "USD",
            "context": {"address_country": "US"},
            "buyer": {"email": "buyer@example.com", "first_name": "Test"},
        },
    )
    cart_id = created["id"]
    line_id = created["line_items"][0]["id"]
    cart = _run_ok(
        ucp_cart_tool,
        {
            "mode": "update",
            "business_url": business_url,
            "cart_id": cart_id,
            "line_items": [{"item_id": "item_001", "quantity": 5}],
        },
    )["result"]
    # The same line with a new quantity, not a new line.
    assert [li["id"] for li in cart["line_items"]] == [line_id]

    _run_ok(
        ucp_cart_tool,
        {
            "mode": "update",
            "business_url": business_url,
            "cart_id": cart_id,
            "line_items": [{"item_id": "item_002", "quantity": 2}],
        },
    )
    cart = _run_ok(
        ucp_cart_tool,
        {"mode": "get", "business_url": business_url, "cart_id": cart_id},
    )["result"]
    assert cart["context"] == {"address_country": "US"}
    assert cart["buyer"]["email"] == "buyer@example.com"
    assert [li["item"]["id"] for li in cart["line_items"]] == ["item_002"]
    assert cart["line_items"][0]["quantity"] == 2


def test_mock_cart_put_is_full_replacement(business_url):
    created = _raw(
        business_url,
        "POST",
        "/carts",
        {
            "line_items": [{"item": {"id": "item_001"}, "quantity": 1}],
            "context": {"address_country": "US"},
            "buyer": {"email": "buyer@example.com"},
        },
    )
    cart_id = created["id"]
    # A raw PUT that omits context/buyer clears them on the server; this
    # is what makes the tool-level preservation test above meaningful.
    _raw(
        business_url,
        "PUT",
        "/carts/{id}".format(id=cart_id),
        {
            "id": cart_id,
            "line_items": [{"item": {"id": "item_003"}, "quantity": 1}],
        },
    )
    cart = _raw(business_url, "GET", "/carts/{id}".format(id=cart_id))
    assert "context" not in cart
    assert "buyer" not in cart
    assert [li["item"]["id"] for li in cart["line_items"]] == ["item_003"]


def test_checkout_update_preserves_buyer_and_fulfillment(business_url):
    created = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "create",
            "business_url": business_url,
            "line_items": [{"item_id": "item_001", "quantity": 1}],
            "buyer": {"email": "buyer@example.com", "first_name": "Test"},
            "shipping_address": {
                "street_address": "1 Main St",
                "address_country": "US",
            },
        },
    )
    checkout_id = created["checkout_id"]

    _run_ok(
        ucp_checkout_tool,
        {
            "mode": "update",
            "business_url": business_url,
            "checkout_id": checkout_id,
            "line_items": [{"item_id": "item_003", "quantity": 1}],
        },
    )
    checkout = _run_ok(
        ucp_checkout_tool,
        {"mode": "get", "business_url": business_url, "checkout_id": checkout_id},
    )["result"]
    assert checkout["buyer"]["email"] == "buyer@example.com"
    # Fulfillment destinations live in the shipping method of the
    # 2026-04-08 fulfillment structure (methods[]), not under a
    # "shipping" key.
    methods = checkout["fulfillment"]["methods"]
    assert methods[0]["type"] == "shipping"
    destinations = methods[0]["destinations"]
    assert destinations[0]["street_address"] == "1 Main St"
    assert methods[0]["selected_destination_id"] == destinations[0]["id"]
    assert [li["item"]["id"] for li in checkout["line_items"]] == ["item_003"]


def _stub_update(monkeypatch, tool_module, current, version="2026-04-08"):
    """Stub discovery + transport; return a dict holding the PUT body."""
    sent = {}

    def fake_request(
        url, path, method="POST", body=None, idempotent=False, profile=None
    ):
        if method == "GET":
            return current
        sent["body"] = body
        return {"id": current["id"]}

    monkeypatch.setattr(tool_module, "discover_business", lambda url: {})
    # Tools that resolve the protocol version after discovery get the
    # stubbed version; modules without that import ignore the stub.
    monkeypatch.setattr(
        tool_module,
        "resolve_business_profile",
        lambda url, profile=None: (profile, version),
        raising=False,
    )
    monkeypatch.setattr(tool_module, "ucp_request", fake_request)
    return sent


def test_cart_update_strips_server_generated_fields(monkeypatch):
    current = {
        "id": "cart_1",
        "line_items": [{"item": {"id": "item_001"}, "quantity": 1}],
        "context": {"address_country": "US"},
        "buyer": {"email": "buyer@example.com"},
        "currency": "USD",
        "totals": [{"type": "total", "amount": 26550}],
        "messages": [],
        "actions": [{"type": "continue"}],
        "ucp": {"version": "2026-04-08"},
        "status": "active",
        "continue_url": "http://business.example/checkout?cart=cart_1",
        "expires_at": "2026-12-24T00:00:00Z",
    }
    sent = _stub_update(monkeypatch, ucp_cart_tool, current)
    payload = json.loads(
        ucp_cart_tool.run_tool(
            {
                "mode": "update",
                "business_url": "http://business.example",
                "cart_id": "cart_1",
                "line_items": [{"item_id": "item_002", "quantity": 1}],
            }
        )
    )
    assert payload["ok"] is True, payload
    body = sent["body"]
    # Writable state survives the full-replacement PUT ...
    assert body["context"] == {"address_country": "US"}
    assert body["buyer"] == {"email": "buyer@example.com"}
    assert body["line_items"] == [{"item": {"id": "item_002"}, "quantity": 1}]
    # ... while business-set fields are not resent.
    for field in (
        "totals",
        "messages",
        "actions",
        "ucp",
        "status",
        "continue_url",
        "expires_at",
    ):
        assert field not in body, field


def test_checkout_update_strips_server_generated_fields(monkeypatch):
    current = {
        "id": "chk_1",
        "line_items": [{"id": "line_1", "item": {"id": "item_001"}, "quantity": 1}],
        "buyer": {"email": "buyer@example.com"},
        "context": {"address_country": "US"},
        "signals": {"device": "test"},
        "attribution": {"source": "test"},
        "currency": "USD",
        "discounts": {},
        "fulfillment": {
            "methods": [
                {
                    "id": "method_1",
                    "type": "shipping",
                    "line_item_ids": ["line_1"],
                    "destinations": [{"id": "dest_1", "address_country": "US"}],
                    "selected_destination_id": "dest_1",
                }
            ]
        },
        "status": "incomplete",
        "totals": [{"type": "total", "amount": 26550}],
        "messages": [],
        "actions": [{"type": "continue"}],
        "links": [{"rel": "continue", "href": "http://business.example/pay"}],
        "policies": [],
        "expires_at": "2026-12-24T00:00:00Z",
        "continue_url": "http://business.example/pay/chk_1",
        "ucp": {"version": "2026-04-08"},
        "payment": {"handlers": [{"id": "gpay"}]},
        "order_id": "ord_1",
    }
    sent = _stub_update(monkeypatch, ucp_checkout_tool, current)
    payload = json.loads(
        ucp_checkout_tool.run_tool(
            {
                "mode": "update",
                "business_url": "http://business.example",
                "checkout_id": "chk_1",
                "line_items": [{"item_id": "item_002", "quantity": 1}],
            }
        )
    )
    assert payload["ok"] is True, payload
    body = sent["body"]
    for field in ("buyer", "context", "signals", "attribution", "fulfillment"):
        assert field in body, field
    assert body["line_items"] == [{"item": {"id": "item_002"}, "quantity": 1}]
    # "payment" is absent here only because this session's payment holds
    # nothing but response-only handlers; instruments are preserved by
    # test_checkout_update_preserves_payment_instruments below.
    for field in (
        "id",
        "status",
        "totals",
        "messages",
        "actions",
        "links",
        "policies",
        "expires_at",
        "continue_url",
        "ucp",
        "payment",
        "order",
        "order_id",
    ):
        assert field not in body, field


def test_checkout_update_line_items_preserve_ids_and_reconcile_fulfillment(
    monkeypatch,
):
    # A line_items update must not churn the IDs of retained lines or
    # leave fulfillment pointing at removed lines: the retained line
    # keeps its id (matched by product), the removed line's references
    # are pruned from methods, groups and available_methods alike,
    # and a newly added line carries no id yet (the business assigns
    # one on the PUT, so it cannot be referenced yet).
    current = {
        "id": "chk_1",
        "line_items": [
            {"id": "line_1", "item": {"id": "item_001"}, "quantity": 1},
            {"id": "line_2", "item": {"id": "item_002"}, "quantity": 1},
        ],
        "fulfillment": {
            "methods": [
                {
                    "id": "method_1",
                    "type": "shipping",
                    "line_item_ids": ["line_1", "line_2"],
                    "destinations": [{"id": "dest_1", "address_country": "US"}],
                    "selected_destination_id": "dest_1",
                    "groups": [
                        {
                            "id": "package_1",
                            "line_item_ids": ["line_1", "line_2"],
                            "selected_option_id": "standard",
                        }
                    ],
                },
                {
                    "id": "method_2",
                    "type": "pickup",
                    "line_item_ids": ["line_2"],
                    "destinations": [{"id": "store_1", "name": "Uptown Store"}],
                },
            ],
            "available_methods": [
                {"type": "shipping", "line_item_ids": ["line_1", "line_2"]},
                {"type": "pickup", "line_item_ids": ["line_2"]},
            ],
        },
    }
    sent = _stub_update(monkeypatch, ucp_checkout_tool, current)
    payload = json.loads(
        ucp_checkout_tool.run_tool(
            {
                "mode": "update",
                "business_url": "http://business.example",
                "checkout_id": "chk_1",
                "line_items": [
                    {"item_id": "item_001", "quantity": 3},
                    {"item_id": "item_003", "quantity": 1},
                ],
            }
        )
    )
    assert payload["ok"] is True, payload
    body = sent["body"]
    assert body["line_items"] == [
        {"id": "line_1", "item": {"id": "item_001"}, "quantity": 3},
        {"item": {"id": "item_003"}, "quantity": 1},
    ]
    shipping, pickup = body["fulfillment"]["methods"]
    assert shipping["line_item_ids"] == ["line_1"]
    assert shipping["groups"][0]["line_item_ids"] == ["line_1"]
    assert shipping["destinations"] == [{"id": "dest_1", "address_country": "US"}]
    assert pickup["line_item_ids"] == []
    available = body["fulfillment"]["available_methods"]
    assert available[0]["line_item_ids"] == ["line_1"]
    assert available[1]["line_item_ids"] == []
    # The retrieved session object itself is not mutated.
    assert current["fulfillment"]["methods"][0]["line_item_ids"] == [
        "line_1",
        "line_2",
    ]


def test_checkout_update_quantity_only_keeps_line_ids_against_mock(business_url):
    # Codex reproduction: a quantity-only update through the tool used
    # to mint a new line ID on the mock while fulfillment still
    # referenced the old one. The line ID — and the fulfillment
    # reference to it — must now survive unchanged.
    created = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "create",
            "business_url": business_url,
            "line_items": [{"item_id": "item_001", "quantity": 1}],
            "shipping_address": {
                "street_address": "1 Main St",
                "address_country": "US",
            },
        },
    )
    checkout_id = created["checkout_id"]
    before = created["result"]
    line_ids_before = [li["id"] for li in before["line_items"]]
    assert before["fulfillment"]["methods"][0]["line_item_ids"] == line_ids_before

    _run_ok(
        ucp_checkout_tool,
        {
            "mode": "update",
            "business_url": business_url,
            "checkout_id": checkout_id,
            "line_items": [{"item_id": "item_001", "quantity": 2}],
        },
    )
    checkout = _run_ok(
        ucp_checkout_tool,
        {"mode": "get", "business_url": business_url, "checkout_id": checkout_id},
    )["result"]
    assert [li["id"] for li in checkout["line_items"]] == line_ids_before
    assert checkout["line_items"][0]["quantity"] == 2
    methods = checkout["fulfillment"]["methods"]
    assert methods[0]["line_item_ids"] == line_ids_before
    assert methods[0]["destinations"][0]["street_address"] == "1 Main St"

    # Replacing the product must not leave the old line ID dangling
    # in fulfillment either.
    _run_ok(
        ucp_checkout_tool,
        {
            "mode": "update",
            "business_url": business_url,
            "checkout_id": checkout_id,
            "line_items": [{"item_id": "item_003", "quantity": 1}],
        },
    )
    checkout = _run_ok(
        ucp_checkout_tool,
        {"mode": "get", "business_url": business_url, "checkout_id": checkout_id},
    )["result"]
    new_line_ids = [li["id"] for li in checkout["line_items"]]
    assert new_line_ids != line_ids_before
    methods = checkout["fulfillment"]["methods"]
    assert all(line_id in new_line_ids for line_id in methods[0]["line_item_ids"])


def test_checkout_update_preserves_payment_instruments(monkeypatch):
    instruments = [
        {
            "id": "inst_1",
            "handler_id": "gpay",
            "type": "tokenized_card",
            "selected": True,
        }
    ]
    current = {
        "id": "chk_1",
        "line_items": [{"item": {"id": "item_001"}, "quantity": 1}],
        "buyer": {"email": "buyer@example.com"},
        # A response may carry the offered handlers alongside the
        # buyer's instruments; only the instruments are writable.
        "payment": {"instruments": instruments, "handlers": [{"id": "gpay"}]},
    }
    sent = _stub_update(monkeypatch, ucp_checkout_tool, current)
    payload = json.loads(
        ucp_checkout_tool.run_tool(
            {
                "mode": "update",
                "business_url": "http://business.example",
                "checkout_id": "chk_1",
                "line_items": [{"item_id": "item_002", "quantity": 1}],
            }
        )
    )
    assert payload["ok"] is True, payload
    assert sent["body"]["payment"] == {"instruments": instruments}


def test_checkout_update_shipping_address_updates_method_destination(monkeypatch):
    # A shipping_address update must land in the existing shipping
    # method's destinations (2026-04-08 fulfillment structure), not
    # replace fulfillment with a non-spec {"shipping": ...} object:
    # the method's groups, the other methods and available_methods
    # all survive, and the destination keeps its id.
    groups = [
        {
            "id": "package_1",
            "line_item_ids": ["line_1"],
            "selected_option_id": "standard",
            "options": [
                {
                    "id": "standard",
                    "title": "Standard Shipping",
                    "totals": [{"type": "total", "amount": 500}],
                }
            ],
        }
    ]
    pickup_method = {
        "id": "method_2",
        "type": "pickup",
        "line_item_ids": [],
        "destinations": [{"id": "store_1", "name": "Uptown Store"}],
    }
    available_methods = [
        {"type": "shipping", "line_item_ids": ["line_1"], "fulfillable_on": "now"}
    ]
    current = {
        "id": "chk_1",
        "line_items": [{"id": "line_1", "item": {"id": "item_001"}, "quantity": 1}],
        "fulfillment": {
            "methods": [
                {
                    "id": "method_1",
                    "type": "shipping",
                    "line_item_ids": ["line_1"],
                    "destinations": [
                        {
                            "id": "dest_1",
                            "street_address": "1 Old St",
                            "address_country": "US",
                        }
                    ],
                    "selected_destination_id": "dest_1",
                    "groups": groups,
                },
                pickup_method,
            ],
            "available_methods": available_methods,
        },
    }
    sent = _stub_update(monkeypatch, ucp_checkout_tool, current)
    payload = json.loads(
        ucp_checkout_tool.run_tool(
            {
                "mode": "update",
                "business_url": "http://business.example",
                "checkout_id": "chk_1",
                "shipping_address": {
                    "street_address": "2 New St",
                    "address_country": "US",
                },
            }
        )
    )
    assert payload["ok"] is True, payload
    fulfillment = sent["body"]["fulfillment"]
    assert "shipping" not in fulfillment
    assert fulfillment["available_methods"] == available_methods
    shipping_method, other_method = fulfillment["methods"]
    assert other_method == pickup_method
    assert shipping_method["groups"] == groups
    assert shipping_method["destinations"] == [
        {"id": "dest_1", "street_address": "2 New St", "address_country": "US"}
    ]
    assert shipping_method["selected_destination_id"] == "dest_1"


def _fulfillment_with_options():
    """Fulfillment state whose shipping group offers two options."""
    return {
        "methods": [
            {
                "id": "method_1",
                "type": "shipping",
                "line_item_ids": ["line_1"],
                "destinations": [
                    {
                        "id": "dest_1",
                        "street_address": "1 Main St",
                        "address_country": "US",
                    }
                ],
                "selected_destination_id": "dest_1",
                "groups": [
                    {
                        "id": "package_1",
                        "line_item_ids": ["line_1"],
                        "selected_option_id": "standard",
                        "options": [
                            {"id": "standard", "title": "Standard Shipping"},
                            {"id": "express", "title": "Express Shipping"},
                        ],
                    }
                ],
            },
            {
                "id": "method_2",
                "type": "pickup",
                "line_item_ids": [],
                "destinations": [{"id": "store_1", "name": "Uptown Store"}],
            },
        ],
        "available_methods": [
            {
                "type": "shipping",
                "line_item_ids": ["line_1"],
                "groups": [
                    {
                        "id": "package_1",
                        "line_item_ids": ["line_1"],
                        "options": [
                            {"id": "standard", "title": "Standard Shipping"},
                            {"id": "express", "title": "Express Shipping"},
                        ],
                    }
                ],
            }
        ],
    }


def test_checkout_update_selects_fulfillment_option(monkeypatch):
    # Selecting an option records it as the selected_option_id of the
    # group offering it — in methods[] and in the available_methods[]
    # mirror — while destinations, line references, the other method
    # and the buyer all survive the full-replacement PUT.
    current = {
        "id": "chk_1",
        "line_items": [{"id": "line_1", "item": {"id": "item_001"}, "quantity": 1}],
        "buyer": {"email": "buyer@example.com"},
        "fulfillment": _fulfillment_with_options(),
    }
    sent = _stub_update(monkeypatch, ucp_checkout_tool, current)
    payload = json.loads(
        ucp_checkout_tool.run_tool(
            {
                "mode": "update",
                "business_url": "http://business.example",
                "checkout_id": "chk_1",
                "selected_option_id": "express",
            }
        )
    )
    assert payload["ok"] is True, payload
    body = sent["body"]
    assert body["buyer"] == {"email": "buyer@example.com"}
    assert body["line_items"] == current["line_items"]
    shipping, pickup = body["fulfillment"]["methods"]
    assert shipping["groups"][0]["selected_option_id"] == "express"
    assert shipping["destinations"] == [
        {"id": "dest_1", "street_address": "1 Main St", "address_country": "US"}
    ]
    assert shipping["selected_destination_id"] == "dest_1"
    assert shipping["line_item_ids"] == ["line_1"]
    assert pickup == current["fulfillment"]["methods"][1]
    available_group = body["fulfillment"]["available_methods"][0]["groups"][0]
    assert available_group["selected_option_id"] == "express"
    # The retrieved session object itself is not mutated.
    assert (
        current["fulfillment"]["methods"][0]["groups"][0]["selected_option_id"]
        == "standard"
    )
    assert (
        "selected_option_id"
        not in current["fulfillment"]["available_methods"][0]["groups"][0]
    )


def test_checkout_update_unknown_fulfillment_option_sends_no_put(monkeypatch):
    # An option the checkout does not offer fails with a clear error
    # naming the requested and available options, and no PUT body is
    # built or sent.
    current = {
        "id": "chk_1",
        "line_items": [{"id": "line_1", "item": {"id": "item_001"}, "quantity": 1}],
        "fulfillment": _fulfillment_with_options(),
    }
    sent = _stub_update(monkeypatch, ucp_checkout_tool, current)
    payload = json.loads(
        ucp_checkout_tool.run_tool(
            {
                "mode": "update",
                "business_url": "http://business.example",
                "checkout_id": "chk_1",
                "selected_option_id": "overnight",
            }
        )
    )
    assert payload["ok"] is False
    message = payload["d"]["error"]["message"]
    assert "overnight" in message
    assert "standard" in message and "express" in message
    assert "body" not in sent


def test_checkout_update_selects_fulfillment_option_against_mock(business_url):
    # End-to-end against the mock: the business returns fulfillment
    # groups with options, the tool selects one through the new
    # argument, and the checkout still completes afterwards.
    fulfillment = _fulfillment_with_options()
    created = _raw(
        business_url,
        "POST",
        "/checkout-sessions",
        {
            "line_items": [{"item": {"id": "item_001"}, "quantity": 1}],
            "fulfillment": fulfillment,
        },
    )
    checkout_id = created["id"]

    _run_ok(
        ucp_checkout_tool,
        {
            "mode": "update",
            "business_url": business_url,
            "checkout_id": checkout_id,
            "selected_option_id": "express",
        },
    )
    checkout = _run_ok(
        ucp_checkout_tool,
        {"mode": "get", "business_url": business_url, "checkout_id": checkout_id},
    )["result"]
    shipping = checkout["fulfillment"]["methods"][0]
    assert shipping["groups"][0]["selected_option_id"] == "express"
    assert shipping["destinations"][0]["street_address"] == "1 Main St"
    assert shipping["selected_destination_id"] == "dest_1"

    data = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "complete",
            "business_url": business_url,
            "checkout_id": checkout_id,
            "payment_handler_id": "gpay",
            "payment_token": "success_token",
        },
    )
    assert data["status"] == "completed"


def test_checkout_update_shipping_address_against_mock(business_url):
    created = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "create",
            "business_url": business_url,
            "line_items": [{"item_id": "item_001", "quantity": 1}],
            "shipping_address": {
                "street_address": "1 Main St",
                "address_country": "US",
            },
        },
    )
    checkout_id = created["checkout_id"]

    _run_ok(
        ucp_checkout_tool,
        {
            "mode": "update",
            "business_url": business_url,
            "checkout_id": checkout_id,
            "shipping_address": {
                "street_address": "9 Other Ave",
                "address_country": "US",
            },
        },
    )
    checkout = _run_ok(
        ucp_checkout_tool,
        {"mode": "get", "business_url": business_url, "checkout_id": checkout_id},
    )["result"]
    methods = checkout["fulfillment"]["methods"]
    assert methods[0]["type"] == "shipping"
    assert methods[0]["destinations"][0]["street_address"] == "9 Other Ave"
    assert methods[0]["selected_destination_id"] == methods[0]["destinations"][0]["id"]


def test_line_item_ids_come_from_line_id_not_item_id():
    # Fulfillment line_item_ids reference line_items[].id (assigned by
    # the business), never the product identifier in item.id / item_id.
    entries = [
        {"id": "line_42", "item": {"id": "sku_7"}, "quantity": 1},
        {"item": {"id": "sku_8"}, "quantity": 1},
        {"item_id": "sku_9", "quantity": 1},
    ]
    assert ucp_checkout_tool._line_item_ids(entries) == ["line_42"]
    assert ucp_checkout_tool._line_item_ids(None) == []


def test_checkout_create_shipping_address_uses_checkout_line_ids(business_url):
    # Line IDs are assigned by the business at creation, so a create
    # carrying a shipping address must apply the destination in a
    # follow-up update whose shipping method references the created
    # checkout's line_items[].id — not the product IDs.
    created = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "create",
            "business_url": business_url,
            "line_items": [{"item_id": "item_001", "quantity": 1}],
            "shipping_address": {
                "street_address": "1 Main St",
                "address_country": "US",
            },
        },
    )
    checkout = created["result"]
    line_ids = [li["id"] for li in checkout["line_items"]]
    assert line_ids and all(
        line_id != li["item"]["id"]
        for line_id, li in zip(line_ids, checkout["line_items"])
    )
    methods = checkout["fulfillment"]["methods"]
    assert methods[0]["type"] == "shipping"
    assert methods[0]["line_item_ids"] == line_ids
    assert methods[0]["destinations"][0]["street_address"] == "1 Main St"
    assert methods[0]["selected_destination_id"] == methods[0]["destinations"][0]["id"]


def test_checkout_create_from_cart_shipping_address_uses_line_ids(business_url):
    # A cart-based create passes no line_items argument; the shipping
    # method must still reference the created checkout's line IDs
    # (taken from the created session), not an empty list.
    cart = _raw(
        business_url,
        "POST",
        "/carts",
        {"line_items": [{"item": {"id": "item_001"}, "quantity": 1}]},
    )
    created = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "create",
            "business_url": business_url,
            "cart_id": cart["id"],
            "shipping_address": {
                "street_address": "1 Main St",
                "address_country": "US",
            },
        },
    )
    checkout = created["result"]
    line_ids = [li["id"] for li in checkout["line_items"]]
    assert line_ids
    methods = checkout["fulfillment"]["methods"]
    assert methods[0]["line_item_ids"] == line_ids


def test_checkout_create_from_cart_keeps_the_buyer(business_url):
    # The buyer and changed items must not be sent next to cart_id (the mock
    # answers 422); they follow in an update.
    cart = _raw(
        business_url,
        "POST",
        "/carts",
        {"line_items": [{"item": {"id": "item_001"}, "quantity": 1}]},
    )
    checkout = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "create",
            "business_url": business_url,
            "cart_id": cart["id"],
            "line_items": [{"item_id": "item_001", "quantity": 3}],
            "buyer": {"email": "buyer@example.com"},
        },
    )["result"]
    assert checkout["buyer"] == {"email": "buyer@example.com"}
    (line,) = checkout["line_items"]
    assert (line["id"], line["quantity"]) == (cart["line_items"][0]["id"], 3)


def test_a_page_to_continue_on_is_still_handed_over():
    error = ucp_shared.UCPBuyerInputError(
        "[requires_buyer_input] 3ds: confirm the payment",
        body={"continue_url": "https://shop.example/c/1"},
    )
    out = json.loads(ucp_checkout_tool._build_escalation_response("chk_1", error))
    assert out["ok"] and out["continue_url"] == "https://shop.example/c/1"
    assert "confirm the payment" in out["reason"]


def test_mock_checkout_put_is_full_replacement(business_url):
    created = _raw(
        business_url,
        "POST",
        "/checkout-sessions",
        {
            "line_items": [{"item": {"id": "item_001"}, "quantity": 1}],
            "buyer": {"email": "buyer@example.com"},
            "fulfillment": {
                "methods": [
                    {
                        "id": "method_1",
                        "type": "shipping",
                        "line_item_ids": ["line_1"],
                        "destinations": [
                            {
                                "id": "dest_1",
                                "street_address": "1 Main St",
                                "address_country": "US",
                            }
                        ],
                        "selected_destination_id": "dest_1",
                    }
                ]
            },
        },
    )
    checkout_id = created["id"]
    _raw(
        business_url,
        "PUT",
        "/checkout-sessions/{id}".format(id=checkout_id),
        {"line_items": [{"item": {"id": "item_002"}, "quantity": 1}]},
    )
    checkout = _raw(
        business_url, "GET", "/checkout-sessions/{id}".format(id=checkout_id)
    )
    assert checkout["buyer"] is None
    assert "fulfillment" not in checkout
    assert [li["item"]["id"] for li in checkout["line_items"]] == ["item_002"]


def test_checkout_update_preserves_payment_instruments_against_mock(business_url):
    instruments = [
        {
            "id": "inst_1",
            "handler_id": "gpay",
            "type": "tokenized_card",
            "selected": True,
        }
    ]
    created = _raw(
        business_url,
        "POST",
        "/checkout-sessions",
        {
            "line_items": [{"item": {"id": "item_001"}, "quantity": 1}],
            "payment": {"instruments": instruments},
        },
    )
    checkout_id = created["id"]
    assert created["payment"] == {"instruments": instruments}

    # A line-items-only update through the tool must not clear the
    # selected instrument: the mock's PUT is a full replacement, so
    # this only passes if the tool resends payment.instruments.
    _run_ok(
        ucp_checkout_tool,
        {
            "mode": "update",
            "business_url": business_url,
            "checkout_id": checkout_id,
            "line_items": [{"item_id": "item_002", "quantity": 1}],
        },
    )
    checkout = _raw(
        business_url, "GET", "/checkout-sessions/{id}".format(id=checkout_id)
    )
    assert checkout["payment"] == {"instruments": instruments}

    # A raw PUT that omits payment clears the instruments on the mock,
    # so the preservation above cannot pass vacuously.
    _raw(
        business_url,
        "PUT",
        "/checkout-sessions/{id}".format(id=checkout_id),
        {"line_items": [{"item": {"id": "item_002"}, "quantity": 1}]},
    )
    checkout = _raw(
        business_url, "GET", "/checkout-sessions/{id}".format(id=checkout_id)
    )
    assert checkout["payment"] == {"instruments": []}


def test_agent_profile_url_must_be_configured(monkeypatch):
    # Businesses MUST fetch and validate the advertised platform
    # profile, so an unconfigured client must fail with a clear
    # configuration error instead of advertising a placeholder URL
    # that no business can resolve.
    monkeypatch.delenv("UCP_AGENT_PROFILE_URL", raising=False)
    with pytest.raises(ucp_shared.UCPUnrecoverableError) as excinfo:
        ucp_shared.ucp_agent_header()
    assert "UCP_AGENT_PROFILE_URL" in str(excinfo.value)

    monkeypatch.setenv(
        "UCP_AGENT_PROFILE_URL", "https://platform.example/.well-known/ucp"
    )
    assert (
        ucp_shared.ucp_agent_header()
        == 'profile="https://platform.example/.well-known/ucp"'
    )


def _load_mcp_server():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "mcps" / "ucp_mcp_server_main.py"
    spec = importlib.util.spec_from_file_location("ucp_mcp_server_main", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_mcp_catalog_dispatch_uses_spec_endpoints(monkeypatch):
    # The MCP server must call the same 2026-04-08 endpoints and body
    # shapes as the native catalog tool: catalog/search and
    # catalog/lookup with an "ids" body (not search / lookup-catalog
    # with "item_ids"), and orders are fetched by ID (no list-orders).
    mcp = _load_mcp_server()
    calls = []

    def fake_request(
        url, path, method="POST", body=None, idempotent=False, profile=None
    ):
        calls.append(
            {
                "path": path,
                "method": method,
                "body": body,
                "idempotent": idempotent,
            }
        )
        return {"ok": True}

    monkeypatch.setattr(mcp, "ucp_request", fake_request)

    def call(tool_name, arguments):
        request = {
            "method": "tools/call",
            "id": 1,
            "params": {"name": tool_name, "arguments": arguments},
        }
        response = asyncio.run(
            mcp.handle_mcp_request(request, "http://business.example", {})
        )
        assert "result" in response, response

    call("ucp_catalog_search", {"query": "coffee", "currency": "USD"})
    call("ucp_catalog_lookup", {"item_ids": ["item_001"]})
    call("ucp_order_get", {"order_id": "ord_1"})
    call(
        "ucp_cart_create",
        {"line_items": [{"item_id": "item_001", "quantity": 1}], "currency": "USD"},
    )
    call("ucp_checkout_create", {"cart_id": "cart_1", "currency": "USD"})

    assert calls[0] == {
        "path": "catalog/search",
        "method": "POST",
        "body": {"query": "coffee", "currency": "USD"},
        "idempotent": False,
    }
    assert calls[1] == {
        "path": "catalog/lookup",
        "method": "POST",
        "body": {"ids": ["item_001"]},
        "idempotent": False,
    }
    assert calls[2] == {
        "path": "orders/ord_1",
        "method": "GET",
        "body": None,
        "idempotent": False,
    }
    # Creates must send an Idempotency-Key like the native tools do;
    # servers enforcing the spec reject them with 422 otherwise.
    assert calls[3]["path"] == "carts"
    assert calls[3]["method"] == "POST"
    assert calls[3]["idempotent"] is True
    assert calls[4] == {
        "path": "checkout-sessions",
        "method": "POST",
        "body": {"cart_id": "cart_1", "currency": "USD"},
        "idempotent": True,
    }


def _stub_complete(monkeypatch):
    """Stub discovery + transport for checkout; record every request."""
    calls = []

    def fake_request(
        url, path, method="POST", body=None, idempotent=False, profile=None
    ):
        calls.append(
            {"path": path, "method": method, "body": body, "idempotent": idempotent}
        )
        return {"id": "chk_1", "status": "completed", "order": {"id": "ord_1"}}

    monkeypatch.setattr(ucp_checkout_tool, "discover_business", lambda url: {})
    monkeypatch.setattr(ucp_checkout_tool, "ucp_request", fake_request)
    return calls


def test_checkout_complete_sends_spec_payment_body(monkeypatch):
    calls = _stub_complete(monkeypatch)
    data = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "complete",
            "business_url": "http://business.example",
            "checkout_id": "chk_1",
            "payment_handler_id": "mock_payment_handler",
            "payment_token": "success_token",
        },
    )
    assert data["status"] == "completed"
    assert len(calls) == 1
    call = calls[0]
    assert call["path"] == "checkout-sessions/chk_1/complete"
    assert call["method"] == "POST"
    assert call["idempotent"] is True
    body = call["body"]
    # The proprietary ap2_token field is gone; the body is exactly the
    # spec's payment object with one selected instrument.
    assert set(body.keys()) == {"payment"}
    instruments = body["payment"]["instruments"]
    assert len(instruments) == 1
    instrument = instruments[0]
    assert instrument["id"].startswith("instr_")
    assert instrument["handler_id"] == "mock_payment_handler"
    assert instrument["type"] == "card"
    assert instrument["credential"] == {"type": "token", "token": "success_token"}


def test_checkout_complete_token_from_env_and_argument_precedence(monkeypatch):
    monkeypatch.setenv("UCP_PAYMENT_CREDENTIAL_TOKEN", "env_token")
    calls = _stub_complete(monkeypatch)
    # No payment_token argument: the env var supplies the credential.
    _run_ok(
        ucp_checkout_tool,
        {
            "mode": "complete",
            "business_url": "http://business.example",
            "checkout_id": "chk_1",
            "payment_handler_id": "mock_payment_handler",
        },
    )
    instrument = calls[0]["body"]["payment"]["instruments"][0]
    assert instrument["credential"]["token"] == "env_token"

    # An explicit (non-secret) argument token wins over the env var.
    _run_ok(
        ucp_checkout_tool,
        {
            "mode": "complete",
            "business_url": "http://business.example",
            "checkout_id": "chk_1",
            "payment_handler_id": "mock_payment_handler",
            "payment_token": "success_token",
        },
    )
    instrument = calls[1]["body"]["payment"]["instruments"][0]
    assert instrument["credential"]["token"] == "success_token"


def test_checkout_complete_missing_handler_or_token_fails_closed(monkeypatch):
    monkeypatch.delenv("UCP_PAYMENT_CREDENTIAL_TOKEN", raising=False)
    calls = _stub_complete(monkeypatch)

    # No handler selected: configuration error, zero requests sent.
    payload = json.loads(
        ucp_checkout_tool.run_tool(
            {
                "mode": "complete",
                "business_url": "http://business.example",
                "checkout_id": "chk_1",
                "payment_token": "success_token",
            }
        )
    )
    assert payload["ok"] is False
    assert "payment_handler_id" in payload["d"]["error"]["message"]
    assert calls == []

    # Handler selected but no token anywhere: also fails closed and
    # names the env var the operator must configure.
    payload = json.loads(
        ucp_checkout_tool.run_tool(
            {
                "mode": "complete",
                "business_url": "http://business.example",
                "checkout_id": "chk_1",
                "payment_handler_id": "mock_payment_handler",
            }
        )
    )
    assert payload["ok"] is False
    assert "UCP_PAYMENT_CREDENTIAL_TOKEN" in payload["d"]["error"]["message"]
    assert calls == []


def _raw_status(base: str, method: str, path: str, body: dict | None = None) -> int:
    headers = dict(_HEADERS)
    headers["Request-Id"] = str(uuid.uuid4())
    headers["Idempotency-Key"] = str(uuid.uuid4())
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def test_checkout_complete_against_mock(business_url):
    created = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "create",
            "business_url": business_url,
            "line_items": [{"item_id": "item_001", "quantity": 1}],
        },
    )
    checkout_id = created["checkout_id"]

    # The mock rejects a complete with no payment, and one whose
    # instrument is malformed, with 422 — the tool can no longer send
    # either, so these go through raw HTTP.
    assert (
        _raw_status(
            business_url,
            "POST",
            "/checkout-sessions/{id}/complete".format(id=checkout_id),
            {},
        )
        == 422
    )
    assert (
        _raw_status(
            business_url,
            "POST",
            "/checkout-sessions/{id}/complete".format(id=checkout_id),
            {"payment": {"instruments": [{"handler_id": "gpay"}]}},
        )
        == 422
    )

    # A declined token surfaces as an error, not a completed order.
    payload = json.loads(
        ucp_checkout_tool.run_tool(
            {
                "mode": "complete",
                "business_url": business_url,
                "checkout_id": checkout_id,
                "payment_handler_id": "gpay",
                "payment_token": "fail_token",
            }
        )
    )
    # Not "open the page in your browser": there is no page.
    assert payload["ok"] is False
    assert payload["d"]["error"]["code"] == "buyer_input_required"
    assert "insufficient funds" in payload["msg"]

    # success_token completes the checkout and produces an order that
    # the order endpoint can fetch.
    data = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "complete",
            "business_url": business_url,
            "checkout_id": checkout_id,
            "payment_handler_id": "gpay",
            "payment_token": "success_token",
        },
    )
    assert data["status"] == "completed"
    order = data["result"]["order"]
    assert order["id"]
    fetched = _raw(business_url, "GET", "/orders/{id}".format(id=order["id"]))
    assert fetched["id"] == order["id"]
    assert fetched["checkout_id"] == checkout_id


def test_mcp_checkout_complete_dispatch(monkeypatch):
    # The MCP checkout-complete dispatch must send the same spec body
    # as the native tool (shared instrument builder), with an
    # Idempotency-Key, and fail closed with zero requests when the
    # handler or credential token is missing.
    monkeypatch.delenv("UCP_PAYMENT_CREDENTIAL_TOKEN", raising=False)
    mcp = _load_mcp_server()
    calls = []

    def fake_request(
        url, path, method="POST", body=None, idempotent=False, profile=None
    ):
        calls.append(
            {"path": path, "method": method, "body": body, "idempotent": idempotent}
        )
        return {"id": "chk_1", "status": "completed"}

    monkeypatch.setattr(mcp, "ucp_request", fake_request)

    def call(arguments):
        request = {
            "method": "tools/call",
            "id": 1,
            "params": {"name": "ucp_checkout_complete", "arguments": arguments},
        }
        return asyncio.run(
            mcp.handle_mcp_request(request, "http://business.example", {})
        )

    response = call(
        {
            "checkout_id": "chk_1",
            "payment_handler_id": "mock_payment_handler",
            "payment_token": "success_token",
        }
    )
    assert "result" in response, response
    assert len(calls) == 1
    assert calls[0]["path"] == "checkout-sessions/chk_1/complete"
    assert calls[0]["method"] == "POST"
    assert calls[0]["idempotent"] is True
    instrument = calls[0]["body"]["payment"]["instruments"][0]
    assert instrument["handler_id"] == "mock_payment_handler"
    assert instrument["credential"] == {"type": "token", "token": "success_token"}

    # Missing token (no argument, no env var): JSON-RPC error, and the
    # business is never called.
    response = call({"checkout_id": "chk_1", "payment_handler_id": "h"})
    assert "error" in response, response
    assert "UCP_PAYMENT_CREDENTIAL_TOKEN" in response["error"]["message"]
    assert len(calls) == 1

    # The complete tool is listed when the business advertises the
    # checkout capability.
    profile = {"ucp": {"capabilities": {"dev.ucp.shopping.checkout": []}}}
    tools = mcp._build_mcp_tools(profile)
    names = [tool["name"] for tool in tools]
    assert "ucp_checkout_create" in names
    assert "ucp_checkout_complete" in names


def test_mcp_creates_succeed_against_mock_business(business_url):
    # Transport-level: the mock requires an Idempotency-Key header on
    # cart/checkout creation (422 without one), so MCP creates only
    # succeed if the dispatch passes idempotent=True through to
    # ucp_request, as the native create tools do.
    mcp = _load_mcp_server()
    profile = ucp_shared.discover_business(business_url)

    def call(tool_name, arguments):
        request = {
            "method": "tools/call",
            "id": 1,
            "params": {"name": tool_name, "arguments": arguments},
        }
        response = asyncio.run(mcp.handle_mcp_request(request, business_url, profile))
        assert "result" in response, response
        return json.loads(response["result"]["content"][0]["text"])

    cart = call(
        "ucp_cart_create",
        {"line_items": [{"item_id": "item_001", "quantity": 1}]},
    )
    assert cart["id"]
    checkout = call("ucp_checkout_create", {"cart_id": cart["id"]})
    assert checkout["id"]
    # The MCP complete dispatch sends the spec payment body through
    # the same transport, so the mock's payment validation accepts it
    # and the credential token decides the outcome.
    completed = call(
        "ucp_checkout_complete",
        {
            "checkout_id": checkout["id"],
            "payment_handler_id": "gpay",
            "payment_token": "success_token",
        },
    )
    assert completed["status"] == "completed"
    assert completed["order"]["checkout_id"] == checkout["id"]


def test_ap2_execute_handoff_does_not_point_at_checkout_complete(monkeypatch):
    # The AP2 signed token used to be passed as ap2_token to
    # ucp_checkout complete; that argument is gone, so neither the
    # tool description nor the execute usage_tip may send callers
    # down that path.
    description = ucp_ap2_tool.TOOL_SPEC["function"]["description"]
    assert "NOT accept" in description or "not accept" in description.lower()

    mandate = {
        "id": "mnt_1",
        "status": "active",
        "signed_jwt": "mandate-jwt",
        "expires_at": int(time.time()) + 3600,
    }
    monkeypatch.setattr(ucp_ap2_tool, "_load_mandates", lambda: {"mnt_1": mandate})
    monkeypatch.setattr(
        ucp_ap2_tool,
        "ap2_execute_token",
        lambda **kwargs: {
            "token_id": "tok_1",
            "signed_token": "signed-token",
            "status": "ok",
            "expires_at": int(time.time()) + 3600,
        },
    )
    data = _run_ok(
        ucp_ap2_tool,
        {
            "mode": "execute",
            "mandate_id": "mnt_1",
            "checkout_id": "chk_1",
            "amount": 100,
        },
    )
    tip = data["usage_tip"]
    assert "Pass the signed_token as ap2_token" not in tip
    assert "NOT accepted by ucp_checkout" in tip
    assert "payment_handler_id" in tip


def _make_ap2_mandate_jwt():
    mandate = ucp_shared.ap2_create_payment_mandate(
        merchant_name="Shop A",
        merchant_url="https://shop-a.example",
        max_amount=10000,
        currency="USD",
    )
    return mandate["signed_jwt"]


def test_ap2_execute_token_rejects_amount_over_mandate_limit():
    result = ucp_shared.ap2_execute_token(
        _make_ap2_mandate_jwt(),
        "chk_1",
        1000000,
        "USD",
        merchant_url="https://shop-a.example",
    )
    assert result["status"] == "error"
    assert result["code"] == "amount_exceeds_mandate"


def test_ap2_execute_token_rejects_currency_mismatch():
    result = ucp_shared.ap2_execute_token(
        _make_ap2_mandate_jwt(),
        "chk_1",
        5000,
        "JPY",
        merchant_url="https://shop-a.example",
    )
    assert result["status"] == "error"
    assert result["code"] == "mandate_currency_mismatch"


def test_ap2_execute_token_rejects_merchant_not_allowed():
    result = ucp_shared.ap2_execute_token(
        _make_ap2_mandate_jwt(),
        "chk_1",
        5000,
        "USD",
        merchant_url="https://other.example",
    )
    assert result["status"] == "error"
    assert result["code"] == "merchant_not_allowed"


def test_ap2_execute_token_rejects_empty_merchant_allowlist():
    mandate = ucp_shared.ap2_create_payment_mandate(
        merchant_name="Shop A",
        merchant_url="https://shop-a.example",
        max_amount=10000,
        currency="USD",
        constraints=[{"type": "payment.allowed_merchants", "allowed": []}],
    )
    result = ucp_shared.ap2_execute_token(
        mandate["signed_jwt"],
        "chk_1",
        5000,
        "USD",
        merchant_url="https://shop-a.example",
    )
    assert result["status"] == "error"
    assert result["code"] == "merchant_not_allowed"


def test_ap2_execute_token_within_mandate_constraints():
    result = ucp_shared.ap2_execute_token(
        _make_ap2_mandate_jwt(),
        "chk_1",
        10000,
        "USD",
        merchant_url="https://shop-a.example",
    )
    assert result["status"] == "active"
    assert result["signed_token"]


def test_cart_update_body_id_depends_on_negotiated_version(monkeypatch):
    # The cart id in an update body is required by the 2026-04-08
    # CartUpdateRequest and marked omit by 2026-08-25, so the tool
    # sends it only at April. The response-only policies / links a
    # cart GET returns are never resent at either version.
    current = {
        "id": "cart_1",
        "line_items": [{"item": {"id": "item_001"}, "quantity": 1}],
        "currency": "USD",
        "totals": [{"type": "total", "amount": 26550}],
        "policies": [{"type": "return_window_days", "value": 30}],
        "links": [{"type": "terms_of_service", "href": "https://mock.example/terms"}],
    }
    args = {
        "mode": "update",
        "business_url": "http://business.example",
        "cart_id": "cart_1",
        "line_items": [{"item_id": "item_002", "quantity": 1}],
    }

    sent = _stub_update(monkeypatch, ucp_cart_tool, current, version="2026-04-08")
    payload = json.loads(ucp_cart_tool.run_tool(args))
    assert payload["ok"] is True, payload
    assert sent["body"]["id"] == "cart_1"
    assert "policies" not in sent["body"]
    assert "links" not in sent["body"]

    sent = _stub_update(monkeypatch, ucp_cart_tool, current, version="2026-08-25")
    payload = json.loads(ucp_cart_tool.run_tool(args))
    assert payload["ok"] is True, payload
    assert "id" not in sent["body"]
    assert "policies" not in sent["body"]
    assert "links" not in sent["body"]
    assert sent["body"]["line_items"] == [{"item": {"id": "item_002"}, "quantity": 1}]


def test_aug_mock_rejects_cart_update_with_id_or_response_fields(aug_business_url):
    # The Aug mock enforces the 2026-08-25 request shape, so the Aug
    # flow test below cannot pass with an April-shaped update body.
    created = _raw(
        aug_business_url,
        "POST",
        "/carts",
        {"line_items": [{"item": {"id": "item_001"}, "quantity": 1}]},
    )
    cart_id = created["id"]
    line_items = [{"item": {"id": "item_002"}, "quantity": 1}]
    assert (
        _raw_status(
            aug_business_url,
            "PUT",
            "/carts/{id}".format(id=cart_id),
            {"id": cart_id, "line_items": line_items},
        )
        == 422
    )
    assert (
        _raw_status(
            aug_business_url,
            "PUT",
            "/carts/{id}".format(id=cart_id),
            {"line_items": line_items, "policies": []},
        )
        == 422
    )
    assert (
        _raw_status(
            aug_business_url,
            "PUT",
            "/carts/{id}".format(id=cart_id),
            {"line_items": line_items},
        )
        == 200
    )


def test_aug_full_flow(aug_business_url):
    # Discovery negotiates 2026-08-25 against the Aug mock.
    discovered = _run_ok(ucp_discover_tool, {"business_url": aug_business_url})
    assert discovered["ucp_version"] == "2026-08-25"
    assert discovered["rest_endpoint"] == aug_business_url
    assert "dev.ucp.shopping.checkout" in discovered["negotiated_capabilities"]

    data = _run_ok(
        ucp_catalog_tool,
        {"mode": "search", "business_url": aug_business_url, "query": "coffee"},
    )
    assert "item_010" in [r["id"] for r in data["results"]["results"]]

    # Cart: created raw with context/buyer, then updated through the
    # tool. The Aug update only succeeds if the tool omits the cart
    # id and does not resend the policies / links the GET returns
    # (the mock rejects both with 422), and the writable fields the
    # update does not mention survive the full replacement.
    created = _raw(
        aug_business_url,
        "POST",
        "/carts",
        {
            "line_items": [{"item": {"id": "item_001"}, "quantity": 1}],
            "currency": "USD",
            "context": {"address_country": "US"},
            "buyer": {"email": "buyer@example.com", "first_name": "Test"},
        },
    )
    cart_id = created["id"]
    _run_ok(
        ucp_cart_tool,
        {
            "mode": "update",
            "business_url": aug_business_url,
            "cart_id": cart_id,
            "line_items": [{"item_id": "item_002", "quantity": 2}],
        },
    )
    cart = _run_ok(
        ucp_cart_tool,
        {"mode": "get", "business_url": aug_business_url, "cart_id": cart_id},
    )["result"]
    assert cart["context"] == {"address_country": "US"}
    assert cart["buyer"]["email"] == "buyer@example.com"
    assert [li["item"]["id"] for li in cart["line_items"]] == ["item_002"]
    # The Aug cart representation carries the response-only fields.
    assert cart["policies"] and cart["links"]

    # Checkout: create, complete with the mock handler, fetch order.
    checkout = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "create",
            "business_url": aug_business_url,
            "line_items": [{"item_id": "item_001", "quantity": 1}],
        },
    )
    checkout_id = checkout["checkout_id"]
    completed = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "complete",
            "business_url": aug_business_url,
            "checkout_id": checkout_id,
            "payment_handler_id": "gpay",
            "payment_token": "success_token",
        },
    )
    assert completed["status"] == "completed"
    order_id = completed["result"]["order"]["id"]
    order = _run_ok(
        ucp_order_tool,
        {"business_url": aug_business_url, "order_id": order_id},
    )
    assert order["result"]["id"] == order_id
    assert order["result"]["checkout_id"] == checkout_id


def test_requests_use_version_selected_leaf_endpoint(dual_business_url, business_url):
    # The fallback business's root advertises an unsupported version;
    # negotiation selects the April leaf, whose endpoint is the April
    # mock. The root's own app has no commerce routes, so these calls
    # only succeed if requests go to the leaf endpoint.
    discovered = _run_ok(ucp_discover_tool, {"business_url": dual_business_url})
    assert discovered["ucp_version"] == "2026-04-08"
    assert discovered["rest_endpoint"] == business_url

    data = _run_ok(
        ucp_catalog_tool,
        {"mode": "search", "business_url": dual_business_url, "query": "coffee"},
    )
    assert "item_010" in [r["id"] for r in data["results"]["results"]]

    created = _run_ok(
        ucp_cart_tool,
        {
            "mode": "create",
            "business_url": dual_business_url,
            "line_items": [{"item_id": "item_001", "quantity": 1}],
        },
    )
    cart = _run_ok(
        ucp_cart_tool,
        {
            "mode": "get",
            "business_url": dual_business_url,
            "cart_id": created["cart_id"],
        },
    )["result"]
    assert cart["id"] == created["cart_id"]
    assert [li["item"]["id"] for li in cart["line_items"]] == ["item_001"]


def test_mcp_operation_mapping():
    # Pure mapping checks for the MCP binding: REST operations map
    # to the spec's tool names, payloads are wrapped in the
    # capability container, and resource ids move to a top-level
    # argument (never repeated inside the wrapped object).
    from uagent.tools import ucp_mcp

    assert ucp_mcp.map_mcp_operation("POST", "catalog/search", {"query": "x"}) == (
        "search_catalog",
        {"catalog": {"query": "x"}},
    )
    assert ucp_mcp.map_mcp_operation("POST", "catalog/lookup", {"ids": ["a"]}) == (
        "lookup_catalog",
        {"catalog": {"ids": ["a"]}},
    )
    assert ucp_mcp.map_mcp_operation("POST", "carts", {"line_items": []}) == (
        "create_cart",
        {"cart": {"line_items": []}},
    )
    assert ucp_mcp.map_mcp_operation("GET", "carts/cart_1") == (
        "get_cart",
        {"id": "cart_1"},
    )
    assert ucp_mcp.map_mcp_operation(
        "PUT", "carts/cart_1", {"id": "cart_1", "line_items": []}
    ) == ("update_cart", {"id": "cart_1", "cart": {"line_items": []}})
    assert ucp_mcp.map_mcp_operation("POST", "checkout-sessions", {"cart_id": "c"}) == (
        "create_checkout",
        {"checkout": {"cart_id": "c"}},
    )
    assert ucp_mcp.map_mcp_operation("GET", "checkout-sessions/chk_1") == (
        "get_checkout",
        {"id": "chk_1"},
    )
    assert ucp_mcp.map_mcp_operation(
        "PUT", "checkout-sessions/chk_1", {"id": "chk_1", "line_items": []}
    ) == ("update_checkout", {"id": "chk_1", "checkout": {"line_items": []}})
    assert ucp_mcp.map_mcp_operation(
        "POST",
        "checkout-sessions/chk_1/complete",
        {"payment": {"instruments": []}},
    ) == (
        "complete_checkout",
        {"id": "chk_1", "checkout": {"payment": {"instruments": []}}},
    )
    assert ucp_mcp.map_mcp_operation("GET", "orders/ord_1") == (
        "get_order",
        {"id": "ord_1"},
    )
    # Resource ids containing slashes (Shopify gid:// identifiers)
    # stay intact: everything after the collection segment is the id.
    assert ucp_mcp.map_mcp_operation("GET", "orders/gid://shopify/Order/1") == (
        "get_order",
        {"id": "gid://shopify/Order/1"},
    )
    assert ucp_mcp.map_mcp_operation("GET", "carts/gid://shopify/Cart/abc") == (
        "get_cart",
        {"id": "gid://shopify/Cart/abc"},
    )
    assert ucp_mcp.map_mcp_operation(
        "POST",
        "checkout-sessions/gid://shopify/Checkout/xyz/complete",
        {"payment": {"instruments": []}},
    ) == (
        "complete_checkout",
        {
            "id": "gid://shopify/Checkout/xyz",
            "checkout": {"payment": {"instruments": []}},
        },
    )
    # Operations outside the shopping binding have no mapping.
    assert ucp_mcp.map_mcp_operation("POST", "identity-link", {}) is None


def test_mcp_operation_mapping_checkout_id_ending_in_complete():
    # A checkout id that itself ends in a "complete" segment: GET
    # and PUT address the resource, so they must map to the resource
    # tools with the full id; only POST is the complete action.
    from uagent.tools import ucp_mcp

    assert ucp_mcp.map_mcp_operation("GET", "checkout-sessions/chk/complete") == (
        "get_checkout",
        {"id": "chk/complete"},
    )
    assert ucp_mcp.map_mcp_operation(
        "PUT",
        "checkout-sessions/chk/complete",
        {"id": "chk/complete", "line_items": []},
    ) == (
        "update_checkout",
        {"id": "chk/complete", "checkout": {"line_items": []}},
    )
    assert ucp_mcp.map_mcp_operation(
        "POST",
        "checkout-sessions/chk/complete",
        {"payment": {"instruments": []}},
    ) == (
        "complete_checkout",
        {"id": "chk", "checkout": {"payment": {"instruments": []}}},
    )


def test_mcp_initialize_tolerates_method_not_found_over_http_error(monkeypatch):
    # A stateless endpoint may answer initialize with an HTTP error
    # status carrying the JSON-RPC error envelope (instead of an
    # in-band error in an HTTP 200 response). The method-not-found
    # tolerance must apply to that shape too; other error codes
    # still fail.
    import email.message
    import io
    from urllib.error import HTTPError

    from uagent.tools import ucp_mcp

    def http_error(status, payload):
        hdrs = email.message.Message()
        hdrs["Content-Type"] = "application/json"
        raw = json.dumps(payload).encode("utf-8")
        return HTTPError(
            "https://biz.example/mcp", status, "error", hdrs, io.BytesIO(raw)
        )

    def raise_http_error(exc):
        def fake_urlopen(req, timeout=None):
            raise exc

        return fake_urlopen

    envelope = {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {"code": -32601, "message": "Method not found"},
    }
    monkeypatch.setattr(ucp_mcp, "urlopen", raise_http_error(http_error(400, envelope)))
    session = ucp_mcp._McpSession("https://biz.example/mcp")
    session.initialize()  # tolerated: must not raise

    envelope["error"] = {"code": -32603, "message": "Internal error"}
    monkeypatch.setattr(ucp_mcp, "urlopen", raise_http_error(http_error(400, envelope)))
    session = ucp_mcp._McpSession("https://biz.example/mcp")
    with pytest.raises(ucp_shared.UCPError):
        session.initialize()


def test_mcp_http_429_json_rpc_error_preserves_rate_limit(monkeypatch):
    # An HTTP 429 carrying a JSON-RPC error envelope keeps the
    # REST-path rate-limit classification (recoverable, carrying the
    # Retry-After guidance and the HTTP status), instead of being
    # flattened to a generic MCP error.
    import email.message
    import io
    from urllib.error import HTTPError

    from uagent.tools import ucp_mcp
    from uagent.tools.ucp_shared import UCPRecoverableError

    hdrs = email.message.Message()
    hdrs["Content-Type"] = "application/json"
    hdrs["Retry-After"] = "60"
    envelope = {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {"code": -32000, "message": "Too many requests"},
    }
    raw = json.dumps(envelope).encode("utf-8")
    exc = HTTPError("https://biz.example/mcp", 429, "error", hdrs, io.BytesIO(raw))

    def fake_urlopen(req, timeout=None):
        raise exc

    monkeypatch.setattr(ucp_mcp, "urlopen", fake_urlopen)
    session = ucp_mcp._McpSession("https://biz.example/mcp")
    with pytest.raises(UCPRecoverableError) as excinfo:
        session.initialize()
    assert excinfo.value.status_code == 429
    assert "60" in str(excinfo.value)


def test_mcp_sse_event_split_across_data_lines():
    # An SSE event may split its JSON payload across several data:
    # lines; the parser must join the event's lines before decoding,
    # not discard each fragment as invalid JSON.
    from uagent.tools import ucp_mcp

    raw = (
        b"event: message\n"
        b'data: {"jsonrpc":"2.0",\n'
        b'data: "id":2,"result":{"ok":true}}\n'
        b"\n"
    )
    parsed = ucp_mcp._parse_rpc_message(raw, 2)
    assert parsed == {"jsonrpc": "2.0", "id": 2, "result": {"ok": True}}


def test_mcp_sse_response_returned_before_stream_closes():
    # An MCP endpoint may keep its SSE stream open after sending
    # the matching result (the spec only recommends closing it).
    # The client must deliver that result as soon as its event is
    # complete instead of waiting for EOF / the socket timeout.
    import http.server

    from uagent.tools import ucp_mcp

    release = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            request_id = body.get("id")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if request_id is not None:
                payload = json.dumps(
                    {"jsonrpc": "2.0", "id": request_id, "result": {"ok": True}}
                )
                self.wfile.write(f"data: {payload}\n\n".encode())
                self.wfile.flush()
                # Keep the stream open well past the client call.
                release.wait(timeout=10)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_address[1]}/mcp"
        session = ucp_mcp._McpSession(endpoint, timeout=10)
        started = time.monotonic()
        result = session.rpc("tools/call", {"name": "search_catalog"})
        assert result == {"ok": True}
        assert time.monotonic() - started < 5
    finally:
        release.set()
        server.shutdown()
        server.server_close()


def test_mcp_negotiated_protocol_version_sent_as_header():
    # When initialize negotiates MCP 2025-06-18 or newer, the
    # transport spec requires the negotiated version in the
    # MCP-Protocol-Version header of every subsequent request (the
    # initialized notification and the tool call). A version older
    # than that predates the header and must not gain one.
    import http.server

    from uagent.tools import ucp_mcp

    for negotiated, expect_header in (("2025-06-18", True), ("2025-03-26", False)):
        seen: dict[str, str | None] = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                method = body.get("method", "")
                seen[method] = self.headers.get("MCP-Protocol-Version")
                if method == "initialize":
                    payload = {
                        "jsonrpc": "2.0",
                        "id": body.get("id"),
                        "result": {"protocolVersion": negotiated},
                    }
                    raw = json.dumps(payload).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if "id" not in body:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                payload = {
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "result": {"ok": True},
                }
                raw = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = f"http://127.0.0.1:{server.server_address[1]}/mcp"
            session = ucp_mcp._McpSession(endpoint, timeout=10)
            session.initialize()
            assert session.protocol_version == negotiated
            assert session.rpc("tools/call", {"name": "search_catalog"}) == {"ok": True}
        finally:
            server.shutdown()
            server.server_close()
        expected = negotiated if expect_header else None
        assert seen["initialize"] is None
        assert seen["notifications/initialized"] == expected
        assert seen["tools/call"] == expected


def test_mcp_error_structured_content_requires_buyer_input():
    # An error result whose structuredContent carries UCP messages
    # must be classified from that payload (preserved as the error
    # body), even when the text content is only a description, so a
    # requires_buyer_input response reaches the escalation path with
    # its continue_url intact.
    from uagent.tools import ucp_mcp
    from uagent.tools.ucp_shared import UCPBuyerInputError

    structured = {
        "ucp": {"version": "2026-08-25"},
        "id": "chk_1",
        "status": "requires_escalation",
        "continue_url": "http://business.example/pay/chk_1",
        "messages": [
            {
                "severity": "requires_buyer_input",
                "code": "requires_3ds",
                "detail": "Buyer must complete verification",
            }
        ],
    }
    result = {
        "isError": True,
        "content": [{"type": "text", "text": "verification required"}],
        "structuredContent": structured,
    }
    with pytest.raises(UCPBuyerInputError) as excinfo:
        ucp_mcp._unwrap_tool_result(result)
    assert excinfo.value.body == structured
    assert excinfo.value.body["continue_url"] == structured["continue_url"]


def test_mcp_error_envelope_without_is_error():
    # The order binding documents not-found / not-authorized as a
    # normal result (no MCP isError) whose structuredContent is an
    # error response: ucp.status == "error" with messages at the top
    # level (their text in ``content``). It must be classified as the
    # typed error its severity implies, not returned as a successful
    # order. The same envelope in a text-decoded payload, and a
    # checkout creation failure, classify the same way, while an
    # ordinary response carrying warning messages stays a success.
    from uagent.tools import ucp_mcp
    from uagent.tools.ucp_shared import (
        UCPRecoverableError,
        UCPUnrecoverableError,
    )

    structured = {
        "ucp": {
            "version": "2026-08-25",
            "status": "error",
            "capabilities": {"dev.ucp.shopping.order": [{"version": "2026-08-25"}]},
        },
        "messages": [
            {
                "type": "error",
                "code": "not_found",
                "severity": "unrecoverable",
                "content": "Order not found.",
            }
        ],
    }
    result = {
        "content": [{"type": "text", "text": "Order not found."}],
        "structuredContent": structured,
    }
    with pytest.raises(UCPUnrecoverableError) as excinfo:
        ucp_mcp._unwrap_tool_result(result)
    assert excinfo.value.body == structured
    assert "Order not found." in str(excinfo.value)

    text_only = {
        "content": [{"type": "text", "text": json.dumps(structured)}],
    }
    with pytest.raises(UCPUnrecoverableError):
        ucp_mcp._unwrap_tool_result(text_only)

    checkout_error = {
        "ucp": {"version": "2026-08-25", "status": "error"},
        "messages": [
            {
                "type": "error",
                "code": "out_of_stock",
                "severity": "recoverable",
                "content": "All items are unavailable.",
            }
        ],
    }
    with pytest.raises(UCPRecoverableError):
        ucp_mcp._unwrap_tool_result({"structuredContent": checkout_error})

    warning_payload = {
        "ucp": {"version": "2026-08-25", "status": "success"},
        "id": "ord_1",
        "messages": [
            {
                "type": "warning",
                "code": "partial_fulfillment",
                "severity": "recoverable",
                "content": "One item ships later.",
            }
        ],
    }
    assert (
        ucp_mcp._unwrap_tool_result({"structuredContent": warning_payload})
        == warning_payload
    )


def test_mcp_full_flow(mcp_business_url):
    # The MCP mock advertises no REST endpoint, so the whole flow
    # below runs over the MCP binding. Its dispatcher requires the
    # agent profile in arguments.meta and rejects a wrapped cart /
    # checkout object that repeats the resource id, so the flow only
    # passes if the client follows the binding's identifier pattern.
    discovered = _run_ok(ucp_discover_tool, {"business_url": mcp_business_url})
    assert discovered["ucp_version"] == "2026-08-25"
    assert discovered["rest_endpoint"] is None
    assert discovered["mcp_endpoint"] == mcp_business_url + "/mcp"
    assert "dev.ucp.shopping.checkout" in discovered["negotiated_capabilities"]

    data = _run_ok(
        ucp_catalog_tool,
        {"mode": "search", "business_url": mcp_business_url, "query": "coffee"},
    )
    assert "item_010" in [r["id"] for r in data["results"]["results"]]

    lookup = _run_ok(
        ucp_catalog_tool,
        {
            "mode": "lookup",
            "business_url": mcp_business_url,
            "item_ids": ["item_001"],
        },
    )
    assert [r["id"] for r in lookup["results"]["results"]] == ["item_001"]

    # Cart: create, update (the tool reads the cart back first, so
    # both calls cross the MCP transport), then read the result.
    created = _run_ok(
        ucp_cart_tool,
        {
            "mode": "create",
            "business_url": mcp_business_url,
            "line_items": [{"item_id": "item_001", "quantity": 1}],
        },
    )
    cart_id = created["cart_id"]
    assert cart_id
    _run_ok(
        ucp_cart_tool,
        {
            "mode": "update",
            "business_url": mcp_business_url,
            "cart_id": cart_id,
            "line_items": [{"item_id": "item_002", "quantity": 2}],
        },
    )
    cart = _run_ok(
        ucp_cart_tool,
        {"mode": "get", "business_url": mcp_business_url, "cart_id": cart_id},
    )["result"]
    assert [li["item"]["id"] for li in cart["line_items"]] == ["item_002"]
    assert cart["line_items"][0]["quantity"] == 2

    # Checkout: create from the cart, update it, complete with the
    # mock handler, then fetch the order — all over MCP.
    checkout = _run_ok(
        ucp_checkout_tool,
        {"mode": "create", "business_url": mcp_business_url, "cart_id": cart_id},
    )
    checkout_id = checkout["checkout_id"]
    updated = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "update",
            "business_url": mcp_business_url,
            "checkout_id": checkout_id,
            "line_items": [{"item_id": "item_001", "quantity": 1}],
        },
    )
    assert updated["result"]["id"] == checkout_id
    completed = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "complete",
            "business_url": mcp_business_url,
            "checkout_id": checkout_id,
            "payment_handler_id": "gpay",
            "payment_token": "success_token",
        },
    )
    assert completed["status"] == "completed"
    order_id = completed["result"]["order"]["id"]
    order = _run_ok(
        ucp_order_tool,
        {"business_url": mcp_business_url, "order_id": order_id},
    )
    assert order["result"]["id"] == order_id
    assert order["result"]["checkout_id"] == checkout_id


def test_mcp_complete_with_declined_token_errors(mcp_business_url):
    # A declined payment over MCP surfaces as a tool error, not a
    # completed order (the mock reports it as an MCP error result).
    checkout = _run_ok(
        ucp_checkout_tool,
        {
            "mode": "create",
            "business_url": mcp_business_url,
            "line_items": [{"item_id": "item_001", "quantity": 1}],
        },
    )
    payload = json.loads(
        ucp_checkout_tool.run_tool(
            {
                "mode": "complete",
                "business_url": mcp_business_url,
                "checkout_id": checkout["checkout_id"],
                "payment_handler_id": "gpay",
                "payment_token": "fail_token",
            }
        )
    )
    assert payload["ok"] is False
    assert "declined" in payload["d"]["error"]["message"]


@pytest.mark.parametrize("offered", [True, False])
def test_identity_only_reports_what_the_business_offers(monkeypatch, offered):
    """The old identity-link endpoints are not in the specification."""
    from uagent.tools import ucp_identity_tool

    capabilities = {"dev.ucp.common.identity_linking": [{}]} if offered else {}
    monkeypatch.setattr(
        ucp_shared,
        "discover_business",
        lambda _url: {"ucp": {"version": "2026-08-25", "capabilities": capabilities}},
    )

    def no_request(*_args, **_named):
        raise AssertionError("only the profile may be read")

    monkeypatch.setattr(ucp_shared, "_request", no_request)
    out = json.loads(ucp_identity_tool.run_tool({"business_url": "https://a.example"}))
    assert out["ok"]
    assert out["d"]["offered_by_business"] is offered
    assert out["d"]["supported"] is False
    assert "guest" in out["msg"]
    assert ("not supported here yet" in out["msg"]) is offered

    missing = json.loads(ucp_identity_tool.run_tool({}))
    assert missing["st"] == "args"
