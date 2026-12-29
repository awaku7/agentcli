"""The sidebar buttons open the panel tabs with their data loaded.

Opening the logs, memory or profile tab from the sidebar used to skip the
request that a click on the tab itself sends, so the tab reported that there
was nothing even when there was.
"""

from __future__ import annotations

import threading
from pathlib import Path

from fastapi.testclient import TestClient

from uagent.runtime.identity_context import IdentityContext
from uagent.web_impl import routes_api
from uagent.web_impl.app import app

ROOT = Path(__file__).resolve().parents[1]
PANEL = "frontend/src/lib/components/UnifiedPanel.svelte"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _as(monkeypatch, principal: str, authenticated: bool, kind: str) -> None:
    monkeypatch.setattr(
        routes_api,
        "_request_identity",
        lambda request: IdentityContext(principal, authenticated, kind),
    )


def test_every_way_into_a_tab_loads_it() -> None:
    source = _read(PANEL)

    assert "untrack(() => openTab(requested))" in source
    for name, loader in (
        ("logs", "loadLogs"),
        ("mem", "loadMemories"),
        ("profile", "loadProfile"),
    ):
        assert f"name === '{name}') {loader}();" in source
        assert f"onclick={{() => openTab('{name}')}}" in source


def test_a_session_with_a_room_is_reopened_in_that_room() -> None:
    source = _read(PANEL)

    assert "window.location.href = `/room/${encodeURIComponent(log.room_id)}`" in source


def test_local_private_rooms_may_rebuild_the_profile() -> None:
    source = _read("frontend/src/lib/stores.svelte.js")
    body = source.split("export async function profileFromLogs()", 1)[1]
    body = body.split("export async function", 1)[0]

    assert "_state.authnKind !== 'local'" in body
    assert "usesPrincipalMemoryApi()" not in body


def test_shipped_bundle_contains_the_fix() -> None:
    bundle = _read("src/uagent/static/assets/index.js")

    # Only the sidebar encoded a room ID for navigation next to the socket.
    assert bundle.count("location.href=`/room/${encodeURIComponent(") == 2


def test_profile_rebuild_runs_off_the_event_loop(monkeypatch) -> None:
    _as(monkeypatch, "local", False, "local")
    seen: dict[str, bool] = {}

    def rebuild(core, max_log_files=None):
        # The event loop's own thread is the one that has a running loop.
        import asyncio

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            seen["on_loop"] = False
        else:
            seen["on_loop"] = True
        seen["main"] = threading.current_thread() is threading.main_thread()
        return {"environment": {}, "preferences": ["short"], "constraints": []}

    monkeypatch.setattr(routes_api._profile_mod, "profile_from_logs", rebuild)
    response = TestClient(app).post("/api/profile/fromlog")

    assert response.status_code == 200
    assert response.json()["profile"]["preferences"] == ["short"]
    assert seen == {"on_loop": False, "main": False}


def test_profile_rebuild_reports_why_it_failed(monkeypatch) -> None:
    _as(monkeypatch, "local", False, "local")

    def rebuild(core, max_log_files=None):
        raise RuntimeError("no LLM client")

    monkeypatch.setattr(routes_api._profile_mod, "profile_from_logs", rebuild)
    response = TestClient(app).post("/api/profile/fromlog")

    assert response.status_code == 500
    assert response.json() == {"error": "no LLM client"}


def test_profile_rebuild_still_refuses_authenticated_users(monkeypatch) -> None:
    _as(monkeypatch, "issuer:alice", True, "oidc")
    response = TestClient(app).post("/api/profile/fromlog")

    assert response.status_code == 403
