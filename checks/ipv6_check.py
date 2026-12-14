"""Measure the Wi-Fi IPv6 switch: Battle.net login reachable, no unneeded IPv6 on Wi-Fi.

Prints ``name = value`` lines for checks/wifi-ipv6.toml:

    python checks/ipv6_check.py report

``bnet_login_ms`` connects to eu.actual.battle.net:1119 by name, as the launcher does
(dual-stack, IPv6 first), 25000 when it fails. ``wifi_ipv6_unneeded`` is 1 when the Wi-Fi
adapter has IPv6 bound while it also has an IPv4 default gateway. Windows-only, stdlib.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

STATUS = Path(r"C:\ProgramData\pathswitch\status.json")
NO_WINDOW = 0x08000000
FAILED_MS = 25000


def connect_ms(host: str, port: int, timeout_s: float = 25.0) -> int:
    start = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return round((time.monotonic() - start) * 1000)
    except OSError:
        return FAILED_MS


def ipv6_bound(ipv6_interfaces: str, adapter: str) -> bool:
    """Whether ``adapter`` appears in ``netsh interface ipv6 show interfaces``."""
    return any(
        re.match(rf"\s*\d+\s+\d+\s+\d+\s+\S+\s+{re.escape(adapter)}\s*$", line)
        for line in ipv6_interfaces.splitlines()
    )


def has_ipv4_gateway(ipv4_config: str, adapter: str) -> bool:
    """Whether ``adapter``'s block in ``netsh interface ipv4 show config`` has a gateway."""
    block = re.split(r'(?m)^Configuration for interface "', ipv4_config)
    for b in block:
        if b.startswith(adapter + '"'):
            return bool(re.search(r"Default Gateway:\s+\d+\.\d+\.\d+\.\d+", b))
    return False


def _netsh(*args: str) -> str:
    r = subprocess.run(  # noqa: S603 - args are this module's own literals, never input
        ["netsh", "interface", *args],  # noqa: S607 - netsh ships in System32, always on PATH
        capture_output=True,
        text=True,
        check=False,
        creationflags=NO_WINDOW,
    )
    return r.stdout


def status_age(now: dt.datetime) -> float:
    try:
        stamp = json.loads(STATUS.read_text(encoding="utf-8"))["time"]
        return max(0.0, (now - dt.datetime.fromisoformat(stamp)).total_seconds())
    except (OSError, ValueError, KeyError):
        return 1e9


def main(argv: list[str]) -> int:
    if argv[:1] != ["report"]:
        print(__doc__)
        return 2
    bound = ipv6_bound(_netsh("ipv6", "show", "interfaces"), "Wi-Fi")
    gateway = has_ipv4_gateway(_netsh("ipv4", "show", "config"), "Wi-Fi")
    print(f"bnet_login_ms = {connect_ms('eu.actual.battle.net', 1119)}")
    print(f"wifi_ipv6_unneeded = {int(bound and gateway)}")
    print(f"status_age_s = {status_age(dt.datetime.now()):.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
