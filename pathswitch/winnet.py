"""Parsing and command building for the Windows networking tools the watcher drives.

Pure functions only: each takes tool output or arguments and returns data or an argv list.
The watcher runs the commands. Stdlib only (see pathquality.py).

Nothing here knows which networks exist. Every connected adapter with an address and a
default gateway is a candidate path, whatever it is: Ethernet, Wi-Fi, USB tethering.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class IfaceConfig:
    ip: str | None = None
    subnet: str | None = None
    gateway: str | None = None
    metric: int = 0  # interface metric plus gateway metric


def parse_netsh_config(text: str) -> dict[str, IfaceConfig]:
    """Parse ``netsh interface ipv4 show config`` (every interface) into {name: config}.

    A disconnected adapter keeps listing its old gateway but loses its IP address, so
    callers must check both, plus the connected state from parse_netsh_interfaces.
    """
    out: dict[str, IfaceConfig] = {}
    name: str | None = None
    vals: dict[str, str] = {}

    def flush() -> None:
        if name is None:
            return
        metric = 0
        for key in ("InterfaceMetric", "Gateway Metric"):
            if vals.get(key, "").isdigit():
                metric += int(vals[key])
        subnet = vals.get("Subnet Prefix", "").split(" ")[0] or None
        out[name] = IfaceConfig(
            ip=vals.get("IP Address"),
            subnet=subnet,
            gateway=vals.get("Default Gateway"),
            metric=metric,
        )

    for line in text.splitlines():
        m = re.match(r'\s*Configuration for interface "(.+)"\s*$', line)
        if m:
            flush()
            name, vals = m.group(1), {}
            continue
        m = re.match(r"\s*([A-Za-z][A-Za-z ]*?):\s+(\S.*?)\s*$", line)
        if m and name is not None and m.group(1) not in vals:
            vals[m.group(1)] = m.group(2)
    flush()
    return out


def parse_netsh_interfaces(text: str) -> dict[str, tuple[int, bool]]:
    """Parse ``netsh interface ipv4 show interfaces`` into {name: (index, connected)}."""
    out: dict[str, tuple[int, bool]] = {}
    for line in text.splitlines():
        m = re.match(r"\s*(\d+)\s+\d+\s+\d+\s+(connected|disconnected)\s+(.+?)\s*$", line)
        if m:
            out[m.group(3)] = (int(m.group(1)), m.group(2) == "connected")
    return out


@dataclass(frozen=True)
class NetPath:
    """One network the tunnel could ride: an adapter with its own way to the internet."""

    name: str
    index: int
    ip: str
    gateway: str
    metric: int


def usable_paths(
    configs: dict[str, IfaceConfig],
    ifaces: dict[str, tuple[int, bool]],
    exclude: frozenset[str] | set[str] = frozenset(),
) -> list[NetPath]:
    """Every connected adapter that can reach the internet, primary (lowest metric) first.

    Refused: disconnected, no address or gateway, a link-local 169.254 address (no DHCP
    lease), a name in ``exclude`` (the tunnel itself), and a second adapter on the same
    subnet behind the same gateway as one already listed (Wi-Fi joined to the same router
    as the Ethernet: one network, one dead uplink, not a backup).
    """
    found: list[NetPath] = []
    for name, cfg in configs.items():
        idx, connected = ifaces.get(name, (0, False))
        if name in exclude or not connected or not cfg.ip or not cfg.gateway:
            continue
        try:
            ip = ipaddress.IPv4Address(cfg.ip)
            ipaddress.IPv4Address(cfg.gateway)
        except ValueError:
            continue
        if ip.is_link_local or ip.is_loopback or ip.is_unspecified:
            continue
        found.append(NetPath(name, idx, cfg.ip, cfg.gateway, cfg.metric))
    found.sort(key=lambda p: (p.metric, p.index, p.name))
    paths: list[NetPath] = []
    seen: set[tuple[str | None, str]] = set()
    for p in found:
        key = (configs[p.name].subnet, p.gateway)
        if key in seen:
            continue
        seen.add(key)
        paths.append(p)
    return paths


def netsh_script(cmds: list[list[str]]) -> str:
    """Several netsh argvs as one script for netsh's standard input: one process for a
    session's forty routes takes half a second, one each took 25 s while a game loaded."""
    lines = [" ".join(f'"{a}"' if " " in a else a for a in argv[1:]) for argv in cmds]
    return "\n".join([*lines, "bye", ""])


