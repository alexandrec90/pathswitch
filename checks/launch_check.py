"""Measure auto mode's launch decisions from the watcher's log.

Reads <log_dir>\\pathswitch.log, where the watcher writes one line per game launch:

    2026-12-14 02:30:00.123 LAUNCH direct (pid [123]): main network over the last 30 min:
    0 bad spell(s), usually 50 ms

and prints ``name = value`` lines for checks/launch-mode.toml:

  launches              launches logged in the last --days days
  direct_launches       of those, sent direct (for the owner's numbers)
  direct_when_unsteady  direct launches with a bad spell, or under ten minutes measured
  relay_when_steady     relay launches although the main network had been steady: each
                        pays the relay's ~20 ms for the whole session

A missing log prints zero launches, which fails: auto mode is not running.

    python checks/launch_check.py report C:\\ProgramData\\netlog --days 7
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

LINE = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+ LAUNCH (direct|relay)\b.*?"
    r"over the last (\d+) min: (\d+) bad spell"
)
MIN_STEADY_MIN = 10  # launchmode.MIN_HISTORY_S in minutes


def measure(lines: list[str], since: dt.datetime) -> dict[str, int]:
    launches = direct = unsteady = relay_steady = 0
    for line in lines:
        m = LINE.match(line)
        if m is None or dt.datetime.fromisoformat(m.group(1)) < since:
            continue
        launches += 1
        shaky = int(m.group(4)) > 0 or int(m.group(3)) < MIN_STEADY_MIN
        if m.group(2) == "direct":
            direct += 1
            unsteady += shaky
        else:
            relay_steady += not shaky
    return {
        "launches": launches,
        "direct_launches": direct,
        "direct_when_unsteady": unsteady,
        "relay_when_steady": relay_steady,
    }


def read(log_dir: Path, since: dt.datetime) -> dict[str, int]:
    try:
        text = (log_dir / "pathswitch.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    return measure(text.splitlines(), since)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("report")
    rp.add_argument("log_dir", type=Path)
    rp.add_argument("--days", type=int, default=7)
    args = ap.parse_args(argv)
    since = dt.datetime.now() - dt.timedelta(days=args.days)
    for name, value in read(args.log_dir, since).items():
        print(f"{name} = {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
