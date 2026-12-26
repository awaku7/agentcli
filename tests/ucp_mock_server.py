"""UCP モックサーバー — 仕様 2026-04-08 / 2026-08-25 準拠（Phase 3 AP2 対応）。

UCP Business + Credential Provider シミュレーション。

現行仕様のリクエスト形を検証する:
- 全 API リクエストに UCP-Agent / Request-Id ヘッダーが必須
- 変更系リクエスト (POST /carts, PUT /carts/{id}, POST /checkout-sessions,
  PUT /checkout-sessions/{id}, complete) には Idempotency-Key が必須
- line_items は {"item": {"id": ...}, "quantity": ...} の入れ子形
- カタログは /catalog/search / /catalog/lookup、注文取得は GET /orders/{id}
- checkout / cart の PUT は全体置換: 送られなかった書き込み可能フィールドは消える
- catalog の capability 名は dev.ucp.shopping.catalog.search / .lookup（ドット形）
- complete は payment.instruments が必須で、mock ハンドラーは credential の
  token で成否を決める（success_token は成功、fail_token は 402、それ以外は 422）

版ごとの違い (cart 更新):
- 2026-04-08 (app): CartUpdateRequest は body の id が必須（パスと一致すること）
- 2026-08-25 (aug_app): id は omit（body にあれば 422）。cart の GET 応答は
  応答専用フィールド policies / links を含み、それらを PUT で再送しても 422

dual_app は版フォールバックの検証用: ルートプロファイルは未対応の新版を
広告し、supported_versions で 2026-04-08 リーフ（宛先は app 側）を指す。
dual_app 自身に commerce ルートは無いので、ルート宛先へのリクエストは 404 に
なり、リーフ宛先が使われたことの証拠になる。

mcp_app は MCP バインディング専用の事業者: プロファイルは transport が
mcp のエンドポイントだけを広告し (REST は無い)、/mcp で JSON-RPC の
initialize / tools/list / tools/call を受ける。各ツール呼び出しは
arguments.meta の ucp-agent.profile を必須とし、リソース id はトップ
レベルの arguments.id に分離され、ラップされた cart / checkout オブ
ジェクトに id が含まれていたらエラーにする (識別子パターンの検証)。
ストア (カート/チェックアウト/注文) は REST 側と共有する。
"""

import json
import uuid
import uvicorn
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="UCP Mock Merchant", version="0.7.0")

# ---------------------------------------------------------------------------
# In-memory store
# ---------------------------------------------------------------------------
_carts: dict[str, dict] = {}
_checkouts: dict[str, dict] = {}
_orders: dict[str, dict] = {}
_order_seq = 0
_identity_links: dict[str, dict] = {}
_ap2_mandates: dict[str, dict] = {}

# ---------------------------------------------------------------------------
# Sample products
# ---------------------------------------------------------------------------
PRODUCTS = [
    {
        "id": "item_001",
        "title": "Monos Carry-On Pro",
        "price": 26550,
        "currency": "USD",
        "description": "Premium carry-on luggage",
        "category": "luggage",
    },
    {
        "id": "item_002",
        "title": "Away Bigger Carry-On",
        "price": 29500,
        "currency": "USD",
        "description": "Polycarbonate carry-on",
        "category": "luggage",
    },
    {
        "id": "item_003",
        "title": "Away Large Suitcase",
        "price": 34500,
        "currency": "USD",
        "description": "Checked luggage 75L",
        "category": "luggage",
    },
    {
        "id": "item_004",
        "title": "Peak Design Travel Backpack 45L",
        "price": 29995,
        "currency": "USD",
        "description": "Travel backpack",
        "category": "bags",
    },
    {
        "id": "item_005",
        "title": "Apple AirTag (4-pack)",
        "price": 9900,
        "currency": "USD",
        "description": "Item tracker",
        "category": "accessories",
    },
    # 新規商品
    {
        "id": "item_010",
        "title": "Organic Coffee Beans - Medium Roast",
        "price": 1850,
        "currency": "USD",
        "description": "Fair trade organic coffee 12oz",
        "category": "food",
    },
    {
        "id": "item_011",
        "title": "Matcha Green Tea Powder",
        "price": 2800,
        "currency": "USD",
        "description": "Ceremonial grade matcha 100g",
        "category": "food",
    },
    {
        "id": "item_012",
        "title": "Dark Chocolate Bar 72%",
        "price": 450,
        "currency": "USD",
        "description": "Single origin dark chocolate",
        "category": "food",
    },
    {
        "id": "item_020",
        "title": "Bamboo Cutting Board",
        "price": 2495,
        "currency": "USD",
        "description": "Large bamboo cutting board",
        "category": "kitchen",
    },
    {
        "id": "item_021",
        "title": "Stainless Steel Water Bottle 1L",
        "price": 3500,
        "currency": "USD",
        "description": "Double wall vacuum insulated",
        "category": "kitchen",
    },
    {
        "id": "item_030",
        "title": "Merino Wool T-Shirt",
        "price": 6500,
        "currency": "USD",
        "description": "Lightweight merino wool crew neck",
        "category": "clothing",
    },
    {
        "id": "item_031",
        "title": "Cashmere Beanie",
        "price": 4500,
        "currency": "USD",
        "description": "Premium cashmere knit beanie",
        "category": "clothing",
    },
    {
        "id": "item_040",
        "title": "Yoga Mat Premium",
        "price": 6800,
        "currency": "USD",
        "description": "Non-slip eco-friendly yoga mat 6mm",
        "category": "sports",
    },
    {
        "id": "item_041",
        "title": "Resistance Bands Set",
        "price": 2200,
        "currency": "USD",
        "description": "Set of 5 resistance bands",
        "category": "sports",
    },
    {
        "id": "item_050",
        "title": "LED Desk Lamp",
        "price": 4200,
        "currency": "USD",
        "description": "Adjustable LED desk lamp with USB",
        "category": "home",
    },
]

