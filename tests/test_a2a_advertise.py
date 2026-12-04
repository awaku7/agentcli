"""Tests for the SSDP advertiser (UPnP discovery extension, stage 2).

Message-shape tests use the example values from Appendix A of
draft-ukawa-a2a-upnp-discovery so the wire format stays aligned
with the specification.  The socket-level test runs on loopback
UDP only; no multicast traffic leaves the machine.
"""

from __future__ import annotations

import socket
import time

import pytest

from uagent.a2a.advertise import (
    Endpoint,
    SsdpAdvertiser,
    build_notify,
    build_search_response,
    card_url_for,
    enumerate_endpoints,
    parse_search,
    select_endpoints,
    server_field,
)
from uagent.a2a.discovery import AgentIdentity
from uagent.a2a.server import _pick_listen_port

IDENTITY = AgentIdentity(agent_uuid="3f6b2c90-6f5f-4c1e-9d3a-2b7f0a1c8e55", boot_id=7)
LAN = Endpoint("eth0", "192.168.1.20", socket.AF_INET)
LOOPBACK = Endpoint("lo", "127.0.0.1", socket.AF_INET)


def _headers(raw: bytes) -> tuple[str, dict[str, str]]:
    lines = raw.decode("utf-8").split("\r\n")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line:
            break
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return lines[0], headers


def test_alive_notify_matches_spec_example() -> None:
    raw = build_notify(
        IDENTITY, LAN, nts="ssdp:alive", agent_port=8765, server=server_field("0.9.0")
    )
    first, headers = _headers(raw)
    assert first == "NOTIFY * HTTP/1.1"
    assert headers["host"] == "239.255.255.250:1900"
    assert headers["cache-control"] == "max-age=1800"
    assert headers["location"] == "http://192.168.1.20:8765/.well-known/agent-card.json"
    assert headers["nt"] == "urn:ukawa.biz:service:a2a-agent:1"
    assert headers["nts"] == "ssdp:alive"
    assert headers["server"].endswith("UPnP/2.0 uagent/0.9.0")
    assert headers["usn"] == (
        "uuid:3f6b2c90-6f5f-4c1e-9d3a-2b7f0a1c8e55"
        "::urn:ukawa.biz:service:a2a-agent:1"
    )
    assert headers["bootid.upnp.org"] == "7"


def test_byebye_notify_omits_location_and_cache_control() -> None:
    raw = build_notify(
        IDENTITY, LAN, nts="ssdp:byebye", agent_port=8765, server=server_field("0.9.0")
    )
    first, headers = _headers(raw)
    assert first == "NOTIFY * HTTP/1.1"
    assert headers["nts"] == "ssdp:byebye"
    assert "location" not in headers
    assert "cache-control" not in headers


def test_search_response_matches_spec_example() -> None:
    raw = build_search_response(
        IDENTITY,
        LAN,
        agent_port=8765,
        server=server_field("0.9.0"),
        date="Wed, 02 Dec 2026 03:12:44 GMT",
    )
    first, headers = _headers(raw)
    assert first == "HTTP/1.1 200 OK"
    assert headers["cache-control"] == "max-age=1800"
    assert headers["date"] == "Wed, 02 Dec 2026 03:12:44 GMT"
    assert headers["ext"] == ""
    assert headers["location"] == "http://192.168.1.20:8765/.well-known/agent-card.json"
    assert headers["st"] == "urn:ukawa.biz:service:a2a-agent:1"
    assert headers["usn"].startswith("uuid:3f6b2c90-")
    assert headers["bootid.upnp.org"] == "7"


def test_card_url_uses_public_base_url_when_configured() -> None:
    url = card_url_for(LAN, 8765, "https://agent.example.com/base/")
    assert url == "https://agent.example.com/base/.well-known/agent-card.json"


def test_card_url_brackets_ipv6_addresses() -> None:
    endpoint = Endpoint("eth0", "2001:db8::1", socket.AF_INET6, 3)
    assert card_url_for(endpoint, 8765) == (
        "http://[2001:db8::1]:8765/.well-known/agent-card.json"
    )


