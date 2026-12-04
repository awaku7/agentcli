"""Tests for the two-source exchange-rate tool."""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from uagent.tools import exchange_rate_tool


def test_i18n_catalog_has_every_supported_target_locale():
    catalog_path = (
        Path(__file__).parents[1] / "src/uagent/tools/exchange_rate_tool.json"
    )
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    required_keys = {
        "tool.description",
        "param.base_currency.description",
        "param.quote_currency.description",
        "param.amount.description",
        "describe.lookup",
        "error.invalid_currency",
        "error.invalid_amount",
        "error.provider_unavailable",
        "error.all_sources_failed",
        "info.same_currency",
        "info.reference_rates",
    }

    assert len(catalog) == 37
    assert "en" not in catalog
    for language, translations in catalog.items():
        assert required_keys <= translations.keys(), language
        assert all(translations[key].strip() for key in required_keys), language
        assert "USD" in translations["param.base_currency.description"], language
        assert "JPY" in translations["param.quote_currency.description"], language


def test_tool_spec_is_external_and_has_strict_currency_inputs():
    assert exchange_rate_tool.TOOL_SPEC["external_data"] is True
    function = exchange_rate_tool.TOOL_SPEC["function"]
    assert function["name"] == "exchange_rate"
    parameters = function["parameters"]
    assert parameters["additionalProperties"] is False
    assert parameters["required"] == ["base_currency", "quote_currency"]
    assert parameters["properties"]["base_currency"]["pattern"] == "^[A-Za-z]{3}$"
    assert parameters["properties"]["quote_currency"]["pattern"] == "^[A-Za-z]{3}$"


def test_run_tool_returns_both_provider_rates_and_amount(monkeypatch):
    monkeypatch.setattr(
        exchange_rate_tool,
        "_fetch_frankfurter",
        lambda base, quote: {
            "provider": "Frankfurter",
            "source_url": "https://frankfurter.dev/",
            "as_of": "2026-11-27",
            "rate": Decimal("159.44"),
        },
    )
    monkeypatch.setattr(
        exchange_rate_tool,
        "_fetch_exchange_rate_api",
        lambda base, quote: {
            "provider": "ExchangeRate-API Open Access",
            "source_url": "https://www.exchangerate-api.com/",
            "attribution_required": True,
            "as_of": "Fri, 27 Nov 2026 00:00:00 +0000",
            "rate": Decimal("159.52"),
        },
    )

    result = json.loads(
        exchange_rate_tool.run_tool(
            {"base_currency": "usd", "quote_currency": "jpy", "amount": 5}
        )
    )

    assert result["ok"] is True
    assert result["d"]["base_currency"] == "USD"
    assert result["d"]["quote_currency"] == "JPY"
    assert [item["provider"] for item in result["d"]["results"]] == [
        "Frankfurter",
        "ExchangeRate-API Open Access",
    ]
    assert [item["converted_amount"] for item in result["d"]["results"]] == [
        797.2,
        797.6,
    ]
    assert result["d"]["results"][1]["attribution_required"] is True
    assert result["d"]["errors"] == []


def test_run_tool_returns_partial_results_if_one_provider_fails(monkeypatch):
    monkeypatch.setattr(
        exchange_rate_tool,
        "_fetch_frankfurter",
        lambda *_: {
            "provider": "Frankfurter",
            "as_of": "2026-11-27",
            "rate": Decimal("1.25"),
        },
    )

    def unavailable(*_args):
        raise OSError("do not leak provider exception")

    monkeypatch.setattr(exchange_rate_tool, "_fetch_exchange_rate_api", unavailable)
    result = json.loads(
        exchange_rate_tool.run_tool({"base_currency": "EUR", "quote_currency": "USD"})
    )

    assert result["ok"] is True
    assert len(result["d"]["results"]) == 1
    assert result["d"]["results"][0]["converted_amount"] == 1.25
    assert result["d"]["errors"][0]["provider"] == "ExchangeRate-API Open Access"
    assert result["d"]["errors"][0]["source_url"] == "https://www.exchangerate-api.com/"
    assert "do not leak" not in json.dumps(result)


