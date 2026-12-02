"""SSDP advertisement for the A2A UPnP discovery extension.

This module implements the server side of Section 6 of the A2A
extension "UPnP Discovery for A2A Agents on a Local Network"
(draft-ukawa-a2a-upnp-discovery, extension version 1):

- On start the agent announces itself with NOTIFY "ssdp:alive"
  messages to the SSDP multicast groups (239.255.255.250 for IPv4,
  FF02::C for IPv6) on each selected interface, and repeats the
  announcement before the announced lifetime (max-age) expires.
- On shutdown it withdraws the announcement with "ssdp:byebye".
- It answers M-SEARCH requests for the extension's service type
  (or "ssdp:all") by unicast, after a random delay between 0 and
  the request's MX value.
- When one of the agent's own advertised addresses changes while
  it runs, the old address is withdrawn and the new one announced.

Every advertised LOCATION is the Agent Card URL on the address of
the interface the announcement is sent on, so it is reachable on
that network; a configured public base URL replaces the per
interface URLs.  Advertisement is opt-in (see discovery.py) and
may be restricted to configured interfaces or subnets; when it is,
searches arriving from outside the configured set are not
answered.

The advertiser runs its sockets on one background thread.  Nothing
here may take the A2A server down: socket failures only drop the
affected interface.
"""

from __future__ import annotations

import ipaddress
import platform
import random
import selectors
import socket
import struct
import threading
import time
from dataclasses import dataclass
from email.utils import formatdate

from .discovery import SSDP_SERVICE_TYPE, AgentIdentity

SSDP_PORT = 1900
SSDP_MULTICAST_V4 = "239.255.255.250"
SSDP_MULTICAST_V6 = "FF02::C"
MAX_AGE_SECONDS = 1800
CARD_PATH = "/.well-known/agent-card.json"

_MX_CAP_SECONDS = 5.0
_ALIVE_REPEAT_DELAY = 0.4


def server_field(version: str) -> str:
    """The SERVER header value, in the shape of the draft's examples."""
    return f"{platform.system()}/{platform.release()} UPnP/2.0 uagent/{version}"


def usn_for(identity: AgentIdentity) -> str:
    return f"uuid:{identity.agent_uuid}::{SSDP_SERVICE_TYPE}"


@dataclass(frozen=True)
class Endpoint:
    """One local address the agent advertises on."""

    name: str | None
    address: str
    family: int  # socket.AF_INET or socket.AF_INET6
    scope_id: int = 0

    @property
    def is_loopback(self) -> bool:
        try:
            return ipaddress.ip_address(self.address).is_loopback
        except ValueError:
            return False


def card_url_for(endpoint: Endpoint, agent_port: int, public_base_url: str = "") -> str:
    """The Agent Card URL advertised on one endpoint.

    A configured public base URL is authoritative and is used on
    every interface; otherwise the URL carries the endpoint's own
    address, so it is reachable on that interface's network.
    """
    if public_base_url:
        return public_base_url.rstrip("/") + CARD_PATH
    host = endpoint.address
    if endpoint.family == socket.AF_INET6:
        host = f"[{host}]"
    return f"http://{host}:{agent_port}{CARD_PATH}"


def _multicast_host_header(endpoint: Endpoint, ssdp_port: int) -> str:
    if endpoint.family == socket.AF_INET6:
        return f"[{SSDP_MULTICAST_V6}]:{ssdp_port}"
    return f"{SSDP_MULTICAST_V4}:{ssdp_port}"