def test_select_endpoints_skips_ipv6_link_local_without_public_url() -> None:
    link_local = Endpoint("eth0", "fe80::20", socket.AF_INET6, 3)
    global_v6 = Endpoint("eth0", "2001:db8::20", socket.AF_INET6, 3)
    endpoints = [LAN, link_local, global_v6]
    # No public base URL: a link-local LOCATION is unusable for
    # other hosts, so that interface is not advertised.
    assert select_endpoints(endpoints, bind_host="") == [LAN, global_v6]
    # With a public base URL the announced URL has no local
    # address in it, so the announcement stays.
    assert (
        select_endpoints(endpoints, public_base_url="https://agent.example.com")
        == endpoints
    )


def _search_packet(st: str, mx: str | None = "2") -> bytes:
    lines = [
        "M-SEARCH * HTTP/1.1",
        "HOST: 239.255.255.250:1900",
        'MAN: "ssdp:discover"',
    ]
    if mx is not None:
        lines.append(f"MX: {mx}")
    lines += [f"ST: {st}", "", ""]
    return "\r\n".join(lines).encode("utf-8")


def test_parse_search_accepts_service_type_and_ssdp_all() -> None:
    assert parse_search(_search_packet("urn:ukawa.biz:service:a2a-agent:1")) == 2.0
    assert parse_search(_search_packet("ssdp:all")) == 2.0


def test_parse_search_rejects_other_traffic() -> None:
    assert parse_search(_search_packet("urn:example:other:1")) is None
    assert parse_search(b"NOTIFY * HTTP/1.1\r\n\r\n") is None
    assert parse_search(b"\x00\x01garbage") is None


def test_parse_search_caps_mx_and_defaults() -> None:
    assert parse_search(_search_packet("ssdp:all", mx="60")) == 5.0
    assert parse_search(_search_packet("ssdp:all", mx=None)) == 1.0
    assert parse_search(_search_packet("ssdp:all", mx="junk")) == 1.0


def test_parse_if_inet6_keeps_routable_addresses() -> None:
    from uagent.a2a.advertise import _parse_if_inet6

    sample = "\n".join(
        [
            "00000000000000000000000000000001 01 00 00 80 lo",
            "fe800000000000000000000000000020 03 40 00 80 eth0",
            "20010db8000000000000000000000020 03 00 00 00 eth0",
            "fd000000000000000000000000000020 03 00 00 00 eth0",
            "garbage line",
            "",
        ]
    )
    rows = _parse_if_inet6(sample)
    assert ("::1", 1, "lo") in rows
    assert ("fe80::20", 3, "eth0") in rows
    assert ("2001:db8::20", 3, "eth0") in rows
    assert ("fd00::20", 3, "eth0") in rows
    assert len(rows) == 4


def test_parse_sockaddr_reads_windows_blobs() -> None:
    import struct as _struct

    from uagent.a2a.advertise import _parse_sockaddr

    v4 = _struct.pack("HH", 2, 8765) + socket.inet_aton("192.168.1.20") + b"\x00" * 8
    assert _parse_sockaddr(v4) == (socket.AF_INET, "192.168.1.20", 0)
    v6 = (
        _struct.pack("HHI", 23, 8765, 0)
        + socket.inet_pton(socket.AF_INET6, "fe80::20")
        + _struct.pack("I", 3)
    )
    assert _parse_sockaddr(v6) == (socket.AF_INET6, "fe80::20", 3)
    assert _parse_sockaddr(b"\x02") is None
    assert _parse_sockaddr(b"\x63\x00" + b"\x00" * 30) is None


def test_enumerate_windows_is_inert_off_windows() -> None:
    import os

    from uagent.a2a.advertise import _enumerate_windows

    if os.name != "nt":
        _enumerate_windows(lambda *args: None)  # must simply return


def test_enumerate_endpoints_always_includes_loopback() -> None:
    endpoints = enumerate_endpoints()
    addresses = {ep.address for ep in endpoints}
    assert "127.0.0.1" in addresses
    assert all(not ep.address.startswith("0.") for ep in endpoints)


