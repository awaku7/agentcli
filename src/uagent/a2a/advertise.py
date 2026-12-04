"""SSDP advertisement for the A2A UPnP discovery extension.

Implements the advertiser half of draft-ukawa-a2a-upnp-discovery
(Section 6): while the A2A server runs, this announces the agent on
the local network with SSDP NOTIFY messages and answers M-SEARCH
requests for the extension service type.  Advertisement is opt-in
(see :mod:`uagent.a2a.discovery`); this module is only started when
the operator enabled it.

Design notes:

- One background thread owns all sockets.  Receiving uses one
  wildcard socket per address family with the multicast group
  joined on every advertised interface: a socket bound to an
  interface's unicast address does NOT receive multicast traffic
  on Linux, so per-interface receive binds would silently miss
  searches.  The receiving interface is recovered from packet
  info (IP_PKTINFO / IPV6_PKTINFO) where the platform provides
  it, with a loopback-aware fallback where it does not.  A search
  whose receiving interface is known and is not a selected
  interface is not answered at all.
- Announcements are sent per interface with the multicast
  interface set to that interface, so the LOCATION in each
  announcement is the Agent Card URL on that interface's own
  address -- never a wildcard, and never a loopback address on a
  non-loopback interface.  Loopback itself is an advertising
  interface, so agents on the same machine are discoverable.
- A configured public base URL replaces the per-interface card
  URLs everywhere (and the server then does not move ports).
- Interface/subnet restrictions are honored, including not
  answering searches that arrive from outside the configured
  subnets, and the advertised set is intersected with the HTTP
  listener's address family so clients are never pointed at a
  port nothing listens on.  IPv6 link-local interfaces are not
  advertised without a public base URL: their addresses carry
  no interface information usable by another host.
- A hostname bind (e.g. ``localhost``) is resolved to its numeric
  addresses before the same filters apply.  Port zero is never
  announced without a public base URL: the OS assigns the actual
  port only when the HTTP socket binds, after advertising starts.
- Advertisement failures never take the server down: an interface
  that cannot be bound or joined is skipped, and the loop keeps
  the remaining interfaces announcing.
"""

from __future__ import annotations

import email.utils
import ipaddress
import os
import platform
import random
import selectors
import socket
import struct
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Optional, Sequence

from .discovery import SSDP_SERVICE_TYPE, AgentIdentity

SSDP_PORT = 1900
SSDP_MULTICAST_V4 = "239.255.255.250"
SSDP_MULTICAST_V6 = "FF02::C"
MAX_AGE_SECONDS = 1800
CARD_PATH = "/.well-known/agent-card.json"

_ALIVE_REPEAT_DELAY = 0.4
_MX_CAP_SECONDS = 5.0


def server_field(version: str) -> str:
    """The SSDP ``SERVER`` header value for announcements/responses."""
    return f"{platform.system()}/{platform.release()} UPnP/2.0 uagent/{version}"


def usn_for(identity: AgentIdentity) -> str:
    return f"uuid:{identity.agent_uuid}::{SSDP_SERVICE_TYPE}"


@dataclass(frozen=True)
class Endpoint:
    """One local address the agent can be announced on."""

    name: Optional[str]
    address: str
    family: int = socket.AF_INET
    scope_id: int = 0

    @property
    def is_loopback(self) -> bool:
        try:
            return ipaddress.ip_address(self.address).is_loopback
        except ValueError:
            return self.address in ("localhost",)


def card_url_for(endpoint: Endpoint, agent_port: int, public_base_url: str = "") -> str:
    """The Agent Card URL announced for one interface."""
    base = (public_base_url or "").strip().rstrip("/")
    if base:
        return base + CARD_PATH
    host = endpoint.address
    if endpoint.family == socket.AF_INET6 and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{agent_port}{CARD_PATH}"


