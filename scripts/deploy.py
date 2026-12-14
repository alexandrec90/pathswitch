"""Install the pathswitch watcher on this PC (run elevated).

Copies the pathswitch package and scripts/watcher.py to C:\\Program Files\\pathswitch,
writes C:\\ProgramData\\pathswitch\\config.json from the flags given (the relay address,
key and game list stay out of the repository), and registers the hidden SYSTEM task
``pathswitch``, replacing whatever version ran before. A routed game in progress is
adopted by the new watcher, not broken. Status line on the terminal; details in
logs/deploy.json.

    python scripts/deploy.py --relay 203.0.113.7 --peer <key> --game Game.exe=198.51.100.0/24
    python scripts/deploy.py            # redeploy code, keep the existing config
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pathswitch.config import DEFAULT_PATH, parse_config

ROOT = Path(__file__).resolve().parent.parent
INSTALL_DIR = Path(r"C:\Program Files\pathswitch")
TASK_NAME = "pathswitch"
ARTIFACT = ROOT / "logs" / "deploy.json"


def task_xml(python_exe: str, script: str) -> str:
    """Task Scheduler XML: SYSTEM, hidden, at boot plus every minute (IgnoreNew restarts a
    crashed watcher within a minute), no time limit, runs on battery."""
    args = escape(f'"{script}"')
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Game tunnel path watcher (pathswitch)</Description></RegistrationInfo>
  <Triggers>
    <BootTrigger><Enabled>true</Enabled></BootTrigger>
    <TimeTrigger>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
      <Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>S-1-5-18</UserId><RunLevel>HighestAvailable</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Hidden>true</Hidden>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{escape(python_exe)}</Command><Arguments>{args}</Arguments></Exec>
  </Actions>
</Task>
"""


def real_python() -> str:
    """The interpreter itself, not a launcher shim, so SYSTEM can start it directly."""
    exe = Path(sys.base_prefix) / "python.exe"
    return str(exe if exe.exists() else Path(sys.executable).resolve())


def parse_game(spec: str) -> tuple[str, list[str]]:
    """``Game.exe=1.2.3.0/24,5.6.0.0/16`` -> ("Game.exe", ["1.2.3.0/24", "5.6.0.0/16"])."""
    image, sep, prefixes = spec.partition("=")
    items = [p.strip() for p in prefixes.split(",") if p.strip()]
    if not sep or not image.strip() or not items:
        raise ValueError(f"--game wants IMAGE=PREFIX[,PREFIX...]: {spec!r}")
    return image.strip(), items


def build_config(
    existing: dict | None, relay: str | None, peer: str | None, games: list[str] | None = None
) -> dict:
    """Merge flags over the installed config; each --game replaces that game's ranges."""
    data = dict(existing or {})
    if relay:
        data["relay"] = relay
    if peer:
        data["peer_public_key"] = peer
    if games:
        merged = dict(data.get("games") or {})
        for spec in games:
            image, prefixes = parse_game(spec)
            merged[image] = prefixes
        data["games"] = merged
    parse_config(data)  # raises ValueError when incomplete or invalid
    return data


def source_files(root: Path) -> list[Path]:
    """What gets installed: the package's modules and the watcher script."""
    return [*sorted((root / "pathswitch").glob("*.py")), root / "scripts" / "watcher.py"]


def source_hash(root: Path) -> str:
    h = hashlib.sha256()
    for f in source_files(root):
        h.update(f.relative_to(root).as_posix().encode())
        h.update(f.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:16]


def is_admin() -> bool:
    windll = getattr(ctypes, "windll", None)  # absent off Windows
    if windll is None:
        return False
    return bool(windll.shell32.IsUserAnAdmin())


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


# What an install step raises: file and process errors, a bad config, a failed schtasks.
INSTALL_ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--relay")
    ap.add_argument("--peer")
    ap.add_argument("--game", action="append", help="IMAGE=PREFIX[,PREFIX...], repeatable")
    args = ap.parse_args(argv)
    stamp = INSTALL_DIR / "VERSION"
    want = source_hash(ROOT)
    report: dict = {"ok": False, "steps": [], "version": want}
    flags = bool(args.relay or args.peer or args.game)
    if not flags and stamp.exists() and stamp.read_text("utf-8").strip() == want:
        report["ok"] = True
        report["steps"].append("already installed; nothing to do")
    else:
        try:
            install(args, report)
            stamp.write_text(want, encoding="utf-8")
            report["ok"] = True
        except INSTALL_ERRORS as e:
            report["error"] = repr(e)
    ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
    ARTIFACT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(("deployed" if report["ok"] else "deploy FAILED") + f" - details in {ARTIFACT}")
    return 0 if report["ok"] else 1


def install(args: argparse.Namespace, report: dict) -> None:
    """Write the config, replace the installed copy and (re)register the task."""
    if not is_admin():
        raise PermissionError("needs an elevated prompt (task registration, Program Files)")
    existing = json.loads(DEFAULT_PATH.read_text("utf-8")) if DEFAULT_PATH.exists() else None
    cfg = build_config(existing, args.relay, args.peer, args.game)
    DEFAULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    report["steps"].append(f"config {DEFAULT_PATH}")

    # Stop the old watcher first; the new one adopts any routed game it left.
    _run(["schtasks", "/End", "/TN", TASK_NAME])
    _run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and "
            "$_.CommandLine -like '*pathswitch*watcher.py*' } | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }",
        ]
    )
    report["steps"].append("stopped old watcher")

    pkg = INSTALL_DIR / "pathswitch"
    if pkg.exists():
        shutil.rmtree(pkg)
    shutil.copytree(ROOT / "pathswitch", pkg, ignore=shutil.ignore_patterns("__pycache__"))
    (INSTALL_DIR / "scripts").mkdir(parents=True, exist_ok=True)
    script = INSTALL_DIR / "scripts" / "watcher.py"
    shutil.copy2(ROOT / "scripts" / "watcher.py", script)
    report["steps"].append(f"copied to {INSTALL_DIR}")

    register_task(script)
    report["steps"].append(f"task {TASK_NAME} registered and started")


def register_task(script: Path) -> None:
    """Register the hidden SYSTEM task for ``script`` and start it; raise on failure."""
    with tempfile.TemporaryDirectory() as td:
        xml = Path(td) / "task.xml"
        xml.write_text(task_xml(real_python(), str(script)), encoding="utf-16")
        r = _run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(xml), "/F"])
        if r.returncode != 0:
            raise RuntimeError(f"schtasks /Create failed: {r.stdout}{r.stderr}")
    r = _run(["schtasks", "/Run", "/TN", TASK_NAME])
    if r.returncode != 0:
        raise RuntimeError(f"schtasks /Run failed: {r.stdout}{r.stderr}")


if __name__ == "__main__":
    sys.exit(main())
