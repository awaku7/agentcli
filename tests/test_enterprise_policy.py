import pytest

from uagent.tools.enterprise_policy import EnterprisePolicy


def _use_default_policy_path(tmp_path, monkeypatch):
    monkeypatch.delenv("UAGENT_POLICY_FILE", raising=False)
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path))
    return tmp_path / "enterprise-policy.yaml"


def test_tool_policy_actions_and_network_default_deny() -> None:
    policy = EnterprisePolicy.from_mapping(
        {
            "tools": {
                "shell": {"action": "deny"},
                "delete_file": {"action": "confirm"},
            },
            "network": {"default": "deny", "allowlist": ["trusted.example"]},
        }
    )
    assert policy.decide("shell").denied
    assert policy.decide("delete_file").requires_confirmation
    assert policy.decide("http_request", {"url": "https://evil.example"}).denied
    assert not policy.decide(
        "http_request", {"url": "https://trusted.example/api"}
    ).denied


def test_delete_file_policy_alias_applies_to_renamed_tool() -> None:
    policy = EnterprisePolicy.from_mapping(
        {
            "tools": {"delete_file": "deny"},
            "auto_pilot": {"tools": {"delete_file": "absconfirm"}},
        }
    )

    assert policy.decide("delete_files").denied
    assert policy.auto_pilot_requires_confirmation("delete_files")


def test_network_allowlist_uses_host_boundaries_and_ports() -> None:
    policy = EnterprisePolicy.from_mapping(
        {
            "network": {
                "default": "deny",
                "allowlist": ["trusted.example.com"],
            }
        }
    )
    assert not policy.decide(
        "http_request", {"url": "https://trusted.example.com/api"}
    ).denied
    assert not policy.decide(
        "http_request", {"url": "https://api.trusted.example.com/api"}
    ).denied
    assert policy.decide(
        "http_request", {"url": "https://trusted.example.com.attacker.test"}
    ).denied
    assert policy.decide(
        "http_request", {"url": "https://trusted.example.com:8443"}
    ).denied
    assert policy.decide(
        "http_request", {"url": "https://user:pass@trusted.example.com"}
    ).denied


def test_mcp_allowlist_uses_url_scheme_port_and_path_boundaries() -> None:
    policy = EnterprisePolicy.from_mapping(
        {
            "mcp_servers": {
                "https://trusted.example.com/mcp": {"action": "allow"},
                "https://blocked.example.com": {"action": "deny"},
            }
        }
    )
    assert not policy.decide_mcp_server("https://trusted.example.com/mcp/tools").denied
    assert policy.decide_mcp_server("https://trusted.example.com/mcp-evil").denied
    assert policy.decide_mcp_server("http://trusted.example.com/mcp/tools").denied
    assert policy.decide_mcp_server("https://blocked.example.com/api").denied


def test_unknown_action_is_rejected() -> None:
    try:
        EnterprisePolicy.from_mapping({"tools": {"shell": {"action": "maybe"}}})
    except ValueError as exc:
        assert "unsupported policy action" in str(exc)
    else:
        raise AssertionError("invalid action was accepted")


def test_mcp_skill_plugin_and_credential_decisions() -> None:
    policy = EnterprisePolicy.from_mapping(
        {
            "mcp_servers": {
                "trusted.example": {"action": "allow"},
                "evil.example": {"action": "deny"},
            },
            "credentials": {"provider/openai": {"action": "deny"}},
            "skills": {"unsafe": {"action": "deny"}},
            "plugins": {"unknown": {"action": "confirm"}},
        }
    )
    assert policy.decide_mcp_server("https://evil.example/mcp").denied
    assert not policy.decide_mcp_server("https://trusted.example/mcp").denied
    assert policy.decide_credential("provider/openai").denied
    assert policy.decide_skill("unsafe").denied
    assert policy.decide_plugin("unknown").requires_confirmation


def test_role_overrides_tool_policy(monkeypatch) -> None:
    policy = EnterprisePolicy.from_mapping(
        {
            "tools": {"shell": {"action": "allow"}},
            "roles": {"viewer": {"tools": {"shell": {"action": "deny"}}}},
        }
    )
    assert policy.decide("shell", {"role": "viewer"}).denied
    assert not policy.decide("shell", {"role": "admin"}).denied


