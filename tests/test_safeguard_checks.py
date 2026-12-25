import datetime as dt
import json
from pathlib import Path

import pytest
from scriptload import load_script

usage_check = load_script("usage_check", "checks/usage_check.py")
tray_check = load_script("tray_check", "checks/tray_check.py")

NOW = dt.datetime(2026, 12, 13, 22, 0, 0)
MB = 1024 * 1024


@pytest.fixture(autouse=True)
def nothing_installed(tmp_path, monkeypatch):
    """Point tray_check at an empty machine. 2026-12-24: a test read this PC's real
    control.json and went red because the owner had quit the tray."""
    machine = tmp_path / "machine"
    for name, value in vars(tray_check).copy().items():
        if isinstance(value, Path):
            monkeypatch.setattr(tray_check, name, machine / name)
    return machine


def test_no_test_here_reads_the_installed_pathswitch(nothing_installed):
    for name in ("STATE", "CONTROL", "STATUS", "STAMP", "TRAY_LOG"):
        assert getattr(tray_check, name) == nothing_installed / name


def test_usage_measure_reads_ledger():
    ledger = {"updated": "2026-12-13T21:59:30", "month_bytes": 50 * MB, "over_cap_bytes": 2 * MB}
    ledger.update(game_bytes=40 * MB, other_bytes=10 * MB)
    m = usage_check.measure(ledger, NOW)
    assert m == {
        "over_cap_mb": 2.0,
        "ledger_age_s": 30.0,
        "backup_mb_month": 50.0,
        "game_mb_month": 40.0,
        "other_mb_month": 10.0,
        "split_recorded": 1.0,
    }


def test_usage_measure_defaults_missing_counters_to_zero():
    m = usage_check.measure({"updated": "2026-12-13T22:00:00"}, NOW)
    assert m["over_cap_mb"] == 0.0
    assert m["backup_mb_month"] == 0.0


def test_usage_ledger_from_a_watcher_without_the_split_says_so():
    # 2026-12-19: the installed watcher predated #39; its ledger had no split, and the
    # check read that as 0 MB of other traffic.
    old = {"updated": "2026-12-13T22:00:00", "month_bytes": 900 * MB}
    assert usage_check.measure(old, NOW)["split_recorded"] == 0.0
    new = dict(old, game_bytes=0, other_bytes=0)
    assert usage_check.measure(new, NOW)["split_recorded"] == 1.0


def test_usage_missing_ledger_records_no_split():
    assert usage_check.MISSING["split_recorded"] == 0.0


def test_usage_read_missing_or_garbled_ledger_fails(tmp_path):
    assert usage_check.read(tmp_path / "nope.json", NOW) == usage_check.MISSING
    bad = tmp_path / "usage.json"
    bad.write_text("{not json", encoding="utf-8")
    assert usage_check.read(bad, NOW)["ledger_age_s"] > 600
    bad.write_text(json.dumps({"month_bytes": 1}), encoding="utf-8")
    assert usage_check.read(bad, NOW) == usage_check.MISSING


def test_usage_main_prints_measures(tmp_path, capsys):
    p = tmp_path / "usage.json"
    p.write_text(json.dumps({"updated": dt.datetime.now().isoformat()}), encoding="utf-8")
    assert usage_check.main(["report", str(p)]) == 0
    names = [line.split(" = ")[0] for line in capsys.readouterr().out.splitlines()]
    assert names == [
        "over_cap_mb",
        "ledger_age_s",
        "backup_mb_month",
        "game_mb_month",
        "other_mb_month",
        "split_recorded",
    ]


def test_tray_running_matches_only_the_tray_script():
    lines = (
        r'"C:\py\pythonw.exe" "C:\Program Files\pathswitch\scripts\tray.py"'
        "\n"
        r'"C:\py\python.exe" "C:\Program Files\pathswitch\scripts\watcher.py"'
    )
    assert tray_check.tray_running(lines) == 1
    assert tray_check.tray_running(r'"C:\py\python.exe" C:\other\tray.py') == 0
    assert tray_check.tray_running("") == 0


TRAY = r'"C:\py\pythonw.exe" "C:\Program Files\pathswitch\scripts\tray.py"'
WATCHER = r'"C:\py\python.exe" "C:\Program Files\pathswitch\scripts\watcher.py"'


