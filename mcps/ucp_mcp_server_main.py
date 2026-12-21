"""UCP MCP Server — wraps UCP REST API as MCP tools.

Usage:
  python ucp_mcp_server_main.py --business-url https://example.shop --port 8100

Or via stdio (for MCP host integration):
  python ucp_mcp_server_main.py --business-url https://example.shop --transport stdio
"""

import argparse
import json
import sys
import os
from typing import Any

# Add the src layout to the path so ucp_shared can be imported as part
# of the uagent package (it uses package-relative imports, so importing
# it as a top-level module fails). When uagent is installed this path
# simply does not take precedence over the installed package.
_src_dir = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
)
if _src_dir not in sys.path:
    sys.path.insert(0, _src_dir)

from uagent.tools.ucp_shared import (  # noqa: E402
    build_payment_instrument,
    convert_line_items,
    discover_business,
    resolve_business_profile,
    ucp_request,
)


def _discover_and_get_profile(business_url: str) -> dict[str, Any]:
    """Discover the business profile at the selected protocol version.

    Applies the same version selection as the native tools: when the
    business's current version is not mutually supported but an older
    ``supported_versions`` leaf is, the leaf profile is used, so the
    tools are built from a single-version snapshot this platform can
    actually negotiate.
    """
    root_profile = discover_business(business_url)
    profile, _version = resolve_business_profile(business_url, root_profile)
    return profile


