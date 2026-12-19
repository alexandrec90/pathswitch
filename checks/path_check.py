"""Measure whether the game's tunnel sat on the best of the networks this PC was on.

Reads the watcher's per-minute rows (C:\\ProgramData\\netlog\\pathswitch-YYYY-MM-DD.csv):
each minute of a routed game session has one row per network, with ``active`` marking
the one carrying the tunnel. Prints ``name = value`` lines for checks/*.toml:

  game_minutes        minutes of routed play measured on at least two networks
  worse_minutes_pct   % of those minutes on a network clearly worse than the best other
                      (the watcher's switch rule: 25 ms of score, which counts loss, and
                      the other at most 60% of it)
  networks_seen       distinct networks measured during play, whatever they were

From the watcher's log (pathswitch.log), its ``PATH -> X (X better: A 59 vs 15)`` lines:

  switches            moves of the game to a better network
  small_switches      of those, made for less than that clear difference (flapping)

    python checks/path_check.py report C:\\ProgramData\\netlog --days 7
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import re
import sys
from collections import defaultdict
from pathlib import Path

LOSS_MS_PER_PCT = 20.0
MARGIN_MS = 25.0  # pathquality.Policy.switch_margin_ms
RATIO = 0.6  # pathquality.Policy.switch_ratio
MIN_SAMPLES = 40
SWITCH = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+ PATH -> .*? better: \S.*? (\d+) vs (\d+)\)"
)


def clearly_worse(active: float, best: float) -> bool:
    return active - best >= MARGIN_MS and best <= active * RATIO


def switches(lines: list[str], since: dt.datetime) -> tuple[int, int]:
    """(moves to a better network, of those made for less than a clear difference)."""
    moves = small = 0
    for line in lines:
        m = SWITCH.match(line)
        if m is None or dt.datetime.fromisoformat(m.group(1)) < since:
            continue
        moves += 1
        small += not clearly_worse(float(m.group(2)), float(m.group(3)))
    return moves, small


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
        if clearly_worse(active[0], min(others)):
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
    try:
        log = (args.log_dir / "pathswitch.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        log = ""
    moved, small = switches(log.splitlines(), dt.datetime.combine(since, dt.time()))
    print(f"switches = {moved}")
    print(f"small_switches = {small}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
