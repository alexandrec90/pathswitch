"""Keep IPv6 off the Wi-Fi adapter unless the network it is on needs it. Pure logic.

Why (2026-12-13): with Ethernet as the primary and the phone hotspot joined on Wi-Fi,
Windows sent all IPv6 over the hotspot, because its IPv6 default route won on metric.
That spent ~490 MB of mobile data in two hours, and Battle.net's login, which tries
IPv6 first, timed out over the phone carrier's IPv6 and never fell back to IPv4.
pathswitch routes only IPv4, so IPv6 on a backup has no use and two costs.

Rule, per managed adapter (config ``ipv6_managed``, default Wi-Fi), each refresh:
  * on a network that gives it an IPv4 gateway, IPv6 is unbound: IPv4 does everything;
  * connected for ``grace_s`` with no IPv4 gateway (an IPv6-only network, as some hotels
    and carriers run), IPv6 is bound again, since without it there is no connection;
  * disconnected, nothing changes;
  * pathswitch switched off in the tray: IPv6 is bound, Windows' default, so "off"
    leaves nothing of pathswitch in effect.
The watcher applies a change with ``binding_cmd`` (Disable/Enable-NetAdapterBinding,
which leaves the adapter's IPv4 link up). Stdlib only.
"""

from __future__ import annotations

import re

GRACE_S = 20.0
COMPONENT = "ms_tcpip6"


def parse_bound(text: str) -> set[str]:
    """Adapters listed by ``netsh interface ipv6 show interfaces``: those with IPv6 bound."""
    out: set[str] = set()
    for line in text.splitlines():
        m = re.match(r"\s*\d+\s+\d+\s+\d+\s+\S+\s+(.+?)\s*$", line)
        if m:
            out.add(m.group(1))
    return out


def binding_cmd(adapter: str, on: bool) -> list[str]:
    """argv binding (on) or unbinding IPv6 on ``adapter``."""
    verb = "Enable" if on else "Disable"
    name = adapter.replace("'", "''")
    return [
        "powershell",
        "-NoProfile",
        "-Command",
        f"{verb}-NetAdapterBinding -Name '{name}' -ComponentID {COMPONENT}",
    ]


class Ipv6Switch:
    def __init__(self, adapters: tuple[str, ...], grace_s: float = GRACE_S) -> None:
        self.adapters = adapters
        self.grace_s = grace_s
        self.no_ipv4_since: dict[str, float] = {}

    def wanted(
        self, now: float, adapter: str, connected: bool, has_gateway: bool, enabled: bool
    ) -> bool | None:
        """Whether IPv6 should be bound on ``adapter`` now; None leaves it as it is."""
        if not enabled or not connected or has_gateway:
            self.no_ipv4_since.pop(adapter, None)
            if not enabled:
                return True
            return False if connected else None
        since = self.no_ipv4_since.setdefault(adapter, now)
        return True if now - since >= self.grace_s else None

    def changes(
        self,
        now: float,
        bound: set[str],
        connected: dict[str, bool],
        gateways: set[str],
        enabled: bool,
    ) -> list[tuple[str, bool]]:
        """(adapter, bind) for each managed adapter whose binding should change."""
        out = []
        for adapter in self.adapters:
            if adapter not in connected:  # no such adapter on this machine
                continue
            want = self.wanted(now, adapter, connected[adapter], adapter in gateways, enabled)
            if want is not None and want != (adapter in bound):
                out.append((adapter, want))
        return out