def test_tray_behind_install_measures_a_tray_older_than_the_install():
    """2026-12-19: the tray started 2026-12-18 12:30, the install stamped 02:25 the next
    day, so the owner's tray ran pre-#39 code with no data notice."""
    lines = f"1797615025\t{TRAY}\n1797665000\t{WATCHER}"
    assert tray_check.tray_behind_install_s(lines, 1797665128.0) == 50103.0


def test_tray_behind_install_is_zero_for_a_tray_started_after_it():
    assert tray_check.tray_behind_install_s(f"1797665130\t{TRAY}", 1797665128.0) == 0.0


def test_tray_behind_install_judges_the_oldest_of_two_trays():
    lines = f"1797665130\t{TRAY}\n1797600000\t{TRAY}"
    assert tray_check.tray_behind_install_s(lines, 1797665128.0) == 65128.0


def test_tray_behind_install_without_a_tray_or_with_a_bad_line():
    assert tray_check.tray_behind_install_s(f"1797665000\t{WATCHER}", 1.0) == tray_check.NO_TRAY
    assert tray_check.tray_behind_install_s(f"not-a-time\t{TRAY}", 1.0) == tray_check.NO_TRAY
    assert tray_check.tray_behind_install_s("", 1.0) == tray_check.NO_TRAY


def test_tray_log_behind_is_no_log_for_a_tray_that_keeps_none():
    """2026-12-19: the running tray showed a restart notice and left no line anywhere."""
    assert tray_check.tray_log_behind_s(f"1797665000\t{TRAY}", None) == tray_check.NO_LOG


def test_tray_log_behind_is_zero_once_the_running_tray_has_written():
    assert tray_check.tray_log_behind_s(f"1797665000\t{TRAY}", 1797665001.0) == 0.0


def test_tray_log_behind_judges_the_newest_tray_against_an_older_log():
    """A log left by an earlier tray does not stand for one started since."""
    lines = f"1797600000\t{TRAY}\n1797665000\t{TRAY}"
    assert tray_check.tray_log_behind_s(lines, 1797600001.0) == 64999.0


def test_tray_log_behind_without_a_tray_or_with_a_bad_line():
    assert tray_check.tray_log_behind_s(f"1797665000\t{WATCHER}", 1.0) == tray_check.NO_TRAY
    assert tray_check.tray_log_behind_s(f"not-a-time\t{TRAY}", 1.0) == tray_check.NO_TRAY
    assert tray_check.tray_log_behind_s("", None) == tray_check.NO_TRAY


def test_logged_prints_both_measures(monkeypatch, tmp_path, capsys):
    log = tmp_path / "tray.log"
    log.write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(tray_check, "TRAY_LOG", log)
    started = log.stat().st_mtime - 1
    monkeypatch.setattr(tray_check, "started_lines", lambda: f"{started}\t{TRAY}")
    assert tray_check.main(["logged"]) == 0
    out = capsys.readouterr().out
    assert "tray_running = 1" in out
    assert "tray_log_behind_s = 0.0" in out


OLD_ALARMS = """\
2026-12-20 09:23:55.058 TRAY START pid 19008: tray.py
2026-12-20 14:11:08.592 NOTICE pathswitch is not responding: Right-click [9399 s ago]
2026-12-20 14:11:12.493 RECOVERED: pathswitch on
2026-12-22 09:52:55.377 TRAY START pid 11080: tray.py
2026-12-22 09:52:59.473 RECOVERED: pathswitch on
2026-12-22 10:58:39.520 NOTICE pathswitch is not responding: Right-click [30 s ago]
2026-12-22 10:58:47.651 RECOVERED: pathswitch on
"""
WAITING_START = "2026-12-22 12:00:00.000 TRAY START pid 1, notices after 16 s: tray.py\n"
LATER = dt.datetime(2026, 12, 22, 13, 0, 0)


def counts(log, now=LATER):
    return tuple(tray_check.alarms(log, now).values())  # logged, false, missed


def test_alarms_counts_the_notices_that_prompted_the_request():
    """2026-12-22: told to turn off or restart for a problem over 8 s later."""
    assert counts(OLD_ALARMS) == (2, 2, 0)
    assert counts("") == (0, 0, 0)


def test_alarms_counts_only_from_the_first_tray_that_waits():
    assert counts(OLD_ALARMS + WAITING_START) == (0, 0, 0)
    blip = "2026-12-22 12:10:00.000 UNANSWERED: stale\n2026-12-22 12:10:08.000 RECOVERED: on\n"
    assert counts(OLD_ALARMS + WAITING_START + blip) == (1, 0, 0)


