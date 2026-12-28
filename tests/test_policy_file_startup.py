"""Startup refuses a configured policy file that does not exist."""

from __future__ import annotations

import io
import sys

import pytest

from uagent.runtime import runtime_env


@pytest.mark.parametrize("context", ["cli", "gui", "web", "a2a"])
def test_startup_stops_when_configured_policy_file_is_missing(
    tmp_path, monkeypatch, context
) -> None:
    path = tmp_path / "policy.yaml"
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(path))
    stderr = io.StringIO()
    monkeypatch.setattr(sys, "__stderr__", stderr)
    monkeypatch.setattr(
        runtime_env,
        "validate_startup_env",
        lambda: pytest.fail("the policy file is checked first"),
    )

    with pytest.raises(SystemExit) as stopped:
        runtime_env.validate_or_exit_startup_env(context=context)

    assert stopped.value.code == 2
    assert str(path) in stderr.getvalue()
    assert not path.exists()


def test_policy_check_accepts_existing_or_unset_path(tmp_path, monkeypatch) -> None:
    path = tmp_path / "policy.yaml"
    path.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(path))
    runtime_env.exit_if_policy_file_missing()

    monkeypatch.delenv("UAGENT_POLICY_FILE")
    runtime_env.exit_if_policy_file_missing()
