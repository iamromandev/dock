"""Finding machines that are pairing: mDNS (`_dockmesh._tcp.local.`), optional, never trusted.

An announcement is only a hint of where to connect: it carries the fingerprint, but the fingerprint is
authenticated by the pairing code, not by what is announced. When zeroconf or multicast does not work, every
command that uses discovery also takes --address.

The zeroconf calls sit behind a small backend (`register`, `unregister`, `browse`, `close`) that `factory`
replaces in tests.
"""

from __future__ import annotations

import contextlib
import ipaddress
import time
from collections.abc import Callable
from dataclasses import dataclass

from hostkit.mesh.wire import MESH_PROTO, MeshError

SERVICE_TYPE = "_dockmesh._tcp.local."
ROLE_PAIRING = "pairing"
MAX_FOUND = 16  # machines `browse` reports: anyone on the LAN can announce names, so the list is capped
BROWSE_BUDGET = 5.0  # seconds in total that one browse may take, lookups included


class DiscoveryError(MeshError):
    pass


@dataclass
class Found:
    name: str
    addresses: list[str]
    port: int
    properties: dict[str, str]


def _label(name: str) -> str:
    return name.replace(".", "-")[:63]


def local_addresses() -> list[str]:
    """This machine's IPv4 addresses other than loopback (loopback when there is none)."""
    import ifaddr  # a dependency of zeroconf

    found = [
        str(ip.ip)
        for adapter in ifaddr.get_adapters()
        for ip in adapter.ips
        if ip.is_IPv4 and not str(ip.ip).startswith("127.")
    ]
    return found or ["127.0.0.1"]


class ZeroconfBackend:
    def __init__(self):
        from zeroconf import IPVersion, Zeroconf

        self._zc = Zeroconf(ip_version=IPVersion.V4Only)
        self._infos: dict[str, object] = {}

    def register(self, name, addresses, port, properties):
        from zeroconf import ServiceInfo

        label = _label(name)
        info = ServiceInfo(
            SERVICE_TYPE,
            f"{label}.{SERVICE_TYPE}",
            port=port,
            properties=properties,
            addresses=[ipaddress.ip_address(a).packed for a in addresses],
            server=f"{label}.local.",
        )
        self._zc.register_service(info)
        self._infos[name] = info

    def unregister(self, name):
        info = self._infos.pop(name, None)
        if info is not None:
            self._zc.unregister_service(info)

    def browse(self, timeout):
        from zeroconf import ServiceBrowser, ServiceStateChange

        names: set[str] = set()

        def on_change(zeroconf, service_type, name, state_change):
            if state_change is ServiceStateChange.Added:
                names.add(name)

        start = time.monotonic()
        timeout = min(timeout, BROWSE_BUDGET)
        browser = ServiceBrowser(self._zc, SERVICE_TYPE, handlers=[on_change])
        try:
            time.sleep(timeout)
        finally:
            browser.cancel()
        found = []
        for full in sorted(names)[:MAX_FOUND]:
            left = BROWSE_BUDGET - (time.monotonic() - start)
            if left <= 0:
                break
            info = self._zc.get_service_info(SERVICE_TYPE, full, timeout=int(min(left, 1.0) * 1000))
            if info is None:
                continue
            props = {
                k.decode(errors="replace"): (v or b"").decode(errors="replace")
                for k, v in info.properties.items()
            }
            found.append(
                Found(full.removesuffix("." + SERVICE_TYPE), info.parsed_addresses(), info.port or 0, props)
            )
        return found

    def close(self):
        self._zc.close()


def announce(
    name: str,
    port: int,
    role: str,
    fingerprint: str,
    *,
    factory: Callable[[], object] = ZeroconfBackend,
    addresses: list[str] | None = None,
) -> Callable[[], None]:
    """Announce this machine; returns a function that withdraws the announcement (safe to call twice)."""
    try:
        backend = factory()
    except Exception as e:  # zeroconf not importable, no network interface, socket errors
        raise DiscoveryError(f"cannot announce on the network ({type(e).__name__}: {e})") from e
    try:
        backend.register(
            name,
            addresses or local_addresses(),
            port,
            {"proto": str(MESH_PROTO), "fp": fingerprint, "role": role},
        )
    except Exception as e:
        backend.close()
        raise DiscoveryError(f"cannot announce on the network ({type(e).__name__}: {e})") from e
    closed = False

    def close() -> None:
        nonlocal closed
        if closed:
            return
        closed = True
        with contextlib.suppress(Exception):
            backend.unregister(name)
        with contextlib.suppress(Exception):
            backend.close()

    return close


def _ipv4(addresses: list[str]) -> str | None:
    for a in addresses:
        with contextlib.suppress(ValueError):
            if isinstance(ipaddress.ip_address(a), ipaddress.IPv4Address):
                return a
    return None


def browse(
    timeout: float = 2, *, factory: Callable[[], object] = ZeroconfBackend
) -> list[tuple[str, str, int, str, str]]:
    """The machines announcing the mesh service: (name, address, port, fingerprint, role), at most MAX_FOUND.
    Entries without an IPv4 address, a port, a fingerprint or a role are left out. The fingerprint is a hint only
    (the first thing anyone on the LAN can forge): what authenticates a machine is the pairing code."""
    try:
        backend = factory()
    except Exception as e:
        raise DiscoveryError(f"cannot browse the network ({type(e).__name__}: {e}); use --address") from e
    try:
        entries = backend.browse(timeout)
    except Exception as e:
        raise DiscoveryError(f"cannot browse the network ({type(e).__name__}: {e}); use --address") from e
    finally:
        with contextlib.suppress(Exception):
            backend.close()
    out = []
    for f in entries:
        address, fp, role = _ipv4(f.addresses), f.properties.get("fp", ""), f.properties.get("role", "")
        if address and fp and role and 0 < f.port < 65536:
            out.append((f.name, address, f.port, fp, role))
            if len(out) == MAX_FOUND:
                break
    return out
