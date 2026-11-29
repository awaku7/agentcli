"""Fetch reference FX rates from Frankfurter and ExchangeRate-API Open Access."""

from __future__ import annotations

import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.request import Request, urlopen

from .i18n_helper import make_tool_translator

_ = make_tool_translator(__file__)

_TIMEOUT_SECONDS = 10
_MAX_RESPONSE_BYTES = 1_000_000
_MAX_AMOUNT = Decimal("1000000000000")
_MAX_RATE = Decimal("1000000000000")
_CURRENCY_RE = re.compile(r"^[A-Za-z]{3}$", re.ASCII)

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    "external_data": True,
    "x_parallel_safe": True,
    "function": {
        "name": "exchange_rate",
        "description": _(
            "tool.description",
            default=(
                "Get reference foreign-exchange rates from both Frankfurter and "
                "ExchangeRate-API Open Access. Returns each available provider's "
                "rate, its update date/time, and the converted amount. These are "
                "reference rates, not a guaranteed live trading or cash-exchange quote."
            ),
        ),
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "base_currency": {
                    "type": "string",
                    "pattern": "^[A-Za-z]{3}$",
                    "description": _(
                        "param.base_currency.description",
                        default="Three-letter ISO 4217 currency code to convert from, e.g. USD.",
                    ),
                },
                "quote_currency": {
                    "type": "string",
                    "pattern": "^[A-Za-z]{3}$",
                    "description": _(
                        "param.quote_currency.description",
                        default="Three-letter ISO 4217 currency code to convert to, e.g. JPY.",
                    ),
                },
                "amount": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 1000000000000,
                    "description": _(
                        "param.amount.description",
                        default="Amount to convert (default: 1).",
                    ),
                },
            },
            "required": ["base_currency", "quote_currency"],
        },
    },
}


def describe(args: dict[str, Any]) -> str:
    """Describe the two-provider lookup before making external requests."""
    base = str(args.get("base_currency") or "?").strip().upper()
    quote = str(args.get("quote_currency") or "?").strip().upper()
    return _(
        "describe.lookup",
        default="Checking %(base)s to %(quote)s reference rates from two providers",
    ) % {"base": base, "quote": quote}


TOOL_DESCRIBER = describe


def _currency_code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    code = value.strip().upper()
    return code if _CURRENCY_RE.fullmatch(code) else None


def _amount(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or amount < 0 or amount > _MAX_AMOUNT:
        return None
    return amount


def _rate(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("invalid rate")
    try:
        rate = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("invalid rate") from exc
    if not rate.is_finite() or rate <= 0 or rate > _MAX_RATE:
        raise ValueError("invalid rate")
    return rate


def _fetch_json(url: str) -> dict[str, Any]:
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "uag-exchange-rate/1.0",
        },
    )
    with urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
        raw = response.read(_MAX_RESPONSE_BYTES + 1)
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise ValueError("provider response too large")
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("provider returned an invalid response")
    return payload


def _fetch_frankfurter(base: str, quote: str) -> dict[str, Any]:
    payload = _fetch_json(f"https://api.frankfurter.dev/v2/rate/{base}/{quote}")
    if (
        str(payload.get("base", "")).upper() != base
        or str(payload.get("quote", "")).upper() != quote
    ):
        raise ValueError("provider returned a mismatched currency pair")
    rate = _rate(payload.get("rate"))
    as_of = payload.get("date")
    if not isinstance(as_of, str) or not as_of.strip():
        raise ValueError("provider omitted the rate date")
    return {
        "provider": "Frankfurter",
        "source_url": "https://frankfurter.dev/",
        "as_of": as_of[:80],
        "rate": rate,
    }