def test_run_tool_reports_failure_when_both_sources_fail(monkeypatch):
    def unavailable(*_args):
        raise OSError("provider offline")

    monkeypatch.setattr(exchange_rate_tool, "_fetch_frankfurter", unavailable)
    monkeypatch.setattr(exchange_rate_tool, "_fetch_exchange_rate_api", unavailable)
    result = json.loads(
        exchange_rate_tool.run_tool({"base_currency": "USD", "quote_currency": "JPY"})
    )

    assert result["ok"] is False
    assert result["d"]["results"] == []
    assert len(result["d"]["errors"]) == 2
    assert "provider offline" not in json.dumps(result)


@pytest.mark.parametrize(
    "args",
    [
        {"base_currency": "US", "quote_currency": "JPY"},
        {"base_currency": "US$", "quote_currency": "JPY"},
        {"base_currency": "USD", "quote_currency": ""},
        {"base_currency": "USD", "quote_currency": "JPY", "amount": -1},
        {"base_currency": "USD", "quote_currency": "JPY", "amount": float("nan")},
        {"base_currency": "USD", "quote_currency": "JPY", "amount": True},
    ],
)
def test_run_tool_rejects_invalid_input_without_network(monkeypatch, args):
    def should_not_run(*_args):
        raise AssertionError("network provider should not be called")

    monkeypatch.setattr(exchange_rate_tool, "_fetch_frankfurter", should_not_run)
    monkeypatch.setattr(exchange_rate_tool, "_fetch_exchange_rate_api", should_not_run)

    result = json.loads(exchange_rate_tool.run_tool(args))
    assert result["ok"] is False
    assert result["msg"]


def test_run_tool_same_currency_does_not_call_providers(monkeypatch):
    def should_not_run(*_args):
        raise AssertionError("same currency requires no provider request")

    monkeypatch.setattr(exchange_rate_tool, "_fetch_frankfurter", should_not_run)
    monkeypatch.setattr(exchange_rate_tool, "_fetch_exchange_rate_api", should_not_run)

    result = json.loads(
        exchange_rate_tool.run_tool(
            {"base_currency": "jpy", "quote_currency": "JPY", "amount": 125}
        )
    )
    assert result["ok"] is True
    assert result["d"]["results"][0]["rate"] == 1
    assert result["d"]["results"][0]["converted_amount"] == 125


@pytest.mark.parametrize(
    "fetcher,base,quote,payload,expected_rate,expected_as_of",
    [
        (
            exchange_rate_tool._fetch_frankfurter,
            "USD",
            "JPY",
            {"base": "USD", "quote": "JPY", "date": "2026-11-27", "rate": 159.44},
            159.44,
            "2026-11-27",
        ),
        (
            exchange_rate_tool._fetch_exchange_rate_api,
            "USD",
            "JPY",
            {
                "result": "success",
                "base_code": "USD",
                "time_last_update_utc": "Fri, 27 Nov 2026 00:00:00 +0000",
                "time_next_update_utc": "Sat, 28 Nov 2026 00:00:00 +0000",
                "rates": {"JPY": 159.52},
            },
            159.52,
            "Fri, 27 Nov 2026 00:00:00 +0000",
        ),
    ],
)
def test_provider_parsers_extract_expected_fields(
    monkeypatch, fetcher, base, quote, payload, expected_rate, expected_as_of
):
    class _FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            return json.dumps(payload).encode("utf-8")

    requests = []

    def fake_urlopen(request, timeout):
        requests.append((request.full_url, timeout))
        return _FakeResponse()

    monkeypatch.setattr(exchange_rate_tool, "urlopen", fake_urlopen)
    record = fetcher(base, quote)

    assert record["rate"] == Decimal(str(expected_rate))
    assert record["as_of"] == expected_as_of
    assert len(requests) == 1
    assert requests[0][1] == exchange_rate_tool._TIMEOUT_SECONDS
    assert requests[0][0].startswith("https://")


def test_describe_uses_localized_template(monkeypatch):
    monkeypatch.setattr(
        exchange_rate_tool, "_", lambda _key, default, **_kwargs: default
    )
    assert "USD to JPY" in exchange_rate_tool.describe(
        {"base_currency": "usd", "quote_currency": "jpy"}
    )
