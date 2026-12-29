"""After an update the browser must not keep running the old Web UI."""

from __future__ import annotations

import os
import re

from fastapi.testclient import TestClient

from uagent.web_impl import routes_pages
from uagent.web_impl.app import app


def test_static_files_are_checked_before_each_use() -> None:
    client = TestClient(app)
    first = client.get("/static/assets/index.js")
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-cache"

    again = client.get(
        "/static/assets/index.js", headers={"If-None-Match": first.headers["etag"]}
    )
    assert again.status_code == 304
    assert again.headers["cache-control"] == "no-cache"


def _bundle_addresses(page: str) -> list[str]:
    return re.findall(r"/static/assets/index\.(?:js|css)[^\"]*", page)


def test_the_page_names_the_version_of_the_bundle(tmp_path, monkeypatch) -> None:
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-cache"
    addresses = _bundle_addresses(page.text)
    assert len(addresses) == 2
    for address in addresses:
        assert "?v=" in address
        assert client.get(address).status_code == 200

    assets = tmp_path / "assets"
    assets.mkdir()
    index = tmp_path / "index.html"
    index.write_text('<script src="/static/assets/index.js"></script>', "utf-8")
    bundle = assets / "index.js"
    bundle.write_text("1", encoding="utf-8")
    os.utime(bundle, (1, 1))
    monkeypatch.setattr(routes_pages, "STATIC_DIR", str(tmp_path))
    old = _bundle_addresses(client.get("/").text)
    os.utime(bundle, (2, 2))
    assert _bundle_addresses(client.get("/").text) != old
