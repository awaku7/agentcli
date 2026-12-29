"""The sidebar buttons open the panel tabs with their data loaded.

Opening the logs, memory or profile tab from the sidebar used to skip the
request that a click on the tab itself sends, so the tab reported that there
was nothing even when there was.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from uagent.runtime.identity_context import IdentityContext
from uagent.runtime.session_store import SessionStore
from uagent.web_impl import routes_api
from uagent.web_impl.app import app
from uagent.web_impl.history import _restore_private_room_session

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


def test_both_session_lists_open_a_session_the_same_way() -> None:
    assert "await openStoredSession(log)" in _read(PANEL)
    sidebar = _read("frontend/src/lib/components/Sidebar.svelte")
    assert "await openStoredSession(session)" in sidebar


def test_the_server_decides_who_may_rebuild_the_profile() -> None:
    source = _read("frontend/src/lib/stores.svelte.js")
    body = source.split("export async function profileFromLogs()", 1)[1]
    body = body.split("export async function", 1)[0]

    assert "/api/profile/fromlog" in body
    assert "authnKind" not in body


def test_shipped_bundle_contains_the_fix() -> None:
    bundle = _read("src/uagent/static/assets/index.js")

    assert "source_session_id" in bundle
    assert "uag-load-session" not in bundle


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


@pytest.fixture
def local_web(tmp_path, monkeypatch):
    _as(monkeypatch, "local", True, "local")
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(tmp_path / "memory.sqlite3"))
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", "")
    monkeypatch.setenv("UAGENT_WEB_ROOM_IDLE_TTL_SECONDS", "60")
    manager = routes_api.web_manager
    monkeypatch.setattr(manager, "execution_profile", "local_trusted", raising=False)
    monkeypatch.setattr(manager, "sandbox_enabled", False, raising=False)
    with SessionStore(tmp_path / "sessions.sqlite3") as store:
        monkeypatch.setattr(routes_api.core, "session_store", store, raising=False)
        yield store
    for room_id in [key for key, room in manager.rooms.items() if room.private_session]:
        manager.rooms.pop(room_id, None)


def _cli_session(store, tmp_path) -> str:
    folder = tmp_path / "work"
    folder.mkdir(exist_ok=True)
    session = store.create_session(
        project="work", project_path=folder, entry_point="cli"
    )
    store.append_message(session.session_id, "user", "question")
    store.append_message(session.session_id, "assistant", "answer")
    return session.session_id


def _open(session_id):
    return TestClient(app).post(
        "/api/me/private-room", json={"source_session_id": session_id}
    )


def _texts(store, session_id) -> list[str]:
    return [m["content"] for m in store.list_messages(session_id)]


def test_a_cli_session_opens_as_a_copy_in_its_own_room(local_web, tmp_path) -> None:
    source = _cli_session(local_web, tmp_path)
    before = local_web.get_session(source)
    response = _open(source)

    assert response.status_code == 200, response.json()
    opened = response.json()
    assert opened["session_id"] != source
    copy = local_web.get_session(opened["session_id"])
    assert copy["entry_point"] == "web"
    assert copy["room_id"] == opened["room_id"]
    assert local_web.get_session(source) == before

    room = routes_api.web_manager.get_room(opened["room_id"])
    assert Path(room.base_dir) == tmp_path / "work"
    assert _restore_private_room_session(room, store=local_web, principal_id="local")
    said = [m["content"] for m in room.history if m["role"] != "system"]
    assert said == ["question", "answer"]


def test_an_expired_room_never_takes_the_cli_session_with_it(
    local_web, tmp_path
) -> None:
    source = _cli_session(local_web, tmp_path)
    opened = _open(source).json()

    removed = routes_api._cleanup_expired_private_rooms(now=time.time() + 120)

    assert opened["room_id"] in removed
    assert _texts(local_web, source) == ["question", "answer"]


def _guest(monkeypatch, letter: str) -> IdentityContext:
    guest = IdentityContext("browser:" + letter * 64, True, "browser")
    monkeypatch.setattr(routes_api, "_request_identity", lambda request: guest)
    return guest


def _client(host: str = "127.0.0.1") -> TestClient:
    # The default identity mode requires the Origin that a browser sends.
    return TestClient(
        app, base_url=f"http://{host}", headers={"Origin": "http://127.0.0.1:8000"}
    )


def _listed(client) -> set[str]:
    return {row["path"] for row in client.get("/api/logs").json()["logs"]}


def test_the_default_browser_guest_sees_and_opens_cli_sessions(
    local_web, tmp_path, monkeypatch
) -> None:
    source = _cli_session(local_web, tmp_path)
    local_web.create_session(project="work", entry_point="cli")  # nothing said
    _guest(monkeypatch, "a")
    client = _client()

    assert _listed(client) == {source}
    response = client.post("/api/me/private-room", json={"source_session_id": source})
    assert response.status_code == 200, response.json()
    copy = response.json()["session_id"]
    assert _texts(local_web, copy) == ["question", "answer"]
    assert _listed(client) == {source, copy}

    # Another browser still does not see this browser's conversation.
    _guest(monkeypatch, "b")
    assert _listed(client) == {source}


@pytest.mark.parametrize("change", ["remote", "sandbox", "name", "proxy", "origins"])
def test_a_browser_guest_elsewhere_gets_no_cli_sessions(
    local_web, tmp_path, monkeypatch, change
) -> None:
    source = _cli_session(local_web, tmp_path)
    _guest(monkeypatch, "a")
    manager = routes_api.web_manager
    if change == "remote":
        monkeypatch.setattr(manager, "execution_profile", "remote")
    elif change == "sandbox":
        monkeypatch.setattr(manager, "sandbox_enabled", True)
    elif change == "origins":
        # A proxy may hide itself, but a page on another origin only works
        # when the operator allows that origin.
        monkeypatch.setenv(
            "UAGENT_WEB_ALLOWED_ORIGINS", "http://127.0.0.1:8000,https://uag.example"
        )
    client = _client("uag.example" if change == "name" else "127.0.0.1")
    if change == "proxy":
        client.headers["X-Forwarded-For"] = "203.0.113.5"

    assert _listed(client) == set()
    response = client.post("/api/me/private-room", json={"source_session_id": source})
    assert response.status_code == 403


def test_store_times_are_shown_as_utc() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable")
    script = (
        f"import {{ parseTimestamp as p }} from {(ROOT / 'frontend/src/lib/utils.js').as_uri()!r};"
        "console.log(JSON.stringify([p('2026-12-29 07:42:20'), p(1), p(''), p('x')]));"
    )
    done = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(done.stdout) == [
        "2026-12-29T07:42:20.000Z",
        "1970-01-01T00:00:01.000Z",
        None,
        None,
    ]


@pytest.mark.parametrize("change", ["remote", "sandbox", "oidc"])
def test_only_a_trusted_local_web_opens_stored_sessions(
    local_web, tmp_path, monkeypatch, change
) -> None:
    source = _cli_session(local_web, tmp_path)
    manager = routes_api.web_manager
    if change == "remote":
        monkeypatch.setattr(manager, "execution_profile", "remote")
    elif change == "sandbox":
        monkeypatch.setattr(manager, "sandbox_enabled", True)
    else:
        _as(monkeypatch, "issuer:alice", True, "oidc")

    assert _open(source).status_code == 403
    assert len(local_web.list_sessions()) == 1


def test_unsuitable_sessions_are_refused(local_web, tmp_path) -> None:
    empty = local_web.create_session(project="work", entry_point="cli").session_id
    other = _cli_session(local_web, tmp_path)
    local_web.bind_identity_context(other, principal_id="issuer:alice", room_id="")
    in_room = _open(_cli_session(local_web, tmp_path)).json()["session_id"]
    count = len(local_web.list_sessions())

    assert _open(empty).status_code == 400
    assert _open(other).status_code == 403
    assert _open("unknown").status_code == 403
    assert _open(5).status_code == 400
    assert _open(in_room).status_code == 400
    assert len(local_web.list_sessions()) == count


def _profiling_llm(monkeypatch) -> list[str]:
    """Stand in for the LLM; return the prompts that it gets."""
    prompts: list[str] = []
    profile_manager = routes_api._profile_mod

    def answer(**kwargs) -> str:
        prompts.append(kwargs["user_prompt"])
        return json.dumps(
            {"environment": {"os": "Windows"}, "preferences": [], "constraints": []}
        )

    monkeypatch.setattr(profile_manager, "_llm_simple_text", answer)
    monkeypatch.setattr(
        profile_manager, "_deduplicate_profile_with_llm", lambda profile, **_: profile
    )
    monkeypatch.setattr(
        routes_api.providers,
        "make_client",
        lambda core, *args, **kwargs: ("openai", object(), "model"),
    )
    return prompts


def test_a_local_browser_guest_rebuilds_its_own_profile(
    local_web, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("UAGENT_LOG_DIR", str(tmp_path / "logs"))
    prompts = _profiling_llm(monkeypatch)
    _cli_session(local_web, tmp_path)
    for letter in "ab":
        session = local_web.create_session(project="web", entry_point="web")
        local_web.bind_identity_context(
            session.session_id, principal_id="browser:" + letter * 64, room_id=letter
        )
        local_web.append_message(
            session.session_id,
            "user",
            f"said by {letter}",
            payload={
                "role": "user",
                "content": f"said by {letter}",
                "actor_id": "browser:" + letter * 64,
            },
        )
    guest = _guest(monkeypatch, "a")
    client = _client()

    response = client.post("/api/profile/fromlog")

    assert response.status_code == 200, response.json()
    assert response.json()["profile"]["environment"]["os"] == "Windows"
    sent = "\n".join(prompts)
    assert "question" in sent and "said by a" in sent
    assert "said by b" not in sent
    load = routes_api._profile_mod.load_profile
    assert load(guest.principal_id)["environment"]["os"] == "Windows"
    # The profile of the CLI is another file.
    assert load()["environment"] == {}
    shown = client.get("/api/me/profile").json()["profile"]
    assert shown["environment"]["os"] == "Windows"


def test_a_remote_browser_guest_may_not_rebuild(
    local_web, tmp_path, monkeypatch
) -> None:
    prompts = _profiling_llm(monkeypatch)
    _cli_session(local_web, tmp_path)
    _guest(monkeypatch, "a")
    monkeypatch.setattr(routes_api.web_manager, "execution_profile", "remote")

    response = _client().post("/api/profile/fromlog")

    assert response.status_code == 403
    assert "local Web" in response.json()["error"]
    assert prompts == []