def test_select_endpoints_defaults_keep_everything() -> None:
    endpoints = [LAN, LOOPBACK]
    assert select_endpoints(endpoints) == endpoints


def test_select_endpoints_honors_interface_and_subnet_restrictions() -> None:
    endpoints = [LAN, LOOPBACK]
    assert select_endpoints(endpoints, interfaces=["lo"]) == [LOOPBACK]
    assert select_endpoints(endpoints, subnets=["192.168.1.0/24"]) == [LAN]
    assert select_endpoints(endpoints, subnets=["127.0.0.0/8"]) == [LOOPBACK]


def test_select_endpoints_specific_bind_host_wins() -> None:
    endpoints = [LAN, LOOPBACK]
    assert select_endpoints(endpoints, bind_host="192.168.1.20") == [LAN]
    assert select_endpoints(endpoints, bind_host="0.0.0.0") == endpoints


def test_select_endpoints_restrictions_intersect_with_bind_host() -> None:
    endpoints = [LAN, LOOPBACK]
    # Bound to the LAN address but discovery restricted to loopback:
    # the intersection is empty and nothing is announced.
    assert (
        select_endpoints(endpoints, interfaces=["lo"], bind_host="192.168.1.20") == []
    )
    assert (
        select_endpoints(endpoints, subnets=["127.0.0.0/8"], bind_host="192.168.1.20")
        == []
    )
    assert select_endpoints(
        endpoints, subnets=["192.168.1.0/24"], bind_host="192.168.1.20"
    ) == [LAN]


def test_select_endpoints_filters_to_the_listener_family() -> None:
    v6 = Endpoint("eth0", "2001:db8::20", socket.AF_INET6, 3)
    endpoints = [LAN, v6]
    # An IPv4-only HTTP listener must not advertise IPv6 card URLs.
    assert select_endpoints(endpoints, bind_host="0.0.0.0") == [LAN]
    assert select_endpoints(endpoints, bind_host="::") == [v6]
    # A public base URL is reachable independently of the listener.
    assert (
        select_endpoints(
            endpoints, bind_host="0.0.0.0", public_base_url="https://a.example"
        )
        == endpoints
    )


def _fake_getaddrinfo(mapping: dict[str, list[tuple[int, str]]]):
    def fake(host, port, *args, **kwargs):
        if host not in mapping:
            raise OSError("name not known")
        infos = []
        for family, address in mapping[host]:
            if family == socket.AF_INET6:
                infos.append((family, socket.SOCK_STREAM, 6, "", (address, 0, 0, 0)))
            else:
                infos.append((family, socket.SOCK_STREAM, 6, "", (address, 0)))
        return infos

    return fake