# ---------------------------------------------------------------------------
# Discovery profile
# ---------------------------------------------------------------------------
PROFILE = {
    "ucp": {
        "version": "2026-04-08",
        "services": {
            "dev.ucp.shopping": [
                {
                    "version": "2026-04-08",
                    "transport": "rest",
                    "endpoint": "http://localhost:8080",
                    "spec": "",
                    "schema": "",
                }
            ]
        },
        "capabilities": {
            "dev.ucp.shopping.catalog.search": [
                {"version": "2026-04-08", "spec": "", "schema": ""}
            ],
            "dev.ucp.shopping.catalog.lookup": [
                {"version": "2026-04-08", "spec": "", "schema": ""}
            ],
            "dev.ucp.shopping.cart": [
                {"version": "2026-04-08", "spec": "", "schema": ""}
            ],
            "dev.ucp.shopping.checkout": [
                {"version": "2026-04-08", "spec": "", "schema": ""}
            ],
            "dev.ucp.shopping.order": [
                {"version": "2026-04-08", "spec": "", "schema": ""}
            ],
        },
        "payment_handlers": {
            "com.google.pay": [
                {
                    "id": "gpay",
                    "version": "2026-01-11",
                    "spec": "",
                    "config_schema": "",
                    "instrument_schemas": [],
                }
            ]
        },
    }
}


@app.get("/.well-known/ucp")
async def well_known():
    return PROFILE


def _profile_for(version: str, endpoint: str) -> dict:
    """Build a single-version business profile in the mock's shape."""
    return {
        "ucp": {
            "version": version,
            "services": {
                "dev.ucp.shopping": [
                    {
                        "version": version,
                        "transport": "rest",
                        "endpoint": endpoint,
                        "spec": "",
                        "schema": "",
                    }
                ]
            },
            "capabilities": {
                name: [{"version": version, "spec": "", "schema": ""}]
                for name in (
                    "dev.ucp.shopping.catalog.search",
                    "dev.ucp.shopping.catalog.lookup",
                    "dev.ucp.shopping.cart",
                    "dev.ucp.shopping.checkout",
                    "dev.ucp.shopping.order",
                )
            },
            "payment_handlers": {
                "com.google.pay": [
                    {
                        "id": "gpay",
                        "version": "2026-01-11",
                        "spec": "",
                        "config_schema": "",
                        "instrument_schemas": [],
                    }
                ]
            },
        }
    }


# 2026-08-25 business, served by aug_app below. The endpoint is a
# placeholder until the test fixture points it at the running server.
AUG_PROFILE = _profile_for("2026-08-25", "http://localhost:8080")

# Version-fallback business, served by dual_app below: the root
# advertises a protocol version the platform does not support and
# offers the 2026-04-08 leaf through supported_versions. The leaf's
# endpoint (rewritten by the fixture) points at the April app, a
# different destination from the root's endpoint (this app itself,
# which has no commerce routes).
DUAL_PROFILE = _profile_for("2026-11-01", "http://localhost:8080")
DUAL_PROFILE["ucp"]["supported_versions"] = {"2026-04-08": "profiles/2026-04-08"}
DUAL_LEAF_PROFILE = _profile_for("2026-04-08", "http://localhost:8080")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _enrich_line_items(line_items: list) -> tuple[list, int]:
    """Resolve wire-shape line items against PRODUCTS and total them.

    Each stored line carries a business-assigned line ``id`` distinct
    from the product (``item.id``), as the 2026-04-08 Line Item entity
    requires; fulfillment ``line_item_ids`` reference that line id. A
    line id the request already carries (an update resending retrieved
    state) is kept, like the spec's optional Line Item Update ``id``.
    """
    enriched, total = [], 0
    for entry in line_items or []:
        if not isinstance(entry, dict):
            continue
        item = entry.get("item") or {}
        pid = item.get("id", "")
        qty = entry.get("quantity", 1)
        product = next((p for p in PRODUCTS if p["id"] == pid), None)
        if product:
            enriched.append(
                {
                    "id": entry.get("id") or "line_" + str(uuid.uuid4())[:8],
                    "item": {
                        "id": pid,
                        "title": product["title"],
                        "price": product["price"],
                    },
                    "quantity": qty,
                }
            )
            total += product["price"] * qty
    return enriched, total


def _totals(total: int) -> list:
    return [
        {"type": "subtotal", "amount": total},
        {"type": "total", "amount": total},
    ]


def _total_amount(totals: list) -> int:
    for entry in totals or []:
        if isinstance(entry, dict) and entry.get("type") == "total":
            return entry.get("amount", 0)
    return 0


