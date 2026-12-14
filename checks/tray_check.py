"""Measure the off switch: tray icon running, watcher answering, switch file writable.

Prints ``name = value`` lines for checks/off-switch.toml:

  tray_running     1 when a scripts/tray.py process is running, else 0
  status_age_s     seconds since the watcher last wrote C:\\ProgramData\\pathswitch\\status.json
  switch_writable  1 when this account can write the off switch (control.json), else 0

    python checks/tray_check.py report
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

STATE = Path(r"C:\ProgramData\pathswitch")
NO_WINDOW = 0x08000000


def tray_running(process_lines: str) -> int:
    """From ``wmic``/CIM command lines, one per line: is the tray script among them?"""
    return int(
        any("tray.py" in line and "pathswitch" in line for line in process_lines.splitlines())
    )


def status_age(status: dict, now: dt.datetime) -> float:
    return max(0.0, (now - dt.datetime.fromisoformat(status["time"])).total_seconds())


def command_lines() -> str:
    r = subprocess.run(
        [  # noqa: S607 - Windows PowerShell is always on PATH; a fixed argv, no input
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
            "ForEach-Object { $_.CommandLine }",
        ],
        capture_output=True,
        text=True,
        check=False,
        creationflags=NO_WINDOW,
    )
    return r.stdout


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("report")
    ap.parse_args(argv)
    try:
        age = status_age(
            json.loads((STATE / "status.json").read_text(encoding="utf-8")), dt.datetime.now()
        )
    except (OSError, ValueError, KeyError):
        age = 999999.0
    control = STATE / "control.json"
    print(f"tray_running = {tray_running(command_lines())}")
    print(f"status_age_s = {age:.1f}")
    print(f"switch_writable = {int(control.exists() and os.access(control, os.W_OK))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
