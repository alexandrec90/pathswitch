"""Measure the backup-network data safeguard from the watcher's ledger.

Reads C:\\ProgramData\\pathswitch\\usage.json (written by the watcher every few seconds) and
prints ``name = value`` lines for checks/backup-data.toml:

  over_cap_mb     MB that crossed backup networks this month after a cap was reached
  ledger_age_s    seconds since the watcher last wrote the ledger
  backup_mb_month MB that crossed backup networks this month (for the owner's numbers)
  game_mb_month   of those, MB the game's tunnel accounts for (pathswitch.usage.attribute)
  other_mb_month  of those, MB nothing pathswitch sent explains: video, updates, IPv6
                  that Windows put on the hotspot. Counted from the release that added
                  it; a ledger written before then shows 0 for both
  split_recorded  1 when the ledger carries that split at all, 0 when the watcher that
                  wrote it predates the split (its 0 MB above counts nothing)

A missing or unreadable ledger prints failing values: the safeguard is not running.

    python checks/usage_check.py report C:\\ProgramData\\pathswitch\\usage.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

MB = 1024 * 1024
MISSING = {
    "over_cap_mb": 999999.0,
    "ledger_age_s": 999999.0,
    "backup_mb_month": 0.0,
    "game_mb_month": 0.0,
    "other_mb_month": 999999.0,
    "split_recorded": 0.0,
}


def measure(ledger: dict, now: dt.datetime) -> dict[str, float]:
    updated = dt.datetime.fromisoformat(ledger["updated"])
    return {
        "over_cap_mb": ledger.get("over_cap_bytes", 0) / MB,
        "ledger_age_s": max(0.0, (now - updated).total_seconds()),
        "backup_mb_month": ledger.get("month_bytes", 0) / MB,
        "game_mb_month": ledger.get("game_bytes", 0) / MB,
        "other_mb_month": ledger.get("other_bytes", 0) / MB,
        "split_recorded": 1.0 if "other_bytes" in ledger and "game_bytes" in ledger else 0.0,
    }


def read(path: Path, now: dt.datetime) -> dict[str, float]:
    try:
        return measure(json.loads(path.read_text(encoding="utf-8")), now)
    except (OSError, ValueError, KeyError, TypeError):
        return dict(MISSING)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("report")
    rp.add_argument("ledger", type=Path)
    args = ap.parse_args(argv)
    for name, value in read(args.ledger, dt.datetime.now()).items():
        print(f"{name} = {value:.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
