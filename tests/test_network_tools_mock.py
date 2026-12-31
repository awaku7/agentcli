from __future__ import annotations

import json

import pytest


def test_fetch_url_success_with_mocked_urlopen(monkeypatch: pytest.MonkeyPatch) -> None:
    from uagent.tools import fetch_url_tool

    class DummyResp:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, _n: int) -> bytes:
            return b"hello"

    monkeypatch.setattr(fetch_url_tool, "urlopen", lambda _req: DummyResp())

    out = fetch_url_tool.run_tool({"url": "https://example.com"})
    payload = json.loads(out)
    assert payload["ok"] is True
    assert payload["d"]["content"] == "hello"


def test_fetch_url_fallback_latin1_decode(monkeypatch: pytest.MonkeyPatch) -> None:
    from uagent.tools import fetch_url_tool

    class DummyResp:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, _n: int) -> bytes:
            return b"\xff"

    monkeypatch.setattr(fetch_url_tool, "urlopen", lambda _req: DummyResp())

    out = fetch_url_tool.run_tool({"url": "https://example.com"})
    assert json.loads(out)["d"]["content"] == "ÿ"


def test_fetch_url_json_parse_failure_reports_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import fetch_url_tool

    body = json.dumps({"info": {"description": "x" * 500}}).encode()

    class StreamResp:
        def __init__(self) -> None:
            self._buf = body

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, n: int = -1) -> bytes:
            if n is None or n < 0:
                chunk, self._buf = self._buf, b""
                return chunk
            chunk, self._buf = self._buf[:n], self._buf[n:]
            return chunk

    monkeypatch.setattr(fetch_url_tool, "urlopen", lambda _req: StreamResp())

    out = fetch_url_tool.run_tool(
        {"url": "https://example.com/x.json", "extract": "json", "maxb": 100}
    )
    payload = json.loads(out)
    assert payload["ok"] is False
    assert "json parse failed" in payload["msg"]
    assert "received 100 bytes" in payload["msg"]
    assert "truncated=yes" in payload["msg"]


def test_fetch_url_no_truncation_probe_outside_json_parse_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import fetch_url_tool

    class CountingResp:
        def __init__(self, body: bytes) -> None:
            self._buf = body
            self.reads: list[int] = []

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, n: int = -1) -> bytes:
            self.reads.append(n)
            if n is None or n < 0:
                chunk, self._buf = self._buf, b""
                return chunk
            chunk, self._buf = self._buf[:n], self._buf[n:]
            return chunk

    # head mode at exactly maxb: no probe read.
    head_resp = CountingResp(b"x" * 100)
    monkeypatch.setattr(fetch_url_tool, "urlopen", lambda _req: head_resp)
    out = fetch_url_tool.run_tool(
        {"url": "https://example.com", "extract": "head", "maxb": 100}
    )
    assert json.loads(out)["ok"] is True
    assert head_resp.reads == [100]

    # Successful JSON at exactly maxb: no probe read either.
    body = json.dumps({"a": 1}).encode()
    body = body + b" " * (100 - len(body))
    json_resp = CountingResp(body)
    monkeypatch.setattr(fetch_url_tool, "urlopen", lambda _req: json_resp)
    out = fetch_url_tool.run_tool(
        {"url": "https://example.com/x.json", "extract": "json", "maxb": 100}
    )
    assert json.loads(out)["ok"] is True
    assert json_resp.reads == [100]


def test_fetch_url_json_default_maxb_reads_past_4000_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import fetch_url_tool

    body = json.dumps({"info": {"version": "1.2.3", "pad": "x" * 6000}}).encode()

    class StreamResp:
        def __init__(self) -> None:
            self._buf = body

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, n: int = -1) -> bytes:
            if n is None or n < 0:
                chunk, self._buf = self._buf, b""
                return chunk
            chunk, self._buf = self._buf[:n], self._buf[n:]
            return chunk

    monkeypatch.setattr(fetch_url_tool, "urlopen", lambda _req: StreamResp())

    out = fetch_url_tool.run_tool(
        {"url": "https://example.com/x.json", "extract": "json", "ptr": "/info/version"}
    )
    payload = json.loads(out)
    assert payload["ok"] is True
    assert payload["d"]["content"] == '"1.2.3"'


def test_fetch_url_returns_json_error_on_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import fetch_url_tool

    def boom(_req):
        raise RuntimeError("network down")

    monkeypatch.setattr(fetch_url_tool, "urlopen", boom)

    out = fetch_url_tool.run_tool({"url": "https://example.com"})
    payload = json.loads(out)
    assert payload["ok"] is False
    assert "network down" in payload["msg"]


