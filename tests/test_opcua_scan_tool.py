from __future__ import annotations

import sys
import types

import pytest

from uagent.tools import opcua_scan_tool


class _FakeNodeId:
    def __init__(self, identifier):
        self.identifier = identifier


class _FakeBuildInfo:
    def __str__(self) -> str:
        return "BuildInfo(product=FakeServer, version=1.2.3)"


class _FakeNode:
    def __init__(self, client: "_FakeClient", node_id: _FakeNodeId) -> None:
        self._client = client
        self.node_id = node_id

    async def read_value(self) -> _FakeBuildInfo:
        self._client.read_value_calls += 1
        if self._client.fail_read:
            raise RuntimeError("read failed")
        return _FakeBuildInfo()


class _FakeClient:
    """Stand-in for asyncua 2.x Client.

    Deliberately has no read_node method: asyncua 2.x removed
    Client.read_node, so a scan that still calls it can never obtain
    build_info from this fake.
    """

    instances: list["_FakeClient"] = []
    fail_connect = False
    fail_read = False

    def __init__(self, url: str, timeout: float | None = None) -> None:
        self.url = url
        self.timeout = timeout
        self.connected = False
        self.disconnected = False
        self.get_node_calls: list[_FakeNodeId] = []
        self.read_value_calls = 0
        type(self).instances.append(self)

    async def connect(self) -> None:
        if type(self).fail_connect:
            raise RuntimeError("connect failed")
        self.connected = True

    async def disconnect(self) -> None:
        self.disconnected = True

    def get_node(self, node_id: _FakeNodeId) -> _FakeNode:
        self.get_node_calls.append(node_id)
        return _FakeNode(self, node_id)


def _fake_asyncua_module() -> types.ModuleType:
    mod = types.ModuleType("asyncua")
    mod.Client = _FakeClient  # type: ignore[attr-defined]
    mod.ua = types.SimpleNamespace(  # type: ignore[attr-defined]
        NodeId=_FakeNodeId,
        ObjectIds=types.SimpleNamespace(Server_ServerStatus_BuildInfo=2260),
    )
    return mod


@pytest.fixture(autouse=True)
def _reset_fake_client():
    _FakeClient.instances = []
    _FakeClient.fail_connect = False
    _FakeClient.fail_read = False
    yield
    _FakeClient.instances = []
    _FakeClient.fail_connect = False
    _FakeClient.fail_read = False


@pytest.fixture()
def fake_asyncua(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    mod = _fake_asyncua_module()
    monkeypatch.setitem(sys.modules, "asyncua", mod)
    return mod


def test_probe_ip_reads_build_info_via_get_node_and_read_value(
    fake_asyncua: types.ModuleType,
) -> None:
    result = opcua_scan_tool._probe_ip("127.0.0.1", 4840, 3)

    assert result == {"build_info": "BuildInfo(product=FakeServer, version=1.2.3)"}
    client = _FakeClient.instances[-1]
    assert client.url == "opc.tcp://127.0.0.1:4840"
    assert client.connected is True
    assert client.disconnected is True
    # BuildInfo is fetched through the current asyncua API surface:
    # Client.get_node(NodeId(Server_ServerStatus_BuildInfo)) + Node.read_value().
    assert len(client.get_node_calls) == 1
    assert client.get_node_calls[0].identifier == 2260
    assert client.read_value_calls == 1


def test_probe_ip_returns_discovered_when_build_info_read_fails(
    fake_asyncua: types.ModuleType,
) -> None:
    _FakeClient.fail_read = True

    result = opcua_scan_tool._probe_ip("127.0.0.1", 4840, 3)

    # build_info is optional: a failed read still reports the server.
    assert result == {"discovered": True}
    assert _FakeClient.instances[-1].disconnected is True


def test_probe_ip_returns_none_when_connect_fails(
    fake_asyncua: types.ModuleType,
) -> None:
    _FakeClient.fail_connect = True

    assert opcua_scan_tool._probe_ip("127.0.0.1", 4840, 3) is None


def test_probe_ip_tries_install_and_returns_none_when_asyncua_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A None entry in sys.modules makes "import asyncua" raise ImportError.
    monkeypatch.setitem(sys.modules, "asyncua", None)
    install_calls: list[str] = []

    def _fake_install(package: str) -> bool:
        install_calls.append(package)
        return False

    monkeypatch.setattr(
        "uagent._pip_auto.install_with_status", _fake_install, raising=False
    )

    assert opcua_scan_tool._probe_ip("127.0.0.1", 4840, 3) is None
    # The shared auto-install path was attempted before giving up.
    assert install_calls == ["asyncua"]
