"""ucp_identity_tool

Report whether a business offers account linking via UCP.

Linking itself is not supported yet. The specification's
``dev.ucp.common.identity_linking`` is an OAuth 2.0 authorization code flow with
PKCE against the business's authorization server; it needs a registered client
and a business to try it with. There is no UCP endpoint for it.
"""

from __future__ import annotations

from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .ucp_shared import has_capability, resolve_business_profile

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:ucp_identity"

_CAPABILITY = "dev.ucp.common.identity_linking"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "ucp_identity",
        "description": _(
            "tool.description",
            default=(
                "Check whether a business offers account linking (UCP identity "
                "linking). Accounts cannot be linked from here yet; this only "
                "reports whether the business offers it. Shopping as a guest "
                "needs no linking."
            ),
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "business_url": {
                    "type": "string",
                    "description": _(
                        "param.business_url.description",
                        default="Base URL of the business.",
                    ),
                },
            },
            "required": ["business_url"],
            "additionalProperties": False,
        },
    },
}


def run_tool(args: dict[str, Any]) -> str:
    business_url = str(args.get("business_url") or "").strip()
    if not business_url:
        return make_std_response(
            False,
            "business_url is required.",
            {"error": {"code": "invalid_argument"}},
            status="invalid_args",
        )
    try:
        profile, _version = resolve_business_profile(business_url)
    except Exception as exc:
        return make_std_response(
            False,
            str(exc),
            {"error": {"code": "discovery_failed", "message": str(exc)}},
        )

    offered = has_capability(profile, _CAPABILITY)
    if offered:
        message = _(
            "msg.offered",
            default=(
                "The business offers account linking, but it is not supported "
                "here yet. Shop as a guest, or sign in on the business's own "
                "website."
            ),
        )
    else:
        message = _(
            "msg.not_offered",
            default=(
                "The business does not offer account linking. Shop as a guest, "
                "or sign in on the business's own website."
            ),
        )
    return make_std_response(
        True,
        message,
        {
            "business_url": business_url,
            "offered_by_business": offered,
            "supported": False,
        },
    )