def _build_mcp_tools(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Build MCP tool definitions from business capabilities."""
    caps = profile.get("ucp", {}).get("capabilities", {})
    tools = []

    cap_to_tool = {
        "dev.ucp.shopping.catalog.search": [
            {
                "name": "ucp_catalog_search",
                "description": "Search product catalog",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search query"},
                        "currency": {"type": "string", "description": "Currency code"},
                    },
                    "required": ["query"],
                },
            }
        ],
        "dev.ucp.shopping.catalog.lookup": [
            {
                "name": "ucp_catalog_lookup",
                "description": "Lookup product details by ID",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "item_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Item IDs",
                        },
                    },
                    "required": ["item_ids"],
                },
            }
        ],
        "dev.ucp.shopping.cart": [
            {
                "name": "ucp_cart_create",
                "description": "Create a shopping cart",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "line_items": {
                            "type": "array",
                            "items": {"type": "object"},
                            "description": "Cart items",
                        },
                        "currency": {"type": "string"},
                    },
                    "required": ["line_items"],
                },
            }
        ],
        "dev.ucp.shopping.checkout": [
            {
                "name": "ucp_checkout_create",
                "description": "Create a checkout session",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "cart_id": {"type": "string"},
                        "currency": {"type": "string"},
                    },
                    "required": ["cart_id"],
                },
            },
            {
                "name": "ucp_checkout_complete",
                "description": "Complete a checkout session with payment",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "checkout_id": {
                            "type": "string",
                            "description": "Checkout session ID",
                        },
                        "payment_handler_id": {
                            "type": "string",
                            "description": "Payment handler ID from the business profile",
                        },
                        "payment_token": {
                            "type": "string",
                            "description": "Non-secret credential token only; "
                            "when omitted, UCP_PAYMENT_CREDENTIAL_TOKEN is used",
                        },
                        "payment_type": {
                            "type": "string",
                            "description": "Payment instrument type (default 'card')",
                        },
                    },
                    "required": ["checkout_id", "payment_handler_id"],
                },
            },
        ],
        "dev.ucp.shopping.order": [
            {
                "name": "ucp_order_get",
                "description": "Get order details by ID",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "order_id": {"type": "string", "description": "Order ID"},
                    },
                    "required": ["order_id"],
                },
            }
        ],
    }

    for cap_name, tool_defs in cap_to_tool.items():
        if cap_name in caps:
            tools.extend(tool_defs)

    # Add a generic tool
    tools.append(
        {
            "name": "ucp_get_profile",
            "description": "Get the UCP business profile",
            "inputSchema": {"type": "object", "properties": {}},
        }
    )

    return tools


# MCP protocol handlers
async def handle_mcp_request(
    request: dict[str, Any], business_url: str, profile: dict[str, Any]
) -> dict[str, Any]:
    """Handle an MCP request."""
    method = request.get("method", "")
    req_id = request.get("id")

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ucp-mcp-server", "version": "0.5.0"},
            },
        }

    if method == "tools/list":
        tools = _build_mcp_tools(profile)
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}

    if method == "tools/call":
        tool_name = request.get("params", {}).get("name", "")
        tool_args = request.get("params", {}).get("arguments", {})

        try:
            if tool_name == "ucp_catalog_search":
                body: dict[str, Any] = {"query": tool_args.get("query", "")}
                if tool_args.get("currency"):
                    body["currency"] = tool_args["currency"]
                result = ucp_request(
                    business_url,
                    "catalog/search",
                    body=body,
                    profile=profile,
                )
            elif tool_name == "ucp_catalog_lookup":
                result = ucp_request(
                    business_url,
                    "catalog/lookup",
                    body={"ids": tool_args.get("item_ids", [])},
                    profile=profile,
                )
            elif tool_name == "ucp_cart_create":
                body = {
                    "line_items": convert_line_items(tool_args.get("line_items", []))
                }
                if tool_args.get("currency"):
                    body["currency"] = tool_args["currency"]
                result = ucp_request(
                    business_url,
                    "carts",
                    method="POST",
                    body=body,
                    profile=profile,
                    idempotent=True,
                )
            elif tool_name == "ucp_checkout_create":
                body = {"cart_id": tool_args.get("cart_id", "")}
                if tool_args.get("currency"):
                    body["currency"] = tool_args["currency"]
                result = ucp_request(
                    business_url,
                    "checkout-sessions",
                    method="POST",
                    body=body,
                    profile=profile,
                    idempotent=True,
                )
            elif tool_name == "ucp_checkout_complete":
                # Same spec shape as the native ucp_checkout complete:
                # payment.instruments built by the shared helper, which
                # fails closed before any request when the handler or
                # the credential token is missing.
                instrument = build_payment_instrument(
                    tool_args.get("payment_handler_id"),
                    token=tool_args.get("payment_token"),
                    instrument_type=tool_args.get("payment_type") or "card",
                )
                result = ucp_request(
                    business_url,
                    "checkout-sessions/{id}/complete".format(
                        id=tool_args.get("checkout_id", "")
                    ),
                    method="POST",
                    body={"payment": {"instruments": [instrument]}},
                    profile=profile,
                    idempotent=True,
                )
            elif tool_name == "ucp_order_get":
                # The 2026-04-08 specification has no list-orders
                # operation; orders are fetched individually by ID,
                # as the native ucp_order tool does.
                result = ucp_request(
                    business_url,
                    "orders/{id}".format(id=tool_args.get("order_id", "")),
                    method="GET",
                    profile=profile,
                )
            elif tool_name == "ucp_get_profile":
                result = profile
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32601,
                        "message": f"Tool not found: {tool_name}",
                    },
                }

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result, indent=2)}]
                },
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(e)},
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio(business_url: str):
    """Run MCP server over stdio."""
    import asyncio

    profile = _discover_and_get_profile(business_url)

    async def _handle_stdin():
        loop = asyncio.get_event_loop()
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                break
            try:
                request = json.loads(line)
                response = await handle_mcp_request(request, business_url, profile)
                sys.stdout.write(json.dumps(response) + "\\n")
                sys.stdout.flush()
            except json.JSONDecodeError:
                pass

    asyncio.run(_handle_stdin())


def run_sse(business_url: str, port: int):
    """Run MCP server over SSE (HTTP)."""
    import asyncio
    from http.server import HTTPServer, BaseHTTPRequestHandler

    profile = _discover_and_get_profile(business_url)

    class MCPHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                request = json.loads(body)
                response = asyncio.run(
                    handle_mcp_request(request, business_url, profile)
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(response).encode())
            except Exception as e:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode())

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"UCP MCP Server running. Use POST with JSON-RPC.")

        def log_message(self, format, *args):
            pass  # Suppress logs

    server = HTTPServer(("0.0.0.0", port), MCPHandler)
    print(f"UCP MCP Server running on http://0.0.0.0:{port}")
    print(f"Business: {business_url}")
    print(
        f"Capabilities: {list(profile.get('ucp', {}).get('capabilities', {}).keys())}"
    )
    server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="UCP MCP Server")
    parser.add_argument("--business-url", required=True, help="UCP Business URL")
    parser.add_argument("--port", type=int, default=8100, help="HTTP port (SSE mode)")
    parser.add_argument(
        "--transport", choices=["stdio", "sse"], default="sse", help="MCP transport"
    )
    args = parser.parse_args()

    if args.transport == "stdio":
        run_stdio(args.business_url)
    else:
        run_sse(args.business_url, args.port)
