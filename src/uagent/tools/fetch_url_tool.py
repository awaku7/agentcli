# tools/fetch_url_tool.py
from __future__ import annotations

import json
import sys
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional
from urllib.request import (
    Request,
    urlopen,
    HTTPRedirectHandler,
    build_opener,
    HTTPSHandler,
)
import urllib.error

if TYPE_CHECKING:
    from bs4 import BeautifulSoup

from ..runtime.spinner import stop_quietly as _spinner_stop_quietly
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

_BS4_LOADED = False


def _load_bs4() -> Any:
    """Import bs4 on first use (~120 ms), installing it once if missing.

    The plugin loader imports every tool module, so bs4 is not imported at
    module level.
    """
    global _BS4_LOADED
    try:
        import bs4
    except ImportError:
        from .._pip_auto import install_with_status as _install_bs4

        _install_bs4("beautifulsoup4", "bs4")
        import bs4
    if not _BS4_LOADED:
        warnings.filterwarnings("ignore", category=bs4.XMLParsedAsHTMLWarning)
        _BS4_LOADED = True
    return bs4


BUSY_LABEL = True

TOOL_SPEC: dict[str, Any] = {
    "computer_use_conflict": True,
    "external_data": True,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "tool_level": 1,
    "function": {
        "name": "fetch_url",
        "description": _(
            "tool.description",
            default=(
                "Fetch and inspect the beginning of HTTP/HTTPS responses as text, HTML, Markdown, or JSON; optionally save the raw response."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "fetch url",
                "http get",
                "download page",
                "Get URL",
                "obtener url",
                "récupérer url",
                "URL 가져오기",
                "получить url",
                "web api",
                "web scraping",
                "web request",
                "json api",
                "rest api",
                "data fetch",
                "http request",
                "web access",
                "api call",
                "save file",
                "download file",
                "save response",
                "raw download",
                "html",
                "scrape",
            ],
        ),
        "x_search_terms_en": [
            "fetch url",
            "http get",
            "download page",
            "Get URL",
            "obtener url",
            "récupérer url",
            "URL 가져오기",
            "получить url",
            "web api",
            "web scraping",
            "web request",
            "json api",
            "rest api",
            "data fetch",
            "http request",
            "web access",
            "api call",
            "save file",
            "download file",
            "save response",
            "raw download",
            "html",
            "scrape",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": _(
                        "param.url.description",
                        default="URL to access (http:// or https://).",
                    ),
                },
                "extract": {
                    "type": "string",
                    "enum": ["head", "text", "html", "json", "markdown"],
                    "default": "head",
                    "description": _(
                        "param.extract.description",
                        default="Extract mode: head/text/html/json/markdown.",
                    ),
                },
                "selector": {
                    "type": "string",
                    "description": _(
                        "param.selector.description",
                        default=(
                            "Optional CSS selector. If provided, the first matched element is extracted for extract=text/html/markdown."
                        ),
                    ),
                },
                "ptr": {
                    "type": "string",
                    "description": _(
                        "param.ptr.description",
                        default=(
                            "Optional RFC 6901 JSON Pointer (e.g., /items/0/title) used when extract=json."
                        ),
                    ),
                },
                "maxb": {
                    "type": "integer",
                    "default": 1000000,
                    "description": _(
                        "param.maxb.description",
                        default="Maximum bytes to read from the response (default 1MB). Default 10MB when save_as is set.",
                    ),
                },
                "maxc": {
                    "type": "integer",
                    "default": 8000,
                    "description": _(
                        "param.maxc.description",
                        default="Maximum characters to return (applied after decoding/extraction).",
                    ),
                },
                "user_agent": {
                    "type": "string",
                    "description": _(
                        "param.user_agent.description",
                        default="Optional User-Agent header value.",
                    ),
                },
                "timeout": {
                    "type": "integer",
                    "default": 10,
                    "description": _(
                        "param.timeout.description",
                        default="Timeout (seconds).",
                    ),
                },
                "ssl": {
                    "type": "boolean",
                    "default": True,
                    "description": _(
                        "param.ssl.description",
                        default="Whether to verify SSL certificates.",
                    ),
                },
                "save_as": {
                    "type": "string",
                    "description": _(
                        "param.save_as.description",
                        default=(
                            "If set, saves the raw response (binary) to the specified file path. "
                            "Overrides extract/selector/ptr/maxc. Returns JSON metadata instead of content."
                        ),
                    ),
                },
            },
            "required": ["url"],
        },
    },
}


class SafeRedirectHandler(HTTPRedirectHandler):
    def __init__(self, max_redirects: int = 5):
        self.max_redirects = max_redirects

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirect_count = getattr(req, "_redirect_count", 0)
        if redirect_count >= self.max_redirects:
            raise urllib.error.HTTPError(
                req.full_url,
                code,
                f"Too many redirects (max: {self.max_redirects})",
                headers,
                fp,
            )
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            new_req._redirect_count = redirect_count + 1
        return new_req


