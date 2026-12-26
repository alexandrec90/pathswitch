"""Install the pathswitch watcher on this PC (run elevated).

Copies the pathswitch package and scripts/watcher.py to C:\\Program Files\\pathswitch,
writes C:\\ProgramData\\pathswitch\\config.json from the flags given (the relay address,
key and game list stay out of the repository), and registers the hidden SYSTEM task
``pathswitch``, replacing whatever version ran before. A routed game in progress is
adopted by the new watcher, not broken. The watcher runs only while the tray (scripts/tray.py)
is open, and the tray starts it (pathswitch/lifetime.py): with no tray, the one this script
starts gives back what the old one held and ends. The tray gets an entry in Windows' Startup
apps, off until the owner switches it on (pathswitch/startupapp.py), a Start menu shortcut,
and the ``pathswitch-tray`` task, which has no trigger and is how this
script starts a tray on the owner's desktop. A running tray is restarted on the new build; one
that is switched off and not running stays so. Creates the off switch the tray writes
(C:\\ProgramData\\pathswitch\\control.json, modifiable by Users) without ever overwriting
the owner's setting. Sets the Windows policy that keeps Wi-Fi connected beside Ethernet,
so the phone hotspot stays available as a backup (the watcher rejoins it, ``--hotspot``).
Status line on the terminal; details in logs/deploy.json, and a line per install in
C:\\ProgramData\\netlog\\deploy.log.

    python scripts/deploy.py --relay 203.0.113.7 --peer <key> --game Game.exe=198.51.100.0/24
    python scripts/deploy.py --hotspot "My Phone"   # a saved Wi-Fi profile to rejoin
    python scripts/deploy.py --last-resort "Neighbour"   # joined only in an emergency
    python scripts/deploy.py --refuse-ipv6 2001:db8::/32   # a game's IPv6 servers
    python scripts/deploy.py            # redeploy code, keep the existing config
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pathswitch import launcher, lifetime, startupapp
from pathswitch.config import DEFAULT_PATH, Config, parse_config
from pathswitch.control import CONTROL_PATH, control_text

ROOT = Path(__file__).resolve().parent.parent
INSTALL_DIR = Path(r"C:\Program Files\pathswitch")
TASK_NAME = lifetime.TASK
TRAY_TASK = "pathswitch-tray"
# The installed scripts by their full path. Until 2026-12-25 "*pathswitch*tray.py*" also took
# any process that only named them, and a deploy stopped it and opened a tray nobody had open.
TRAY_PATTERN = rf"*{INSTALL_DIR}\scripts\tray.py*"
WATCHER_PATTERN = rf"*{INSTALL_DIR}\scripts\watcher.py*"
START_MENU = Path(r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs")
SHORTCUT = START_MENU / "pathswitch.lnk"
OLD_SHORTCUT = START_MENU / "pathswitch tray.lnk"  # until 2026-12-24
# The watcher's task: administrators and SYSTEM own it; whoever is signed in may read and run
# it, so the unelevated tray can start it, and may change nothing about what it runs.
TASK_ACCESS = "D:(A;;FA;;;BA)(A;;FA;;;SY)(A;;GRGX;;;IU)"
ARTIFACT = ROOT / "logs" / "deploy.json"
DEPLOY_LOG = Path(r"C:\ProgramData\netlog\deploy.log")  # one line per install
# "Minimize the number of simultaneous connections" (WcmSvc): 0 lets Wi-Fi stay up beside
# Ethernet. Under Windows' default, Wi-Fi that dropped was not rejoined while Ethernet was
# up, and the game lost its backup network (2026-12-14).
WCM_POLICY_KEY = (
    r"HKLM\SOFTWARE\Policies\Microsoft\Windows\WcmSvc\GroupPolicy"  # pragma: allowlist secret
)


def task_xml(python_exe: str, script: str) -> str:
    """Task Scheduler XML: SYSTEM, hidden, no time limit, runs on battery. No trigger: the tray
    starts it, and starts a crashed one again (IgnoreNew: never two)."""
    args = escape(f'"{script}"')
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Game tunnel path watcher (pathswitch)</Description></RegistrationInfo>
  <Triggers />
  <Principals>
    <Principal id="Author"><UserId>S-1-5-18</UserId><RunLevel>HighestAvailable</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Hidden>true</Hidden>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{escape(python_exe)}</Command><Arguments>{args}</Arguments></Exec>
  </Actions>
</Task>
"""


