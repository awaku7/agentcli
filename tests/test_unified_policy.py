from __future__ import annotations

from uagent.runtime.policy_engine import Permission, PolicyDecision, UnifiedPolicy
from uagent.tools.enterprise_policy import EnterprisePolicy


def test_unified_policy_combines_permission_and_enterprise_rules(tmp_path):
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text("tools:\n  delete_file: deny\n", encoding="utf-8")
    policy = UnifiedPolicy.from_file(policy_file, permission=Permission.WRITE)

    assert policy.decide("delete_file", {}) is PolicyDecision.DENY
    assert policy.decide("delete_files", {}) is PolicyDecision.DENY
    assert policy.decide("read_file", {}) is PolicyDecision.ALLOW


def test_unified_policy_permission_is_stricter_than_yaml(tmp_path):
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text("tools:\n  create_file: allow\n", encoding="utf-8")
    policy = UnifiedPolicy.from_file(policy_file, permission=Permission.READ_ONLY)

    assert policy.decide("create_file", {}) is PolicyDecision.DENY


def test_revision_changes_when_mcp_server_rules_are_reordered():
    broad = ("https://mcp.example", "allow")
    narrow = ("https://mcp.example/private", "deny")
    url = "https://mcp.example/private"
    first = EnterprisePolicy.from_mapping({"mcp_servers": dict([broad, narrow])})
    second = EnterprisePolicy.from_mapping({"mcp_servers": dict([narrow, broad])})

    assert not first.decide_mcp_server(url).denied
    assert second.decide_mcp_server(url).denied
    assert UnifiedPolicy(first).revision != UnifiedPolicy(second).revision


def test_revision_ignores_order_where_lookup_is_by_name():
    first = EnterprisePolicy.from_mapping({"tools": {"a": "deny", "b": "confirm"}})
    second = EnterprisePolicy.from_mapping({"tools": {"b": "confirm", "a": "deny"}})

    assert UnifiedPolicy(first).revision == UnifiedPolicy(second).revision
