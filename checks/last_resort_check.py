"""Measure whether the PC uses a Wi-Fi network kept as a last resort without needing it.

Prints ``name = value`` lines for checks/last-resort.toml:

    python checks/last_resort_check.py report

Needless means joined while the main network answers (a ping that follows Windows' own
default route, which prefers Ethernet) or a hotspot of the owner's is in range, and still
so ``RECHECK_S`` later. Reads ``netsh wlan`` directly rather than anything of
pathswitch's, so it measures what Windows does. Windows-only, stdlib.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

CONFIG = Path(r"C:\ProgramData\pathswitch\config.json")
NO_WINDOW = 0x08000000
RECHECK_S = 120.0
PROBE = "1.1.1.1"


def listed(path: Path, key: str) -> list[str]:
    """The network names config.json lists under ``key``; none when unreadable."""
    try:
        return list(json.loads(path.read_text(encoding="utf-8")).get(key, []))
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def joined(interfaces: str) -> set[str]:
    """SSIDs the PC is on, from ``netsh wlan show interfaces``."""
    return set(re.findall(r"^\s*SSID\s*:\s*(.*?)\s*$", interfaces, re.MULTILINE))


def visible(networks: str) -> set[str]:
    """SSIDs in range, from ``netsh wlan show networks``."""
    return {s for s in re.findall(r"^\s*SSID \d+\s*:\s*(.*?)\s*$", networks, re.MULTILINE) if s}


def automatic(profile: str) -> bool:
    """Whether Windows joins this ``netsh wlan show profile`` by itself."""
    return re.search(r"Connection mode\s*:\s*Connect automatically", profile) is not None


def run(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - this module's own literals and the owner's config
        argv, capture_output=True, text=True, check=False, creationflags=NO_WINDOW
    )


def needless(last_resort: list[str], hotspots: list[str]) -> bool:
    if not joined(run(["netsh", "wlan", "show", "interfaces"]).stdout) & set(last_resort):
        return False
    if visible(run(["netsh", "wlan", "show", "networks"]).stdout) & set(hotspots):
        return True
    return "TTL=" in run(["ping", "-n", "4", "-w", "1000", PROBE]).stdout


def main(argv: list[str]) -> int:
    if argv[:1] != ["report"]:
        print(__doc__)
        return 2
    names, hotspots = listed(CONFIG, "last_resort"), listed(CONFIG, "hotspots")
    bad = needless(names, hotspots)
    if bad:  # give the watcher time to leave once the main network is back
        time.sleep(RECHECK_S)
        bad = needless(names, hotspots)
    auto = any(automatic(run(["netsh", "wlan", "show", "profile", n]).stdout) for n in names)
    print(f"last_resort_listed = {len(names)}")
    print(f"joins_automatically = {int(auto)}")
    print(f"used_needlessly = {int(bad)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