def test_search_web_missing_query_returns_error_json() -> None:
    from uagent.tools import search_web_tool

    out = search_web_tool.run_tool({"query": "", "q": ""})
    payload = json.loads(out)
    assert payload["ok"] is False
    assert "query" in payload["msg"]


def test_search_web_uses_alias_and_parses_n(monkeypatch: pytest.MonkeyPatch) -> None:
    from uagent.tools import search_web_tool

    called: list[tuple[str, int]] = []

    def fake_search_web(query: str, max_results: int):
        called.append((query, max_results))
        return [{"title": "t", "href": "u", "text": "s"}]

    monkeypatch.setattr(search_web_tool, "search_web", fake_search_web)

    out = search_web_tool.run_tool({"query": "", "q": "abc", "n": "3"})
    payload = json.loads(out)

    assert called == [("abc", 3)]
    assert payload["ok"] is True
    assert isinstance(payload["d"].get("results"), list)
    assert payload["d"]["results"][0]["title"] == "t"


def test_search_web_returns_error_json_on_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import search_web_tool

    def boom(_q: str, _n: int):
        raise RuntimeError("ddg failed")

    monkeypatch.setattr(search_web_tool, "search_web", boom)

    out = search_web_tool.run_tool({"query": "abc", "max_results": 2})
    payload = json.loads(out)
    assert payload["ok"] is False
    assert "ddg failed" in payload["msg"]


def test_get_geoip_json_output_from_mocked_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import get_geoip_tool

    sample = {
        "ip": "1.2.3.4",
        "city": "Tokyo",
        "region": "Tokyo",
        "country": "JP",
        "loc": "35,139",
        "org": "ASX",
        "postal": "100-0001",
        "timezone": "Asia/Tokyo",
    }
    monkeypatch.setattr(
        get_geoip_tool, "fetch_url_run", lambda _args: json.dumps(sample)
    )

    out = get_geoip_tool.run_tool({})
    payload = json.loads(out)

    assert payload["ok"] is True
    assert payload["d"]["ip"] == "1.2.3.4"
    assert payload["d"]["country"] == "JP"


def test_get_geoip_parses_payload_after_prefix_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import get_geoip_tool

    raw = 'meta line\n{"ip":"1.1.1.1","country":"JP"}'
    monkeypatch.setattr(get_geoip_tool, "fetch_url_run", lambda _args: raw)

    out = get_geoip_tool.run_tool({})
    payload = json.loads(out)
    assert payload["ok"] is True
    assert payload["d"]["ip"] == "1.1.1.1"


def test_get_geoip_returns_parse_error_with_raw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.tools import get_geoip_tool

    monkeypatch.setattr(get_geoip_tool, "fetch_url_run", lambda _args: "not-json")

    out = get_geoip_tool.run_tool({})
    payload = json.loads(out)
    assert payload["ok"] is False
    assert "not-json" in payload["msg"]


def test_get_geoip_local_result_includes_configured_dataset_attribution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from uagent.tools import get_geoip_tool

    record = {
        "country": {"iso_code": "JP", "names": {"en": "Japan"}},
        "city": {"names": {"en": "Tokyo"}},
        "location": {"latitude": 35.68, "longitude": 139.69},
    }
    reader = SimpleNamespace(get=lambda _ip: record)
    monkeypatch.setattr(get_geoip_tool, "_get_mmdb_reader", lambda: reader)
    monkeypatch.setattr(
        get_geoip_tool,
        "env_get",
        lambda name: (
            "DB-IP Lite by DB-IP.com (CC BY 4.0)"
            if name == "UAGENT_GEOIP_DB_ATTRIBUTION"
            else ""
        ),
    )

    result = get_geoip_tool._lookup_local("203.0.113.1")

    assert result is not None
    assert result["source"] == "DB-IP Lite by DB-IP.com (CC BY 4.0)"


def test_fetch_url_extract_text_from_html(monkeypatch: pytest.MonkeyPatch) -> None:
    from uagent.tools import fetch_url_tool

    class DummyHeaders:
        def get_content_charset(self):
            return "utf-8"

    class DummyResp:
        headers = DummyHeaders()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, _n: int) -> bytes:
            return b"<html><body><main><h1>Hello</h1><p>World</p></main></body></html>"

    monkeypatch.setattr(fetch_url_tool, "urlopen", lambda _req: DummyResp())

    out = fetch_url_tool.run_tool({"url": "https://example.com", "extract": "text"})
    assert json.loads(out)["d"]["content"] == "Hello\nWorld"