def build_notify(
    identity: AgentIdentity,
    endpoint: Endpoint,
    *,
    nts: str,
    agent_port: int,
    server: str,
    public_base_url: str = "",
    max_age: int = MAX_AGE_SECONDS,
) -> bytes:
    """One NOTIFY message (``ssdp:alive`` or ``ssdp:byebye``)."""
    if endpoint.family == socket.AF_INET6:
        host = f"[{SSDP_MULTICAST_V6}]:{SSDP_PORT}"
    else:
        host = f"{SSDP_MULTICAST_V4}:{SSDP_PORT}"
    lines = [
        "NOTIFY * HTTP/1.1",
        f"HOST: {host}",
    ]
    if nts == "ssdp:alive":
        lines.append(f"CACHE-CONTROL: max-age={max_age}")
        lines.append(f"LOCATION: {card_url_for(endpoint, agent_port, public_base_url)}")
    lines += [
        f"NT: {SSDP_SERVICE_TYPE}",
        f"NTS: {nts}",
    ]
    if nts == "ssdp:alive":
        lines.append(f"SERVER: {server}")
    lines += [
        f"USN: {usn_for(identity)}",
        f"BOOTID.UPNP.ORG: {identity.boot_id}",
        "",
        "",
    ]
    return "\r\n".join(lines).encode("utf-8")


def build_search_response(
    identity: AgentIdentity,
    endpoint: Endpoint,
    *,
    agent_port: int,
    server: str,
    public_base_url: str = "",
    max_age: int = MAX_AGE_SECONDS,
    date: Optional[str] = None,
) -> bytes:
    """The unicast response to one M-SEARCH for this agent."""
    lines = [
        "HTTP/1.1 200 OK",
        f"CACHE-CONTROL: max-age={max_age}",
        f"DATE: {date or email.utils.formatdate(usegmt=True)}",
        "EXT:",
        f"LOCATION: {card_url_for(endpoint, agent_port, public_base_url)}",
        f"SERVER: {server}",
        f"ST: {SSDP_SERVICE_TYPE}",
        f"USN: {usn_for(identity)}",
        f"BOOTID.UPNP.ORG: {identity.boot_id}",
        "",
        "",
    ]
    return "\r\n".join(lines).encode("utf-8")


