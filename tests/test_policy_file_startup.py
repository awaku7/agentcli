"""Startup continues, with tools refused, when the policy file is missing."""

from __future__ import annotations

import json

import pytest

from uagent.runtime import runtime_env, runtime_init, runtime_plugins


@pytest.fixture
def startup_env(monkeypatch):
    monkeypatch.setattr(runtime_env, "validate_startup_env", lambda: ("openai", [], []))
    monkeypatch.setattr(runtime_env, "_maybe_offer_envsec_sync", lambda **_kw: False)
    monkeypatch.setattr(runtime_init, "get_startup_uagent_env_snapshot", lambda: {})


@pytest.mark.parametrize("context", ["cli", "gui", "web", "a2a"])
def test_startup_continues_with_warning_when_policy_file_is_missing(
    tmp_path, monkeypatch, capsys, startup_env, context
) -> None:
    path = tmp_path / "policy.yaml"
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(path))

    runtime_env.validate_or_exit_startup_env(context=context)

    err = capsys.readouterr().err
    assert "[WARN]" in err and str(path) in err
    assert not path.exists()


def test_no_warning_for_existing_or_unset_policy_file(
    tmp_path, monkeypatch, capsys, startup_env
) -> None:
    path = tmp_path / "policy.yaml"
    path.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(path))
    runtime_env.validate_or_exit_startup_env(context="cli")
    monkeypatch.delenv("UAGENT_POLICY_FILE")
    runtime_env.validate_or_exit_startup_env(context="cli")
    assert "UAGENT_POLICY_FILE" not in capsys.readouterr().err


def test_plugins_stay_off_when_policy_is_unavailable(tmp_path, monkeypatch) -> None:
    from uagent.tools import enterprise_policy

    manifest = tmp_path / "plugins" / "demo" / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"name": "demo"}), encoding="utf-8")

    def unavailable():
        raise ValueError("policy file missing")

    monkeypatch.setattr(enterprise_policy, "get_enterprise_policy", unavailable)
    loaded = runtime_plugins.load_plugins_at_startup(
        cwd=str(tmp_path),
        state_dir=str(tmp_path / "state"),
        plugin_dirs=[str(tmp_path / "plugins")],
    )

    assert [item["name"] for item in loaded] == ["demo"]
    assert loaded[0]["enabled"] is False
    assert "policy unavailable" in loaded[0]["policy_denied"]
    assert "activation" not in loaded[0]
