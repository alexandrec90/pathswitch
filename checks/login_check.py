"""Measure whether the running game's Battle.net login rides the tunnel.

Prints ``name = value`` lines for checks/game-login-tunnel.toml:

    python checks/login_check.py report

``routed_session`` is 1 while pathswitch routes a running game. ``logins_seen`` counts
that game's established connections to port 1119; ``logins_in_tunnel`` and
``logins_outside_tunnel`` count that game's established connections to port 1119 by their
local address (both 0 with no routed session). ``ipv6_ranges_refused`` counts the ranges
in config.json. ``bnet_login_ms`` connects by name, 25000 when it fails.
``game_servers_outside_tunnel`` counts its connections to Google Cloud, where D2R's game
servers run, that are outside the tunnel, judged by Google's own published list
(``google_ranges`` is that list's length, 0 when it could not be read). Windows-only,
stdlib.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import ipaddress
import json
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

STATE = Path(r"C:\ProgramData\pathswitch")
NO_WINDOW = 0x08000000
LOGIN_HOST = "us.actual.battle.net"
LOGIN_PORT = 1119
FAILED_MS = 25000
GOOGLE_RANGES = "https://www.gstatic.com/ipranges/cloud.json"


def connect_ms(host: str, port: int, timeout_s: float = 25.0) -> int:
    start = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return round((time.monotonic() - start) * 1000)
    except OSError:
        return FAILED_MS


def game_pids(tasklist_csv: str, images: list[str]) -> set[str]:
    """PIDs of ``images`` in ``tasklist /FO CSV /NH``."""
    want = {i.lower() for i in images}
    rows = csv.reader(io.StringIO(tasklist_csv))
    return {r[1] for r in rows if len(r) > 1 and r[0].lower() in want}


def login_sources(netstat: str, pids: set[str]) -> list[str]:
    """Local addresses of ``pids``' established login connections in ``netstat -ano``."""
    out = []
    for line in netstat.splitlines():
        f = line.split()
        if len(f) != 5 or f[0] != "TCP" or f[3] != "ESTABLISHED" or f[4] not in pids:
            continue
        if f[2].rpartition(":")[2] == str(LOGIN_PORT):
            out.append(f[1].rpartition(":")[0].strip("[]"))
    return out


def google_ranges() -> list[str]:
    """Google Cloud's IPv4 ranges as published now, empty when the list cannot be read."""
    try:
        with urllib.request.urlopen(GOOGLE_RANGES, timeout=20) as r:
            data = json.load(r)
        return [p["ipv4Prefix"] for p in data["prefixes"] if "ipv4Prefix" in p]
    except (OSError, ValueError, KeyError):
        return []


def servers_outside(netstat: str, pids: set[str], tunnel_ip: str, ranges: list[str]) -> int:
    """How many of ``pids``' established connections into ``ranges`` avoid the tunnel."""
    nets = [ipaddress.ip_network(r) for r in ranges]
    count = 0
    for line in netstat.splitlines():
        f = line.split()
        if len(f) != 5 or f[0] != "TCP" or f[3] != "ESTABLISHED" or f[4] not in pids:
            continue
        if f[2].startswith("[") or f[1].rpartition(":")[0] == tunnel_ip:
            continue
        remote = ipaddress.ip_address(f[2].rpartition(":")[0])
        count += any(remote in n for n in nets)
    return count


def load(name: str) -> dict:
    try:
        return json.loads((STATE / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def status_age(status: dict, now: dt.datetime) -> float:
    try:
        return max(0.0, (now - dt.datetime.fromisoformat(status["time"])).total_seconds())
    except (KeyError, ValueError):
        return 1e9


def _output(*argv: str) -> str:
    r = subprocess.run(  # noqa: S603 - argv are this module's own literals, never input
        argv, capture_output=True, text=True, check=False, creationflags=NO_WINDOW
    )
    return r.stdout


def main(argv: list[str]) -> int:
    if argv[:1] != ["report"]:
        print(__doc__)
        return 2
    config, status = load("config.json"), load("status.json")
    tunnel_ip = config.get("tunnel_ip", "10.66.0.2")
    routed = bool(status.get("game"))
    ranges = google_ranges()
    sources, loose = [], 0
    if routed:
        pids = game_pids(_output("tasklist", "/FO", "CSV", "/NH"), list(config.get("games", {})))
        netstat = _output("netstat", "-ano")
        sources = login_sources(netstat, pids)
        loose = servers_outside(netstat, pids, tunnel_ip, ranges)
    print(f"google_ranges = {len(ranges)}")
    print(f"game_servers_outside_tunnel = {loose}")
    inside = sources.count(tunnel_ip)
    print(f"routed_session = {int(routed)}")
    print(f"logins_seen = {len(sources)}")
    print(f"logins_in_tunnel = {inside}")
    print(f"logins_outside_tunnel = {len(sources) - inside}")
    print(f"ipv6_ranges_refused = {len(config.get('ipv6_refused', []))}")
    print(f"bnet_login_ms = {connect_ms(LOGIN_HOST, LOGIN_PORT)}")
    print(f"status_age_s = {status_age(status, dt.datetime.now()):.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
