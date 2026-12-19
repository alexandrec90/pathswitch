"""Data budget for backup networks: count every byte they carry, stop using them at a cap.

A backup network (any but the primary, typically a phone hotspot) should carry only the
game's tunnel and its probes. Its adapter's byte counters are read every few seconds
(``netsh interface ipv4|ipv6 show subinterfaces``, both: each counts only its own
protocol) and every byte counts, whatever sent it. That catches traffic pathswitch never
sent: on 2026-12-13 Windows routed all IPv6 over the hotspot, whose IPv6 route won on
metric, and ~500 MB crossed it while the IPv4-only count showed 1 MB. At the daily or monthly
cap the watcher stops probing backups and keeps the game on the primary; anything that
still crosses a backup after that is recorded as ``over_cap_bytes``, which the acceptance
check holds near zero.

The month's backup bytes are also split by what explains them (``attribute``):
``game_bytes`` is what the game's tunnel can account for on the backup carrying it, and
``other_bytes`` the rest, net of an allowance for pathswitch's own probes during a
routed game. Video or Windows updates riding the hotspot land in ``other_bytes``, which
the tray reports and the acceptance check bounds. Stdlib only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MB = 1024 * 1024
# WireGuard wraps each packet in 60 bytes (outer IPv4, UDP, its own header), so the
# small packets of a game cost up to about twice their size on the network beneath.
TUNNEL_OVERHEAD = 2.0
# The relay probes on a backup during a routed game: 4 a second each way, under 128
# bytes each with headers, so 1 kB/s is a generous ceiling.
PROBE_BYTES_PER_S = 1024


def parse_subinterfaces(text: str) -> dict[str, int]:
    """{adapter: bytes in + bytes out} from ``netsh interface ipv4 show subinterfaces``
    followed by ``netsh interface ipv6 show subinterfaces``: an adapter's rows in both
    tables are added, since each table counts only its own protocol's bytes."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"\s*\d+\s+\d+\s+(\d+)\s+(\d+)\s+(.+?)\s*$", line)
        if m:
            name = m.group(3)
            out[name] = out.get(name, 0) + int(m.group(1)) + int(m.group(2))
    return out


@dataclass(frozen=True)
class Caps:
    daily_bytes: int
    monthly_bytes: int


@dataclass
class Ledger:
    day: str = ""
    day_bytes: int = 0
    month: str = ""
    month_bytes: int = 0
    over_cap_bytes: int = 0
    counters: dict[str, int] = field(default_factory=dict)
    game_bytes: int = 0
    other_bytes: int = 0

    def to_json(self) -> dict:
        return {
            "day": self.day,
            "day_bytes": self.day_bytes,
            "month": self.month,
            "month_bytes": self.month_bytes,
            "over_cap_bytes": self.over_cap_bytes,
            "counters": dict(self.counters),
            "game_bytes": self.game_bytes,
            "other_bytes": self.other_bytes,
        }

    @classmethod
    def from_json(cls, data: object) -> Ledger:
        """A ledger from its saved form; a fresh one when the data is not a ledger."""
        if not isinstance(data, dict):
            return cls()
        try:
            return cls(
                day=str(data.get("day", "")),
                day_bytes=int(data.get("day_bytes", 0)),
                month=str(data.get("month", "")),
                month_bytes=int(data.get("month_bytes", 0)),
                over_cap_bytes=int(data.get("over_cap_bytes", 0)),
                counters={str(k): int(v) for k, v in dict(data.get("counters", {})).items()},
                game_bytes=int(data.get("game_bytes", 0)),
                other_bytes=int(data.get("other_bytes", 0)),
            )
        except (TypeError, ValueError):
            return cls()


def exhausted(ledger: Ledger, caps: Caps) -> str | None:
    """Why backups are off limits now, or None while within both caps."""
    if ledger.month_bytes >= caps.monthly_bytes:
        return f"monthly backup data cap reached ({caps.monthly_bytes // MB} MB)"
    if ledger.day_bytes >= caps.daily_bytes:
        return f"daily backup data cap reached ({caps.daily_bytes // MB} MB)"
    return None


def _delta(ledger: Ledger, totals: dict[str, int], name: str | None) -> int:
    """Bytes ``name``'s counter moved since the last reading; 0 when either reading is
    missing or the counter went backwards (reset or re-created)."""
    if name is None:
        return 0
    before, now = ledger.counters.get(name), totals.get(name)
    if before is not None and now is not None and now >= before:
        return now - before
    return 0


@dataclass(frozen=True)
class Routing:
    """What pathswitch itself sent over the backups since the last reading."""

    carrying: str | None = None  # the backup carrying the game's tunnel, if one does
    tunnel: str | None = None  # the tunnel adapter, whose counter is the game's bytes
    probing_s: float = 0.0  # seconds the backups were probed (during a routed game)


def attribute(added: dict[str, int], tunnel_bytes: int, routing: Routing) -> tuple[int, int]:
    """(game bytes, other bytes) of what each backup carried: the tunnel's bytes, with
    WireGuard's overhead, explain the carrying backup's traffic; probes explain a little
    on every backup while a game is routed; anything beyond that is other traffic."""
    game = other = 0
    for name, n in added.items():
        allowance = round(PROBE_BYTES_PER_S * routing.probing_s)
        if name == routing.carrying:
            tunnel_share = min(n, round(tunnel_bytes * TUNNEL_OVERHEAD))
            game += tunnel_share
            n -= tunnel_share
        other += max(0, n - allowance)
    return game, other


def update(
    ledger: Ledger,
    day: str,
    totals: dict[str, int],
    backups: set[str],
    caps: Caps,
    routing: Routing | None = None,
) -> Ledger:
    """Add what the backup adapters carried since the last reading.

    ``day`` is today's ISO date; a new day or month restarts that counter. An adapter seen
    for the first time, or whose counter went backwards (it was reset or re-created), adds
    nothing for this reading: only bytes between two readings of the same counter count.
    ``routing`` says what pathswitch sent meanwhile, for the game/other split.
    """
    routing = routing or Routing()
    month = day[:7]
    same_month = ledger.month == month
    new = Ledger(
        day=day,
        day_bytes=ledger.day_bytes if ledger.day == day else 0,
        month=month,
        month_bytes=ledger.month_bytes if same_month else 0,
        over_cap_bytes=ledger.over_cap_bytes if same_month else 0,
        counters=dict(totals),
        game_bytes=ledger.game_bytes if same_month else 0,
        other_bytes=ledger.other_bytes if same_month else 0,
    )
    per_backup = {name: _delta(ledger, totals, name) for name in backups}
    added = sum(per_backup.values())
    game, other = attribute(per_backup, _delta(ledger, totals, routing.tunnel), routing)
    if exhausted(new, caps) is not None:
        new.over_cap_bytes += added
    new.day_bytes += added
    new.month_bytes += added
    new.game_bytes += game
    new.other_bytes += other
    return new
