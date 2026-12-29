"""The policy view reports the configured rules without side effects."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from uagent.runtime.policy_view import build_policy_view, redact_endpoint
from uagent.tools import enterprise_policy


@pytest.fixture
def policy_file(tmp_path, monkeypatch):
    path = tmp_path / "policy.yaml"
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(path))
    monkeypatch.delenv("UAGENT_POLICY_LEVEL", raising=False)
    monkeypatch.delenv("UAGENT_ROLE", raising=False)
    return path


def _view(path, text: str) -> dict:
    path.write_text(text, encoding="utf-8")
    view = build_policy_view()
    json.dumps(view)
    assert path.read_text(encoding="utf-8") == text
    assert str(path) not in json.dumps(view)
    return view


def _codes(view) -> set[str]:
    return {item["code"] for item in view["warnings"]}


@pytest.mark.parametrize("explicit", [True, False])
def test_missing_file_is_reported_and_not_created(
    tmp_path, monkeypatch, policy_file, explicit
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("UAGENT_STATE_DIR", str(state_dir))
    if not explicit:
        monkeypatch.delenv("UAGENT_POLICY_FILE")
    view = build_policy_view()
    assert view["source"] == ("environment" if explicit else "default")
    if explicit:
        assert view["state"] == "missing" and view["rules"] is None
    else:
        # The default file is optional, so its absence is not a problem.
        assert view["state"] == "ok"
        assert view["warnings"] == [{"code": "no_rules"}]
    assert not policy_file.exists() and not state_dir.exists()


def test_vanished_default_file_with_rules_is_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("UAGENT_POLICY_FILE", raising=False)
    path = tmp_path / "enterprise-policy.yaml"
    path.write_text('{"tools": {"shell": "deny"}}', encoding="utf-8")
    enterprise_policy.EnterprisePolicy.from_environment()
    path.unlink()
    assert build_policy_view()["state"] == "missing"


def test_import_and_view_have_no_side_effects_in_a_fresh_process(tmp_path) -> None:
    import os

    env = {**os.environ, "UAGENT_STATE_DIR": str(tmp_path / "state")}
    env.pop("UAGENT_POLICY_FILE", None)
    code = (
        "from uagent.tools import enterprise_policy\n"
        "from uagent.runtime.policy_view import build_policy_view\n"
        "print(build_policy_view()['state'], enterprise_policy._DEFAULT_POLICY)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True
    )
    assert done.stdout.split() == ["ok", "None"], done.stderr
    assert not (tmp_path / "state" / "enterprise-policy.yaml").exists()


def test_view_does_not_change_the_active_policy(policy_file, monkeypatch) -> None:
    active = enterprise_policy.EnterprisePolicy(tools={"shell": "deny"})
    monkeypatch.setattr(enterprise_policy, "_DEFAULT_POLICY", active)
    _view(policy_file, "{}\n")
    assert enterprise_policy._DEFAULT_POLICY is active


def test_rules_are_complete_and_server_order_is_kept(policy_file, monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_POLICY_LEVEL", "read_only")
    monkeypatch.setenv("UAGENT_ROLE", "viewer")
    view = _view(
        policy_file,
        """
tools: {b: {action: deny}, a: confirm}
providers: {openai: deny}
mcp_servers:
  https://z.example/private: deny
  https://a.example: allow