def test_missing_default_policy_file_means_no_rules(tmp_path, monkeypatch) -> None:
    path = _use_default_policy_path(tmp_path, monkeypatch)
    policy = EnterprisePolicy.from_environment()
    assert not path.exists()
    assert not policy.decide("any_tool").denied
    assert not policy.decide_mcp_server("https://example.test").denied


def test_replace_in_file_preview_and_write_are_not_destructive() -> None:
    from uagent.tools.tool_policy import SideEffect, policy_for

    preview = policy_for("replace_in_file", {"path": "a.txt", "preview": True})
    write = policy_for("replace_in_file", {"path": "a.txt", "preview": False})
    assert preview.side_effect is SideEffect.READ_ONLY
    assert preview.requires_confirmation is False
    assert write.requires_confirmation is False


def test_mcp_tool_level_gate_confirm() -> None:
    policy = EnterprisePolicy.from_mapping(
        {
            "mcp_tools": {
                "physical_vision:arm_sort": {"action": "confirm"},
                "physical_vision:erase": {"action": "deny"},
            }
        }
    )
    # 指定機能は承認が必要
    decision = policy.decide(
        "handle_mcp_v2",
        {"server_name": "physical_vision", "tool_name": "arm_sort"},
    )
    assert decision.requires_confirmation
    assert decision.reason == "mcp_tool:physical_vision:arm_sort"
    # deny 指定は実行不可
    assert policy.decide(
        "handle_mcp_v2",
        {"server_name": "physical_vision", "tool_name": "erase"},
    ).denied
    # 未指定の機能は従来どおり許可
    assert not policy.decide(
        "handle_mcp_v2",
        {"server_name": "physical_vision", "tool_name": "scan_and_judge"},
    ).denied
    # server / tool が欠けている場合は判定しない
    assert not policy.decide("handle_mcp_v2", {"tool_name": "arm_sort"}).denied
    assert not policy.decide("handle_mcp_v2", {"server_name": "physical_vision"}).denied
    # 他ツールには影響しない
    assert not policy.decide("read_file", {"path": "x"}).denied


def test_auto_pilot_absconfirm_supports_mcp_tool_level() -> None:
    policy = EnterprisePolicy.from_mapping(
        {
            "auto_pilot": {
                "mcp_tools": {
                    "physical_vision:arm_sort": "absconfirm",
                },
            }
        }
    )
    assert policy.auto_pilot_requires_confirmation(
        "handle_mcp_v2",
        {"server_name": "physical_vision", "tool_name": "arm_sort"},
    )
    assert not policy.auto_pilot_requires_confirmation(
        "handle_mcp_v2",
        {"server_name": "other", "tool_name": "read"},
    )
    assert not policy.auto_pilot_requires_confirmation(
        "handle_mcp_v2",
        {"server_name": "physical_vision", "tool_name": "scan_and_judge"},
    )


def test_mcp_tool_gate_falls_back_to_tool_level() -> None:
    # tools で handle_mcp_v2 を deny すれば mcp_tools の allow より優先(安全側)
    policy = EnterprisePolicy.from_mapping(
        {
            "tools": {"handle_mcp_v2": {"action": "deny"}},
            "mcp_tools": {"physical_vision:arm_sort": {"action": "confirm"}},
        }
    )
    decision = policy.decide(
        "handle_mcp_v2",
        {"server_name": "physical_vision", "tool_name": "arm_sort"},
    )
    assert decision.denied
    assert decision.reason == "tool:handle_mcp_v2"


_DENY_SHELL = '{"tools": {"shell": "deny"}}\n'


def test_vanished_policy_file_with_rules_is_not_replaced(tmp_path, monkeypatch) -> None:
    path = _use_default_policy_path(tmp_path, monkeypatch)
    path.write_text(_DENY_SHELL, encoding="utf-8")
    assert EnterprisePolicy.from_environment().decide("shell").denied

    path.unlink()
    for _attempt in range(2):
        with pytest.raises(ValueError, match="policy file"):
            EnterprisePolicy.from_environment()
        assert not path.exists()

    path.write_text(_DENY_SHELL, encoding="utf-8")
    assert EnterprisePolicy.from_environment().decide("shell").denied


