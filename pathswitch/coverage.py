"""Keep every server of a routed game inside the tunnel, the ones nobody listed included.

Why (2026-12-15): D2R starts its game servers anywhere in Google Cloud, and the config
named four of its ranges by hand. On three days out of four a game landed on a server
outside them (136.90.34.173, 8.235.24.82, 136.66.40.191) and ran on the main network at
17% loss, while the tunnel sat on a backup at 8 ms with none. The last session's login
also got out over IPv6: its routes went in one process at a time and took 25 seconds.

Rules, for a session that is routed:
  * ``google-cloud`` in a game's ranges stands for all of Google Cloud (GOOGLE_CLOUD);
  * the session's routes go in as one batch, the IPv6 refusal first;
  * a server the game reaches outside the tunnel is *learned*: its /16 is kept in
    learned.json and routed from then on, in this session and every later one;
  * a range is never routed while the game has a connection to it outside the tunnel,
    since that would change the connection's source address and break it. It goes in as
    soon as that connection closes, so the next game is inside.
Stdlib only (see pathquality.py).
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Callable, Iterable
from pathlib import Path

from pathswitch import winnet

# Google Cloud's published IPv4 ranges (https://www.gstatic.com/ipranges/cloud.json,
# 2026-12-15: 473 after collapsing), widened to the blocks that hold them so a routed
# session adds a few dozen routes. What a newer list adds, ``learn`` picks up.
GOOGLE_CLOUD = (
    "8.34.208.0/20",
    "8.35.192.0/21",
    "8.228.0.0/14",
    "8.232.0.0/13",
    "23.236.48.0/20",
    "23.251.128.0/19",
    "34.0.0.0/8",
    "35.0.0.0/8",
    "104.154.0.0/15",
    "104.196.0.0/14",
    "107.167.160.0/19",
    "107.178.192.0/18",
    "108.59.80.0/20",
    "130.211.0.0/16",
    "136.23.64.0/18",
    "136.64.0.0/11",
    "136.104.0.0/13",
    "136.112.0.0/13",
    "146.148.0.0/17",
    "152.239.128.0/17",
    "162.216.148.0/22",
    "162.222.176.0/21",
    "173.255.112.0/20",
    "179.67.0.0/17",
    "179.69.128.0/17",
    "179.193.128.0/17",
    "179.199.0.0/17",
    "186.242.0.0/18",
    "192.158.28.0/22",
    "199.192.112.0/22",
    "199.223.232.0/21",
    "207.175.0.0/16",
)
GROUPS = {"google-cloud": GOOGLE_CLOUD}
MAX_LEARNED = 64


def expand(prefixes: Iterable[str]) -> list[str]:
    """Ranges with each group name replaced by the ranges it stands for."""
    return [p for item in prefixes for p in GROUPS.get(item, (item,))]


def covered(ip: str, prefixes: Iterable[str]) -> bool:
    addr = ipaddress.ip_address(ip)
    return any(addr in ipaddress.ip_network(p) for p in prefixes)


def outside_tunnel(netstat: str, pids: set[int], tunnel_ip: str) -> set[str]:
    """Public IPv4 servers ``pids`` hold a connection to from an address other than the
    tunnel's, from ``netstat -ano -p TCP``."""
    out = set()
    for line in netstat.splitlines():
        f = line.split()
        if len(f) != 5 or f[0] != "TCP" or f[3] != "ESTABLISHED" or not f[4].isdigit():
            continue
        local, remote = f[1].rpartition(":")[0], f[2].rpartition(":")[0]
        if int(f[4]) not in pids or local == tunnel_ip:
            continue
        try:
            if ipaddress.IPv4Address(remote).is_global:
                out.add(remote)
        except ValueError:  # an IPv6 address: refused, never tunnelled
            continue
    return out


def learn(ip: str, relay: str) -> str | None:
    """The range to route for a server seen outside the tunnel: its /16, or its /24 when
    the relay is in the /16. Never a range holding the relay itself, whose traffic is the
    tunnel and cannot go through it."""
    for bits in (16, 24):
        net = ipaddress.ip_network(f"{ip}/{bits}", strict=False)
        if ipaddress.ip_address(relay) not in net:
            return str(net)
    return None


