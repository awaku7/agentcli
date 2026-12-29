"""An OPC UA subscription can be listed, and cancelling it reaches the server."""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from uagent.tools import opcua_subscribe_tool, opcua_unsubscribe_tool


@pytest.fixture
def server(monkeypatch):
    """A stand-in for asyncua whose objects only work on their own loop."""
    state = SimpleNamespace(log=[], handlers=[], connect_delay=0, broken=(), silent=())

    class Bound:
        def __init__(self) -> None:
            self.loop = asyncio.get_running_loop()

        async def call(self, name: str) -> None:
            assert asyncio.get_running_loop() is self.loop
            if name in state.silent:
                await asyncio.sleep(60)
            if name in state.broken:
                raise ConnectionError(f"{name} failed")
            state.log.append(name)

    class Subscription(Bound):
        async def subscribe_data_change(self, _node):
            return 1

        async def delete(self):
            await self.call("delete")

    class Client(Bound):
        def __init__(self, _url, timeout):
            super().__init__()

        async def connect(self):
            await asyncio.sleep(state.connect_delay)

        def get_node(self, node):
            return node

        async def create_subscription(self, _period, handler):
            state.handlers.append(handler)
            return Subscription()

        async def disconnect(self):
            await self.call("disconnect")

        def disconnect_socket(self):
            state.log.append("socket closed")

    monkeypatch.setitem(sys.modules, "asyncua", SimpleNamespace(Client=Client))
    monkeypatch.setattr(opcua_subscribe_tool, "_SUBSCRIPTIONS", {})
    return state


def _subscribe(**extra):
    args = {"url": "opc.tcp://plc.example", "node_id": "ns=2;s=Temp", **extra}
    return json.loads(opcua_subscribe_tool.run_tool(args))


def _unsubscribe(**args):
    return json.loads(opcua_unsubscribe_tool.run_tool(args))


def _listed():
    data = _unsubscribe(action="list")["d"]
    return [item["subscription_id"] for item in data["subscriptions"]]


def test_subscriptions_are_listed_and_cancelled_on_the_server(server) -> None:
    # Two subscriptions to one node within a second stay separate.
    first, second = (_subscribe()["d"]["subscription_id"] for _ in range(2))
    assert _listed() == [first, second]

    result = _unsubscribe(subscription_id=first)
    assert result["ok"] and "warning" not in result["d"]
    assert server.log == ["delete", "disconnect"]
    assert _listed() == [second]
    assert not _unsubscribe(subscription_id=first)["ok"]


@pytest.mark.parametrize(
    "broken, warned",
    [(("delete",), False), (("disconnect",), True), (("delete", "disconnect"), True)],
)
def test_notifications_stop_when_the_server_does_not_answer(
    server, monkeypatch, broken, warned
) -> None:
    from uagent import scheduler

    added = []
    monkeypatch.setattr(
        scheduler, "SchedulerStore", lambda: SimpleNamespace(add_item=added.append)
    )
    sub_id = _subscribe()["d"]["subscription_id"]
    server.handlers[0].datachange_notification(None, 1, None)
    assert len(added) == 1

    server.broken = broken
    result = _unsubscribe(subscription_id=sub_id)
    assert result["ok"] and ("warning" in result["d"]) == warned
    server.handlers[0].datachange_notification(None, 2, None)
    assert len(added) == 1 and _listed() == []


@pytest.mark.parametrize(
    "silent, log",
    [
        (("delete",), ["disconnect"]),
        (("delete", "disconnect"), ["socket closed"]),
    ],
)
def test_silent_server_does_not_keep_the_connection_open(
    server, monkeypatch, silent, log
) -> None:
    monkeypatch.setattr(opcua_subscribe_tool, "STEP_TIMEOUT_SECONDS", 0.05)
    sub_id = _subscribe()["d"]["subscription_id"]
    server.silent = silent
    result = _unsubscribe(subscription_id=sub_id)
    assert result["ok"] and ("warning" in result["d"]) == (len(silent) == 2)
    assert server.log == log


def test_subscription_that_timed_out_does_not_become_active(
    server, monkeypatch
) -> None:
    server.connect_delay = 60
    real = asyncio.run_coroutine_threadsafe
    futures = []

    def impatient(coroutine, loop):
        future = real(coroutine, loop)
        futures.append(future)
        wait = future.result
        monkeypatch.setattr(future, "result", lambda timeout: wait(0.2))
        return future

    monkeypatch.setattr(
        opcua_subscribe_tool.asyncio, "run_coroutine_threadsafe", impatient
    )
    result = _subscribe()
    assert not result["ok"] and result["msg"]
    assert futures[0].cancelled()
    assert _listed() == []
    for _ in range(50):
        if server.log:
            break
        asyncio.run(asyncio.sleep(0.02))
    assert server.log == ["disconnect"]
