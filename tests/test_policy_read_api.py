"""Authentication and response of the policy read API, without a Web host."""

from __future__ import annotations

import json

import pytest

from uagent.runtime import policy_read_api
from uagent.runtime.policy_read_api import policy_read_response, policy_read_token

TOKEN = "policy-read-service-token-with-at-least-32-characters"
INSTANCE_ID = "12345678-1234-5678-1234-567812345678"


@pytest.fixture(autouse=True)
def configured(tmp_path, monkeypatch):
    path = tmp_path / "policy.yaml"
    path.write_text("tools: {shell: deny}\n", encoding="utf-8")
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(path))
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("UAGENT_INSTANCE_ID", INSTANCE_ID)
    monkeypatch.setenv("UAGENT_MANAGEMENT_POLICY_READ_TOKEN", TOKEN)
    monkeypatch.delenv("UAGENT_POLICY_LEVEL", raising=False)
    monkeypatch.delenv("UAGENT_ROLE", raising=False)
    return path


def test_token_is_optional_and_must_be_strong_and_unshared(monkeypatch) -> None:
    assert policy_read_token(["", "another-token"]) == TOKEN
    with pytest.raises(ValueError):
        policy_read_token(["another-token", TOKEN])
    for weak in ("x" * 31, "x" * 4097, "a b" * 20, "\u3042" * 40):
        monkeypatch.setenv("UAGENT_MANAGEMENT_POLICY_READ_TOKEN", weak)
        with pytest.raises(ValueError):
            policy_read_token([])
    monkeypatch.setenv("UAGENT_MANAGEMENT_POLICY_READ_TOKEN", " ")
    assert policy_read_token([]) is None
    assert policy_read_response(f"Bearer {TOKEN}", None)[0] == 404


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "",
        TOKEN,
        "Bearer",
        "Bearer ",
        f"Basic {TOKEN}",
        f"Bearer {TOKEN}x",
        "Bearer \u3042",
        "Bearer " + "x" * 5000,
    ],
)
def test_wrong_credentials_are_rejected_before_reading(
    monkeypatch, authorization
) -> None:
    monkeypatch.setattr(
        policy_read_api, "build_policy_view", lambda: pytest.fail("policy was read")
    )
    status, body = policy_read_response(authorization, TOKEN)
    assert status == 401 and body == {"error": "invalid credential"}


def test_response_describes_the_policy(configured) -> None:
    status, body = policy_read_response(f"Bearer {TOKEN}", TOKEN)
    assert status == 200
    assert set(body) == {
        "api_version",
        "instance_id",
        "observed_at",
        "entrypoint",
        "state",
        "source",
        "permission_level",
        "role",
        "rules",
        "warnings",
    }
    assert body["api_version"] == "1" and body["entrypoint"] == "web"
    assert body["instance_id"] == INSTANCE_ID
    assert body["observed_at"].endswith("Z")
    assert body["rules"]["tools"] == [{"key": "shell", "action": "deny"}]
    text = json.dumps(body)
    assert TOKEN not in text and str(configured) not in text


def test_missing_policy_is_a_state_not_an_error(configured) -> None:
    configured.unlink()
    status, body = policy_read_response(f"Bearer {TOKEN}", TOKEN)
    assert status == 200 and body["state"] == "missing" and body["rules"] is None
    assert not configured.exists()


def test_unexpected_failure_hides_details(monkeypatch) -> None:
    def fail():
        raise RuntimeError("secret detail")

    monkeypatch.setattr(policy_read_api, "build_policy_view", fail)
    status, body = policy_read_response(f"Bearer {TOKEN}", TOKEN)
    assert status == 503 and body == {"error": "policy unavailable"}


def test_paired_token_is_used_until_the_environment_sets_one(
    monkeypatch, tmp_path
) -> None:
    from uagent import admin_pairing

    monkeypatch.delenv("UAGENT_MANAGEMENT_POLICY_READ_TOKEN")
    output = tmp_path / "link.json"
    admin_pairing.export_pairing(
        uag_url="http://127.0.0.1:8000",
        admin_url="http://127.0.0.1:8088",
        output=output,
        policy=True,
    )
    paired = json.loads(output.read_text())["policy_bearer"]
    assert policy_read_token(["another-token"]) == paired
    with pytest.raises(ValueError):
        policy_read_token([paired])
    monkeypatch.setenv("UAGENT_MANAGEMENT_POLICY_READ_TOKEN", TOKEN)
    assert policy_read_token([]) == TOKEN
