"""Measure hotspot rejoining: is a listed hotspot in range left unjoined, has the watcher crashed.

Prints ``name = value`` lines for checks/hotspot-rejoin.toml:

    python checks/hotspot_check.py report

``stranded`` is 1 when a hotspot from config.json's ``hotspots`` is visible while a Wi-Fi
adapter is disconnected, and still is ``RECHECK_S`` later. Reads ``netsh wlan`` directly
rather than anything of pathswitch's, so it measures what Windows sees. Windows-only,
stdlib.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
import time
from pathlib import Path

CONFIG = Path(r"C:\ProgramData\pathswitch\config.json")
STATUS = Path(r"C:\ProgramData\pathswitch\status.json")
LOG = Path(r"C:\ProgramData\netlog\pathswitch.log")
NO_WINDOW = 0x08000000
RECHECK_S = 90.0
CRASH_DAYS = 7


def adapter_states(interfaces: str) -> dict[str, str]:
    """{adapter: state} from ``netsh wlan show interfaces``."""
    out: dict[str, str] = {}
    name = None
    for line in interfaces.splitlines():
        m = re.match(r"\s*(Name|State)\s*:\s*(.*?)\s*$", line)
        if not m:
            continue
        if m.group(1) == "Name":
            name = m.group(2)
        elif name is not None:
            out[name] = m.group(2)
    return out


def visible_ssids(networks: str) -> set[str]:
    """SSIDs listed by ``netsh wlan show networks``, on any adapter."""
    return {
        m.group(1)
        for line in networks.splitlines()
        if (m := re.match(r"\s*SSID \d+\s*:\s*(.*?)\s*$", line)) and m.group(1)
    }


def is_stranded(interfaces: str, networks: str, hotspots: list[str]) -> bool:
    idle = any(s == "disconnected" for s in adapter_states(interfaces).values())
    return idle and bool(set(hotspots) & visible_ssids(networks))


def crashes(log_text: str, since: dt.datetime) -> int:
    """Watcher CRASH lines stamped at or after ``since``."""
    count = 0
    for line in log_text.splitlines():
        m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+ CRASH\b", line)
        if m and dt.datetime.fromisoformat(m.group(1)) >= since:
            count += 1
    return count


def listed_hotspots(path: Path) -> list[str]:
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("hotspots", [])
    except (OSError, ValueError, AttributeError):
        return []
    return [h for h in value if isinstance(h, str) and h] if isinstance(value, list) else []


def status_age(now: dt.datetime) -> float:
    try:
        stamp = json.loads(STATUS.read_text(encoding="utf-8"))["time"]
        return max(0.0, (now - dt.datetime.fromisoformat(stamp)).total_seconds())
    except (OSError, ValueError, KeyError):
        return 1e9


def _wlan(what: str) -> str:
    r = subprocess.run(  # noqa: S603 - args are this module's own literals, never input
        ["netsh", "wlan", "show", what],  # noqa: S607 - netsh ships in System32, always on PATH
        capture_output=True,
        text=True,
        check=False,
        creationflags=NO_WINDOW,
    )
    return r.stdout


def main(argv: list[str]) -> int:
    if argv[:1] != ["report"]:
        print(__doc__)
        return 2
    hotspots = listed_hotspots(CONFIG)
    stranded = is_stranded(_wlan("interfaces"), _wlan("networks"), hotspots)
    if stranded:  # give the watcher time to join a hotspot that has just come on
        time.sleep(RECHECK_S)
        stranded = is_stranded(_wlan("interfaces"), _wlan("networks"), hotspots)
    now = dt.datetime.now()
    try:
        log_text = LOG.read_text(encoding="utf-8", errors="replace")
    except OSError:
        log_text = ""
    print(f"hotspots_listed = {len(hotspots)}")
    print(f"stranded = {int(stranded)}")
    print(f"watcher_crashes = {crashes(log_text, now - dt.timedelta(days=CRASH_DAYS))}")
    print(f"status_age_s = {status_age(now):.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