def access_cmd() -> list[str]:
    """powershell argv giving the watcher's task ``TASK_ACCESS``. Through the scheduler's API:
    ``schtasks /Create`` ignores a SecurityDescriptor in the XML, and the tray was refused
    (2026-12-24)."""
    return [
        "powershell",
        "-NoProfile",
        "-Command",
        "$ErrorActionPreference = 'Stop'; $s = New-Object -ComObject Schedule.Service; "
        f"$s.Connect(); $s.GetFolder('\\').GetTask('{TASK_NAME}')"
        f".SetSecurityDescriptor('{TASK_ACCESS}', 0)",
    ]


def tray_task_xml(pythonw_exe: str, script: str) -> str:
    """The tray in the signed-in user's own session, unelevated (any member of Users), so it
    can show an icon and write only what that user may write. No trigger: a logon one would
    start it whatever Startup apps says, and that list never shows a task."""
    args = escape(f'"{script}"')
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>pathswitch tray icon (off switch, status)</Description></RegistrationInfo>
  <Triggers />
  <Principals>
    <Principal id="Author"><GroupId>S-1-5-32-545</GroupId><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{escape(pythonw_exe)}</Command><Arguments>{args}</Arguments></Exec>
  </Actions>
</Task>
"""


def control_acl_cmd(path: Path) -> list[str]:
    """icacls argv letting local Users modify the off switch, and only that file."""
    return ["icacls", str(path), "/grant", "*S-1-5-32-545:(M)"]


def tunnel_on_demand_cmd(tunnel: str) -> list[str]:
    """sc argv: the tunnel's service starts when the watcher starts it, not with Windows."""
    return ["sc", "config", lifetime.service_name(tunnel), "start=", "demand"]


def simultaneous_connections_cmd() -> list[str]:
    """reg argv setting fMinimizeConnections to 0: Wi-Fi may stay up beside Ethernet."""
    return [
        "reg",
        "add",
        WCM_POLICY_KEY,
        "/v",
        "fMinimizeConnections",
        "/t",
        "REG_DWORD",
        "/d",
        "0",
        "/f",
    ]


def real_python() -> str:
    """The interpreter itself, not a launcher shim, so SYSTEM can start it directly.

    Resolved, because SYSTEM may not traverse a junction a user made ("untrusted mount
    point"), and uv reaches its Python through one (``cpython-3.14-...``)."""
    exe = Path(sys.base_prefix) / "python.exe"
    return str(exe.resolve() if exe.exists() else Path(sys.executable).resolve())


def windowless(python_exe: str) -> str:
    """pythonw.exe beside ``python_exe``, so the tray opens no console; python.exe if absent."""
    exe = Path(python_exe).with_name("pythonw.exe")
    return str(exe) if exe.exists() else python_exe


def parse_game(spec: str) -> tuple[str, list[str]]:
    """``Game.exe=1.2.3.0/24,5.6.0.0/16`` -> ("Game.exe", ["1.2.3.0/24", "5.6.0.0/16"])."""
    image, sep, prefixes = spec.partition("=")
    items = [p.strip() for p in prefixes.split(",") if p.strip()]
    if not sep or not image.strip() or not items:
        raise ValueError(f"--game wants IMAGE=PREFIX[,PREFIX...]: {spec!r}")
    return image.strip(), items


def build_config(
    existing: dict | None,
    relay: str | None,
    peer: str | None,
    games: list[str] | None = None,
    hotspots: list[str] | None = None,
    ipv6_refused: list[str] | None = None,
) -> dict:
    """Merge flags over the installed config; each --game replaces that game's ranges, each
    --hotspot and --refuse-ipv6 is added to its list once."""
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
    for key, added in (("hotspots", hotspots), ("ipv6_refused", ipv6_refused)):
        add_names(data, key, added)
    parse_config(data)  # raises ValueError when incomplete or invalid
    return data


def add_names(data: dict, key: str, added: list[str] | None) -> None:
    """Append to the list ``data[key]`` the names it lacks, each once."""
    if added:
        names = list(data.get(key) or [])
        names += [n for n in dict.fromkeys(a.strip() for a in added) if n and n not in names]
        data[key] = names


def manual_join_cmd(profile: str) -> list[str]:
    """netsh argv: Windows no longer joins this saved Wi-Fi network by itself."""
    return ["netsh", "wlan", "set", "profileparameter", f"name={profile}", "connectionmode=manual"]


