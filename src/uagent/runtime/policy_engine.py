"""Unified permission decisions built on the existing tool side-effect policy."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict
from enum import IntEnum, StrEnum
from typing import Any

from ..tools.enterprise_policy import EnterprisePolicy
from ..tools.tool_policy import SideEffect, policy_for


class Permission(IntEnum):
    NONE = 0
    READ_ONLY = 1
    PROPOSE_ONLY = 2
    WRITE = 3
    ADMIN = 4

    @classmethod
    def assert_child_allowed(cls, parent: "Permission", child: "Permission") -> None:
        if child > parent:
            raise ValueError(
                f"child permission {child.name} exceeds parent {parent.name}"
            )


class PolicyDecision(StrEnum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


class UnifiedPolicy:
    """Single public policy facade for runtime and enterprise rules."""

    def __init__(
        self,
        enterprise: EnterprisePolicy | None = None,
        permission: Permission | None = None,
    ) -> None:
        self.enterprise = enterprise or EnterprisePolicy()
        self.permission = permission

    @classmethod
    def from_file(
        cls, path: str, *, permission: Permission | None = None
    ) -> "UnifiedPolicy":
        return cls(EnterprisePolicy.from_file(path), permission)

    @classmethod
    def from_environment(cls) -> "UnifiedPolicy":
        return cls(EnterprisePolicy.from_environment(), permission_from_environment())

    @property
    def revision(self) -> str:
        """Opaque digest used to invalidate approvals after policy changes."""
        enterprise = asdict(self.enterprise)
        # The first matching MCP server rule wins, so its order is significant.
        enterprise["mcp_servers"] = list(self.enterprise.mcp_servers.items())
        payload = {
            "enterprise": enterprise,
            "permission": None if self.permission is None else int(self.permission),
            "role": os.environ.get("UAGENT_ROLE", ""),
        }
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), default=str
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def decide(
        self, tool_name: str, args: dict[str, Any] | None = None
    ) -> PolicyDecision:
        args = args or {}
        enterprise = self.enterprise.decide(tool_name, args)
        if enterprise.denied:
            return PolicyDecision.DENY
        if self.permission is None:
            return (
                PolicyDecision.CONFIRM
                if enterprise.requires_confirmation
                else PolicyDecision.ALLOW
            )
        runtime = evaluate_tool(tool_name, args, self.permission)
        if runtime is PolicyDecision.DENY or enterprise.requires_confirmation:
            return (
                PolicyDecision.DENY
                if runtime is PolicyDecision.DENY
                else PolicyDecision.CONFIRM
            )
        return runtime


def permission_from_environment() -> Permission | None:
    """Return the optional process-wide policy level.

    Unset means legacy behavior. Invalid values fail closed to read-only.

    A bound hosted run may declare a permission mode on its run
    scope: ``"plan"`` caps the level at read-only for that run.
    The cap only ever tightens — a run can never raise the level
    above what the process environment configured — and
    ``"default"`` (or no scope) leaves the environment's answer
    exactly as it was.
    """
    import os

    raw = os.environ.get("UAGENT_POLICY_LEVEL")
    level: Permission | None
    if raw is None or not raw.strip():
        level = None
    else:
        try:
            level = Permission[raw.strip().upper()]
        except KeyError:
            level = Permission.READ_ONLY
    try:
        from .identity_context import current_run_scope

        scope = current_run_scope()
    except Exception:
        scope = None
    if scope is not None and scope.permission_mode == "plan":
        if level is None or level > Permission.READ_ONLY:
            level = Permission.READ_ONLY
    return level


def evaluate_tool(
    tool_name: str,
    args: dict[str, Any] | None,
    permission: Permission,
) -> PolicyDecision:
    """Return a conservative decision without prompting the user."""
    if permission <= Permission.NONE:
        return PolicyDecision.DENY

    policy = policy_for(tool_name, args)
    if policy.side_effect is SideEffect.READ_ONLY:
        return PolicyDecision.ALLOW
    if permission <= Permission.READ_ONLY:
        return PolicyDecision.DENY
    if permission == Permission.PROPOSE_ONLY:
        return PolicyDecision.CONFIRM
    if policy.side_effect in {SideEffect.EXTERNAL_SEND, SideEffect.DESTRUCTIVE}:
        return PolicyDecision.CONFIRM
    if policy.requires_confirmation:
        return PolicyDecision.CONFIRM
    return PolicyDecision.ALLOW


__all__ = [
    "Permission",
    "PolicyDecision",
    "evaluate_tool",
    "permission_from_environment",
]
