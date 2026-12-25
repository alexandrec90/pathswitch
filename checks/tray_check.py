"""Measure the off switch: turn it off the way the tray does, and see the network given back.

Prints ``name = value`` lines for checks/off-switch.toml:

  tray_running     1 when a scripts/tray.py process is running, else 0
  status_age_s     seconds since the watcher last wrote C:\\ProgramData\\pathswitch\\status.json
  switch_writable  1 when the switch could be written from this account (a real write, as
                   the tray does it, not ``os.access``, which ignores ACLs on Windows)
  off_obeyed_s     seconds from writing ``{"enabled": false}`` until the watcher reported
                   itself off in status.json
  routes_left_off  routes into the tunnel left in the routing table while switched off
  net_ms_off       Battle.net's login server reached by name while switched off, in ms
                   (25000 when it could not be reached): the network is usable
  back_on_s        seconds from switching back on until the watcher reported itself on
  test_age_h       hours since that test ran

``current`` prints tray_running and tray_behind_install_s: seconds by which the oldest
running tray started before C:\\Program Files\\pathswitch\\VERSION was written. A tray
that started before the install still runs the old build's code.

``logged`` prints tray_running and tray_log_behind_s: seconds by which
C:\\ProgramData\\netlog\\tray.log was last written before the newest running tray
started. The tray writes a line the moment it starts and one per notice it shows, so a
tray that logs is 0 behind; with no log at all, NO_LOG.

``alarms`` prints, from tray.log, problems_logged (times the watcher stopped answering),
false_alarms (notices for one over within BLIP_S) and missed_alarms (no notice for one
that lasted over LASTING_S); see ``alarms``. They count from when this PC last installed
pathswitch, which devkit's acceptance run hands over as DEVKIT_ACCEPTANCE_SINCE.

``wanted`` prints ``on = 1`` while the owner has pathswitch open, or on in Windows' Startup
apps and not quit since, else ``on = 0``: the owner_switch of the checks that need it running.

``autostart`` prints startup_listed, 1 when the tray has an entry in Startup apps, and
logon_triggers, how many triggers its scheduled task has: one would start the tray whatever
that list says.

``together`` prints startup_listed; own_starts, the triggers of the watcher's and the tray's
tasks and a tunnel service that starts with Windows, each of which would start a part of
pathswitch without the owner; and apart, how many of the watcher and the tunnel run while the
tray does not, or the reverse, once that has had TOGETHER_S to settle. From tray.log and the
watcher's log, since the last install: whole_runs, not_started, not_ended and games_cut (see
``followed``).

The test switches pathswitch off for a few seconds and back on. It never runs while a
game is running (turning off would pull its routes and drop it) or while the owner has
switched pathswitch off or closed it (``switch`` prints ``on = 0`` then, the check's
owner_switch):
those runs report the last test, kept in %LOCALAPPDATA%\\pathswitch\\offswitch-test.json,
with its age. Before any test has run, they print failing values.

    python checks/tray_check.py report
    python checks/tray_check.py running
    python checks/tray_check.py switch
    python checks/tray_check.py current
    python checks/tray_check.py logged
    python checks/tray_check.py alarms
    python checks/tray_check.py wanted
    python checks/tray_check.py autostart
    python checks/tray_check.py together
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pathswitch import lifetime, startupapp
from pathswitch.control import quit_asked

STATE = Path(r"C:\ProgramData\pathswitch")
CONTROL = STATE / "control.json"
STATUS = STATE / "status.json"
NO_WINDOW = 0x08000000
LOGIN = ("us.actual.battle.net", 1119)
FAILED_MS = 25000
WAIT_S = 20.0
STAMP = Path(r"C:\Program Files\pathswitch\VERSION")
NO_TRAY = 999999.0
TRAY_LOG = Path(r"C:\ProgramData\netlog\tray.log")
WATCHER_LOG = TRAY_LOG.with_name("pathswitch.log")
NO_LOG = 999999.0
TRAY_TASK = "pathswitch-tray"
BLIP_S = 20.0  # a problem over this soon was not worth a notice
LASTING_S = 30.0  # one that lasted this long was
ANSWERS_S = 30.0  # the watcher rewrites its status every 5 s, and deletes it as it ends
TOGETHER_S = 45.0
STAMP_LEN = len("2026-12-22 10:58:39.520")
UNTESTED = {
    "switch_writable": 0,
    "off_obeyed_s": 999999.0,
    "routes_left_off": 999999,
    "net_ms_off": FAILED_MS,
    "back_on_s": 999999.0,
}


def tray_running(process_lines: str) -> int:
    """From ``wmic``/CIM command lines, one per line: is the tray script among them?"""
    return int(
        any("tray.py" in line and "pathswitch" in line for line in process_lines.splitlines())
    )


def tray_behind_install_s(started_lines: str, installed: float) -> float:
    """From ``<start epoch>\\t<command line>`` lines: seconds by which the oldest running
    tray started before ``installed`` (the install stamp's mtime), 0 when none did;
    NO_TRAY when no tray runs. Python never reloads a module, so a tray that started
    before the install still runs the code it found then."""
    starts = []
    for line in started_lines.splitlines():
        epoch, _, cmd = line.partition("\t")
        if tray_running(cmd):
            try:
                starts.append(float(epoch))
            except ValueError:
                continue
    if not starts:
        return NO_TRAY
    return round(max(0.0, installed - min(starts)), 1)


def tray_log_behind_s(started_lines: str, logged: float | None) -> float:
    """From ``<start epoch>\\t<command line>`` lines: seconds by which the log was last
    written (``logged``, its mtime) before the newest running tray started; 0 when it was
    written since. NO_TRAY when no tray runs, NO_LOG when there is no log."""
    starts = []
    for line in started_lines.splitlines():
        epoch, _, cmd = line.partition("\t")
        if tray_running(cmd):
            try:
                starts.append(float(epoch))
            except ValueError:
                continue
    if not starts:
        return NO_TRAY
    if logged is None:
        return NO_LOG
    return round(max(0.0, max(starts) - logged), 1)


def installed_since(raw: str) -> dt.datetime | None:
    """DEVKIT_ACCEPTANCE_SINCE as the naive local time tray.log stamps; None when it is
    unset or unreadable, which counts the whole log."""
    try:
        when = dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    return when.astimezone().replace(tzinfo=None) if when.tzinfo else when


def stamped(log: str) -> list[tuple[dt.datetime, str]]:
    """(when, what) for each stamped line of the tray's or the watcher's log."""
    out = []
    for line in log.splitlines():
        try:
            stamp = dt.datetime.fromisoformat(line[:STAMP_LEN])
        except ValueError:
            continue
        out.append((stamp, line[STAMP_LEN:].strip()))
    return out


def games_cut(watcher: list[tuple[dt.datetime, str]]) -> int:
    """Times the watcher ended for want of a tray with a game still routed: it says why it
    ends, then takes the game's routes away, then stops."""
    cut = 0
    orphaned = False
    for _, text in watcher:
        if text.startswith("ENDING"):
            orphaned = "the tray is not open" in text
        elif text == "stop" or text.startswith("start ("):
            orphaned = False
        elif text.startswith("GAME OFF") and orphaned:
            cut += 1
    return cut


def followed(
    tray_log: str, watcher_log: str, now: dt.datetime, since: dt.datetime | None = None
) -> dict[str, int]:
    """Whether the watcher did what the owner did with the tray, from both logs.

    ``whole_runs`` counts an opening the watcher ran for, then a Quit it ended after;
    ``not_started`` and ``not_ended`` count the openings and Quits it did not follow within
    TOGETHER_S. One that the owner undid, or that happened, less than that ago proves nothing."""
    watcher = [line for line in stamped(watcher_log) if since is None or line[0] >= since]
    begun = [at for at, text in watcher if text.startswith("start (")]
    ended = [at for at, text in watcher if text == "stop"]
    acts = [
        (at, text.startswith("TRAY START"))
        for at, text in stamped(tray_log)
        if text.startswith(("TRAY START", "QUIT")) and (since is None or at >= since)
    ]
    count = {"whole_runs": 0, "not_started": 0, "not_ended": 0, "games_cut": games_cut(watcher)}
    settle = dt.timedelta(seconds=TOGETHER_S)
    ran = False  # the watcher ran for the last opening
    for i, (at, opened) in enumerate(acts):
        until = at + settle
        undone = until > (acts[i + 1][0] if i + 1 < len(acts) else now)
        running = max([t for t in begun if t <= at], default=dt.datetime.min) > max(
            [t for t in ended if t <= at], default=dt.datetime.min
        )
        came = running or any(at <= t <= until for t in begun)
        if opened:
            ran = came
            count["not_started"] += not came and not undone
        elif came:
            gone = any(at <= t <= until for t in ended)
            count["whole_runs"] += ran and gone
            count["not_ended"] += not gone and not undone
            ran = False
    return count


def alarm_lines(log: str, since: dt.datetime | None = None) -> list[tuple[dt.datetime, str]]:
    """tray.log's stamped lines, from the first start of a tray that waits before it
    notifies and, given ``since``, from then: an alarm the installed fix ended must not
    keep the check red. All of them when no such tray ever started."""
    out = stamped(log)
    for i, (_, text) in enumerate(out):
        if text.startswith("TRAY START") and "notices after" in text:
            return [line for line in out[i:] if since is None or line[0] >= since]
    return out


def alarms(log: str, now: dt.datetime, since: dt.datetime | None = None) -> dict[str, int]:
    """What the owner was told of each time the watcher stopped answering. A problem runs
    from its first line (UNANSWERED, or the notice in a log without those) to RECOVERED, or
    to ``now`` for one still going; one cut short by the tray restarting has no known
    length and is only counted."""
    count = {"problems_logged": 0, "false_alarms": 0, "missed_alarms": 0}
    began: dt.datetime | None = None
    told = False
    for stamp, text in alarm_lines(log, since):
        notice = text.startswith("NOTICE pathswitch is not responding")
        if notice or text.startswith("UNANSWERED"):
            if began is None:
                began, told = stamp, False
                count["problems_logged"] += 1
            told = told or notice
        elif text.startswith("TRAY START"):
            began = None
        elif text.startswith("RECOVERED") and began is not None:
            lasted = (stamp - began).total_seconds()
            count["false_alarms"] += told and lasted <= BLIP_S
            count["missed_alarms"] += not told and lasted > LASTING_S
            began = None
    if began is not None and not told and (now - began).total_seconds() > LASTING_S:
        count["missed_alarms"] += 1
    return count


def status_age(status: dict, now: dt.datetime) -> float:
    return max(0.0, (now - dt.datetime.fromisoformat(status["time"])).total_seconds())


def switch_on(text: str | None) -> int:
    """The owner's switch from control.json's text: on when absent or unreadable, as the
    watcher reads it (pathswitch.control)."""
    if text is None:
        return 1
    try:
        data = json.loads(text)
    except ValueError:
        return 1
    return int(not (isinstance(data, dict) and data.get("enabled") is False))


def tunnel_routes(route_print: str, tunnel_ip: str) -> int:
    """Routes in ``route print -4`` sent through the tunnel's interface, other than the
    tunnel's own subnet, multicast and broadcast, which exist whenever it is up."""
    own = ipaddress.ip_network(f"{tunnel_ip}/24", strict=False)
    count = 0
    for line in route_print.splitlines():
        f = line.split()
        if len(f) != 5 or f[3] != tunnel_ip:
            continue
        try:
            dest = ipaddress.ip_address(f[0])
        except ValueError:
            continue
        if dest in own or dest.is_multicast or str(dest) == "255.255.255.255":
            continue
        count += 1
    return count


def wait_for(cond: Callable[[], bool], timeout_s: float, step_s: float = 0.5) -> float:
    """Seconds until ``cond`` held, polling; ``timeout_s`` times 1000 when it never did."""
    start = time.monotonic()
    while True:
        if cond():
            return round(time.monotonic() - start, 1)
        if time.monotonic() - start >= timeout_s:
            return timeout_s * 1000
        time.sleep(step_s)


def connect_ms(host: str, port: int, timeout_s: float = 25.0) -> int:
    start = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return round((time.monotonic() - start) * 1000)
    except OSError:
        return FAILED_MS


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _status() -> dict:
    try:
        data = json.loads(_read(STATUS) or "")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_switch(enabled: bool) -> bool:
    """In place, as the tray writes it (scripts/tray.py write_switch)."""
    try:
        CONTROL.write_text(json.dumps({"enabled": enabled}), encoding="utf-8")
    except OSError:
        return False
    return True


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # argv are this module's own literals, never input
        argv, capture_output=True, text=True, check=False, creationflags=NO_WINDOW
    )


