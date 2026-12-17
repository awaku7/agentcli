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
  an Idempotency-Key like the native creates.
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

from uagent.tools import ucp_cart_tool, ucp_catalog_tool, ucp_checkout_tool, ucp_shared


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


def _stub_update(monkeypatch, tool_module, current):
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