def build_notify(
    identity: AgentIdentity,
    endpoint: Endpoint,
    *,
    nts: str,
    agent_port: int,
    public_base_url: str = "",
    server: str,
    max_age: int = MAX_AGE_SECONDS,
    ssdp_port: int = SSDP_PORT,
) -> bytes:
    """Build a NOTIFY message (ssdp:alive or ssdp:byebye)."""
    lines = [
        "NOTIFY * HTTP/1.1",
        f"HOST: {_multicast_host_header(endpoint, ssdp_port)}",
    ]
    if nts == "ssdp:alive":
        lines += [
            f"CACHE-CONTROL: max-age={max_age}",
            f"LOCATION: {card_url_for(endpoint, agent_port, public_base_url)}",
        ]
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
    public_base_url: str = "",
    server: str,
    max_age: int = MAX_AGE_SECONDS,
    date: str | None = None,
) -> bytes:
    """Build the unicast M-SEARCH response for one endpoint."""
    lines = [
        "HTTP/1.1 200 OK",
        f"CACHE-CONTROL: max-age={max_age}",
        f"DATE: {date if date is not None else formatdate(usegmt=True)}",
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


def parse_search(data: bytes) -> float | None:
    """Return the MX delay cap for a matching M-SEARCH, else None.

    A request matches when its ST header is the extension's service
    type or "ssdp:all".  Malformed packets and other SSDP traffic
    return None.
    """
    try:
        text = data.decode("iso-8859-1")
    except Exception:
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
    st = headers.get("st", "")
    if st.lower() not in (SSDP_SERVICE_TYPE.lower(), "ssdp:all"):
        return None
    try:
        mx = float(headers.get("mx", "1"))
    except ValueError:
        mx = 1.0
    return max(0.0, min(mx, _MX_CAP_SECONDS))


def _loopback_scope_id() -> int:
    try:
        for index, name in socket.if_nameindex():
            if name == "lo":
                return index
    except Exception:
        pass
    return 0


def enumerate_endpoints() -> list[Endpoint]:
    """List this machine's addresses advertisement can use.

    Loopback is always present (agents on the same machine are in
    scope).  IPv6 endpoints carry link-local addresses: the FF02::C
    group is link-local, so the announced LOCATION must be an
    address reachable on that link.
    """
    endpoints: list[Endpoint] = []
    seen: set[tuple[int, str]] = set()

    def add(name: str | None, address: str, family: int, scope_id: int = 0) -> None:
        key = (family, address)
        if key in seen:
            return
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return
        if ip.is_unspecified:
            return
        if family == socket.AF_INET6 and not (ip.is_link_local or ip.is_loopback):
            return
        seen.add(key)
        endpoints.append(Endpoint(name, address, family, scope_id))

    add("lo", "127.0.0.1", socket.AF_INET)
    add("lo", "::1", socket.AF_INET6, _loopback_scope_id())

    found_posix_v4 = False
    try:
        import fcntl

        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for _index, name in socket.if_nameindex():
                ifreq = struct.pack(
                    "16sH14s", name.encode("utf-8")[:15], socket.AF_INET, b"\x00" * 14
                )
                try:
                    result = fcntl.ioctl(probe.fileno(), 0x8915, ifreq)
                except OSError:
                    continue
                add(name, socket.inet_ntoa(result[20:24]), socket.AF_INET)
                found_posix_v4 = True
        finally:
            probe.close()
    except Exception:
        pass

    try:
        with open("/proc/net/if_inet6", encoding="ascii") as handle:
            for line in handle:
                parts = line.split()
                if len(parts) < 6:
                    continue
                raw = bytes.fromhex(parts[0])
                address = str(ipaddress.IPv6Address(raw))
                add(parts[5], address, socket.AF_INET6, int(parts[1], 16))
    except Exception:
        pass

    if not found_posix_v4:
        # Fallback (notably Windows): the hostname's addresses,
        # without interface names.
        for family in (socket.AF_INET, socket.AF_INET6):
            try:
                infos = socket.getaddrinfo(
                    socket.gethostname(), None, family, socket.SOCK_DGRAM
                )
            except Exception:
                continue
            for info in infos:
                sockaddr = info[4]
                scope_id = int(sockaddr[3]) if len(sockaddr) > 3 else 0
                add(None, str(sockaddr[0]), family, scope_id)

    return endpoints


def _parse_networks(
    subnets: list[str],
) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    networks = []
    for item in subnets:
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return networks


def _address_in_networks(
    address: str,
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    return any(ip in network for network in networks)


def select_endpoints(
    endpoints: list[Endpoint],
    *,
    interfaces: list[str] | None = None,
    subnets: list[str] | None = None,
    bind_host: str = "",
) -> list[Endpoint]:
    """Apply the operator's restrictions to the enumerated endpoints.

    When the HTTP server binds one specific address, only that
    address can serve the advertised card, so it is the only
    endpoint.  Interface and subnet restrictions are honored as
    configured (an endpoint whose interface name is unknown cannot
    be shown to match a name restriction and is dropped).
    """
    host = (bind_host or "").strip()
    if host and host not in ("0.0.0.0", "::"):
        selected = [ep for ep in endpoints if ep.address == host]
        if selected:
            return selected
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return []
        family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        return [Endpoint(None, host, family, 0)]
    selected = list(endpoints)
    if interfaces:
        wanted = set(interfaces)
        selected = [ep for ep in selected if ep.name in wanted]
    if subnets:
        networks = _parse_networks(subnets)
        selected = [ep for ep in selected if _address_in_networks(ep.address, networks)]
    return selected


class SsdpAdvertiser:
    """Announces one agent on the selected endpoints from a thread."""

    def __init__(
        self,
        identity: AgentIdentity,
        *,
        agent_port: int,
        bind_host: str = "0.0.0.0",
        public_base_url: str = "",
        version: str = "unknown",
        interfaces: list[str] | None = None,
        subnets: list[str] | None = None,
        ssdp_port: int = SSDP_PORT,
        max_age: int = MAX_AGE_SECONDS,
        endpoint_provider=enumerate_endpoints,
    ) -> None:
        self._identity = identity
        self._agent_port = int(agent_port)
        self._bind_host = bind_host
        self._public_base_url = public_base_url
        self._server = server_field(version)
        self._interfaces = list(interfaces or [])
        self._subnets = list(subnets or [])
        self._networks = _parse_networks(self._subnets)
        self._ssdp_port = int(ssdp_port)
        self._max_age = int(max_age)
        self._endpoint_provider = endpoint_provider
        self._sockets: dict[Endpoint, socket.socket] = {}
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def endpoints(self) -> list[Endpoint]:
        return list(self._sockets.keys())

    def _selected_endpoints(self) -> list[Endpoint]:
        return select_endpoints(
            self._endpoint_provider(),
            interfaces=self._interfaces,
            subnets=self._subnets,
            bind_host=self._bind_host,
        )

    def _open_socket(self, endpoint: Endpoint) -> socket.socket | None:
        # One unusable interface (address already gone, multicast
        # unsupported, ...) must not stop the others, so a bind
        # failure drops only this endpoint.  Joining the group can
        # fail in restricted networks while unicast still works, so
        # a failed join keeps its (bound) socket.
        try:
            sock = socket.socket(endpoint.family, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if endpoint.family == socket.AF_INET6:
                sock.bind((endpoint.address, self._ssdp_port, 0, endpoint.scope_id))
            else:
                sock.bind((endpoint.address, self._ssdp_port))
        except OSError:
            return None
        try:
            if endpoint.family == socket.AF_INET6:
                group = socket.inet_pton(socket.AF_INET6, SSDP_MULTICAST_V6)
                sock.setsockopt(
                    socket.IPPROTO_IPV6,
                    socket.IPV6_JOIN_GROUP,
                    struct.pack("16sI", group, endpoint.scope_id),
                )
                if endpoint.scope_id:
                    sock.setsockopt(
                        socket.IPPROTO_IPV6,
                        socket.IPV6_MULTICAST_IF,
                        struct.pack("I", endpoint.scope_id),
                    )
            else:
                membership = struct.pack(
                    "4s4s",
                    socket.inet_aton(SSDP_MULTICAST_V4),
                    socket.inet_aton(endpoint.address),
                )
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
                sock.setsockopt(
                    socket.IPPROTO_IP,
                    socket.IP_MULTICAST_IF,
                    socket.inet_aton(endpoint.address),
                )
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        except OSError:
            pass
        sock.setblocking(False)
        return sock

    def _multicast_target(self, endpoint: Endpoint) -> tuple:
        if endpoint.family == socket.AF_INET6:
            return (SSDP_MULTICAST_V6, self._ssdp_port, 0, endpoint.scope_id)
        return (SSDP_MULTICAST_V4, self._ssdp_port)

    def _send_notify(self, endpoint: Endpoint, nts: str) -> None:
        sock = self._sockets.get(endpoint)
        if sock is None:
            return
        payload = build_notify(
            self._identity,
            endpoint,
            nts=nts,
            agent_port=self._agent_port,
            public_base_url=self._public_base_url,
            server=self._server,
            max_age=self._max_age,
            ssdp_port=self._ssdp_port,
        )
        try:
            sock.sendto(payload, self._multicast_target(endpoint))
        except OSError:
            pass

    def start(self) -> int:
        """Open the endpoint sockets and start announcing.

        Returns the number of endpoints actually announced on.
        """
        for endpoint in self._selected_endpoints():
            sock = self._open_socket(endpoint)
            if sock is not None:
                self._sockets[endpoint] = sock
        if not self._sockets:
            return 0
        self._thread = threading.Thread(
            target=self._run, name="a2a-ssdp-advertise", daemon=True
        )
        self._thread.start()
        return len(self._sockets)

    def stop(self) -> None:
        """Withdraw the announcements and close the sockets."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        for endpoint in list(self._sockets):
            self._send_notify(endpoint, "ssdp:byebye")
        for sock in self._sockets.values():
            try:
                sock.close()
            except OSError:
                pass
        self._sockets.clear()

    def _run(self) -> None:
        selector = selectors.DefaultSelector()
        for endpoint, sock in self._sockets.items():
            selector.register(sock, selectors.EVENT_READ, endpoint)
        pending: list[tuple[float, socket.socket, bytes, tuple]] = []
        # Announce a small number of times at a short interval.
        now = time.monotonic()
        for endpoint in list(self._sockets):
            self._send_notify(endpoint, "ssdp:alive")
        repeat_alive_at: float | None = now + _ALIVE_REPEAT_DELAY
        next_refresh = now + max(1.0, self._max_age / 2)
        try:
            while not self._stop_event.is_set():
                now = time.monotonic()
                deadlines = [next_refresh] + [item[0] for item in pending]
                if repeat_alive_at is not None:
                    deadlines.append(repeat_alive_at)
                timeout = max(0.0, min(0.5, min(deadlines) - now))
                for key, _mask in selector.select(timeout):
                    endpoint = key.data
                    sock = key.fileobj
                    try:
                        data, sender = sock.recvfrom(65535)
                    except OSError:
                        continue
                    mx = parse_search(data)
                    if mx is None:
                        continue
                    if self._networks and not _address_in_networks(
                        str(sender[0]), self._networks
                    ):
                        continue
                    payload = build_search_response(
                        self._identity,
                        endpoint,
                        agent_port=self._agent_port,
                        public_base_url=self._public_base_url,
                        server=self._server,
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
                    for endpoint in list(self._sockets):
                        self._send_notify(endpoint, "ssdp:alive")
                if now >= next_refresh:
                    self._refresh(selector)
                    next_refresh = now + max(1.0, self._max_age / 2)
        finally:
            selector.close()

    def _refresh(self, selector: selectors.DefaultSelector) -> None:
        """Re-check the endpoint set and re-announce.

        New addresses are announced; vanished ones are withdrawn
        (best effort) and their sockets closed.
        """
        current = self._selected_endpoints()
        for endpoint in current:
            if endpoint not in self._sockets:
                sock = self._open_socket(endpoint)
                if sock is not None:
                    self._sockets[endpoint] = sock
                    selector.register(sock, selectors.EVENT_READ, endpoint)
        for endpoint in list(self._sockets):
            if endpoint not in current:
                self._send_notify(endpoint, "ssdp:byebye")
                sock = self._sockets.pop(endpoint)
                try:
                    selector.unregister(sock)
                except Exception:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
        for endpoint in list(self._sockets):
            self._send_notify(endpoint, "ssdp:alive")
