"""The owner's safeguards, as the watcher (scripts/watcher.py) applies them.

  * the off switch (pathswitch.control): while off, every game route is removed and
    nothing is routed;
  * the backup data budget (pathswitch.usage): every byte a backup network carries is
    counted, and at the daily or monthly cap backups are neither probed nor used;
  * IPv6 on managed adapters (pathswitch.ipv6switch): unbound unless their network needs it.

Also the small file helpers the watcher shares with it: status.json and usage.json are
rewritten every five seconds, atomically. Stdlib only (see pathquality.py).
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path

from pathswitch import usage, winnet
from pathswitch.config import STATE_DIR
from pathswitch.control import CONTROL_PATH, read_enabled
from pathswitch.ipv6switch import Ipv6Switch, binding_cmd, parse_bound


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def save_json(path: Path, data: dict) -> None:
    """Write beside the target and rename over it, so a reader (the tray, the checks)
    never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def load_ledger(path: Path) -> usage.Ledger:
    try:
        return usage.Ledger.from_json(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return usage.Ledger()


class Guard:
    """The owner's two safeguards: the off switch and the backup data budget."""

    def __init__(
        self,
        caps: usage.Caps,
        log: Callable[[str], None],
        dry: bool,
        ipv6_managed: tuple[str, ...] = (),
    ) -> None:
        self.caps = caps
        self.v6 = Ipv6Switch(ipv6_managed)
        self.log = log
        self.dry = dry
        self.control_path = CONTROL_PATH
        self.usage_path = STATE_DIR / "usage.json"
        self.enabled = True
        self.ledger = load_ledger(self.usage_path)
        self._last_account: float | None = None
        self.budget: str | None = usage.exhausted(self.ledger, caps)

    def read_switch(self) -> bool:
        """The off switch (control.py), logged when it changes."""
        enabled = read_enabled(self.control_path, self.enabled)
        if enabled != self.enabled:
            self.log(
                "SWITCH: turned on by the owner"
                if enabled
                else "SWITCH: turned OFF by the owner: game routes removed, nothing routed"
            )
            self.enabled = enabled
        return enabled

    def account(
        self,
        subinterfaces: str,
        backups: set[str],
        now: float | None = None,
        sent: usage.Routing | None = None,
    ) -> None:
        """Count what the backup networks carried since the last reading (usage.py), from
        the IPv4 and IPv6 ``netsh interface ... show subinterfaces`` tables together:
        whatever crosses a backup counts, IPv6 included, though pathswitch routes only
        IPv4, because Windows may send IPv6 over it on its own (2026-12-13).

        ``sent`` is what pathswitch itself sent: the backup carrying the game's tunnel, the
        tunnel adapter, and ``probing_s`` > 0 while a routed game has the backups probed,
        which is turned into the seconds since the last reading (``now``, monotonic)."""
        totals = usage.parse_subinterfaces(subinterfaces)
        routing = sent or usage.Routing()
        if now is not None:
            elapsed = 0.0 if self._last_account is None else max(0.0, now - self._last_account)
            self._last_account = now
            routing = usage.Routing(
                routing.carrying, routing.tunnel, elapsed if routing.probing_s else 0.0
            )
        self.ledger = usage.update(
            self.ledger, dt.date.today().isoformat(), totals, backups, self.caps, routing
        )
        budget = usage.exhausted(self.ledger, self.caps)
        if budget != self.budget:
            self.log(f"BUDGET: {budget}: backup networks off" if budget else "BUDGET: within caps")
            self.budget = budget
        if not self.dry:
            save_json(self.usage_path, {"updated": now_iso(), **self.ledger.to_json()})

    def ipv6(
        self,
        now: float,
        ipv6_interfaces: str,
        ifaces: dict[str, tuple[int, bool]],
        configs: dict[str, winnet.IfaceConfig],
    ) -> list[list[str]]:
        """Commands binding or unbinding IPv6 on managed adapters (ipv6switch.py), logged."""
        changes = self.v6.changes(
            now,
            parse_bound(ipv6_interfaces),
            {name: up for name, (_, up) in ifaces.items()},
            {name for name, c in configs.items() if c.ip and c.gateway},
            self.enabled,
        )
        for adapter, on in changes:
            why = (
                "pathswitch off"
                if not self.enabled
                else ("no IPv4 on this network" if on else "network has IPv4")
            )
            self.log(f"IPV6 {'on' if on else 'off'} for {adapter} ({why})")
        return [binding_cmd(adapter, on) for adapter, on in changes]

    def summary(self) -> dict:
        """The safeguards' part of status.json."""
        return {
            "enabled": self.enabled,
            "budget": self.budget,
            "backup_mb_today": round(self.ledger.day_bytes / usage.MB, 1),
            "backup_mb_month": round(self.ledger.month_bytes / usage.MB, 1),
            "backup_other_mb_month": round(self.ledger.other_bytes / usage.MB, 1),
            "cap_mb_today": self.caps.daily_bytes // usage.MB,
            "cap_mb_month": self.caps.monthly_bytes // usage.MB,
        }