def _output(*argv: str) -> str:
    return _run(list(argv)).stdout


def triggers(task_xml: str) -> int:
    """How many triggers a task has, from ``schtasks /Query /XML``."""
    return len(re.findall(r"<\w+Trigger\b", task_xml))


def wanted() -> bool:
    """Whether the owner has pathswitch open, or on at sign-in and not quit since."""
    if tray_running(command_lines()):
        return True
    return not startupapp.is_off(_run) and not quit_asked(CONTROL)


def apart(tray: bool, status: dict, tunnel: bool, now: dt.datetime) -> int:
    """How many of the watcher and the tunnel are not doing what the tray does. Holding a
    routed game after the tray crashed is what they are for (pathswitch/lifetime.py)."""
    try:
        watcher = status_age(status, now) <= ANSWERS_S
    except (KeyError, ValueError, TypeError):
        watcher = False
    if watcher and tunnel and not tray and status.get("game"):
        return 0
    return (watcher != tray) + (tunnel != tray)


def tunnel_running(service: str) -> bool:
    """From ``sc query``."""
    return "RUNNING" in service


def together(timeout_s: float = TOGETHER_S) -> dict[str, int]:
    """The measures of checks/whole-process.toml."""
    service = lifetime.service_name("pathswitch")

    def count() -> int:
        return apart(
            bool(tray_running(command_lines())),
            _status(),
            tunnel_running(_output("sc", "query", service)),
            dt.datetime.now(),
        )

    wait_for(lambda: count() == 0, timeout_s, step_s=3.0)
    tasks = [_run(["schtasks", "/Query", "/TN", t, "/XML"]) for t in (lifetime.TASK, TRAY_TASK)]
    # A task this account may not even read is the old one, which started by itself.
    starts = sum(triggers(t.stdout) if t.returncode == 0 else 1 for t in tasks)
    starts += "AUTO_START" in _output("sc", "qc", service)
    since = installed_since(os.environ.get("DEVKIT_ACCEPTANCE_SINCE", ""))
    logs = _read(TRAY_LOG) or "", _read(WATCHER_LOG) or ""
    return {
        "startup_listed": int(startupapp.is_listed(_run)),
        "own_starts": starts,
        "apart": count(),
        **followed(*logs, dt.datetime.now(), since),
    }