mcp_tools: {"arm:sort": confirm}
network: {default: deny, allowlist: [b.example, a.example]}
credentials: {provider/openai: deny}
skills: {s: deny}
plugins: {p: deny}
roles: {viewer: {tools: {shell: deny}}}
auto_pilot: {tools: {shell: absconfirm}, mcp_tools: {"arm:sort": absconfirm}}
inject_message: {shell: absconfirm}
""",
    )
    assert view["state"] == "ok" and view["warnings"] == []
    assert view["permission_level"] == "read_only" and view["role"] == "viewer"
    rules = view["rules"]
    assert rules["tools"] == [
        {"key": "a", "action": "confirm"},
        {"key": "b", "action": "deny"},
    ]
    assert [item["key"] for item in rules["mcp_servers"]] == [
        "https://z.example/private",
        "https://a.example",
    ]
    assert rules["network"] == {
        "default": "deny",
        "allowlist": ["a.example", "b.example"],
    }
    assert rules["roles"] == [
        {"role": "viewer", "tools": [{"key": "shell", "action": "deny"}]}
    ]
    assert rules["auto_pilot"]["mcp_tools"][0]["key"] == "arm:sort"
    assert rules["inject_message"]["tools"][0]["key"] == "shell"
    for section in ("providers", "mcp_tools", "credentials", "skills", "plugins"):
        assert len(rules[section]) == 1


def test_broken_yaml_reports_the_line_but_not_the_text(policy_file) -> None:
    view = _view(policy_file, "tools:\n  shell: deny\n  secret-value: [\n")
    assert view["state"] == "invalid" and view["rules"] is None
    assert view["warnings"][0]["code"] == "syntax_error"
    assert view["warnings"][0]["line"] >= 3
    assert "secret-value" not in json.dumps(view)


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "tools: {shell: blocked}\n",
            {"code": "unsupported_action", "section": "tools", "key": "shell"},
        ),
        (
            "roles: {viewer: {tools: {shell: no-way}}}\n",
            {
                "code": "unsupported_action",
                "section": "roles.viewer",
                "key": "shell",
            },
        ),
        ("roles: [viewer]\n", {"code": "invalid_structure"}),
        ("- tools\n", {"code": "syntax_error"}),
    ],
)
def test_policy_the_engine_rejects_is_invalid(policy_file, text, expected) -> None:
    view = _view(policy_file, text)
    assert view["state"] == "invalid"
    assert view["warnings"] == [expected]
    with pytest.raises(Exception):
        enterprise_policy.EnterprisePolicy.from_file(policy_file)


def test_unreadable_encoding_is_invalid(policy_file) -> None:
    policy_file.write_bytes(b"\xff\xfe\x00")
    view = build_policy_view()
    assert view["state"] == "invalid" and _codes(view) == {"unreadable"}


@pytest.mark.parametrize(
    "text, expected",
    [
        ("{}\n", {"code": "no_rules"}),
        (
            "tool: {shell: deny}\n",
            {"code": "unknown_section", "section": "tool"},
        ),
        ("tools: [shell]\n", {"code": "ignored_section", "section": "tools"}),
        (
            "auto_pilot: {tools: {shell: absconfrim}}\n",
            {"code": "ignored_entry", "section": "auto_pilot.tools", "key": "shell"},
        ),
        (
            "roles: {viewer: deny}\n",
            {"code": "ignored_entry", "section": "roles", "key": "viewer"},
        ),
        (
            "providers: {OpenAI: deny}\n",
            {"code": "rule_never_matches", "section": "providers", "key": "OpenAI"},
        ),
        (
            "credentials: {provider/OpenAI: deny}\n",
            {
                "code": "rule_never_matches",
                "section": "credentials",
                "key": "provider/OpenAI",
            },
        ),
        (
            "network: {allowlist: [a.example]}\n",
            {"code": "allowlist_without_deny", "section": "network"},
        ),
        (
            "network: {default: block}\n",
            {"code": "unsupported_action", "section": "network", "key": "default"},
        ),
    ],
)
def test_settings_without_effect_are_warned_about(policy_file, text, expected) -> None:
    view = _view(policy_file, text)
    assert view["state"] == "ok"
    assert expected in view["warnings"]


def test_role_and_level_that_do_not_apply(policy_file, monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_ROLE", "auditor")
    monkeypatch.setenv("UAGENT_POLICY_LEVEL", "readonly")
    view = _view(policy_file, "tools: {shell: deny}\n")
    assert _codes(view) == {"role_without_rules", "unsupported_permission_level"}
    # The engine treats an unknown level as read-only.
    assert view["permission_level"] == "read_only"


def test_url_secrets_are_hidden(policy_file) -> None:
    view = _view(
        policy_file,
        """
mcp_servers: {"https://u:hidden1@a.example/x": deny, "https://b.example/?k=hidden2": deny}
network: {default: deny, allowlist: ["u:hidden3@c.example", "d.example#hidden4"]}
"https://u:hidden5@e.example": deny
""",
    )
    text = json.dumps(view)
    assert "hidden" not in text
    assert {"https://***@a.example/x", "https://b.example/?***"} == {
        item["key"] for item in view["rules"]["mcp_servers"]
    }
    never = [w for w in view["warnings"] if w["code"] == "rule_never_matches"]
    assert {w["section"] for w in never} == {"mcp_servers", "network"}


@pytest.mark.parametrize(
    "value, expected",
    [
        ("https://a.example/x", "https://a.example/x"),
        ("https://u:p/w@a.example", "https://***@a.example"),
        ("https://u:p?q@a.example?t=1#f", "https://***@a.example?***"),
        ("u@v://x@a.example", "***@a.example"),
    ],
)
def test_redact_endpoint(value, expected) -> None:
    assert redact_endpoint(value) == expected


def test_policy_deleted_before_the_first_tool_call_is_not_replaced(tmp_path) -> None:
    import os

    env = {**os.environ, "UAGENT_STATE_DIR": str(tmp_path)}
    env.pop("UAGENT_POLICY_FILE", None)
    path = tmp_path / "enterprise-policy.yaml"
    path.write_text('{"tools": {"get_env": "deny"}}\n', encoding="utf-8")
    code = (
        "import pathlib, sys\n"
        "from uagent import tools\n"
        "tools._ensure_loaded()\n"
        "pathlib.Path(sys.argv[1]).unlink()\n"
        "print('RESULT', tools.run_tool('get_env', {'name': 'HOME'}))"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(path)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert "RESULT [tool policy] unified policy error" in done.stdout, done.stderr
    assert not path.exists()