# ---------------------------------------------------------------------------
# Catalog (2026-04-08: /catalog/search, /catalog/lookup)
#
# Required headers on every API request: UCP-Agent and Request-Id.
# FastAPI answers 422 when a required header is missing, matching the
# behaviour of the official sample business server.
# ---------------------------------------------------------------------------
@app.post("/catalog/search")
async def search_catalog(
    request: Request,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
):
    body = await request.json()
    query = body.get("query", "").lower()
    results = [
        p
        for p in PRODUCTS
        if query in p["title"].lower() or query in p["description"].lower()
    ]
    return JSONResponse(content={"results": results, "total": len(results)})


@app.post("/catalog/lookup")
async def lookup_catalog(
    request: Request,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
):
    body = await request.json()
    item_ids = body.get("ids", [])
    results = [p for p in PRODUCTS if p["id"] in item_ids]
    return JSONResponse(content={"results": results})


# ---------------------------------------------------------------------------
# Cart (create/update are PUT/POST mutations requiring Idempotency-Key)
# ---------------------------------------------------------------------------
# Writable fields a platform may set on a cart / checkout. On a PUT
# (full replacement) only the fields present in the request body survive;
# the rest are cleared from the stored resource.
_CART_WRITABLE_FIELDS = (
    "context",
    "signals",
    "attribution",
    "buyer",
    "discounts",
)
_CHECKOUT_WRITABLE_FIELDS = (
    "context",
    "signals",
    "attribution",
    "discounts",
    "fulfillment",
    "extensions",
)


def _copy_present(body: dict, fields: tuple) -> dict:
    """Return the subset of *fields* present in *body* (PUT replacement)."""
    return {key: body[key] for key in fields if key in body}