def test_select_endpoints_resolves_a_hostname_bind(monkeypatch) -> None:
    v6_loopback = Endpoint("lo", "::1", socket.AF_INET6, 1)
    endpoints = [LAN, LOOPBACK, v6_loopback]
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        _fake_getaddrinfo(
            {"localhost": [(socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")]}
        ),
    )
    # ``localhost`` serves on loopback only: the LAN endpoint the
    # listener does not serve must not be announced.
    assert select_endpoints(endpoints, bind_host="localhost") == [
        LOOPBACK,
        v6_loopback,
    ]
    # The discovery restrictions still apply on top of the
    # resolved addresses.
    assert select_endpoints(endpoints, interfaces=["eth0"], bind_host="localhost") == []
    assert select_endpoints(
        endpoints, subnets=["127.0.0.0/8"], bind_host="localhost"
    ) == [LOOPBACK]


def test_select_endpoints_hostname_bind_single_family(monkeypatch) -> None:
    v6 = Endpoint("eth0", "fe80::20", socket.AF_INET6, 3)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        _fake_getaddrinfo({"myhost": [(socket.AF_INET, "192.168.1.20")]}),
    )
    assert select_endpoints([LAN, v6], bind_host="myhost") == [LAN]


def test_select_endpoints_hostname_bind_not_enumerated(monkeypatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        _fake_getaddrinfo({"otherhost": [(socket.AF_INET, "10.0.0.5")]}),
    )
    # The resolved address was not enumerated (e.g. an address the
    # POSIX enumeration missed): it is announced as itself.
    assert select_endpoints([LAN, LOOPBACK], bind_host="otherhost") == [
        Endpoint(None, "10.0.0.5", socket.AF_INET)
    ]


def test_select_endpoints_unresolvable_hostname_announces_nowhere(
    monkeypatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo({}))
    assert select_endpoints([LAN, LOOPBACK], bind_host="no-such-host") == []


def test_pick_listen_port_returns_requested_when_free() -> None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    free_port = probe.getsockname()[1]
    probe.close()
    assert _pick_listen_port("127.0.0.1", free_port) == free_port


def test_pick_listen_port_moves_past_a_busy_port() -> None:
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    busy_port = blocker.getsockname()[1]
    try:
        assert _pick_listen_port("127.0.0.1", busy_port) == busy_port + 1
    finally:
        blocker.close()


def _localhost_families() -> set[int]:
    try:
        infos = socket.getaddrinfo("localhost", None, 0, socket.SOCK_STREAM)
    except OSError:
        return set()
    return {family for family, *_rest, _sockaddr in infos}


def _ipv6_loopback_bindable() -> bool:
    """Resolution alone is not enough: on IPv4-only systems localhost
    still resolves to ::1, but creating an AF_INET6 socket raises
    EAFNOSUPPORT or binding ::1 raises EADDRNOTAVAIL."""
    try:
        probe = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    except OSError:
        return False
    try:
        probe.bind(("::1", 0))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def test_port_probe_skips_unsupported_address_families(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.a2a.server import _port_free_everywhere

    # On a machine with IPv6 disabled, creating an AF_INET6 socket
    # raises EAFNOSUPPORT even though localhost still resolves to
    # ::1.  The probe must skip that family, not abort.
    real_socket = socket.socket

    def guarded(family: int, *args: object, **kwargs: object) -> socket.socket:
        if family == socket.AF_INET6:
            raise OSError(97, "Address family not supported by protocol")
        return real_socket(family, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket, "socket", guarded)
    targets = [
        (socket.AF_INET6, ("::1", 0, 0, 0)),
        (socket.AF_INET, ("127.0.0.1", 0)),
    ]
    probe = real_socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    free_port = probe.getsockname()[1]
    probe.close()
    assert _port_free_everywhere(targets, "example", free_port)


def test_port_probe_skips_addresses_not_assigned_locally() -> None:
    from uagent.a2a.server import _port_free_everywhere

    # 192.0.2.0/24 is TEST-NET-1: resolvable in a hosts file but
    # never assigned to an interface.  The server skips such
    # addresses, so the probe must too -- requiring a bind there
    # would reject every port.
    targets = [
        (socket.AF_INET, ("192.0.2.123", 0)),
        (socket.AF_INET, ("127.0.0.1", 0)),
    ]
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    free_port = probe.getsockname()[1]
    probe.close()
    assert _port_free_everywhere(targets, "example", free_port)
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", free_port))
    blocker.listen(1)
    try:
        assert not _port_free_everywhere(targets, "example", free_port)
    finally:
        blocker.close()
    # Nothing local at all: not free (the server could not bind).
    assert not _port_free_everywhere(
        [(socket.AF_INET, ("192.0.2.123", 0))], "example", free_port
    )


@pytest.mark.skipif(
    socket.AF_INET6 not in _localhost_families()
    or socket.AF_INET not in _localhost_families()
    or not _ipv6_loopback_bindable(),
    reason="localhost does not resolve to both families here, "
    "or IPv6 loopback binding is unavailable",
)
def test_pick_listen_port_checks_every_localhost_address() -> None:
    # Occupy the port on IPv6 loopback only: a probe of just the
    # IPv4 address would wrongly accept it, and the server (which
    # binds both) would then fail to start.
    blocker = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    blocker.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    blocker.bind(("::1", 0))
    blocker.listen(1)
    busy_port = blocker.getsockname()[1]
    try:
        assert _pick_listen_port("localhost", busy_port) == busy_port + 1
    finally:
        blocker.close()


def _free_udp_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _udp_loopback_available() -> bool:
    """Some sandboxes block UDP sends entirely (EPERM on sendto)."""
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        server.bind(("127.0.0.1", 0))
        server.settimeout(2)
        client.sendto(b"probe", ("127.0.0.1", server.getsockname()[1]))
        server.recvfrom(64)
        return True
    except OSError:
        return False
    finally:
        server.close()
        client.close()


requires_udp = pytest.mark.skipif(
    not _udp_loopback_available(), reason="UDP loopback is blocked here"
)


def _loopback_advertiser(ssdp_port: int, **kwargs) -> SsdpAdvertiser:
    return SsdpAdvertiser(
        IDENTITY,
        agent_port=8765,
        ssdp_port=ssdp_port,
        endpoint_provider=lambda: [LOOPBACK],
        **kwargs,
    )


@requires_udp
def test_advertiser_answers_search_on_loopback() -> None:
    ssdp_port = _free_udp_port()
    advertiser = _loopback_advertiser(ssdp_port)
    assert advertiser.start() == 1
    try:
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        client.settimeout(5)
        try:
            client.sendto(
                _search_packet("urn:ukawa.biz:service:a2a-agent:1", mx="0"),
                ("127.0.0.1", ssdp_port),
            )
            raw, _sender = client.recvfrom(65535)
        finally:
            client.close()
    finally:
        advertiser.stop()
    first, headers = _headers(raw)
    assert first == "HTTP/1.1 200 OK"
    assert headers["st"] == "urn:ukawa.biz:service:a2a-agent:1"
    assert headers["location"] == ("http://127.0.0.1:8765/.well-known/agent-card.json")
    assert headers["bootid.upnp.org"] == "7"


def test_advertiser_with_restrictive_subnets_announces_nowhere() -> None:
    # The only endpoint is loopback, which is outside 10.0.0.0/8:
    # the restriction is honored and nothing is announced.
    advertiser = _loopback_advertiser(_free_udp_port(), subnets=["10.0.0.0/8"])
    assert advertiser.start() == 0
    advertiser.stop()


def test_sender_subnet_match() -> None:
    from uagent.a2a.advertise import _address_in_networks, _parse_networks

    networks = _parse_networks(["10.0.0.0/8", "not-a-network"])
    assert _address_in_networks("10.1.2.3", networks)
    assert not _address_in_networks("127.0.0.1", networks)
    assert not _address_in_networks("junk", networks)


@requires_udp
def test_advertiser_answers_search_from_an_allowed_subnet() -> None:
    ssdp_port = _free_udp_port()
    advertiser = _loopback_advertiser(ssdp_port, subnets=["127.0.0.0/8"])
    assert advertiser.start() == 1
    try:
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        client.settimeout(5)
        try:
            client.sendto(
                _search_packet("urn:ukawa.biz:service:a2a-agent:1", mx="0"),
                ("127.0.0.1", ssdp_port),
            )
            raw, _sender = client.recvfrom(65535)
        finally:
            client.close()
    finally:
        advertiser.stop()
    _first, headers = _headers(raw)
    assert headers["st"] == "urn:ukawa.biz:service:a2a-agent:1"


def _resolver(endpoints, by_ifindex) -> SsdpAdvertiser:
    advertiser = SsdpAdvertiser(
        IDENTITY,
        agent_port=8765,
        endpoint_provider=lambda: endpoints,
    )
    advertiser._endpoints = list(endpoints)
    advertiser._by_ifindex = dict(by_ifindex)
    return advertiser


def test_resolve_endpoint_rejects_a_known_excluded_interface() -> None:
    # Discovery restricted to loopback: both candidates' interfaces
    # are known, so a search received on any other interface index
    # is rejected instead of falling back to the loopback endpoint.
    advertiser = _resolver([LOOPBACK], {(socket.AF_INET, 1): LOOPBACK})
    assert advertiser._resolve_endpoint(socket.AF_INET, 1, "127.0.0.1") == LOOPBACK
    assert advertiser._resolve_endpoint(socket.AF_INET, 9, "192.168.1.50") is None
    # No packet info keeps the loopback-aware fallback.
    assert advertiser._resolve_endpoint(socket.AF_INET, None, "127.0.0.1") == LOOPBACK


def test_resolve_endpoint_picks_the_receiving_interface() -> None:
    by_ifindex = {(socket.AF_INET, 1): LOOPBACK, (socket.AF_INET, 2): LAN}
    advertiser = _resolver([LAN, LOOPBACK], by_ifindex)
    assert advertiser._resolve_endpoint(socket.AF_INET, 2, "192.168.1.50") == LAN
    assert advertiser._resolve_endpoint(socket.AF_INET, 9, "192.168.1.50") is None
    assert advertiser._resolve_endpoint(socket.AF_INET, None, "192.168.1.50") == LAN
    assert advertiser._resolve_endpoint(socket.AF_INET, None, "127.0.0.1") == LOOPBACK


def test_resolve_endpoint_falls_back_when_an_interface_is_unmapped() -> None:
    # An endpoint without a resolvable interface index (specific
    # bind address / hostname fallback) cannot be ruled out by
    # packet info, so the fallback still applies.
    unmapped = Endpoint(None, "192.168.1.20", socket.AF_INET)
    advertiser = _resolver([unmapped], {})
    assert advertiser._resolve_endpoint(socket.AF_INET, 9, "192.168.1.50") == unmapped


def test_advertiser_with_port_zero_announces_nowhere() -> None:
    # --port 0 lets the OS assign the HTTP port at bind time, after
    # the advertiser starts: announcing port 0 would point clients
    # at a port nothing serves, so nothing is announced.
    advertiser = SsdpAdvertiser(
        IDENTITY,
        agent_port=0,
        ssdp_port=_free_udp_port(),
        endpoint_provider=lambda: [LOOPBACK],
    )
    assert advertiser.start() == 0
    assert advertiser.endpoints == []
    advertiser.stop()


def test_advertiser_with_port_zero_still_announces_a_public_base_url() -> None:
    # A public base URL pins the advertised address, so the
    # (unknown) local port never appears in a LOCATION.
    advertiser = SsdpAdvertiser(
        IDENTITY,
        agent_port=0,
        public_base_url="https://agent.example.com",
        ssdp_port=_free_udp_port(),
        endpoint_provider=lambda: [LOOPBACK],
    )
    assert advertiser.start() == 1
    advertiser.stop()


def test_advertiser_start_stop_is_clean() -> None:
    advertiser = _loopback_advertiser(_free_udp_port())
    assert advertiser.start() == 1
    started = time.monotonic()
    advertiser.stop()
    assert time.monotonic() - started < 5
    assert advertiser.endpoints == []


def test_advertiser_stop_withdraws_even_when_join_is_interrupted(
    monkeypatch,
) -> None:
    # A second Ctrl+C landing in the worker join must not skip the
    # withdrawal: peers key "offline" off the byebye and would
    # otherwise treat the agent as online until max-age expiry.
    advertiser = _loopback_advertiser(_free_udp_port())
    sent: list[str] = []
    monkeypatch.setattr(advertiser, "_send_notify", lambda _ep, nts: sent.append(nts))
    advertiser._endpoints = [LOOPBACK]

    class _Receiver:
        closed = False

        def close(self) -> None:
            self.closed = True

    receiver = _Receiver()
    advertiser._receivers = {socket.AF_INET: receiver}  # type: ignore[dict-item]

    class _Thread:
        def join(self, timeout: float | None = None) -> None:
            raise KeyboardInterrupt

    advertiser._thread = _Thread()  # type: ignore[assignment]
    with pytest.raises(KeyboardInterrupt):
        advertiser.stop()
    assert sent == ["ssdp:byebye"]
    assert receiver.closed
    assert advertiser._receivers == {}
    assert advertiser.endpoints == []