def test_alarms_wants_a_notice_for_a_problem_that_lasts():
    began = WAITING_START + "2026-12-22 12:10:00.000 UNANSWERED: stale\n"
    notice = "2026-12-22 12:10:16.000 NOTICE pathswitch is not responding: x\n"
    over = "2026-12-22 12:11:00.000 RECOVERED: on\n"
    assert counts(began + notice + over) == (1, 0, 0)
    assert counts(began + over) == (1, 0, 1)
    assert counts(began) == (1, 0, 1)  # still going, never told
    assert counts(began, dt.datetime(2026, 12, 22, 12, 10, 5)) == (1, 0, 0)


def test_alarms_ignores_other_lines_and_a_problem_cut_by_a_restart():
    log = WAITING_START + "garbled\n2026-12-22 12:09:00.000 NOTICE Game moved to Wi-Fi: x\n"
    assert counts(log) == (0, 0, 0)
    log += "2026-12-22 12:10:00.000 UNANSWERED: stale\n"
    log += "2026-12-22 12:50:00.000 TRAY START pid 2, notices after 16 s: tray.py\n"
    log += "2026-12-22 12:50:04.000 RECOVERED: on\n"
    assert counts(log) == (1, 0, 0)


MISSED = (
    WAITING_START
    + "2026-12-22 12:10:00.000 UNANSWERED: stale\n2026-12-22 12:11:00.000 RECOVERED: on\n"
)


def test_alarms_counts_from_the_last_install():
    """One missed notice kept the check red after the fix for it was installed."""
    assert counts(MISSED) == (1, 0, 1)
    installed = dt.datetime(2026, 12, 22, 12, 30)
    assert tuple(tray_check.alarms(MISSED, LATER, installed).values()) == (0, 0, 0)
    again = MISSED + "2026-12-22 12:40:00.000 UNANSWERED: stale\n"
    assert tuple(tray_check.alarms(again, LATER, installed).values()) == (1, 0, 1)


def test_alarms_with_no_waiting_tray_counts_the_whole_log_whatever_was_installed():
    installed = dt.datetime(2026, 12, 22, 12, 30)
    assert tuple(tray_check.alarms(OLD_ALARMS, LATER, installed).values()) == (2, 2, 0)


def test_installed_since_is_local_and_none_when_unreadable():
    assert tray_check.installed_since("2026-12-22T12:30:00") == dt.datetime(2026, 12, 22, 12, 30)
    aware = dt.datetime(2026, 12, 22, 12, 30, tzinfo=dt.UTC)
    local = aware.astimezone().replace(tzinfo=None)
    assert tray_check.installed_since(aware.isoformat()) == local
    assert tray_check.installed_since("") is None
    assert tray_check.installed_since("soon") is None


def test_alarms_command_counts_from_what_devkit_hands_it(monkeypatch, tmp_path, capsys):
    log = tmp_path / "tray.log"
    log.write_text(MISSED, encoding="utf-8")
    monkeypatch.setattr(tray_check, "TRAY_LOG", log)
    monkeypatch.setenv("DEVKIT_ACCEPTANCE_SINCE", "2026-12-22T12:30:00")
    assert tray_check.main(["alarms"]) == 0
    assert "missed_alarms = 0" in capsys.readouterr().out