@app.post("/carts")
async def create_cart(
    request: Request,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    body = await request.json()
    cart_id = "cart_" + str(uuid.uuid4())[:8]
    enriched, total = _enrich_line_items(body.get("line_items", []))
    cart = {
        "id": cart_id,
        "line_items": enriched,
        "currency": body.get("currency", "USD"),
        "totals": _totals(total),
        "status": "active",
    }
    cart.update(_copy_present(body, _CART_WRITABLE_FIELDS))
    _carts[cart_id] = cart
    return JSONResponse(content=cart, status_code=201)


@app.get("/carts/{cart_id}")
async def get_cart(
    cart_id: str,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
):
    cart = _carts.get(cart_id)
    if not cart:
        return JSONResponse(content={"error": "cart not found"}, status_code=404)
    return cart


def _apply_cart_replacement(cart: dict, body: dict) -> dict:
    """Rebuild the stored cart from a PUT body (full replacement).

    Writable fields omitted from the body (context, buyer, discounts,
    ...) are cleared, not kept. Totals and status are server-generated
    and regenerated here.
    """
    enriched, total = _enrich_line_items(body["line_items"])
    replaced = {
        "id": cart["id"],
        "line_items": enriched,
        "currency": body.get("currency", "USD"),
        "totals": _totals(total),
        "status": cart.get("status", "active"),
    }
    replaced.update(_copy_present(body, _CART_WRITABLE_FIELDS))
    _carts[cart["id"]] = replaced
    return replaced


@app.put("/carts/{cart_id}")
async def update_cart(
    cart_id: str,
    request: Request,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    cart = _carts.get(cart_id)
    if not cart:
        return JSONResponse(content={"error": "cart not found"}, status_code=404)
    body = await request.json()
    # CartUpdateRequest requires the cart id in the body as well as the path.
    if body.get("id") != cart_id:
        return JSONResponse(
            content={"detail": "body id must match the cart id in the path"},
            status_code=422,
        )
    # line_items is a required field of CartUpdateRequest.
    if "line_items" not in body:
        return JSONResponse(
            content={"detail": "line_items is required"},
            status_code=422,
        )
    return _apply_cart_replacement(cart, body)


# ---------------------------------------------------------------------------
# Checkout (complete requires payment.instruments per 2026-04-08)
# ---------------------------------------------------------------------------
@app.post("/checkout-sessions")
async def create_checkout(
    request: Request,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    body = await request.json()
    checkout_id = "chk_" + str(uuid.uuid4())[:8]
    cart_id = body.get("cart_id", "")
    if cart_id and {"line_items", "buyer", "context", "payment"} & body.keys():
        # The cart is the only source; the rest goes into an update.
        return JSONResponse(
            content={"detail": "cart_id must not come with other checkout state"},
            status_code=422,
        )
    if cart_id and cart_id in _carts:
        line_items = _carts[cart_id].get("line_items", [])
        total = sum(
            item.get("item", {}).get("price", 0) * item.get("quantity", 1)
            for item in line_items
        )
    else:
        line_items, total = _enrich_line_items(body.get("line_items", []))
    checkout_data = {
        "id": checkout_id,
        "line_items": line_items,
        "status": "ready_for_complete",
        "currency": body.get("currency", "USD"),
        "totals": _totals(total),
        "messages": [],
        # Payment carries the platform-populated instruments (the spec's
        # Payment object has no "handlers"; handlers live in the profile's
        # ucp.payment_handlers).
        "payment": body.get("payment") or {"instruments": []},
        "buyer": body.get("buyer"),
    }
    # Handle fulfillment (shipping)
    fulfillment = body.get("fulfillment")
    if fulfillment:
        checkout_data["fulfillment"] = fulfillment
    # Handle vendor extensions
    extensions = body.get("extensions")
    if extensions:
        checkout_data["extensions"] = extensions
    # Remaining writable fields (context, signals, attribution, discounts)
    checkout_data.update(
        _copy_present(body, ("context", "signals", "attribution", "discounts"))
    )
    _checkouts[checkout_id] = checkout_data
    return JSONResponse(content=_checkouts[checkout_id], status_code=201)


@app.get("/checkout-sessions/{checkout_id}")
async def get_checkout(
    checkout_id: str,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
):
    checkout = _checkouts.get(checkout_id)
    if not checkout:
        return JSONResponse(content={"error": "checkout not found"}, status_code=404)
    return checkout


@app.put("/checkout-sessions/{checkout_id}")
async def update_checkout(
    checkout_id: str,
    request: Request,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    checkout = _checkouts.get(checkout_id)
    if not checkout:
        return JSONResponse(content={"error": "checkout not found"}, status_code=404)
    body = await request.json()
    # line_items is a required field of CheckoutUpdateRequest.
    if "line_items" not in body:
        return JSONResponse(
            content={"detail": "line_items is required"},
            status_code=422,
        )
    # PUT is a full replacement (2026-04-08): the stored session is
    # rebuilt from the request body, so writable fields omitted from
    # the body (buyer, fulfillment, context, discounts, payment
    # instruments, ...) are cleared, not kept. Server-generated fields
    # (id, status, totals, messages) are regenerated here. In
    # particular the old payment object is NOT retained: instruments
    # survive only when the request resends them.
    line_items, total = _enrich_line_items(body["line_items"])
    replaced = {
        "id": checkout_id,
        "line_items": line_items,
        "status": checkout.get("status", "ready_for_complete"),
        "currency": body.get("currency", "USD"),
        "totals": _totals(total),
        "messages": checkout.get("messages", []),
        "payment": body.get("payment") or {"instruments": []},
        "buyer": body.get("buyer"),
    }
    replaced.update(_copy_present(body, _CHECKOUT_WRITABLE_FIELDS))
    _checkouts[checkout_id] = replaced
    return replaced


@app.post("/checkout-sessions/{checkout_id}/complete")
async def complete_checkout(
    checkout_id: str,
    request: Request,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    checkout = _checkouts.get(checkout_id)
    if not checkout:
        return JSONResponse(content={"error": "checkout not found"}, status_code=404)

    if checkout.get("status") == "completed":
        order = _orders.get(checkout.get("order_id", ""))
        return JSONResponse(
            content={
                "id": checkout.get("order_id"),
                "checkout_id": checkout_id,
                "status": "completed",
                "order": order,
            }
        )

    # The 2026-04-08 specification requires Complete Checkout to carry
    # payment.instruments: a non-empty list of selected instruments,
    # each with handler_id, type and a credential {type, token}.
    # Anything else is malformed and rejected with 422, like the
    # official sample business server binding the SDK model.
    body = await request.json()
    payment = body.get("payment")
    instruments = payment.get("instruments") if isinstance(payment, dict) else None
    if not isinstance(instruments, list) or not instruments:
        return JSONResponse(
            content={"detail": "payment.instruments is required"},
            status_code=422,
        )
    for instrument in instruments:
        credential = (
            instrument.get("credential") if isinstance(instrument, dict) else None
        )
        if (
            not isinstance(instrument, dict)
            or not instrument.get("handler_id")
            or not instrument.get("type")
            or not isinstance(credential, dict)
            or not credential.get("type")
            or not credential.get("token")
        ):
            return JSONResponse(
                content={
                    "detail": "each instrument requires handler_id, type "
                    "and credential {type, token}"
                },
                status_code=422,
            )

    # The mock payment handler decides the outcome from the credential
    # token, like the official sample's mock handler: success_token
    # succeeds, fail_token is declined, anything else is unknown.
    token = instruments[0]["credential"]["token"]
    if token == "fail_token":
        return JSONResponse(
            # The official sample answers like this: "the buyer has to do
            # something", but there is no continue_url.
            content={
                "ucp": {"version": "2026-04-08", "status": "error"},
                "messages": [
                    {
                        "type": "error",
                        "code": "INSUFFICIENT_FUNDS",
                        "content": "payment declined: insufficient funds",
                        "severity": "requires_buyer_input",
                    }
                ],
            },
            status_code=402,
        )
    if token != "success_token":
        return JSONResponse(
            content={"detail": "unknown credential token"},
            status_code=422,
        )

    global _order_seq
    _order_seq += 1
    order_id = "ord_" + str(_order_seq).zfill(6)
    order = {
        "id": order_id,
        "checkout_id": checkout_id,
        "status": "completed",
        "line_items": checkout.get("line_items", []),
        "currency": checkout.get("currency", "USD"),
        "totals": checkout.get("totals", []),
    }
    _orders[order_id] = order
    checkout["status"] = "completed"
    checkout["order_id"] = order_id
    return JSONResponse(
        content={
            "id": order_id,
            "checkout_id": checkout_id,
            "status": "completed",
            "order": order,
        }
    )


@app.get("/pay/{checkout_id}")
async def payment_page(checkout_id: str):
    checkout = _checkouts.get(checkout_id)
    if not checkout:
        return HTML_RESPONSE.format(body="<h1>Checkout not found</h1>")
    total = _total_amount(checkout.get("totals", []))
    items_html = "".join(
        f"<li>{item.get('item', {}).get('title', 'Item')} x {item.get('quantity', 1)}</li>"
        for item in checkout.get("line_items", [])
    )
    return HTML_RESPONSE.format(
        body=f"<h1>Mock Payment Page</h1><p>Total: ${total / 100:.2f}</p><ul>{items_html}</ul><form action='/pay/{checkout_id}' method='post'><button style='padding:12px 24px;font-size:16px;background:#1a73e8;color:white;border:none;border-radius:4px;cursor:pointer'>Pay</button></form>"
    )


@app.post("/pay/{checkout_id}")
async def payment_complete(checkout_id: str):
    checkout = _checkouts.get(checkout_id)
    if not checkout:
        return HTML_RESPONSE.format(body="<h1>Checkout not found</h1>")
    global _order_seq
    _order_seq += 1
    order_id = "ord_" + str(_order_seq).zfill(6)
    _orders[order_id] = {
        "id": order_id,
        "checkout_id": checkout_id,
        "status": "completed",
        "line_items": checkout.get("line_items", []),
        "currency": checkout.get("currency", "USD"),
        "totals": checkout.get("totals", []),
    }
    checkout["status"] = "completed"
    checkout["order_id"] = order_id
    return HTML_RESPONSE.format(
        body=f"<h1>Payment Successful!</h1><p>Order ID: {order_id}</p>"
    )


HTML_RESPONSE = '<html><body style="font-family:sans-serif;max-width:600px;margin:50px auto">{body}</body></html>'


# ---------------------------------------------------------------------------
# Orders (2026-04-08: GET /orders/{id} only — no list operation)
# ---------------------------------------------------------------------------
@app.get("/orders/{order_id}")
async def get_order(
    order_id: str,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
):
    order = _orders.get(order_id)
    if not order:
        return JSONResponse(content={"error": "order not found"}, status_code=404)
    return order


# ---------------------------------------------------------------------------
# Identity Linking
# ---------------------------------------------------------------------------
@app.post("/identity-link")
async def identity_link(request: Request):
    body = await request.json()
    redirect_uri = body.get("redirect_uri", "http://localhost:3000/callback")
    link_id = "link_" + str(uuid.uuid4())[:8]
    auth_url = f"http://localhost:8080/oauth/authorize?link_id={link_id}&redirect_uri={redirect_uri}"
    _identity_links[link_id] = {
        "id": link_id,
        "status": "pending",
        "redirect_uri": redirect_uri,
        "authorization_url": auth_url,
    }
    return JSONResponse(
        content={"id": link_id, "status": "pending", "authorization_url": auth_url},
        status_code=201,
    )


@app.get("/oauth/authorize")
async def oauth_authorize(request: Request):
    link_id = request.query_params.get("link_id", "")
    if link_id not in _identity_links:
        return HTML_RESPONSE.format(body="<h1>Link not found</h1>")
    return HTML_RESPONSE.format(
        body=f"<h1>OAuth Authorization</h1><p>Link ID: {link_id}</p><form action='/oauth/authorize/{link_id}' method='post'><button>Authorize</button></form>"
    )


@app.post("/oauth/authorize/{link_id}")
async def oauth_authorize_confirm(link_id: str):
    if link_id not in _identity_links:
        return HTML_RESPONSE.format(body="<h1>Link not found</h1>")
    _identity_links[link_id]["status"] = "linked"
    return HTML_RESPONSE.format(body="<h1>Authorization Successful!</h1>")


@app.post("/identity-link-status")
async def identity_link_status(request: Request):
    body = await request.json()
    link_id = body.get("link_id", "")
    link = _identity_links.get(link_id)
    if not link:
        return JSONResponse(content={"error": "link not found"}, status_code=404)
    return JSONResponse(
        content={"id": link_id, "status": link.get("status", "pending")}
    )


# ---------------------------------------------------------------------------
# AP2 Mandate Authorization (Trusted Surface simulation)
# ---------------------------------------------------------------------------
@app.get("/ap2/authorize/{mandate_id}")
async def ap2_authorize_page(mandate_id: str):
    """User authorizes an AP2 payment mandate via browser."""
    mandate = _ap2_mandates.get(mandate_id)
    if not mandate:
        return HTML_RESPONSE.format(body="<h1>Mandate not found</h1>")
    return HTML_RESPONSE.format(
        body=f"<h1>AP2 Payment Mandate Authorization</h1>"
        f"<p>Merchant: {mandate.get('merchant_name', 'Unknown')}</p>"
        f"<p>Max Amount: ${mandate.get('max_amount', 0) / 100:.2f}</p>"
        f"<form action='/ap2/authorize/{mandate_id}' method='post'>"
        f"<button style='padding:12px 24px;font-size:16px;background:#1a73e8;color:white;border:none;border-radius:4px;cursor:pointer'>"
        f"Authorize Mandate</button></form>"
    )


@app.post("/ap2/authorize/{mandate_id}")
async def ap2_authorize_confirm(mandate_id: str):
    """User confirms the AP2 mandate in browser."""
    mandate = _ap2_mandates.get(mandate_id)
    if not mandate:
        return HTML_RESPONSE.format(body="<h1>Mandate not found</h1>")
    mandate["status"] = "active"
    return HTML_RESPONSE.format(
        body=f"<h1>Mandate Authorized!</h1>"
        f"<p>Mandate ID: {mandate_id}</p>"
        f"<p>The agent can now make autonomous purchases up to ${mandate.get('max_amount', 0) / 100:.2f}.</p>"
        f"<p>You can close this window.</p>"
    )


@app.post("/ap2/mandate-status")
async def ap2_mandate_status(request: Request):
    """Check AP2 mandate authorization status."""
    body = await request.json()
    mandate_id = body.get("mandate_id", "")
    mandate = _ap2_mandates.get(mandate_id)
    if not mandate:
        return JSONResponse(content={"error": "mandate not found"}, status_code=404)
    return JSONResponse(
        content={
            "id": mandate_id,
            "status": mandate.get("status", "pending"),
            "merchant_name": mandate.get("merchant_name"),
            "max_amount": mandate.get("max_amount"),
        }
    )


@app.post("/ap2/register-mandate")
async def ap2_register_mandate(request: Request):
    """Register a mandate created by the agent (simulates CP storage)."""
    body = await request.json()
    mandate_id = body.get("mandate_id", "")
    if not mandate_id:
        mandate_id = "mnt_" + str(uuid.uuid4())[:8]
    _ap2_mandates[mandate_id] = {
        "id": mandate_id,
        "status": "pending",
        "merchant_name": body.get("merchant_name", ""),
        "max_amount": body.get("max_amount", 0),
        "currency": body.get("currency", "USD"),
    }
    return JSONResponse(
        content={"id": mandate_id, "status": "pending"}, status_code=201
    )


# ---------------------------------------------------------------------------
# 2026-08-25 business (aug_app)
#
# Same commerce behaviour as the April app, except for the cart wire
# shape: cart responses carry the response-only "policies" and "links"
# fields, and CartUpdateRequest marks "id" (and those response-only
# fields) omit, so a PUT body containing them is rejected with 422.
# ---------------------------------------------------------------------------
aug_app = FastAPI(title="UCP Mock Merchant (2026-08-25)", version="0.7.0")


@aug_app.get("/.well-known/ucp")
async def aug_well_known():
    return AUG_PROFILE


async def get_cart_aug(
    cart_id: str,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
):
    cart = _carts.get(cart_id)
    if not cart:
        return JSONResponse(content={"error": "cart not found"}, status_code=404)
    result = dict(cart)
    result["links"] = [
        {"type": "terms_of_service", "href": "https://mock.example/terms"},
        {"type": "privacy_policy", "href": "https://mock.example/privacy"},
    ]
    result["policies"] = [
        {"type": "return_window_days", "value": 30},
    ]
    return result


async def update_cart_aug(
    cart_id: str,
    request: Request,
    ucp_agent: str = Header(..., alias="UCP-Agent"),
    request_id: str = Header(..., alias="Request-Id"),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    cart = _carts.get(cart_id)
    if not cart:
        return JSONResponse(content={"error": "cart not found"}, status_code=404)
    body = await request.json()
    # 2026-08-25 marks the cart id "ucp_request": "omit" — the id is in
    # the path only, never in the update body.
    if "id" in body:
        return JSONResponse(
            content={"detail": "id must be omitted from the update body"},
            status_code=422,
        )
    # policies / links are response-only fields ("ucp_request": "omit");
    # resending them on an update is a request-shape error.
    for field in ("policies", "links"):
        if field in body:
            return JSONResponse(
                content={"detail": f"{field} is a response-only field"},
                status_code=422,
            )
    if "line_items" not in body:
        return JSONResponse(
            content={"detail": "line_items is required"},
            status_code=422,
        )
    return _apply_cart_replacement(cart, body)


aug_app.add_api_route("/catalog/search", search_catalog, methods=["POST"])
aug_app.add_api_route("/catalog/lookup", lookup_catalog, methods=["POST"])
aug_app.add_api_route("/carts", create_cart, methods=["POST"])
aug_app.add_api_route("/carts/{cart_id}", get_cart_aug, methods=["GET"])
aug_app.add_api_route("/carts/{cart_id}", update_cart_aug, methods=["PUT"])
aug_app.add_api_route("/checkout-sessions", create_checkout, methods=["POST"])
aug_app.add_api_route("/checkout-sessions/{checkout_id}", get_checkout, methods=["GET"])
aug_app.add_api_route(
    "/checkout-sessions/{checkout_id}", update_checkout, methods=["PUT"]
)
aug_app.add_api_route(
    "/checkout-sessions/{checkout_id}/complete", complete_checkout, methods=["POST"]
)
aug_app.add_api_route("/orders/{order_id}", get_order, methods=["GET"])


# ---------------------------------------------------------------------------
# Version-fallback business (dual_app)
#
# Discovery only: the root profile advertises an unsupported version
# plus a supported_versions leaf (see DUAL_PROFILE). There are no
# commerce routes here, so a request sent to the root endpoint fails
# with 404 — proof that the version-selected leaf endpoint was used
# is a request succeeding at all.
# ---------------------------------------------------------------------------
dual_app = FastAPI(title="UCP Mock Merchant (version fallback)", version="0.7.0")


@dual_app.get("/.well-known/ucp")
async def dual_well_known():
    return DUAL_PROFILE


@dual_app.get("/profiles/2026-04-08")
async def dual_leaf_profile():
    return DUAL_LEAF_PROFILE


# ---------------------------------------------------------------------------
# MCP-only business (mcp_app)
#
# Advertises only the MCP transport (2026-08-25) and serves the
# shopping operations as MCP tools on /mcp, sharing the in-memory
# store with the REST apps. Tool arguments follow the MCP binding:
# "meta" with the agent profile on every call, the payload wrapped
# in the capability container, and resource ids as top-level
# arguments (a wrapped cart/checkout object carrying "id" is an
# error, so a client that fails to separate them cannot pass).
# ---------------------------------------------------------------------------
def _mcp_profile_for(version: str, endpoint: str) -> dict:
    """Build a single-version profile advertising only MCP transport."""
    profile = _profile_for(version, endpoint)
    profile["ucp"]["services"]["dev.ucp.shopping"][0]["transport"] = "mcp"
    return profile


MCP_PROFILE = _mcp_profile_for("2026-08-25", "http://localhost:8080/mcp")

mcp_app = FastAPI(title="UCP Mock Merchant (MCP binding)", version="0.7.0")


@mcp_app.get("/.well-known/ucp")
async def mcp_well_known():
    return MCP_PROFILE


def _mcp_result(request_id, payload: dict) -> JSONResponse:
    return JSONResponse(
        content={
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "content": [
                    {"type": "text", "text": json.dumps(payload, ensure_ascii=False)}
                ],
                "structuredContent": payload,
            },
        }
    )


def _mcp_tool_error(request_id, message: str) -> JSONResponse:
    return JSONResponse(
        content={
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "content": [{"type": "text", "text": message}],
                "isError": True,
            },
        }
    )


def _mcp_envelope(payload: dict) -> dict:
    """Wrap a resource payload with the response's ucp metadata."""
    return {"ucp": {"version": "2026-08-25"}, **payload}


_MCP_TOOL_NAMES = (
    "search_catalog",
    "lookup_catalog",
    "create_cart",
    "get_cart",
    "update_cart",
    "create_checkout",
    "get_checkout",
    "update_checkout",
    "complete_checkout",
    "get_order",
)


def _mcp_dispatch(name: str, arguments: dict):
    """Run one MCP tool call against the shared store.

    Returns (payload, None) on success or (None, error_message).
    """
    global _order_seq
    meta = arguments.get("meta") or {}
    agent = meta.get("ucp-agent") or {}
    if not agent.get("profile"):
        return None, "meta.ucp-agent.profile is required"

    if name == "search_catalog":
        catalog = arguments.get("catalog") or {}
        query = str(catalog.get("query", "")).lower()
        results = [
            p
            for p in PRODUCTS
            if query in p["title"].lower() or query in p["description"].lower()
        ]
        return _mcp_envelope({"results": results, "total": len(results)}), None

    if name == "lookup_catalog":
        catalog = arguments.get("catalog") or {}
        item_ids = catalog.get("ids", [])
        results = [p for p in PRODUCTS if p["id"] in item_ids]
        return _mcp_envelope({"results": results}), None

    if name == "create_cart":
        cart_body = arguments.get("cart") or {}
        cart_id = "cart_" + str(uuid.uuid4())[:8]
        enriched, total = _enrich_line_items(cart_body.get("line_items", []))
        cart = {
            "id": cart_id,
            "line_items": enriched,
            "currency": cart_body.get("currency", "USD"),
            "totals": _totals(total),
            "status": "active",
        }
        cart.update(_copy_present(cart_body, _CART_WRITABLE_FIELDS))
        _carts[cart_id] = cart
        return _mcp_envelope(cart), None

    if name == "get_cart":
        cart = _carts.get(str(arguments.get("id", "")))
        if not cart:
            return None, "cart not found"
        return _mcp_envelope(cart), None

    if name == "update_cart":
        cart = _carts.get(str(arguments.get("id", "")))
        if not cart:
            return None, "cart not found"
        cart_body = arguments.get("cart") or {}
        if "id" in cart_body:
            return None, "the cart object must not contain an id"
        if "line_items" not in cart_body:
            return None, "line_items is required"
        return _mcp_envelope(_apply_cart_replacement(cart, cart_body)), None

    if name == "create_checkout":
        checkout_body = arguments.get("checkout") or {}
        checkout_id = "chk_" + str(uuid.uuid4())[:8]
        cart_id = checkout_body.get("cart_id", "")
        if cart_id and cart_id in _carts:
            line_items = _carts[cart_id].get("line_items", [])
            total = sum(
                item.get("item", {}).get("price", 0) * item.get("quantity", 1)
                for item in line_items
            )
        else:
            line_items, total = _enrich_line_items(checkout_body.get("line_items", []))
        checkout_data = {
            "id": checkout_id,
            "line_items": line_items,
            "status": "ready_for_complete",
            "currency": checkout_body.get("currency", "USD"),
            "totals": _totals(total),
            "messages": [],
            "payment": checkout_body.get("payment") or {"instruments": []},
            "buyer": checkout_body.get("buyer"),
        }
        checkout_data.update(
            _copy_present(
                checkout_body, ("context", "signals", "attribution", "discounts")
            )
        )
        if checkout_body.get("fulfillment"):
            checkout_data["fulfillment"] = checkout_body["fulfillment"]
        if checkout_body.get("extensions"):
            checkout_data["extensions"] = checkout_body["extensions"]
        _checkouts[checkout_id] = checkout_data
        return _mcp_envelope(checkout_data), None

    if name == "get_checkout":
        checkout = _checkouts.get(str(arguments.get("id", "")))
        if not checkout:
            return None, "checkout not found"
        return _mcp_envelope(checkout), None

    if name == "update_checkout":
        checkout = _checkouts.get(str(arguments.get("id", "")))
        if not checkout:
            return None, "checkout not found"
        checkout_body = arguments.get("checkout") or {}
        if "id" in checkout_body:
            return None, "the checkout object must not contain an id"
        if "line_items" not in checkout_body:
            return None, "line_items is required"
        line_items, total = _enrich_line_items(checkout_body["line_items"])
        replaced = {
            "id": checkout["id"],
            "line_items": line_items,
            "status": checkout.get("status", "ready_for_complete"),
            "currency": checkout_body.get("currency", "USD"),
            "totals": _totals(total),
            "messages": checkout.get("messages", []),
            "payment": checkout_body.get("payment") or {"instruments": []},
            "buyer": checkout_body.get("buyer"),
        }
        replaced.update(_copy_present(checkout_body, _CHECKOUT_WRITABLE_FIELDS))
        _checkouts[checkout["id"]] = replaced
        return _mcp_envelope(replaced), None

    if name == "complete_checkout":
        checkout = _checkouts.get(str(arguments.get("id", "")))
        if not checkout:
            return None, "checkout not found"
        checkout_body = arguments.get("checkout") or {}
        if "id" in checkout_body:
            return None, "the checkout object must not contain an id"
        payment = checkout_body.get("payment")
        instruments = payment.get("instruments") if isinstance(payment, dict) else None
        if not isinstance(instruments, list) or not instruments:
            return None, "payment.instruments is required"
        instrument = instruments[0] if isinstance(instruments[0], dict) else {}
        credential = instrument.get("credential") or {}
        if (
            not instrument.get("handler_id")
            or not instrument.get("type")
            or not credential.get("type")
            or not credential.get("token")
        ):
            return None, "each instrument requires handler_id, type and credential"
        token = credential["token"]
        if token == "fail_token":
            return None, "payment declined: insufficient funds"
        if token != "success_token":
            return None, "unknown credential token"
        _order_seq += 1
        order_id = "ord_" + str(_order_seq).zfill(6)
        order = {
            "id": order_id,
            "checkout_id": checkout["id"],
            "status": "completed",
            "line_items": checkout.get("line_items", []),
            "currency": checkout.get("currency", "USD"),
            "totals": checkout.get("totals", []),
        }
        _orders[order_id] = order
        checkout["status"] = "completed"
        checkout["order_id"] = order_id
        return (
            _mcp_envelope(
                {
                    "id": order_id,
                    "checkout_id": checkout["id"],
                    "status": "completed",
                    "order": order,
                }
            ),
            None,
        )

    if name == "get_order":
        order = _orders.get(str(arguments.get("id", "")))
        if not order:
            return None, "order not found"
        return _mcp_envelope(order), None

    return None, f"Tool not found: {name}"


@mcp_app.post("/mcp")
async def mcp_endpoint(request: Request):
    body = await request.json()
    method = body.get("method", "")
    request_id = body.get("id")
    if method == "initialize":
        return JSONResponse(
            content={
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "ucp-mock-mcp", "version": "0.1.0"},
                },
            }
        )
    if request_id is None:
        # Notification (e.g. notifications/initialized): no response.
        return JSONResponse(content=None, status_code=202)
    if method == "tools/list":
        tools = [
            {
                "name": name,
                "description": f"UCP mock tool: {name}",
                "inputSchema": {
                    "type": "object",
                    "properties": {"meta": {"type": "object"}},
                    "required": ["meta"],
                },
            }
            for name in _MCP_TOOL_NAMES
        ]
        return JSONResponse(
            content={"jsonrpc": "2.0", "id": request_id, "result": {"tools": tools}}
        )
    if method == "tools/call":
        params = body.get("params") or {}
        payload, error = _mcp_dispatch(
            str(params.get("name", "")), params.get("arguments") or {}
        )
        if error is not None:
            return _mcp_tool_error(request_id, error)
        return _mcp_result(request_id, payload or {})
    return JSONResponse(
        content={
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    print("=" * 60)
    print("UCP Mock Merchant Server v0.7.0 (spec 2026-04-08)")
    print("Profile: http://localhost:8080/.well-known/ucp")
    print("AP2:     /ap2/authorize/{id}, /ap2/mandate-status")
    print("=" * 60)
    uvicorn.run(app, host="0.0.0.0", port=8080, log_level="info")
