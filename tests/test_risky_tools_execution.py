from __future__ import annotations

import json

import pytest

from uagent.tools.fetch_url_tool import run_tool as fetch_url
from uagent.tools.get_geoip_tool import run_tool as get_geoip
from uagent.tools.search_web_tool import run_tool as search_web


def _loads(s: str) -> dict:
    obj = json.loads(s)
    assert isinstance(obj, dict)
    return obj


def test_get_geoip_smoke() -> None:
    out = get_geoip({"format": "json"})
    payload = _loads(out)

    if payload.get("ok") is False:
        assert payload.get("msg")
        return

    assert payload


def test_fetch_url_smoke() -> None:
    out = fetch_url({"url": "https://example.com"})
    assert isinstance(out, str)

    if out.startswith("{"):
        payload = _loads(out)
        if payload.get("ok") is False:
            assert payload.get("msg")
            return
        assert payload.get("ok") is True
        data = payload.get("d")
        assert isinstance(data, dict)
        assert "Example Domain" in str(data.get("content") or "")
        return

    assert "Example Domain" in out


def test_search_web_smoke() -> None:
    out = search_web({"query": "example.com", "max_results": 3, "q": "", "n": 0})
    payload = _loads(out)

    if payload.get("ok") is False:
        assert payload.get("msg")
        return

    data = payload.get("d")
    assert isinstance(data, dict)
    results = data.get("results")
    assert isinstance(results, list)

    if not results:
        return

    first = results[0]
    assert isinstance(first, dict)
    assert any(k in first for k in ("title", "link", "snippet"))


@pytest.mark.skip(reason="External process/GUI dependent")
def test_playwright_inspector_skipped() -> None:
    raise AssertionError("should not run")