def _json_pointer_get(doc: Any, pointer: str) -> Any:
    if pointer in ("", None):
        return doc
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        raise ValueError("json_pointer must start with '/'")

    cur: Any = doc
    for token in pointer.split("/")[1:]:
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, list):
            try:
                idx = int(token)
            except Exception as e:  # pragma: no cover
                raise ValueError(f"invalid list index: {token}") from e
            cur = cur[idx]
        elif isinstance(cur, dict):
            cur = cur[token]
        else:
            raise KeyError(token)
    return cur


def _decode_bytes(content: bytes, declared_charset: Optional[str]) -> str:
    if declared_charset:
        try:
            return content.decode(declared_charset, errors="replace")
        except Exception:
            pass

    try:
        return content.decode("utf-8")
    except Exception:
        return content.decode("latin-1", errors="replace")


def _truncate_chars(s: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(s) <= max_chars:
        return s
    return s[:max_chars]


def _pick_html_element(soup: BeautifulSoup, selector: str | None):
    if selector:
        el = soup.select_one(selector)
        if el is not None:
            return el

    for sel in ("main", "article", "[role=main]", "body"):
        el = soup.select_one(sel)
        if el is not None:
            return el

    return soup


def _html_to_markdown(soup_or_el) -> str:
    bs4 = _load_bs4()

    def _convert(node) -> str:
        if isinstance(node, bs4.element.NavigableString):
            return str(node)
        if not isinstance(node, bs4.element.Tag):
            return ""

        tag_name = node.name

        if tag_name in ("script", "style"):
            return ""

        children_text = "".join(_convert(child) for child in node.children)

        if tag_name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(tag_name[1])
            return f"\n\n{'#' * level} {children_text.strip()}\n\n"
        elif tag_name == "a":
            href = node.get("href", "")
            text = children_text.strip()
            if text and href:
                return f"[{text}]({href})"
            elif text:
                return text
            elif href:
                return f"({href})"
            return ""
        elif tag_name in ("strong", "b"):
            text = children_text.strip()
            return f"**{text}**" if text else ""
        elif tag_name in ("em", "i"):
            text = children_text.strip()
            return f"*{text}*" if text else ""
        elif tag_name == "p":
            return f"\n\n{children_text.strip()}\n\n"
        elif tag_name == "br":
            return "\n"
        elif tag_name == "li":
            parent = node.parent
            if parent and parent.name == "ol":
                siblings = [
                    sibling
                    for sibling in parent.children
                    if isinstance(sibling, bs4.element.Tag) and sibling.name == "li"
                ]
                try:
                    idx = siblings.index(node) + 1
                except ValueError:
                    idx = 1
                return f"\n{idx}. {children_text.strip()}"
            else:
                return f"\n- {children_text.strip()}"
        elif tag_name in ("ul", "ol"):
            return f"\n{children_text}\n"
        elif tag_name in ("div", "section", "article", "main", "header", "footer"):
            return f"\n{children_text}\n"

        return children_text

    raw_md = _convert(soup_or_el)

    lines = raw_md.splitlines()
    result = []
    prev_empty = False
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if not prev_empty:
                result.append("")
                prev_empty = True
        else:
            result.append(line)
            prev_empty = False

    return "\n".join(result).strip()


def _content_note(content_type: str, extract: str) -> str:
    """Return a browser_playwright suggestion note for HTML content."""
    if extract == "json":
        return ""
    if "text/html" in content_type:
        return (
            "This page was fetched via HTTP GET and may not reflect "
            "JavaScript-rendered content. Consider using browser_playwright "
            "for full rendering."
        )
    return ""


def _fetched(result: str, content_type: str, extract: str) -> str:
    """Wrap extracted content in the standard result envelope."""
    return make_std_response(
        True,
        _content_note(content_type, extract) or "fetched",
        {"content": result, "mime_type": content_type},
    )


def run_tool(args: dict[str, Any]) -> str:
    url = str(args.get("url", "") or "")
    if not url:
        raise ValueError("url is required")

    save_as = str(args.get("save_as") or "") or None

    extract = str(args.get("extract") or "head")
    selector = str(args.get("selector") or "") or None
    json_pointer = str(args.get("json_pointer") or args.get("ptr") or "") or None

    max_bytes = int(args.get("maxb") or 1_000_000)
    max_chars = int(args.get("maxc") or 8000)

    if save_as:
        # When saving to file, default to 10MB, max 100MB
        if "maxb" not in args:
            max_bytes = 10_000_000
        max_bytes = max(0, min(max_bytes, 100_000_000))
    else:
        max_bytes = max(0, min(max_bytes, 2_000_000))
        max_chars = max(0, min(max_chars, 200_000))

    ua = str(args.get("user_agent") or "") or "curl/7.79.1"
    timeout = int(args.get("timeout") or 10)
    verify_ssl = args.get("ssl", True)
    if not isinstance(verify_ssl, bool):
        verify_ssl = str(verify_ssl).lower() in ("true", "1", "yes")

    _spinner_stop_quietly()
    print("[url] " + url, file=sys.stderr)

    req = Request(url, headers={"User-Agent": ua})

    import ssl
    from urllib.error import HTTPError, URLError

    handlers = [SafeRedirectHandler(max_redirects=5)]
    if not verify_ssl:
        context = ssl._create_unverified_context()
        handlers.append(HTTPSHandler(context=context))

    opener = build_opener(*handlers)

    def _is_ssl_error(exc: Exception) -> bool:
        s = f"{type(exc).__name__}: {exc}".lower()
        return (
            "ssl" in s
            or "certificate verify failed" in s
            or "certificate" in s
            or "tls" in s
        )

    def _browser_suggestion() -> str:
        return (
            ".suggestion: This page could not be fetched via HTTP GET. "
            "Try browser_playwright if the page requires JavaScript or blocks simple requests."
        )

    try:
        import urllib.request

        if urlopen is not urllib.request.urlopen:
            resp_ctx = urlopen(req)
        else:
            resp_ctx = opener.open(req, timeout=timeout)

        with resp_ctx as resp:
            headers = getattr(resp, "headers", None)
            if headers is None:
                content_type = ""
            else:
                try:
                    content_type = headers.get("Content-Type", "")
                except Exception:
                    content_type = ""
            declared = None
            try:
                declared = headers.get_content_charset() if headers is not None else None  # type: ignore[attr-defined]
            except Exception:
                declared = None
            content = resp.read(max_bytes)
            truncated = False
            if not save_as and extract == "json" and len(content) >= max_bytes > 0:
                # Probe for truncation only when the JSON parse actually
                # fails: an extra read can block until the socket timeout
                # on a stalled response, so successful fetches and the
                # non-JSON modes must not pay for this diagnostic.
                try:
                    json.loads(_decode_bytes(content, declared_charset=declared))
                except Exception:
                    try:
                        truncated = bool(resp.read(1))
                    except Exception:
                        truncated = False

        # --- save_as mode ---
        if save_as:
            save_path = Path(save_as).resolve()
            save_path.parent.mkdir(parents=True, exist_ok=True)
            save_path.write_bytes(content)
            return make_std_response(
                True,
                f"saved to {save_path} ({len(content)} bytes)",
                {
                    "saved_path": str(save_path),
                    "size": len(content),
                    "mime_type": content_type,
                },
            )

        # --- text extraction modes ---
        text = _decode_bytes(content, declared_charset=declared)

        if extract == "head":
            result = _truncate_chars(text, max_chars)
            return _fetched(result, content_type, extract)

        if extract in ("text", "html", "markdown"):
            soup = _load_bs4().BeautifulSoup(text, "html.parser")
            el = _pick_html_element(soup, selector=selector)
            if extract == "text":
                extracted = el.get_text("\n", strip=True)
            elif extract == "html":
                extracted = str(el)
            elif extract == "markdown":
                extracted = _html_to_markdown(el)
            result = _truncate_chars(extracted, max_chars)
            return _fetched(result, content_type, extract)

        if extract == "json":
            try:
                doc = json.loads(text)
            except Exception as e:
                detail = (
                    f"json parse failed: {type(e).__name__}: {e} "
                    f"(received {len(content)} bytes, maxb={max_bytes}, "
                    f"truncated={'yes' if truncated else 'no'})"
                )
                if truncated:
                    detail += (
                        ".suggestion: The response was cut off at maxb, so the"
                        " JSON is incomplete. Retry with a larger maxb."
                    )
                return make_std_response(False, detail)

            if json_pointer:
                try:
                    doc = _json_pointer_get(doc, json_pointer)
                except Exception as e:
                    return make_std_response(
                        False, f"json_pointer failed: {type(e).__name__}: {e}"
                    )

            result = _truncate_chars(json.dumps(doc, ensure_ascii=False), max_chars)
            return _fetched(result, content_type, extract)

        return make_std_response(
            False, f"invalid extract: {extract}", status="invalid_args"
        )

    except HTTPError as e:
        return make_std_response(
            False,
            f"HTTP Error {e.code}: {e.reason}" + _browser_suggestion(),
            {"status_code": e.code},
        )
    except URLError as e:
        msg = str(e.reason)
        if _is_ssl_error(e):
            msg = "SSL error: " + msg
        timed_out = isinstance(e.reason, TimeoutError) or "timed out" in msg.lower()
        return make_std_response(
            False,
            f"URL Error: {msg}" + _browser_suggestion(),
            status="timeout" if timed_out else None,
        )
    except Exception as e:
        msg = str(e)
        if _is_ssl_error(e):
            msg = "SSL error: " + msg
        timed_out = isinstance(e, TimeoutError) or "timed out" in msg.lower()
        return make_std_response(
            False,
            msg + _browser_suggestion(),
            status="timeout" if timed_out else None,
        )
