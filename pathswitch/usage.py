"""Data budget for backup networks: count every byte they carry, stop using them at a cap.

A backup network (any but the primary, typically a phone hotspot) should carry only the
game's tunnel and its probes. Its adapter's byte counters are read every few seconds
(``netsh interface ipv4|ipv6 show subinterfaces``, both: each counts only its own
protocol) and every byte counts, whatever sent it. That catches traffic pathswitch never
sent: on 2026-12-13 Windows routed all IPv6 over the hotspot, whose IPv6 route won on
metric, and ~500 MB crossed it while the IPv4-only count showed 1 MB. At the daily or monthly
cap the watcher stops probing backups and keeps the game on the primary; anything that
still crosses a backup after that is recorded as ``over_cap_bytes``, which the acceptance
check holds near zero. Stdlib only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MB = 1024 * 1024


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

    def to_json(self) -> dict:
        return {
            "day": self.day,
            "day_bytes": self.day_bytes,
            "month": self.month,
            "month_bytes": self.month_bytes,
            "over_cap_bytes": self.over_cap_bytes,
            "counters": dict(self.counters),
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


def update(
    ledger: Ledger, day: str, totals: dict[str, int], backups: set[str], caps: Caps
) -> Ledger:
    """Add what the backup adapters carried since the last reading.

    ``day`` is today's ISO date; a new day or month restarts that counter. An adapter seen
    for the first time, or whose counter went backwards (it was reset or re-created), adds
    nothing for this reading: only bytes between two readings of the same counter count.
    """
    month = day[:7]
    new = Ledger(
        day=day,
        day_bytes=ledger.day_bytes if ledger.day == day else 0,
        month=month,
        month_bytes=ledger.month_bytes if ledger.month == month else 0,
        over_cap_bytes=ledger.over_cap_bytes if ledger.month == month else 0,
        counters=dict(totals),
    )
    added = 0
    for name in backups:
        before, now = ledger.counters.get(name), totals.get(name)
        if before is not None and now is not None and now >= before:
            added += now - before
    if exhausted(new, caps) is not None:
        new.over_cap_bytes += added
    new.day_bytes += added
    new.month_bytes += added
    return new