def _fetch_exchange_rate_api(base: str, quote: str) -> dict[str, Any]:
    payload = _fetch_json(f"https://open.er-api.com/v6/latest/{base}")
    if payload.get("result") != "success":
        raise ValueError("provider reported an unsuccessful response")
    if str(payload.get("base_code", "")).upper() != base:
        raise ValueError("provider returned a mismatched base currency")
    rates = payload.get("rates")
    if not isinstance(rates, dict) or quote not in rates:
        raise ValueError("provider does not have the requested currency")
    rate = _rate(rates[quote])
    as_of = payload.get("time_last_update_utc")
    if not isinstance(as_of, str) or not as_of.strip():
        raise ValueError("provider omitted the update time")
    next_update = payload.get("time_next_update_utc")
    return {
        "provider": "ExchangeRate-API Open Access",
        "source_url": "https://www.exchangerate-api.com/",
        "attribution_required": True,
        "as_of": as_of[:80],
        "next_update": next_update[:80] if isinstance(next_update, str) else None,
        "rate": rate,
    }


def _json_number(value: Decimal) -> int | float:
    rounded = round(float(value), 8)
    return int(rounded) if math.isfinite(rounded) and rounded.is_integer() else rounded


def _provider_result(record: dict[str, Any], amount: Decimal) -> dict[str, Any]:
    rate = record["rate"]
    result = {key: value for key, value in record.items() if key != "rate"}
    result["rate"] = _json_number(rate)
    result["converted_amount"] = _json_number(amount * rate)
    return result


def run_tool(args: dict[str, Any]) -> str:
    """Return both available provider rates, without treating them as live quotes."""
    base = _currency_code(args.get("base_currency"))
    quote = _currency_code(args.get("quote_currency"))
    amount = _amount(args.get("amount", 1))
    if base is None or quote is None:
        return json.dumps(
            {
                "ok": False,
                "error": _(
                    "error.invalid_currency",
                    default="Both currencies must be three-letter ISO 4217 codes, such as USD and JPY.",
                ),
            },
            ensure_ascii=False,
        )
    if amount is None:
        return json.dumps(
            {
                "ok": False,
                "error": _(
                    "error.invalid_amount",
                    default="Amount must be a finite number from 0 to 1,000,000,000,000.",
                ),
            },
            ensure_ascii=False,
        )

    if base == quote:
        result = {
            "provider": "Identity (same currency)",
            "as_of": None,
            "rate": 1,
            "converted_amount": _json_number(amount),
        }
        return json.dumps(
            {
                "ok": True,
                "base_currency": base,
                "quote_currency": quote,
                "amount": _json_number(amount),
                "results": [result],
                "note": _(
                    "info.same_currency",
                    default="The currencies are identical, so no external rate lookup was needed.",
                ),
            },
            ensure_ascii=False,
        )

    providers = (
        (
            "Frankfurter",
            _fetch_frankfurter,
            (base, quote),
            "https://frankfurter.dev/",
        ),
        (
            "ExchangeRate-API Open Access",
            _fetch_exchange_rate_api,
            (base, quote),
            "https://www.exchangerate-api.com/",
        ),
    )
    records: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="fx-rate") as pool:
        futures = [
            pool.submit(fetch, *params) for _name, fetch, params, _url in providers
        ]
        for (provider_name, _fetch, _params, source_url), future in zip(
            providers, futures
        ):
            try:
                records.append(_provider_result(future.result(), amount))
            except Exception:
                # Do not expose raw third-party responses or exception text.
                errors.append(
                    {
                        "provider": provider_name,
                        "source_url": source_url,
                        "error": _(
                            "error.provider_unavailable",
                            default="Rate unavailable from this provider.",
                        ),
                    }
                )

    if not records:
        return json.dumps(
            {
                "ok": False,
                "base_currency": base,
                "quote_currency": quote,
                "amount": _json_number(amount),
                "results": [],
                "errors": errors,
                "error": _(
                    "error.all_sources_failed",
                    default="Neither exchange-rate provider returned a usable rate. Try again later.",
                ),
            },
            ensure_ascii=False,
        )

    return json.dumps(
        {
            "ok": True,
            "base_currency": base,
            "quote_currency": quote,
            "amount": _json_number(amount),
            "results": records,
            "errors": errors,
            "note": _(
                "info.reference_rates",
                default=(
                    "These are provider reference rates, not guaranteed live trading, "
                    "cash-exchange, bank, or card rates. ExchangeRate-API Open Access "
                    "requires attribution; its source link is included in the result."
                ),
            ),
        },
        ensure_ascii=False,
    )