def netsh_errors(output: str) -> list[str]:
    """What netsh said beyond ``Ok.`` while running a script: its exit code is 1 anyway."""
    said = (line.replace("netsh>", "").strip() for line in output.splitlines())
    return [s for s in said if s and s != "Ok."]


@dataclass(frozen=True)
class Route:
    prefix: str
    if_index: int
    target: str  # next-hop address, or the interface name for an on-link route


def parse_netsh_routes(text: str) -> list[Route]:
    """Parse ``netsh interface ipv4 show route`` (Publish Type Met Prefix Idx Gateway/Name)."""
    routes = []
    for line in text.splitlines():
        m = re.match(r"\s*(?:Yes|No)\s+\S+\s+\d+\s+(\S+/\d+)\s+(\d+)\s+(.+?)\s*$", line)
        if m:
            routes.append(Route(m.group(1), int(m.group(2)), m.group(3)))
    return routes


def find_route(routes: list[Route], prefix: str, if_index: int | None = None) -> Route | None:
    want = _prefix(prefix)
    return next((r for r in routes if r.prefix == want and if_index in (None, r.if_index)), None)


def name_for_index(ifaces: dict[str, tuple[int, bool]], index: int) -> str | None:
    return next((n for n, (i, _) in ifaces.items() if i == index), None)


def _prefix(p: str) -> str:
    return str(ipaddress.ip_network(p, strict=True))


def add_route_cmd(prefix: str, iface: str, gateway: str | None = None) -> list[str]:
    """netsh argv adding an active-store route; on-link when gateway is None."""
    cmd = ["netsh", "interface", "ipv4", "add", "route", _prefix(prefix), iface]
    if gateway:
        cmd.append(str(ipaddress.ip_address(gateway)))
    return [*cmd, "metric=1", "store=active"]


def delete_route_cmd(prefix: str, iface: str, gateway: str | None = None) -> list[str]:
    cmd = ["netsh", "interface", "ipv4", "delete", "route", _prefix(prefix), iface]
    if gateway:
        cmd.append(str(ipaddress.ip_address(gateway)))
    return [*cmd, "store=active"]


def refuse_ipv6_cmd(prefix: str, tunnel: str, on: bool) -> list[str]:
    """netsh argv making an IPv6 range unreachable (on), or reachable again: an
    active-store route for it into the tunnel, which has no IPv6 address and carries none.

    The tunnel is IPv4-only, so a game that reached its servers over IPv6 went around it:
    D2R's Battle.net login did, and dropped with Rogers mid-session (2026-12-14). Measured
    that night with Battle.net's login servers: under this route Windows' name lookup lists
    the IPv4 address first, so a client connects through the tunnel at once (120 ms),
    and a connection already open over IPv6 carries on. A firewall block refused new IPv6
    connections as fast but cut the running game's login off.
    """
    if ipaddress.ip_network(prefix, strict=True).version != 6:
        raise ValueError(f"not an IPv6 range: {prefix}")
    verb = ["add" if on else "delete", "route", _prefix(prefix), tunnel]
    metric = ["metric=1"] if on else []
    return ["netsh", "interface", "ipv6", *verb, *metric, "store=active"]


def wg_rebind_cmd(wg_exe: str, tunnel: str) -> list[str]:
    """argv giving the tunnel a fresh random listen port, so WireGuard reopens its socket.

    WireGuard caches the source address it last sent from and keeps it while that path
    still delivers, so a new relay /32 via another network is ignored until the old
    network fails outright (2026-12-13: the game stayed on a slow Rogers for minutes
    after the switch). A new socket looks the route up again; the relay sees the new
    source and roams to it within one packet, and the session inside survives.
    """
    return [wg_exe, "set", tunnel, "listen-port", "0"]


def wg_allowed_ips_cmd(wg_exe: str, tunnel: str, peer: str, prefixes: list[str]) -> list[str]:
    if not prefixes:
        raise ValueError("a peer needs at least one allowed prefix")
    return [
        wg_exe,
        "set",
        tunnel,
        "peer",
        peer,
        "allowed-ips",
        ",".join(_prefix(p) for p in prefixes),
    ]