def source_files(root: Path) -> list[Path]:
    """What gets installed: the package's modules, the watcher and the tray, and this
    script, whose steps are part of the install: a fix to them must run again."""
    return [
        *sorted((root / "pathswitch").glob("*.py")),
        root / "scripts" / "watcher.py",
        root / "scripts" / "tray.py",
        root / "scripts" / "deploy.py",
    ]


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
    ap.add_argument("--hotspot", action="append", help="saved Wi-Fi profile to rejoin, repeatable")
    ap.add_argument("--refuse-ipv6", action="append", help="a game's IPv6 range, repeatable")
    ap.add_argument("--last-resort", action="append", help="Wi-Fi profile for emergencies only")
    args = ap.parse_args(argv)
    stamp = INSTALL_DIR / "VERSION"
    want = source_hash(ROOT)
    report: dict = {"ok": False, "steps": [], "version": want}
    if not any(vars(args).values()) and stamp.exists() and stamp.read_text("utf-8").strip() == want:
        report["ok"] = True
        report["steps"].append("already installed; nothing to do")
    else:
        try:
            before = owner_state()
            install(args, report)
            stamp.write_text(want, encoding="utf-8")
            log_install(want, before, owner_state()[0], dt.datetime.now())
            report["ok"] = True
        except INSTALL_ERRORS as e:
            report["error"] = repr(e)
    ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
    ARTIFACT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(("deployed" if report["ok"] else "deploy FAILED") + f" - details in {ARTIFACT}")
    return 0 if report["ok"] else 1


def owner_state() -> tuple[str, str]:
    """What a deploy has to leave as the owner had it: the Startup apps entry, on, off or new
    (never switched), and the tray, open or closed."""
    approval = startupapp.value(_run(startupapp.query_cmd(startupapp.APPROVED_KEY)))
    entry = "new" if approval is None else "off" if startupapp.switched_off(approval) else "on"
    running = _run(find_processes_cmd(TRAY_PATTERN)).stdout.strip()
    return entry, "open" if running else "closed"


def log_install(version: str, before: tuple[str, str], entry: str, now: dt.datetime) -> None:
    """Append what this install found and what it left, for checks/lifecycle_check.py: the
    report in logs/ goes with the deploy's own tree."""
    stamp = now.strftime("%Y-%m-%d %H:%M:%S.") + f"{now.microsecond // 1000:03d}"
    DEPLOY_LOG.parent.mkdir(parents=True, exist_ok=True)
    with DEPLOY_LOG.open("a", encoding="utf-8") as f:
        f.write(
            f"{stamp} INSTALLED {version}: Startup apps {before[0]} -> {entry}, "
            f"tray was {before[1]}\n"
        )


def install(args: argparse.Namespace, report: dict) -> None:
    """Write the config, replace the installed copy and (re)register the task."""
    if not is_admin():
        raise PermissionError("needs an elevated prompt (task registration, Program Files)")
    existing = json.loads(DEFAULT_PATH.read_text("utf-8")) if DEFAULT_PATH.exists() else None
    cfg = build_config(existing, args.relay, args.peer, args.game, args.hotspot, args.refuse_ipv6)
    add_names(cfg, "last_resort", args.last_resort)
    parse_config(cfg)
    DEFAULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    report["steps"].append(f"config {DEFAULT_PATH}")
    for name in cfg.get("last_resort", []):
        manual = _run(manual_join_cmd(name)).returncode == 0
        result = "Windows no longer joins it by itself" if manual else "no saved profile"
        report["steps"].append(f"{name}: {result}")

    r = _run(simultaneous_connections_cmd())
    if r.returncode != 0:
        raise RuntimeError(f"reg add {WCM_POLICY_KEY} failed: {r.stdout}{r.stderr}")
    report["steps"].append("Wi-Fi may stay connected beside Ethernet (fMinimizeConnections=0)")

    demand = _run(tunnel_on_demand_cmd(cfg.get("tunnel", Config.tunnel))).returncode == 0
    report["steps"].append("tunnel " + ("starts with the watcher" if demand else "not installed"))

    # Stop the old watcher first; the new one adopts any routed game it left.
    _run(["schtasks", "/End", "/TN", TASK_NAME])
    _run(stop_processes_cmd(WATCHER_PATTERN))
    report["steps"].append("stopped old watcher")

    pkg = INSTALL_DIR / "pathswitch"
    if pkg.exists():
        shutil.rmtree(pkg)
    shutil.copytree(ROOT / "pathswitch", pkg, ignore=shutil.ignore_patterns("__pycache__"))
    (INSTALL_DIR / "scripts").mkdir(parents=True, exist_ok=True)
    script = INSTALL_DIR / "scripts" / "watcher.py"
    shutil.copy2(ROOT / "scripts" / "watcher.py", script)
    tray = INSTALL_DIR / "scripts" / "tray.py"
    shutil.copy2(ROOT / "scripts" / "tray.py", tray)
    report["steps"].append(f"copied to {INSTALL_DIR}")

    ensure_switch(report)
    register_task(script)
    report["steps"].append(f"task {TASK_NAME} registered and started")
    pythonw = windowless(real_python())
    register(TRAY_TASK, tray_task_xml(pythonw, str(tray)))
    report["steps"].append(f"task {TRAY_TASK} registered (no trigger)")
    launcher.build(pythonw, str(tray), INSTALL_DIR / launcher.EXE_NAME, _run)
    startupapp.ensure(f'"{INSTALL_DIR / launcher.EXE_NAME}"', _run)
    r = _run(shortcut_cmd(INSTALL_DIR / launcher.EXE_NAME))
    if r.returncode != 0:
        raise RuntimeError(f"Start menu shortcut failed: {r.stdout}{r.stderr}")
    for old in (OLD_SHORTCUT, INSTALL_DIR / launcher.OLD_EXE_NAME):
        old.unlink(missing_ok=True)
    off = startupapp.is_off(_run)
    report["steps"].append(f"in Startup apps ({'off' if off else 'on'}) and the Start menu")
    if off and not _run(find_processes_cmd(TRAY_PATTERN)).stdout.strip():
        report["steps"].append("left closed: the owner has it off in Startup apps")
        return
    restart_tray()
    report["steps"].append("tray restarted on the new build")