def load_learned(path: Path, relay: str) -> list[str]:
    """The ranges learned so far; anything unreadable, or unsafe to route, is dropped."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        nets = [ipaddress.IPv4Network(p) for p in data]
    except (OSError, ValueError, TypeError):
        return []
    safe = [n for n in nets if n.prefixlen >= 16 and ipaddress.IPv4Address(relay) not in n]
    return [str(n) for n in safe][:MAX_LEARNED]


class Coverage:
    """The routed session's ranges: which are wanted, and which are in the tunnel now."""

    def __init__(
        self,
        cfg,
        run: Callable[[list[str]], object],
        batch: Callable[[list[list[str]]], object],
        log: Callable[[str], None],
        path: Path,
    ) -> None:
        self.cfg, self.run, self.batch, self.log, self.path = cfg, run, batch, log, path
        self.learned = load_learned(path, cfg.relay)
        self.routed: list[str] = []  # IPv4 ranges in the tunnel now
        self.refused: list[str] = []  # IPv6 ranges made unreachable now

    def wanted(self) -> list[str]:
        return list(dict.fromkeys([*self.cfg.game_prefixes, *self.learned]))

    def start(self) -> None:
        """A game just launched: refuse its IPv6 ranges and route all its ranges at once."""
        self._route(self.wanted(), self._refusals())

    def stop(self) -> None:
        """The game exited: take out everything that is in."""
        t = self.cfg.tunnel
        refused = [winnet.refuse_ipv6_cmd(p, t, on=False) for p in self.refused]
        self.batch([*refused, *(winnet.delete_route_cmd(p, t) for p in self.routed)])
        self._allow([])
        self.routed, self.refused = [], []

    def found(self, v4: list[winnet.Route], v6: list[winnet.Route], tunnel_idx: int) -> None:
        """Take stock of what an earlier watcher left in the tunnel, read from Windows
        rather than from the config, which may have named other ranges then."""
        subnet = ipaddress.ip_network(self.cfg.tunnel_subnet)
        for route in (r for r in v4 if r.if_index == tunnel_idx):
            net = ipaddress.ip_network(route.prefix)
            # Longer ones, and multicast, are Windows' own.
            if net != subnet and net.prefixlen <= 24 and not net.is_multicast:
                self.routed.append(route.prefix)
        self.refused = [p for p in self.cfg.ipv6_refused if winnet.find_route(v6, p, tunnel_idx)]

    def adopt(self) -> None:
        """Carry on the session ``found`` saw: refuse the IPv6 it did not. ``update`` adds
        each range it lacked, once that is safe."""
        if missing := self._refusals():
            self.batch(missing)

    def _refusals(self) -> list[list[str]]:
        new = [p for p in self.cfg.ipv6_refused if p not in self.refused]
        self.refused += new
        return [winnet.refuse_ipv6_cmd(p, self.cfg.tunnel, on=True) for p in new]

    def update(self, netstat: str, pids: set[int]) -> None:
        """Learn servers the game reached outside the tunnel, and route what is missing
        wherever no connection of the game would break."""
        loose = outside_tunnel(netstat, pids, self.cfg.tunnel_ip)
        for ip in sorted(loose):
            if covered(ip, self.wanted()) or len(self.learned) >= MAX_LEARNED:
                continue
            if (net := learn(ip, self.cfg.relay)) is None:
                continue
            self.learned.append(net)
            self.path.write_text(json.dumps(self.learned), encoding="utf-8")
            self.log(f"LEARNED {net}: the game reached {ip} outside the tunnel")
        ready = [
            p
            for p in self.wanted()
            if p not in self.routed and not any(covered(ip, [p]) for ip in loose)
        ]
        if ready:
            self.log(f"COVER: routing {len(ready)} more range(s) into the tunnel")
            self._route(ready, [])

    def _route(self, prefixes: list[str], first: list[list[str]]) -> None:
        # WireGuard accepts the ranges before Windows sends them.
        self.routed += [p for p in prefixes if p not in self.routed]
        self._allow(self.routed)
        self.batch([*first, *(winnet.add_route_cmd(p, self.cfg.tunnel) for p in prefixes)])

    def _allow(self, prefixes: list[str]) -> None:
        c = self.cfg
        allowed = [c.tunnel_subnet, *prefixes]
        self.run(winnet.wg_allowed_ips_cmd(c.wg_exe, c.tunnel, c.peer_public_key, allowed))