def test_fetch_url_extract_text_with_selector(monkeypatch: pytest.MonkeyPatch) -> None:
    from uagent.tools import fetch_url_tool

    class DummyHeaders:
        def get_content_charset(self):
            return "utf-8"

    class DummyResp:
        headers = DummyHeaders()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, _n: int) -> bytes:
            return b"<html><body><main><h1>Hello</h1><p>World</p></main></body></html>"

    monkeypatch.setattr(fetch_url_tool, "urlopen", lambda _req: DummyResp())

    out = fetch_url_tool.run_tool(
        {"url": "https://example.com", "extract": "text", "selector": "h1"}
    )
    assert json.loads(out)["d"]["content"] == "Hello"


def test_fetch_url_extract_json_with_pointer(monkeypatch: pytest.MonkeyPatch) -> None:
    from uagent.tools import fetch_url_tool

    class DummyHeaders:
        def get_content_charset(self):
            return "utf-8"

    class DummyResp:
        headers = DummyHeaders()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, _n: int) -> bytes:
            return b'{"a":{"b":[{"c":1},{"c":2}]}}'

    monkeypatch.setattr(fetch_url_tool, "urlopen", lambda _req: DummyResp())

    out = fetch_url_tool.run_tool(
        {
            "url": "https://example.com",
            "extract": "json",
            "json_pointer": "/a/b/1/c",
        }
    )
    assert json.loads(out)["d"]["content"] == "2"


def test_fetch_url_extract_markdown(monkeypatch: pytest.MonkeyPatch) -> None:
    from uagent.tools import fetch_url_tool

    class DummyHeaders:
        def get_content_charset(self):
            return "utf-8"

    class DummyResp:
        headers = DummyHeaders()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, _n: int) -> bytes:
            return b"<html><body><main><h1>Hello</h1><p>World with <a href='http://link'>link</a> and <strong>bold</strong></p><ul><li>item 1</li><li>item 2</li></ul></main></body></html>"

    monkeypatch.setattr(fetch_url_tool, "urlopen", lambda _req: DummyResp())

    out = fetch_url_tool.run_tool(
        {
            "url": "https://example.com",
            "extract": "markdown",
        }
    )
    content = json.loads(out)["d"]["content"]
    assert "# Hello" in content
    assert "[link](http://link)" in content
    assert "**bold**" in content
    assert "- item 1" in content


def test_fetch_url_http_error_handling(monkeypatch: pytest.MonkeyPatch) -> None:
    from uagent.tools import fetch_url_tool
    import urllib.error

    def boom_http(_req, **kwargs):
        raise urllib.error.HTTPError(
            "https://example.com/404", 404, "Not Found", {}, None
        )

    # Mock urllib.request.urlopen to be the standard one so that our opener is used
    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", urllib.request.urlopen)

    # We mock opener.open instead
    class DummyOpener:
        def open(self, req, timeout=10):
            raise urllib.error.HTTPError(
                "https://example.com/404", 404, "Not Found", {}, None
            )

    monkeypatch.setattr(fetch_url_tool, "build_opener", lambda *args: DummyOpener())

    out = fetch_url_tool.run_tool({"url": "https://example.com/404"})
    payload = json.loads(out)
    assert payload["ok"] is False
    assert payload["d"]["status_code"] == 404
    assert "HTTP Error 404" in payload["msg"]


def test_fetch_url_url_error_handling(monkeypatch: pytest.MonkeyPatch) -> None:
    from uagent.tools import fetch_url_tool
    import urllib.error

    class DummyOpener:
        def open(self, req, timeout=10):
            raise urllib.error.URLError("connection timed out")

    monkeypatch.setattr(fetch_url_tool, "build_opener", lambda *args: DummyOpener())

    out = fetch_url_tool.run_tool({"url": "https://example.com"})
    payload = json.loads(out)
    assert payload["ok"] is False
    assert "URL Error" in payload["msg"]


def test_fetch_url_redirect_loop_prevention() -> None:
    from uagent.tools.fetch_url_tool import SafeRedirectHandler
    import urllib.request
    import urllib.error

    handler = SafeRedirectHandler(max_redirects=2)
    req = urllib.request.Request("https://example.com")
    req._redirect_count = 2

    with pytest.raises(urllib.error.HTTPError) as excinfo:
        handler.redirect_request(req, None, 302, "Found", {}, "https://example.com/new")
    assert "Too many redirects" in str(excinfo.value)