def shortcut_cmd(exe: Path) -> list[str]:
    """powershell argv writing the Start menu shortcut to the launcher, so pathswitch is one
    click away while it is off at sign-in."""
    return [
        "powershell",
        "-NoProfile",
        "-Command",
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{SHORTCUT}'); "
        f"$s.TargetPath = '{exe}'; $s.Save()",
    ]


def restart_tray() -> None:
    """Replace a running tray with one on the build just copied; raise on failure.

    Python never reloads a module, so a tray left running keeps the old build's code until
    the owner logs off: #39's data notice sat dead that way on 2026-12-19. One started by
    the task still counts as the task running, and IgnoreNew would turn a bare /Run into
    nothing, so end it first."""
    _run(["schtasks", "/End", "/TN", TRAY_TASK])
    _run(stop_processes_cmd(TRAY_PATTERN))
    r = _run(["schtasks", "/Run", "/TN", TRAY_TASK])
    if r.returncode != 0:
        raise RuntimeError(f"schtasks /Run {TRAY_TASK} failed: {r.stdout}{r.stderr}")


def find_processes_cmd(pattern: str, then: str = "$_.ProcessId") -> list[str]:
    """powershell argv doing ``then`` (printing the pid) for every Python process whose command
    line is ``-like`` pattern."""
    return [
        "powershell",
        "-NoProfile",
        "-Command",
        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and "
        f"$_.Name -like 'python*' -and $_.CommandLine -like '{pattern}' }} | "
        f"ForEach-Object {{ {then} }}",
    ]


def stop_processes_cmd(pattern: str) -> list[str]:
    """powershell argv stopping every Python process whose command line is ``-like`` pattern."""
    return find_processes_cmd(pattern, "Stop-Process -Id $_.ProcessId -Force")


def ensure_switch(report: dict) -> None:
    """Create the off switch (on) when absent, never overwriting the owner's choice, and let
    Users modify it so the unelevated tray can."""
    if not CONTROL_PATH.exists():
        CONTROL_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONTROL_PATH.write_text(control_text(True), encoding="utf-8")
    r = _run(control_acl_cmd(CONTROL_PATH))
    if r.returncode != 0:
        raise RuntimeError(f"icacls failed: {r.stdout}{r.stderr}")
    report["steps"].append(f"off switch {CONTROL_PATH} (Users may modify)")


def register(name: str, xml_text: str) -> None:
    """Register (or replace) the task ``name`` from its XML; raise on failure."""
    with tempfile.TemporaryDirectory() as td:
        xml = Path(td) / "task.xml"
        xml.write_text(xml_text, encoding="utf-16")
        r = _run(["schtasks", "/Create", "/TN", name, "/XML", str(xml), "/F"])
        if r.returncode != 0:
            raise RuntimeError(f"schtasks /Create failed: {r.stdout}{r.stderr}")


def register_task(script: Path) -> None:
    """Register the hidden SYSTEM task for ``script``, let the tray run it, and start it;
    raise on failure."""
    register(TASK_NAME, task_xml(real_python(), str(script)))
    r = _run(access_cmd())
    if r.returncode != 0:
        raise RuntimeError(f"letting the tray start {TASK_NAME} failed: {r.stdout}{r.stderr}")
    r = _run(["schtasks", "/Run", "/TN", TASK_NAME])
    if r.returncode != 0:
        raise RuntimeError(f"schtasks /Run failed: {r.stdout}{r.stderr}")


if __name__ == "__main__":
    sys.exit(main())