def toggle_test(tunnel_ip: str) -> dict[str, float]:
    """Switch off, measure, switch back on. Always leaves the switch on."""
    if not _write_switch(False):
        return dict(UNTESTED)
    try:
        off_s = wait_for(lambda: _status().get("enabled") is False, WAIT_S)
        routes = tunnel_routes(_output("route", "print", "-4"), tunnel_ip)
        net_ms = connect_ms(*LOGIN)
    finally:
        wrote_on = _write_switch(True)
    on_s = wait_for(lambda: _status().get("enabled") is True, WAIT_S) if wrote_on else 999999.0
    return {
        "switch_writable": int(wrote_on),
        "off_obeyed_s": off_s,
        "routes_left_off": routes,
        "net_ms_off": net_ms,
        "back_on_s": on_s,
    }


def last_test_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "pathswitch" / "offswitch-test.json"


def load_last(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        dt.datetime.fromisoformat(data["time"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return data if all(k in data for k in UNTESTED) else None


def report_values(last: dict | None, now: dt.datetime) -> dict[str, float]:
    """The test's measures and its age from the kept result; failing values without one."""
    if last is None:
        return {**UNTESTED, "test_age_h": 999999.0}
    age = (now - dt.datetime.fromisoformat(last["time"])).total_seconds() / 3600
    return {**{k: last[k] for k in UNTESTED}, "test_age_h": round(max(0.0, age), 1)}


def command_lines() -> str:
    return _output(
        "powershell",
        "-NoProfile",
        "-Command",
        "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
        "ForEach-Object { $_.CommandLine }",
    )


def started_lines() -> str:
    return _output(
        "powershell",
        "-NoProfile",
        "-Command",
        "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | ForEach-Object { "
        "('{0}' + [char]9 + '{1}') -f "
        "([DateTimeOffset]$_.CreationDate).ToUnixTimeSeconds(), $_.CommandLine }",
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("report")
    sub.add_parser("running")
    sub.add_parser("switch")
    sub.add_parser("current")
    sub.add_parser("logged")
    sub.add_parser("alarms")
    sub.add_parser("wanted")
    sub.add_parser("autostart")
    sub.add_parser("together")
    args = ap.parse_args(argv)
    if args.cmd == "wanted":
        print(f"on = {int(wanted())}")
        return 0
    if args.cmd == "autostart":
        print(f"startup_listed = {int(startupapp.is_listed(_run))}")
        task = _output("schtasks", "/Query", "/TN", TRAY_TASK, "/XML")
        print(f"logon_triggers = {triggers(task)}")
        return 0
    if args.cmd == "together":
        for name, count in together().items():
            print(f"{name} = {count}")
        return 0
    if args.cmd == "alarms":
        since = installed_since(os.environ.get("DEVKIT_ACCEPTANCE_SINCE", ""))
        for name, count in alarms(_read(TRAY_LOG) or "", dt.datetime.now(), since).items():
            print(f"{name} = {count}")
        return 0
    if args.cmd == "logged":
        lines = started_lines()
        logged = TRAY_LOG.stat().st_mtime if TRAY_LOG.exists() else None
        print(f"tray_running = {tray_running(lines)}")
        print(f"tray_log_behind_s = {tray_log_behind_s(lines, logged)}")
        return 0
    if args.cmd == "switch":
        print(f"on = {int(bool(switch_on(_read(CONTROL))) and wanted())}")
        return 0
    if args.cmd == "current":
        lines = started_lines()
        installed = STAMP.stat().st_mtime if STAMP.exists() else time.time()
        print(f"tray_running = {tray_running(lines)}")
        print(f"tray_behind_install_s = {tray_behind_install_s(lines, installed)}")
        return 0
    print(f"tray_running = {tray_running(command_lines())}")
    if args.cmd == "running":
        return 0
    status = _status()
    try:
        age = status_age(status, dt.datetime.now())
    except (KeyError, ValueError, TypeError):
        age = 999999.0
    print(f"status_age_s = {age:.1f}")
    kept = last_test_path()
    if switch_on(_read(CONTROL)) and wanted() and not status.get("game") and age <= 30:
        try:
            config = json.loads(_read(STATE / "config.json") or "{}")
        except ValueError:
            config = {}
        result: dict[str, object] = {
            **toggle_test(str(config.get("tunnel_ip", "10.66.0.2"))),
            "time": dt.datetime.now().isoformat(timespec="seconds"),
        }
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps(result), encoding="utf-8")
    for name, value in report_values(load_last(kept), dt.datetime.now()).items():
        print(f"{name} = {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