def parse_search(data: bytes) -> Optional[float]:
    """Return the MX delay for an M-SEARCH we answer, else ``None``.

    Only searches for the extension service type or ``ssdp:all``
    are answered.  The returned delay is capped as the
    specification requires.
    """
    try:
        text = data.decode("utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        return None
    lines = text.split("\r\n")
    if not lines or not lines[0].startswith("M-SEARCH"):
        return None
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line:
            break
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()
    if headers.get("st") not in (SSDP_SERVICE_TYPE, "ssdp:all"):
        return None
    try:
        mx = float(headers.get("mx", "1") or 1)
    except ValueError:
        mx = 1.0
    return max(0.0, min(mx, _MX_CAP_SECONDS))


def _parse_networks(
    values: Sequence[str],
) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    networks = []
    for value in values:
        try:
            networks.append(ipaddress.ip_network(value, strict=False))
        except ValueError:
            continue
    return networks


def _address_in_networks(
    address: str,
    networks: Sequence[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    return any(ip in network for network in networks)


def enumerate_endpoints() -> list[Endpoint]:
    """Enumerate this machine's usable interface addresses.

    Loopback is always included (agents on the same machine must
    be discoverable).  Link-local and global addresses are
    included; unspecified addresses never are.  The enumeration
    is best-effort per platform: whatever can be discovered is
    returned, and the loopback entries are guaranteed.
    """
    endpoints: list[Endpoint] = []
    seen: set[tuple[int, str]] = set()

    def add(name: Optional[str], address: str, family: int, scope_id: int = 0) -> None:
        address = address.split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return
        if ip.is_unspecified:
            return
        key = (family, address)
        if key in seen:
            return
        seen.add(key)
        endpoints.append(
            Endpoint(name=name, address=address, family=family, scope_id=scope_id)
        )

    lo_scope = 0
    try:
        for index, name in socket.if_nameindex():
            if name == "lo":
                lo_scope = index
    except (OSError, AttributeError):
        pass
    add("lo", "127.0.0.1", socket.AF_INET)
    add("lo", "::1", socket.AF_INET6, lo_scope)

    names: list[str] = []
    try:
        names = [name for _index, name in socket.if_nameindex()]
    except (OSError, AttributeError):
        names = []

    if os.name == "nt":
        try:
            _enumerate_windows(add)
        except Exception:
            pass
    elif hasattr(socket, "if_nameindex"):
        _enumerate_posix(endpoints, names, add)
    if not any(ep.family == socket.AF_INET and not ep.is_loopback for ep in endpoints):
        # Fallback: resolve the hostname (covers platforms without
        # the POSIX enumeration above).
        try:
            infos = socket.getaddrinfo(socket.gethostname(), None)
        except OSError:
            infos = []
        for family, _type, _proto, _canon, sockaddr in infos:
            if family == socket.AF_INET:
                add(None, str(sockaddr[0]), family)
            elif family == socket.AF_INET6:
                scope = int(sockaddr[3]) if len(sockaddr) > 3 else 0
                add(None, str(sockaddr[0]), family, scope)
    return endpoints


def _parse_sockaddr(raw: bytes) -> Optional[tuple[int, str, int]]:
    """Parse a Windows sockaddr blob: (family, address, scope).

    The blob carries the Windows family numbers (2 and 23), which
    are not the host platform's ``AF_*`` values everywhere, so they
    are matched literally and translated.
    """
    if len(raw) < 2:
        return None
    family = struct.unpack_from("H", raw, 0)[0]
    if family == 2 and len(raw) >= 8:
        return (socket.AF_INET, socket.inet_ntoa(raw[4:8]), 0)
    if family == 23 and len(raw) >= 28:
        address = socket.inet_ntop(socket.AF_INET6, raw[8:24])
        scope = struct.unpack_from("I", raw, 24)[0]
        return (socket.AF_INET6, address, scope)
    return None


def _enumerate_windows(add) -> None:
    """Enumerate adapters via GetAdaptersAddresses (Windows only).

    Interface names and indices come from the adapter list, so
    the interface restriction works on Windows too.  The loopback
    adapter is reported under the name ``lo``, as on POSIX.
    Failures propagate to the caller, which falls back to hostname
    resolution.
    """
    import ctypes
    from ctypes import wintypes

    if os.name != "nt":
        return

    class _SocketAddress(ctypes.Structure):
        _fields_ = [
            ("lpSockaddr", ctypes.c_void_p),
            ("iSockaddrLength", ctypes.c_int),
        ]

    class _UnicastAddress(ctypes.Structure):
        pass

    _UnicastAddress._fields_ = [
        ("Length", wintypes.ULONG),
        ("Flags", wintypes.DWORD),
        ("Next", ctypes.POINTER(_UnicastAddress)),
        ("Address", _SocketAddress),
    ]

    class _AdapterAddresses(ctypes.Structure):
        pass

    _AdapterAddresses._fields_ = [
        ("Length", wintypes.ULONG),
        ("IfIndex", wintypes.DWORD),
        ("Next", ctypes.POINTER(_AdapterAddresses)),
        ("AdapterName", ctypes.c_char_p),
        ("FirstUnicastAddress", ctypes.POINTER(_UnicastAddress)),
        ("FirstAnycastAddress", ctypes.c_void_p),
        ("FirstMulticastAddress", ctypes.c_void_p),
        ("FirstDnsServerAddress", ctypes.c_void_p),
        ("DnsSuffix", wintypes.LPWSTR),
        ("Description", wintypes.LPWSTR),
        ("FriendlyName", wintypes.LPWSTR),
        ("PhysicalAddress", ctypes.c_ubyte * 8),
        ("PhysicalAddressLength", wintypes.DWORD),
        ("Flags", wintypes.DWORD),
        ("Mtu", wintypes.DWORD),
        ("IfType", wintypes.DWORD),
        ("OperStatus", ctypes.c_int),
        ("Ipv6IfIndex", wintypes.DWORD),
        ("ZoneIndices", wintypes.DWORD * 16),
        ("FirstPrefix", ctypes.c_void_p),
    ]

    get_adapters = ctypes.windll.iphlpapi.GetAdaptersAddresses
    get_adapters.restype = wintypes.ULONG
    size = wintypes.ULONG(15000)
    buffer = ctypes.create_string_buffer(size.value)
    result = get_adapters(0, 0, None, buffer, ctypes.byref(size))
    if result == 111:  # ERROR_BUFFER_OVERFLOW: retry at the size asked for
        buffer = ctypes.create_string_buffer(size.value)
        result = get_adapters(0, 0, None, buffer, ctypes.byref(size))
    if result != 0:
        return
    adapter = ctypes.cast(buffer, ctypes.POINTER(_AdapterAddresses))
    while adapter:
        entry = adapter.contents
        if entry.OperStatus == 1:  # IfOperStatusUp
            name = "lo" if entry.IfType == 24 else (entry.FriendlyName or None)
            unicast = entry.FirstUnicastAddress
            while unicast:
                item = unicast.contents
                raw = ctypes.string_at(
                    item.Address.lpSockaddr, item.Address.iSockaddrLength
                )
                parsed = _parse_sockaddr(raw)
                if parsed is not None:
                    family, address, scope = parsed
                    if family == socket.AF_INET6 and not scope:
                        scope = int(entry.Ipv6IfIndex)
                    add(name, address, family, scope)
                unicast = item.Next if item.Next else None
        adapter = entry.Next if entry.Next else None


def _parse_if_inet6(text: str) -> list[tuple[str, int, str]]:
    """Parse ``/proc/net/if_inet6`` rows: (address, ifindex, name)."""
    rows: list[tuple[str, int, str]] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 6:
            continue
        try:
            address = str(ipaddress.IPv6Address(int(parts[0], 16)))
            index = int(parts[1], 16)
        except ValueError:
            continue
        rows.append((address, index, parts[5]))
    return rows


def _enumerate_posix(endpoints: list[Endpoint], names: list[str], add) -> None:
    if os.name == "posix":
        try:
            import fcntl

            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                for name in names:
                    if name == "lo":
                        continue
                    try:
                        packed = struct.pack("256s", name.encode()[:15])
                        result = fcntl.ioctl(probe.fileno(), 0x8915, packed)
                        address = socket.inet_ntoa(result[20:24])
                        add(name, address, socket.AF_INET)
                    except OSError:
                        continue
            finally:
                probe.close()
        except ImportError:
            pass
        # IPv6 addresses from the proc table: link-local, unique-
        # local and global alike -- selection decides which ones
        # are advertised, enumeration must not hide routable ones.
        try:
            with open("/proc/net/if_inet6", encoding="ascii") as handle:
                for address, index, name in _parse_if_inet6(handle.read()):
                    add(name, address, socket.AF_INET6, index)
        except OSError:
            pass
    _ = endpoints


def _resolve_bind_addresses(host: str) -> list[tuple[int, str, int]]:
    """Resolve a hostname bind (e.g. ``localhost``) to numeric
    ``(family, address, scope_id)`` entries; empty when it does
    not resolve."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return []
    resolved: list[tuple[int, str, int]] = []
    seen: set[tuple[int, str]] = set()
    for family, _type, _proto, _canon, sockaddr in infos:
        if family not in (socket.AF_INET, socket.AF_INET6) or not sockaddr:
            continue
        address = str(sockaddr[0]).split("%", 1)[0]
        try:
            ipaddress.ip_address(address)
        except ValueError:
            continue
        if (family, address) in seen:
            continue
        seen.add((family, address))
        scope = (
            int(sockaddr[3]) if family == socket.AF_INET6 and len(sockaddr) > 3 else 0
        )
        resolved.append((family, address, scope))
    return resolved


def _listener_family(bind_host: str, public_base_url: str) -> Optional[int]:
    """The address family the HTTP listener confines us to, if any.

    A public base URL is an independently reachable destination,
    so it lifts the restriction.  A wildcard or specific IPv4
    bind leaves no IPv6 listener (and the reverse), so endpoints
    of the other family would point at a port nothing serves.
    """
    if (public_base_url or "").strip():
        return None
    host = (bind_host or "").strip()
    if host == "0.0.0.0":
        return socket.AF_INET
    if host == "::":
        return socket.AF_INET6
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # A hostname bind confines the listener only when every
        # resolved address shares one family (``localhost`` may
        # resolve to both, and then neither family is excluded).
        families = {family for family, _addr, _scope in _resolve_bind_addresses(host)}
        if len(families) == 1:
            return families.pop()
        return None
    return socket.AF_INET6 if address.version == 6 else socket.AF_INET


def select_endpoints(
    endpoints: Iterable[Endpoint],
    *,
    interfaces: Sequence[str] = (),
    subnets: Sequence[str] = (),
    bind_host: str = "",
    public_base_url: str = "",
) -> list[Endpoint]:
    """Apply the bind-address, family, interface and subnet filters.

    The filters intersect: a specific HTTP bind address narrows
    the set to that address, and the discovery restrictions still
    apply on top of it (a restricted-out bind address announces
    nowhere).
    """
    selected = list(endpoints)
    host = (bind_host or "").strip()
    if host and host not in ("0.0.0.0", "::"):
        matched = [ep for ep in selected if ep.address == host]
        if matched:
            selected = matched
        else:
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                address = None
            if address is not None:
                family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
                selected = [Endpoint(None, host, family)]
            else:
                # A hostname bind (e.g. ``localhost``): the listener
                # serves the addresses the name resolves to, so
                # select those -- the enumerated numeric endpoints
                # when they cover them, the resolved addresses
                # themselves otherwise.  An unresolvable name
                # announces nowhere.
                resolved = _resolve_bind_addresses(host)
                if not resolved:
                    return []
                resolved_addresses = {addr for _fam, addr, _scope in resolved}
                matched = [ep for ep in selected if ep.address in resolved_addresses]
                if matched:
                    selected = matched
                else:
                    selected = [
                        Endpoint(None, addr, family, scope)
                        for family, addr, scope in resolved
                    ]
    family = _listener_family(bind_host, public_base_url)
    if family is not None:
        selected = [ep for ep in selected if ep.family == family]
    if interfaces:
        wanted = set(interfaces)
        selected = [ep for ep in selected if ep.name in wanted]
    if subnets:
        networks = _parse_networks(subnets)
        selected = [ep for ep in selected if _address_in_networks(ep.address, networks)]
    if not (public_base_url or "").strip():
        # An IPv6 link-local LOCATION is unusable for other hosts:
        # the address names no interface on their side, and a zone
        # ID would name one of ours only by coincidence.  Do not
        # advertise those interfaces at all.  With a public base
        # URL the announced URL carries no local address, so the
        # announcement itself stays useful.
        selected = [ep for ep in selected if not _is_ipv6_link_local(ep)]
    return selected


def _is_ipv6_link_local(endpoint: Endpoint) -> bool:
    if endpoint.family != socket.AF_INET6:
        return False
    try:
        return ipaddress.ip_address(endpoint.address).is_link_local
    except ValueError:
        return False


def _pktinfo_ifindex(family: int, ancdata) -> Optional[int]:
    """Extract the receiving interface index from packet info."""
    try:
        if family == socket.AF_INET:
            level, ctype = socket.IPPROTO_IP, getattr(socket, "IP_PKTINFO", 8)
            offset = 0
        else:
            level = socket.IPPROTO_IPV6
            ctype = getattr(socket, "IPV6_PKTINFO", 50)
            offset = 16
        for cmsg_level, cmsg_type, cmsg_data in ancdata:
            if cmsg_level == level and cmsg_type == ctype:
                return struct.unpack_from("I", cmsg_data, offset)[0]
    except (OSError, struct.error, AttributeError):
        return None
    return None


class SsdpAdvertiser:
    """Announces one agent on every selected interface until stopped."""

    def __init__(
        self,
        identity: AgentIdentity,
        *,
        agent_port: int,
        bind_host: str = "0.0.0.0",
        public_base_url: str = "",
        version: str = "",
        interfaces: Sequence[str] = (),
        subnets: Sequence[str] = (),
        ssdp_port: int = SSDP_PORT,
        max_age: int = MAX_AGE_SECONDS,
        endpoint_provider: Callable[[], list[Endpoint]] = enumerate_endpoints,
    ) -> None:
        self._identity = identity
        self._agent_port = agent_port
        self._bind_host = bind_host
        self._public_base_url = public_base_url
        self._server = server_field(version)
        self._interfaces = tuple(interfaces)
        self._subnets = tuple(subnets)
        self._networks = _parse_networks(self._subnets)
        self._ssdp_port = ssdp_port
        self._max_age = max_age
        self._endpoint_provider = endpoint_provider
        self._endpoints: list[Endpoint] = []
        self._receivers: dict[int, socket.socket] = {}
        self._by_ifindex: dict[tuple[int, int], Endpoint] = {}
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    @property
    def endpoints(self) -> list[Endpoint]:
        return list(self._endpoints)

    # -- lifecycle -------------------------------------------------

    def start(self) -> int:
        """Open the receivers and start announcing; returns the
        number of endpoints being announced (0 when none usable)."""
        if self._agent_port <= 0 and not (self._public_base_url or "").strip():
            # Port zero means the OS assigns the HTTP port at bind
            # time, after the advertiser starts: every LOCATION
            # would announce port 0, which no client can use.  A
            # public base URL pins the advertised address instead,
            # so it is unaffected.
            self._endpoints = []
            return 0
        self._endpoints = self._select_current()
        self._open_receivers()
        if not self._receivers:
            self._endpoints = []
            return 0
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="a2a-ssdp-advertise", daemon=True
        )
        self._thread.start()
        return len(self._endpoints)

    def stop(self) -> None:
        """Withdraw the announcements (ssdp:byebye) and stop."""
        self._stop_event.set()
        thread, self._thread = self._thread, None
        try:
            if thread is not None:
                thread.join(timeout=5)
        finally:
            # Withdraw and clean up even when the join is
            # interrupted (a second Ctrl+C during shutdown): peers
            # otherwise keep treating this agent as online until
            # the announcement max-age expires.
            for endpoint in list(self._endpoints):
                self._send_notify(endpoint, "ssdp:byebye")
            self._close_receivers()
            self._endpoints = []

    # -- setup -----------------------------------------------------

    def _select_current(self) -> list[Endpoint]:
        return select_endpoints(
            self._endpoint_provider(),
            interfaces=self._interfaces,
            subnets=self._subnets,
            bind_host=self._bind_host,
            public_base_url=self._public_base_url,
        )

    def _open_receivers(self) -> None:
        families = {ep.family for ep in self._endpoints}
        for family in families:
            sock = self._open_receiver(family)
            if sock is not None:
                self._receivers[family] = sock
        # Families whose receiver failed lose their endpoints:
        # announcements we cannot hear searches on are of no use.
        self._endpoints = [ep for ep in self._endpoints if ep.family in self._receivers]
        self._by_ifindex = {}
        for endpoint in self._endpoints:
            index = endpoint.scope_id
            if endpoint.family == socket.AF_INET and endpoint.name:
                try:
                    index = socket.if_nametoindex(endpoint.name)
                except (OSError, AttributeError):
                    index = 0
            if index:
                self._by_ifindex[(endpoint.family, index)] = endpoint

    def _open_receiver(self, family: int) -> Optional[socket.socket]:
        try:
            sock = socket.socket(family, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                try:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                except OSError:
                    pass
                sock.bind(("::", self._ssdp_port))
            else:
                sock.bind(("0.0.0.0", self._ssdp_port))
        except OSError:
            return None
        # Join the group on every advertised interface of this
        # family.  A failed join (restricted network, odd driver)
        # keeps the socket: unicast traffic still works.
        for endpoint in self._endpoints:
            if endpoint.family != family:
                continue
            try:
                if family == socket.AF_INET6:
                    group = socket.inet_pton(socket.AF_INET6, SSDP_MULTICAST_V6)
                    sock.setsockopt(
                        socket.IPPROTO_IPV6,
                        socket.IPV6_JOIN_GROUP,
                        struct.pack("16sI", group, endpoint.scope_id),
                    )
                else:
                    membership = struct.pack(
                        "4s4s",
                        socket.inet_aton(SSDP_MULTICAST_V4),
                        socket.inet_aton(endpoint.address),
                    )
                    sock.setsockopt(
                        socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership
                    )
            except OSError:
                continue
        try:
            if family == socket.AF_INET6:
                sock.setsockopt(
                    socket.IPPROTO_IPV6,
                    getattr(socket, "IPV6_RECVPKTINFO", 49),
                    1,
                )
            else:
                sock.setsockopt(socket.IPPROTO_IP, getattr(socket, "IP_PKTINFO", 8), 1)
        except OSError:
            pass
        if family == socket.AF_INET:
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
            except OSError:
                pass
        sock.setblocking(False)
        return sock

    def _close_receivers(self) -> None:
        for sock in self._receivers.values():
            try:
                sock.close()
            except OSError:
                pass
        self._receivers = {}
        self._by_ifindex = {}

    # -- sending ---------------------------------------------------

    def _send_notify(self, endpoint: Endpoint, nts: str) -> None:
        sock = self._receivers.get(endpoint.family)
        if sock is None:
            return
        payload = build_notify(
            self._identity,
            endpoint,
            nts=nts,
            agent_port=self._agent_port,
            server=self._server,
            public_base_url=self._public_base_url,
            max_age=self._max_age,
        )
        try:
            if endpoint.family == socket.AF_INET6:
                sock.setsockopt(
                    socket.IPPROTO_IPV6,
                    socket.IPV6_MULTICAST_IF,
                    struct.pack("I", endpoint.scope_id),
                )
                sock.sendto(
                    payload, (SSDP_MULTICAST_V6, self._ssdp_port, 0, endpoint.scope_id)
                )
            else:
                sock.setsockopt(
                    socket.IPPROTO_IP,
                    socket.IP_MULTICAST_IF,
                    socket.inet_aton(endpoint.address),
                )
                sock.sendto(payload, (SSDP_MULTICAST_V4, self._ssdp_port))
        except OSError:
            pass

    # -- main loop -------------------------------------------------

    def _resolve_endpoint(
        self, family: int, ifindex: Optional[int], sender: str
    ) -> Optional[Endpoint]:
        candidates = [ep for ep in self._endpoints if ep.family == family]
        if not candidates:
            return None
        if ifindex:
            endpoint = self._by_ifindex.get((family, ifindex))
            if endpoint is not None:
                return endpoint
            # Packet info names the receiving interface and it is
            # not one of the selected endpoints: the search arrived
            # on an excluded interface and must not be answered.
            # Reject only when every candidate's interface is known,
            # so endpoints without a resolvable index (a specific
            # bind address, hostname fallback) still fall through
            # to the no-packet-info handling below.
            mapped = {
                ep
                for (ep_family, _index), ep in self._by_ifindex.items()
                if ep_family == family
            }
            if mapped and all(ep in mapped for ep in candidates):
                return None
        if len(candidates) == 1:
            return candidates[0]
        # No packet info: a loopback sender is after the loopback
        # endpoint, anyone else after a non-loopback one.
        sender_is_loopback = sender.split("%", 1)[0] in ("127.0.0.1", "::1")
        for endpoint in candidates:
            if endpoint.is_loopback == sender_is_loopback:
                return endpoint
        return candidates[0]

    def _refresh(self) -> None:
        selected = self._select_current()
        if selected != self._endpoints:
            vanished = [ep for ep in self._endpoints if ep not in selected]
            for endpoint in vanished:
                self._send_notify(endpoint, "ssdp:byebye")
            self._close_receivers()
            self._endpoints = selected
            self._open_receivers()
        for endpoint in list(self._endpoints):
            self._send_notify(endpoint, "ssdp:alive")

    def _run(self) -> None:
        selector = selectors.DefaultSelector()
        registered: set[int] = set()

        def sync_selector() -> None:
            wanted = {id(sock): sock for sock in self._receivers.values()}
            for key in list(selector.get_map().values()):
                if id(key.fileobj) not in wanted:
                    try:
                        selector.unregister(key.fileobj)
                    except (KeyError, ValueError):
                        pass
                    registered.discard(id(key.fileobj))
            for sock_id, sock in wanted.items():
                if sock_id not in registered:
                    selector.register(sock, selectors.EVENT_READ)
                    registered.add(sock_id)

        pending: list[tuple[float, socket.socket, bytes, tuple]] = []
        for endpoint in list(self._endpoints):
            self._send_notify(endpoint, "ssdp:alive")
        repeat_alive_at: float | None = time.monotonic() + _ALIVE_REPEAT_DELAY
        next_refresh = time.monotonic() + max(1.0, self._max_age / 2)
        try:
            while not self._stop_event.is_set():
                sync_selector()
                now = time.monotonic()
                deadlines = [next_refresh] + [item[0] for item in pending]
                if repeat_alive_at is not None:
                    deadlines.append(repeat_alive_at)
                timeout = max(0.0, min(0.5, min(deadlines) - now))
                events = selector.select(timeout) if registered else []
                if not registered:
                    self._stop_event.wait(timeout)
                for key, _mask in events:
                    sock = key.fileobj
                    try:
                        if hasattr(sock, "recvmsg"):
                            data, ancdata, _flags, sender = sock.recvmsg(65535, 1024)
                            ifindex = _pktinfo_ifindex(sock.family, ancdata)
                        else:
                            data, sender = sock.recvfrom(65535)
                            ifindex = None
                    except OSError:
                        continue
                    mx = parse_search(data)
                    if mx is None:
                        continue
                    sender_host = str(sender[0])
                    if self._networks and not _address_in_networks(
                        sender_host, self._networks
                    ):
                        continue
                    endpoint = self._resolve_endpoint(sock.family, ifindex, sender_host)
                    if endpoint is None:
                        continue
                    payload = build_search_response(
                        self._identity,
                        endpoint,
                        agent_port=self._agent_port,
                        server=self._server,
                        public_base_url=self._public_base_url,
                        max_age=self._max_age,
                    )
                    pending.append(
                        (
                            time.monotonic() + random.uniform(0, mx),
                            sock,
                            payload,
                            sender,
                        )
                    )
                now = time.monotonic()
                due = [item for item in pending if item[0] <= now]
                pending = [item for item in pending if item[0] > now]
                for _deadline, sock, payload, sender in due:
                    try:
                        sock.sendto(payload, sender)
                    except OSError:
                        pass
                if repeat_alive_at is not None and now >= repeat_alive_at:
                    repeat_alive_at = None
                    for endpoint in list(self._endpoints):
                        self._send_notify(endpoint, "ssdp:alive")
                if now >= next_refresh:
                    next_refresh = now + max(1.0, self._max_age / 2)
                    self._refresh()
        finally:
            selector.close()
