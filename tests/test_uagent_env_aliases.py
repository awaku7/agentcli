"""UAGENT_ names win over the vendor names they stand for."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from uagent import setup_cli
from uagent.providers import bedrock_api_mode, llm_bedrock_converse, util_providers
from uagent.tools import search_web_tool, ucp_shared


@pytest.fixture()
def aws_config(monkeypatch, tmp_path):
    for name in (
        "UAGENT_BEDROCK_REGION",
        "UAGENT_BEDROCK_PROFILE",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
        "AWS_PROFILE",
        "AWS_DEFAULT_PROFILE",
    ):
        monkeypatch.delenv(name, raising=False)
    config = tmp_path / "config"
    config.write_text(
        "[profile a]\nregion = eu-west-1\n[profile b]\nregion = us-west-2\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    monkeypatch.setitem(sys.modules, "boto3", None)


def test_bedrock_profile_wins_over_aws_profile(aws_config, monkeypatch) -> None:
    monkeypatch.setenv("AWS_PROFILE", "a")
    assert bedrock_api_mode.bedrock_region() == "eu-west-1"
    monkeypatch.setenv("UAGENT_BEDROCK_PROFILE", "b")
    assert bedrock_api_mode.bedrock_region() == "us-west-2"


def test_setup_takes_the_region_of_an_entered_profile(aws_config) -> None:
    missing = setup_cli.missing_bedrock_fields
    assert missing({"UAGENT_BEDROCK_PROFILE": "b"}) == []
    assert missing({"UAGENT_BEDROCK_PROFILE": "other"}) == ["UAGENT_BEDROCK_REGION"]


def test_setup_ignores_the_region_of_a_replaced_profile(
    aws_config, monkeypatch
) -> None:
    monkeypatch.setenv("AWS_PROFILE", "a")
    missing = setup_cli.missing_bedrock_fields
    assert missing({}) == []
    assert missing({"UAGENT_BEDROCK_PROFILE": "new"}) == ["UAGENT_BEDROCK_REGION"]
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    assert missing({"UAGENT_BEDROCK_PROFILE": "new"}) == []


@pytest.mark.parametrize(
    "api_key, expected", [(None, {"profile_name": "b"}), ("k", {})]
)
def test_converse_client_profile(monkeypatch, api_key, expected) -> None:
    calls: list[dict] = []

    def session(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(client=lambda *_a, **_k: object())

    fake = SimpleNamespace(session=SimpleNamespace(Session=session))
    monkeypatch.setitem(sys.modules, "boto3", fake)
    monkeypatch.setattr(
        llm_bedrock_converse, "_install_bedrock_api_key", lambda *_a: None
    )
    llm_bedrock_converse.make_bedrock_converse_client(api_key=api_key, profile="b")
    assert calls == [expected]


@pytest.mark.parametrize(
    "api_key, expected", [(None, {"aws_profile": "b"}), ("k", {"api_key": "k"})]
)
def test_messages_client_profile(monkeypatch, api_key, expected) -> None:
    monkeypatch.setenv("UAGENT_BEDROCK_PROFILE", "b")
    monkeypatch.setitem(
        sys.modules, "anthropic", SimpleNamespace(AnthropicBedrock=object)
    )
    monkeypatch.setattr(util_providers, "_provider_api_key", lambda *_a: api_key)
    monkeypatch.setattr(
        util_providers, "_construct_anthropic_client", lambda _cls, **kwargs: kwargs
    )
    client = util_providers._make_anthropic_bedrock_client(
        region="", core=SimpleNamespace()
    )
    assert client == expected


def test_search_web_ssl_setting(monkeypatch) -> None:
    monkeypatch.delenv("UAGENT_DDG_SSL_VERIFY", raising=False)
    monkeypatch.setenv("DDG_SSL_VERIFY", "0")
    assert search_web_tool._ssl_verify_setting() is False
    monkeypatch.setenv("UAGENT_DDG_SSL_VERIFY", "1")
    assert search_web_tool._ssl_verify_setting() is True


@pytest.mark.parametrize(
    "name, read",
    [
        ("UCP_AGENT_PROFILE_URL", ucp_shared._get_agent_profile_url),
        ("UCP_PAYMENT_CREDENTIAL_TOKEN", ucp_shared._get_payment_credential_token),
        ("UCP_DEFAULT_KEY_FILE", ucp_shared._get_key_file),
    ],
)
def test_ucp_settings(monkeypatch, name, read) -> None:
    monkeypatch.delenv(f"UAGENT_{name}", raising=False)
    monkeypatch.setenv(name, "old")
    assert read() == "old"
    monkeypatch.setenv(f"UAGENT_{name}", "new")
    assert read() == "new"


def test_ucp_cache_ttl(monkeypatch) -> None:
    monkeypatch.delenv("UAGENT_UCP_CACHE_TTL", raising=False)
    monkeypatch.delenv("UCP_CACHE_TTL", raising=False)
    assert ucp_shared._cache_ttl() == 300
    monkeypatch.setenv("UCP_CACHE_TTL", "60")
    assert ucp_shared._cache_ttl() == 60
    monkeypatch.setenv("UAGENT_UCP_CACHE_TTL", "10")
    assert ucp_shared._cache_ttl() == 10
    monkeypatch.setenv("UAGENT_UCP_CACHE_TTL", "invalid")
    assert ucp_shared._cache_ttl() == 300
