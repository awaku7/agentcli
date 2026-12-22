from __future__ import annotations

import asyncio

from uagent.tools import nostr_transport


def test_connect_does_not_start_bitchat_beacon_or_discovery(monkeypatch) -> None:
    transport = nostr_transport.NostrTransport(
        priv_hex="01" * 32,
        pub_hex="02" * 32,
    )
    transport.relays = []
    transport._stop_event.set()
    scheduled: list[str] = []

    class FakeTask:
        def cancel(self) -> None:
            pass

    def record_task(coro):
        scheduled.append(coro.cr_code.co_name)
        coro.close()
        return FakeTask()

    monkeypatch.setattr(nostr_transport.asyncio, "create_task", record_task)
    asyncio.run(transport._run())

    assert "_beacon_loop" not in scheduled
    assert "_discovery_subscribe" not in scheduled


def test_relay_failure_is_reported_once_until_it_recovers(monkeypatch) -> None:
    """A relay that keeps rejecting must not print the same
    "disconnected" line on every retry; it reports again only
    after a successful connection in between."""
    transport = nostr_transport.NostrTransport(
        priv_hex="01" * 32,
        pub_hex="02" * 32,
    )
    shown: list[str] = []
    monkeypatch.setattr(nostr_transport, "_notify_display", shown.append)

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(nostr_transport.asyncio, "sleep", no_sleep)

    url = "wss://relay.example"
    attempts = {"count": 0}
    behaviour: list[str] = []

    class FakeSocket:
        async def send(self, _data: str) -> None:
            return None

        def __aiter__(self):
            async def empty():
                if False:
                    yield None

            return empty()

    class FakeConnect:
        def __init__(self, mode: str) -> None:
            self._mode = mode

        async def __aenter__(self):
            attempts["count"] += 1
            if attempts["count"] >= 3:
                transport._stop_event.set()
            if self._mode == "fail":
                raise OSError("server rejected WebSocket connection: HTTP 503")
            return FakeSocket()

        async def __aexit__(self, *exc) -> bool:
            return False

    def fake_connect(_url, **_kwargs):
        return FakeConnect(behaviour.pop(0))

    monkeypatch.setattr("websockets.connect", fake_connect)

    # Three failures in a row: exactly one line is shown.
    behaviour.extend(["fail", "fail", "fail"])
    asyncio.run(transport._connect_relay(url))
    assert attempts["count"] == 3
    assert shown == [
        f"[nostr] Relay {url} disconnected: "
        "server rejected WebSocket connection: HTTP 503"
    ]

    # A successful connection resets the report; the next failure
    # is shown again (once).
    transport._stop_event.clear()
    attempts["count"] = 0
    behaviour.extend(["ok"])
    asyncio.run(transport._connect_relay(url))
    assert shown[-1] == f"[nostr] Connected to {url}"
    assert url not in transport._relay_failure_reported

    transport._stop_event.clear()
    attempts["count"] = 0
    behaviour.extend(["fail", "fail", "fail"])
    asyncio.run(transport._connect_relay(url))
    assert shown.count(shown[0]) == 2
    assert len(shown) == 3


def test_timeline_fetch_passes_supported_connect_kwargs(monkeypatch, capsys) -> None:
    """Regression: the timeline fetch passed ``timeout=`` to
    websockets.connect. Current websockets has no such parameter: the
    value falls into ``**kwargs`` and is forwarded to
    loop.create_connection(), which raises TypeError when connecting.
    The per-relay handler swallowed it, so the timeline silently came
    back empty. The fetch must use ``open_timeout`` and must surface
    the relay's events."""
    import inspect
    import json

    import websockets

    real_connect = websockets.connect
    named_params = {
        name
        for name, param in inspect.signature(real_connect).parameters.items()
        if param.kind is not inspect.Parameter.VAR_KEYWORD
    }
    calls: list[dict] = []

    event = {
        "id": "ab" * 32,
        "pubkey": "02" * 32,
        "created_at": 1700000000,
        "kind": 1,
        "tags": [],
        "content": "hello from a relay",
        "sig": "00" * 64,
    }
    messages = [
        json.dumps(["EVENT", "timeline-fetch", event]),
        json.dumps(["EOSE", "timeline-fetch"]),
    ]

    class FakeSocket:
        async def send(self, _data: str) -> None:
            return None

        async def recv(self) -> str:
            return messages.pop(0)

    class FakeConnection:
        async def __aenter__(self) -> FakeSocket:
            return FakeSocket()

        async def __aexit__(self, *exc: object) -> bool:
            return False

    def fake_connect(url: str, **kwargs: object) -> FakeConnection:
        # Mirror the real failure mode: kwargs outside the named
        # parameters land in **kwargs and blow up at connect time.
        unexpected = set(kwargs) - named_params
        if unexpected:
            raise TypeError(f"unexpected connect kwargs: {sorted(unexpected)}")
        calls.append(kwargs)
        return FakeConnection()

    class FakeInstance:
        is_running = True
        relays = ["wss://relay.example"]

    monkeypatch.setattr(nostr_transport, "get_nostr_instance", lambda: FakeInstance())
    monkeypatch.setattr(websockets, "connect", fake_connect)

    nostr_transport._cmd_nostr_timeline("")

    out = capsys.readouterr().out
    assert calls and calls[0].get("open_timeout") == 5
    assert "hello from a relay" in out


def test_ensure_dependencies_installs_missing_pynacl(monkeypatch) -> None:
    """Regression: ensure_dependencies imported ensure_packages from
    uagent.tools._pip_auto, a module that does not exist, so the
    auto-install was dead code. A missing nacl must go through
    uagent._pip_auto.install_with_status as ("pynacl", "nacl")."""
    import sys

    import uagent._pip_auto as pip_auto

    calls: list[tuple] = []

    def fake_install(
        package: str, module: str | None = None, **_kwargs: object
    ) -> bool:
        calls.append((package, module))
        return True

    monkeypatch.setattr(pip_auto, "install_with_status", fake_install)
    monkeypatch.setitem(sys.modules, "nacl", None)  # import nacl -> ImportError

    assert nostr_transport.ensure_dependencies() is True
    assert ("pynacl", "nacl") in calls


def test_ensure_dependencies_reports_failed_install(monkeypatch) -> None:
    """When the auto-install cannot provide a missing package,
    ensure_dependencies reports the manual install command and
    returns False instead of raising."""
    import sys

    import uagent._pip_auto as pip_auto

    monkeypatch.setattr(pip_auto, "install_with_status", lambda *a, **k: False)
    monkeypatch.setitem(sys.modules, "nacl", None)
    shown: list[str] = []
    monkeypatch.setattr(nostr_transport, "_notify_display", shown.append)

    assert nostr_transport.ensure_dependencies() is False
    assert shown and "pynacl" in shown[0]


def test_ensure_dependencies_installs_nothing_when_present(monkeypatch) -> None:
    """With websockets and nacl importable, no install is attempted."""
    import sys
    import types

    import uagent._pip_auto as pip_auto

    monkeypatch.setitem(sys.modules, "websockets", types.ModuleType("websockets"))
    monkeypatch.setitem(sys.modules, "nacl", types.ModuleType("nacl"))

    calls: list[tuple] = []
    monkeypatch.setattr(
        pip_auto,
        "install_with_status",
        lambda *a, **k: calls.append(a) or True,
    )

    assert nostr_transport.ensure_dependencies() is True
    assert calls == []