def test_vanished_policy_file_without_rules_is_accepted(tmp_path, monkeypatch) -> None:
    path = _use_default_policy_path(tmp_path, monkeypatch)
    path.write_text(_DENY_SHELL, encoding="utf-8")
    EnterprisePolicy.from_environment()
    # The operator removes every rule on purpose before the file goes away.
    path.write_text("{}\n", encoding="utf-8")
    EnterprisePolicy.from_environment()

    path.unlink()
    assert not EnterprisePolicy.from_environment().decide("shell").denied
    assert not path.exists()


def test_another_process_does_not_turn_the_rules_off(tmp_path, monkeypatch) -> None:
    import subprocess
    import sys

    path = _use_default_policy_path(tmp_path, monkeypatch)
    path.write_text(_DENY_SHELL, encoding="utf-8")
    assert EnterprisePolicy.from_environment().decide("shell").denied
    path.unlink()

    code = (
        "from uagent.tools.enterprise_policy import get_enterprise_policy as get\n"
        "print(get().decide('shell').denied, flush=True)\n"
        "input()\n"
        "print(get().decide('shell').denied)\n"
    )
    with subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as other:
        assert other.stdout.readline().strip() == "False"
        with pytest.raises(ValueError, match="policy file"):
            EnterprisePolicy.from_environment()
        path.write_text(_DENY_SHELL, encoding="utf-8")
        # The restored rules reach the other process without a restart.
        output, _error = other.communicate("\n", timeout=60)
    assert output.strip() == "True"
    assert EnterprisePolicy.from_environment().decide("shell").denied


def test_explicit_policy_file_must_exist(tmp_path, monkeypatch) -> None:
    path = tmp_path / "sub" / "policy.yaml"
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(path))

    # No earlier load in this process: a fresh process must not create it.
    with pytest.raises(ValueError, match="UAGENT_POLICY_FILE"):
        EnterprisePolicy.from_environment()
    assert not path.parent.exists()

    path.parent.mkdir()
    path.write_text("{}\n", encoding="utf-8")
    assert not EnterprisePolicy.from_environment().decide("shell").denied


@pytest.mark.parametrize("explicit", [True, False])
def test_run_tool_is_denied_after_policy_file_vanishes(
    tmp_path, monkeypatch, explicit
) -> None:
    from uagent import tools

    path = _use_default_policy_path(tmp_path, monkeypatch)
    path.write_text('{"tools": {"get_env": "deny"}}\n', encoding="utf-8")
    if explicit:
        monkeypatch.setenv("UAGENT_POLICY_FILE", str(path))
    calls: list[dict] = []
    monkeypatch.setattr(tools, "_ensure_loaded", lambda: None)
    monkeypatch.setattr(tools, "_emit_tool_trace", lambda *_args: None)
    monkeypatch.setitem(
        tools._RUNNERS, "get_env", lambda args: calls.append(args) or "ran"
    )
    assert "denied by configured policy" in tools.run_tool("get_env", {"name": "X"})

    path.unlink()
    assert "unified policy error" in tools.run_tool("get_env", {"name": "X"})
    assert calls == []
    assert not path.exists()

    # Restoring the file is enough; no restart is needed.
    path.write_text("{}\n", encoding="utf-8")
    assert tools.run_tool("get_env", {"name": "X"}) == "ran"


def test_cached_policy_loads_on_first_use_and_follows_edits(
    tmp_path, monkeypatch
) -> None:
    import os

    from uagent.tools import enterprise_policy

    path = tmp_path / "policy.yaml"
    # "~" must resolve for reloading too, not only for the first load.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("UAGENT_POLICY_FILE", "~/policy.yaml")
    monkeypatch.setattr(enterprise_policy, "_DEFAULT_POLICY", None)
    monkeypatch.setattr(enterprise_policy, "_POLICY_PATH", "")
    monkeypatch.setattr(enterprise_policy, "_POLICY_MTIME", None)
    get_policy = enterprise_policy.get_enterprise_policy

    with pytest.raises(ValueError, match="UAGENT_POLICY_FILE"):
        get_policy()
    path.write_text("{}\n", encoding="utf-8")
    os.utime(path, (1_000, 1_000))
    assert not get_policy().decide("shell").denied

    path.write_text(_DENY_SHELL, encoding="utf-8")
    os.utime(path, (2_000, 2_000))
    assert get_policy().decide("shell").denied
