"""Measure what the game itself felt: its servers' latency, second by second, during play.

Reads C:\\ProgramData\\netlog\\d2r-YYYY-MM-DD.csv, written by the d2r-lag logger (the
d2r-tools project) once a second while D2R.exe runs: an ICMP round trip to each server
the game is connected to, ``ip=ms`` in ``servers`` (-1 when no reply). The pings follow
the routing table, so a routed game's servers are measured through the tunnel, on
whichever network carries it: this is the latency the owner plays with, not the
watcher's own probes.

Prints ``name = value`` lines for checks/*.toml:

  play_minutes      minutes of play with at least one server that answers pings
  game_rtt_p50_ms   median, over those seconds, of the best server's round trip
  stall_pct         % of those seconds in which no server answered under STALL_MS
  stalls_per_hour   runs of STALL_RUN_S or more such seconds, per hour of play (the 1-4 s
                    stalls the owner felt about once a minute)

A server that never answered in a day (some block ICMP) is left out of that day. With
no play measured, ``game_rtt_p50_ms``, ``stall_pct`` and ``stalls_per_hour`` print
failing values: nothing was measured.

    python checks/game_check.py report C:\\ProgramData\\netlog --days 1
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import statistics
import sys
from pathlib import Path

STALL_MS = 150  # the owner's spikes: 130-220 ms
STALL_RUN_S = 2  # one lost ping is noise; two seconds in a row is a stall
GAP_S = 2.0  # samples further apart than this do not continue a run
UNMEASURED = 999999.0


def _pings(servers: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in servers.split():
        ip, _, ms = item.rpartition("=")
        try:
            out[ip] = int(ms)
        except ValueError:
            continue
    return out


def seconds(rows: list[dict]) -> list[tuple[dt.datetime, int | None]]:
    """(time, best server round trip or None for no answer) per sampled second, from one
    day's rows. Only servers that answered at least once that day are judged."""
    parsed = []
    answering: set[str] = set()
    for r in rows:
        try:
            t = dt.datetime.fromisoformat(r.get("time", ""))
        except ValueError:
            continue
        pings = _pings(r.get("servers") or "")
        answering |= {ip for ip, ms in pings.items() if ms >= 0}
        parsed.append((t, pings))
    out: list[tuple[dt.datetime, int | None]] = []
    for t, pings in parsed:
        judged = [ms for ip, ms in pings.items() if ip in answering]
        if not judged:
            continue
        ok = [ms for ms in judged if ms >= 0]
        out.append((t, min(ok) if ok else None))
    return out


def measure(samples: list[tuple[dt.datetime, int | None]]) -> dict[str, float]:
    if not samples:
        return {
            "play_minutes": 0.0,
            "game_rtt_p50_ms": UNMEASURED,
            "stall_pct": UNMEASURED,
            "stalls_per_hour": UNMEASURED,
        }
    stalled = [ms is None or ms >= STALL_MS for _, ms in samples]
    runs = run = 0
    last: dt.datetime | None = None
    for (t, _), bad in zip(samples, stalled, strict=True):
        if last is not None and (t - last).total_seconds() > GAP_S:
            run = 0
        last = t
        run = run + 1 if bad else 0
        if run == STALL_RUN_S:
            runs += 1
    answered = [ms for _, ms in samples if ms is not None]
    hours = len(samples) / 3600.0
    return {
        "play_minutes": len(samples) / 60.0,
        "game_rtt_p50_ms": float(statistics.median(answered)) if answered else UNMEASURED,
        "stall_pct": 100.0 * sum(stalled) / len(samples),
        "stalls_per_hour": runs / hours,
    }


def read(log_dir: Path, since: dt.date) -> list[tuple[dt.datetime, int | None]]:
    samples: list[tuple[dt.datetime, int | None]] = []
    for f in sorted(log_dir.glob("d2r-*.csv")):
        try:
            day = dt.date.fromisoformat(f.stem.removeprefix("d2r-"))
        except ValueError:
            continue
        if day < since:
            continue
        with f.open(newline="", encoding="utf-8", errors="replace") as fh:
            samples.extend(seconds(list(csv.DictReader(fh))))
    return samples


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("report")
    rp.add_argument("log_dir", type=Path)
    rp.add_argument("--days", type=int, default=7)
    args = ap.parse_args(argv)
    since = dt.date.today() - dt.timedelta(days=args.days)
    for name, value in measure(read(args.log_dir, since)).items():
        print(f"{name} = {value:.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