def test_alarms_command_reads_the_tray_log(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("DEVKIT_ACCEPTANCE_SINCE", raising=False)
    log = tmp_path / "tray.log"
    log.write_text(OLD_ALARMS, encoding="utf-8")
    monkeypatch.setattr(tray_check, "TRAY_LOG", log)
    assert tray_check.main(["alarms"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["problems_logged = 2", "false_alarms = 2", "missed_alarms = 0"]


def test_status_age():
    assert tray_check.status_age({"time": "2026-12-13T21:59:50"}, NOW) == 10.0
    assert tray_check.status_age({"time": "2026-12-13T22:00:10"}, NOW) == 0.0


# ---- the off switch, really toggled ----

ROUTES = """\
Network Destination        Netmask          Gateway       Interface  Metric
          0.0.0.0          0.0.0.0      192.168.0.1    192.168.0.246     25
        10.66.0.0    255.255.255.0         On-link         10.66.0.2      5
        10.66.0.2  255.255.255.255         On-link         10.66.0.2    261
      10.66.0.255  255.255.255.255         On-link         10.66.0.2    261
        224.0.0.0        240.0.0.0         On-link         10.66.0.2    261
  255.255.255.255  255.255.255.255         On-link         10.66.0.2    261
     66.40.184.0    255.255.248.0         10.66.0.1        10.66.0.2      5
"""


def test_tunnel_routes_counts_only_game_routes_into_the_tunnel():
    assert tray_check.tunnel_routes(ROUTES, "10.66.0.2") == 1
    assert tray_check.tunnel_routes(ROUTES.splitlines()[0], "10.66.0.2") == 0


def test_switch_on_reads_the_owner_switch_like_the_watcher():
    assert tray_check.switch_on('{"enabled": false}') == 0
    assert tray_check.switch_on('{"enabled": true}') == 1
    assert tray_check.switch_on(None) == 1  # no file: never turned off
    assert tray_check.switch_on("{half") == 1


def test_wait_for_times_the_condition_or_reports_a_miss(monkeypatch):
    assert tray_check.wait_for(lambda: True, 5.0) == 0.0
    monkeypatch.setattr(tray_check.time, "sleep", lambda s: None)
    assert tray_check.wait_for(lambda: False, 0.01, step_s=0.0) == 10.0


class FakeWatcher:
    """Answers the switch in status.json the way the real watcher does, or not at all."""

    def __init__(self, tmp_path, monkeypatch, obeys=True):
        self.control = tmp_path / "control.json"
        self.control.write_text('{"enabled": true}', encoding="utf-8")
        monkeypatch.setattr(tray_check, "CONTROL", self.control)
        monkeypatch.setattr(tray_check, "_status", self.status)
        monkeypatch.setattr(tray_check, "connect_ms", lambda host, port: 120)
        monkeypatch.setattr(tray_check.time, "sleep", lambda s: None)
        monkeypatch.setattr(tray_check, "WAIT_S", 0.01)
        self.obeys = obeys
        self.routes = ""
        monkeypatch.setattr(tray_check, "_output", lambda *a: self.routes)

    def status(self):
        enabled = json.loads(self.control.read_text(encoding="utf-8"))["enabled"]
        return {"enabled": enabled if self.obeys else True}


def test_toggle_test_measures_the_watcher_obeying_and_leaves_it_on(tmp_path, monkeypatch):
    fake = FakeWatcher(tmp_path, monkeypatch)
    m = tray_check.toggle_test("10.66.0.2")
    assert m == {
        "switch_writable": 1,
        "off_obeyed_s": 0.0,
        "routes_left_off": 0,
        "net_ms_off": 120,
        "back_on_s": 0.0,
    }
    assert json.loads(fake.control.read_text(encoding="utf-8")) == {"enabled": True}


def test_toggle_test_shows_a_watcher_that_ignores_the_switch(tmp_path, monkeypatch):
    fake = FakeWatcher(tmp_path, monkeypatch, obeys=False)
    fake.routes = ROUTES
    m = tray_check.toggle_test("10.66.0.2")
    assert m["off_obeyed_s"] >= 10.0
    assert m["routes_left_off"] == 1
    assert json.loads(fake.control.read_text(encoding="utf-8")) == {"enabled": True}


def test_toggle_test_reports_an_unwritable_switch(tmp_path, monkeypatch):
    monkeypatch.setattr(tray_check, "CONTROL", tmp_path / "missing-dir" / "control.json")
    assert tray_check.toggle_test("10.66.0.2") == tray_check.UNTESTED


def test_report_values_from_the_kept_test_or_failing(tmp_path):
    assert tray_check.report_values(None, NOW)["test_age_h"] > 48
    kept = {**tray_check.UNTESTED, "switch_writable": 1, "time": "2026-12-13T20:00:00"}
    p = tmp_path / "t.json"
    p.write_text(json.dumps(kept), encoding="utf-8")
    values = tray_check.report_values(tray_check.load_last(p), NOW)
    assert values["test_age_h"] == 2.0
    assert values["switch_writable"] == 1
    p.write_text('{"time": "2026-12-13T20:00:00"}', encoding="utf-8")
    assert tray_check.load_last(p) is None
    assert tray_check.load_last(tmp_path / "none.json") is None


def test_last_test_path_is_per_user(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert tray_check.last_test_path() == tmp_path / "pathswitch" / "offswitch-test.json"


def run_main(tmp_path, monkeypatch, capsys, status, cmd="report"):
    fake = FakeWatcher(tmp_path, monkeypatch)
    monkeypatch.setattr(tray_check, "_status", lambda: {**fake.status(), **status})
    monkeypatch.setattr(tray_check, "STATE", tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(tray_check, "command_lines", lambda: "pythonw pathswitch\\tray.py")
    assert tray_check.main([cmd]) == 0
    out = capsys.readouterr().out
    return dict(line.split(" = ") for line in out.splitlines())


def test_main_toggles_when_idle_and_keeps_the_result(tmp_path, monkeypatch, capsys):
    fresh = {"time": dt.datetime.now().isoformat(timespec="seconds"), "game": False}
    out = run_main(tmp_path, monkeypatch, capsys, fresh)
    assert out["tray_running"] == "1"
    assert out["off_obeyed_s"] == "0.0"
    assert out["test_age_h"] == "0.0"
    assert (tmp_path / "pathswitch" / "offswitch-test.json").exists()


def test_main_never_toggles_during_a_game(tmp_path, monkeypatch, capsys):
    playing = {"time": dt.datetime.now().isoformat(timespec="seconds"), "game": True}
    monkeypatch.setattr(tray_check, "toggle_test", lambda ip: pytest.fail("toggled during a game"))
    out = run_main(tmp_path, monkeypatch, capsys, playing)
    assert float(out["test_age_h"]) > 48  # no test kept yet: failing values, not a pass


@pytest.mark.parametrize(
    ("off", "lines", "on"),
    [(True, "", 0), (True, TRAY, 1), (False, "", 1), (False, TRAY, 1)],
)
def test_wanted_is_off_only_for_a_closed_tray_the_owner_switched_off(
    monkeypatch, capsys, off, lines, on
):
    monkeypatch.setattr(tray_check.startupapp, "is_off", lambda _run: off)
    monkeypatch.setattr(tray_check, "command_lines", lambda: lines)
    assert tray_check.main(["wanted"]) == 0
    assert capsys.readouterr().out == f"on = {on}\n"


def test_autostart_prints_the_entry_and_the_tasks_triggers(monkeypatch, capsys):
    monkeypatch.setattr(tray_check.startupapp, "is_listed", lambda _run: True)
    monkeypatch.setattr(tray_check, "_output", lambda *_a: "<Triggers><LogonTrigger /></Triggers>")
    assert tray_check.main(["autostart"]) == 0
    assert capsys.readouterr().out == "startup_listed = 1\nlogon_triggers = 1\n"


def test_triggers_counts_triggers_and_not_their_container():
    assert tray_check.triggers("<Triggers />") == 0
    assert tray_check.triggers("<Triggers><LogonTrigger>x</LogonTrigger><TimeTrigger/>") == 2


def test_main_switch_and_running(tmp_path, monkeypatch, capsys):
    assert run_main(tmp_path, monkeypatch, capsys, {}, "switch") == {"on": "1"}
    assert run_main(tmp_path, monkeypatch, capsys, {}, "running") == {"tray_running": "1"}


FRESH = {"time": "2026-12-13T21:59:50"}


@pytest.mark.parametrize(
    ("tray", "status", "tunnel", "count"),
    [
        (True, FRESH, True, 0),
        (False, {}, False, 0),
        (False, FRESH, True, 2),  # 2026-12-24: the icon closed, all else running
        (True, {}, False, 2),
        (True, FRESH, False, 1),
        (False, {"time": "2026-12-13T21:50:00"}, False, 0),
        (False, {**FRESH, "game": True}, True, 0),  # holding a game after a tray crash
    ],
)
def test_apart_counts_what_does_not_follow_the_tray(tray, status, tunnel, count):
    assert tray_check.apart(tray, status, tunnel, NOW) == count


def test_tunnel_running_reads_sc_query():
    assert tray_check.tunnel_running("        STATE              : 4  RUNNING")
    assert not tray_check.tunnel_running("        STATE              : 1  STOPPED")


@pytest.mark.parametrize(
    ("running", "off", "quit_", "want"),
    [
        (True, True, False, True),
        (False, True, False, False),
        (False, False, False, True),
        (False, False, True, False),  # on at sign-in, but the owner quit it
    ],
)
def test_wanted_reads_what_the_owner_chose(monkeypatch, tmp_path, running, off, quit_, want):
    monkeypatch.setattr(tray_check, "command_lines", lambda: TRAY if running else "")
    monkeypatch.setattr(tray_check.startupapp, "is_off", lambda _run: off)
    control = tmp_path / "control.json"
    control.write_text(json.dumps({"enabled": True, "quit": quit_}), encoding="utf-8")
    monkeypatch.setattr(tray_check, "CONTROL", control)
    assert tray_check.wanted() is want


def test_together_counts_what_starts_by_itself(monkeypatch):
    import subprocess

    def run(argv):
        denied = argv[:2] == ["schtasks", "/Query"] and argv[3] == "pathswitch"
        out = "START_TYPE : 2   AUTO_START" if argv[:2] == ["sc", "qc"] else ""
        return subprocess.CompletedProcess(argv, int(denied), out, "")

    monkeypatch.setattr(tray_check, "_run", run)
    monkeypatch.setattr(tray_check, "_status", dict)
    monkeypatch.setattr(tray_check, "command_lines", str)
    monkeypatch.setattr(tray_check.startupapp, "is_listed", lambda _run: True)
    unseen = {"whole_runs": 0, "not_started": 0, "not_ended": 0, "games_cut": 0}
    assert tray_check.together(0.0) == {
        "startup_listed": 1,
        "own_starts": 2,
        "apart": 0,
        **unseen,
    }


OPENED = "2026-12-24 12:00:00.000 TRAY START pid 1, notices after 23 s awake: tray.py\n"
QUIT = "2026-12-24 12:10:00.000 QUIT by the owner\n"
RAN = "2026-12-24 12:00:03.000 start (dry=False, relay=192.0.2.1, games=Game.exe)\n"
ENDED = "2026-12-24 12:10:01.000 ENDING: the owner quit pathswitch\n2026-12-24 12:10:01.001 stop\n"


def followed(tray, watcher, now="2026-12-24T13:00:00", since=None):
    """(whole_runs, not_started, not_ended, games_cut)"""
    when = dt.datetime.fromisoformat
    said = tray_check.followed(tray, watcher, when(now), when(since) if since else None)
    return tuple(said.values())


@pytest.mark.parametrize(
    ("tray", "watcher", "want"),
    [
        ("", "", (0, 0, 0, 0)),  # 2026-12-24: all closed, which used to pass by itself
        (OPENED + QUIT, RAN + ENDED, (1, 0, 0, 0)),
        (OPENED, RAN, (0, 0, 0, 0)),  # open still: no Quit seen yet
        (OPENED, "", (0, 1, 0, 0)),
        (OPENED + QUIT, RAN, (0, 0, 1, 0)),  # the icon closed, the watcher runs on
        (OPENED + QUIT, "", (0, 1, 0, 0)),  # it never ran, so nothing was left to end
    ],
)
def test_followed_counts_openings_and_quits(tray, watcher, want):
    assert followed(tray, watcher) == want


def test_followed_does_not_judge_what_was_undone_or_is_only_just_done():
    assert followed(OPENED, "", now="2026-12-24T12:00:20") == (0, 0, 0, 0)
    assert followed(OPENED + QUIT, RAN, now="2026-12-24T12:10:20") == (0, 0, 0, 0)
    reopened = QUIT.replace("12:10:00", "12:00:06")
    assert followed(OPENED + reopened, "") == (0, 0, 0, 0)


def test_followed_takes_a_watcher_already_running_as_started():
    """A tray replaced within the watcher's grace: the same watcher goes on."""
    again = OPENED.replace("12:00:00", "12:05:00")
    assert followed(OPENED + again + QUIT, RAN + ENDED) == (1, 0, 0, 0)


def test_followed_counts_from_the_last_install():
    assert followed(OPENED, "", since="2026-12-24T12:30:00") == (0, 0, 0, 0)


def test_followed_counts_a_game_cut_by_a_tray_crash_not_by_a_quit():
    off = "2026-12-24 12:10:01.000 GAME OFF: removing game routes\n"
    crash = "2026-12-24 12:10:00.500 ENDING: the tray is not open\n"
    stop = "2026-12-24 12:10:02.000 stop\n"
    assert followed("", RAN + crash + off + stop) == (0, 0, 0, 1)
    assert followed("", RAN + crash.replace("the tray is not open", "the owner quit") + off) == (
        0,
        0,
        0,
        0,
    )
    held = off + "2026-12-24 12:10:03.000 ENDING: the tray is not open\n" + stop
    assert followed("", RAN + held) == (0, 0, 0, 0)  # the game exited first
