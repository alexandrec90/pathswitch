"""Measure whether the game's tunnel sat on the best of the networks this PC was on.

Reads the watcher's per-minute rows (C:\\ProgramData\\netlog\\pathswitch-YYYY-MM-DD.csv):
each minute of a routed game session has one row per network, with ``active`` marking
the one carrying the tunnel. Prints ``name = value`` lines for checks/*.toml:

  game_minutes        minutes of routed play measured on at least two networks
  worse_minutes_pct   % of those minutes on a network clearly worse than the best other
                      (by the switch margin, 50 ms of score, which counts loss)
  networks_seen       distinct networks measured during play, whatever they were

    python checks/path_check.py report C:\\ProgramData\\netlog --days 7
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import sys
from collections import defaultdict
from pathlib import Path

LOSS_MS_PER_PCT = 20.0
MARGIN_MS = 50.0
MIN_SAMPLES = 40


def score(n: str, loss: str, p90: str) -> float | None:
    """The watcher's score from a CSV row's fields; None when not measured enough."""
    if not n or not p90 or int(n) < MIN_SAMPLES:
        return None
    return float(p90) + float(loss) * 100.0 * LOSS_MS_PER_PCT


def judge(rows: list[dict]) -> tuple[int, int, int]:
    """(minutes measured on 2+ networks, minutes on a clearly worse one, networks seen)."""
    minutes: dict[str, list[dict]] = defaultdict(list)
    seen: set[str] = set()
    for r in rows:
        minutes[r.get("time", "")].append(r)
    measured = worse = 0
    for group in minutes.values():
        scored = []
        for r in group:
            s = score(r.get("n", ""), r.get("loss", ""), r.get("p90", ""))
            if s is not None:
                scored.append((s, r.get("active") == "1"))
                seen.add(r.get("path", ""))
        active = [s for s, a in scored if a]
        others = [s for s, a in scored if not a]
        if not active or not others:
            continue
        measured += 1
        if active[0] - min(others) >= MARGIN_MS:
            worse += 1
    return measured, worse, len(seen)


def read_rows(log_dir: Path, since: dt.date) -> list[dict]:
    rows: list[dict] = []
    for f in sorted(log_dir.glob("pathswitch-*.csv")):
        try:
            day = dt.date.fromisoformat(f.stem.removeprefix("pathswitch-"))
        except ValueError:
            continue
        if day < since:
            continue
        with f.open(newline="", encoding="utf-8") as fh:
            rows.extend(csv.DictReader(fh))
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("report")
    rp.add_argument("log_dir", type=Path)
    rp.add_argument("--days", type=int, default=7)
    args = ap.parse_args(argv)
    since = dt.date.today() - dt.timedelta(days=args.days)
    measured, worse, seen = judge(read_rows(args.log_dir, since))
    pct = 100.0 * worse / measured if measured else 100.0
    print(f"game_minutes = {measured}")
    print(f"worse_minutes_pct = {pct:.1f}")
    print(f"networks_seen = {seen}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
