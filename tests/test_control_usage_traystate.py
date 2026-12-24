import datetime as dt

import pytest

from pathswitch import traystate, usage
from pathswitch.config import parse_config
from pathswitch.control import control_text, parse_control, quit_asked, read_enabled

MB = usage.MB

# ---- off switch ----


def test_control_round_trip():
    assert parse_control(control_text(False)) is False
    assert parse_control(control_text(True)) is True


@pytest.mark.parametrize("text", ["", "{", "[]", '{"enabled": "no"}', '{"enabled": 0}', "{}"])
def test_parse_control_rejects_anything_but_a_bool(text):
    assert parse_control(text) is None


def test_read_enabled_missing_file_is_on(tmp_path):
    assert read_enabled(tmp_path / "control.json", last=False) is True


def test_read_enabled_half_written_file_keeps_last_state(tmp_path):
    p = tmp_path / "control.json"
    p.write_text('{"enab', encoding="utf-8")
    assert read_enabled(p, last=False) is False
    assert read_enabled(p, last=True) is True


def test_read_enabled_reads_the_owner_choice(tmp_path):
    p = tmp_path / "control.json"
    p.write_text(control_text(False), encoding="utf-8")
    assert read_enabled(p, last=True) is False


# ---- usage ledger ----

SUBINTERFACES = """
       MTU  MediaSenseState      Bytes In     Bytes Out  Interface
----------  ---------------  ------------  ------------  -------------
4294967295                1             0        132274  Loopback Pseudo-Interface 1
      1500                1       2121438       2378554  Wi-Fi
      1500                1     156296374      55100210  Ethernet
      1500                5             0             0  Bluetooth Network Connection 2
"""

CAPS = usage.Caps(daily_bytes=100 * MB, monthly_bytes=1000 * MB)


def test_parse_subinterfaces_sums_in_and_out():
    t = usage.parse_subinterfaces(SUBINTERFACES)
    assert t["Wi-Fi"] == 2121438 + 2378554
    assert t["Ethernet"] == 156296374 + 55100210
    assert t["Bluetooth Network Connection 2"] == 0
    assert usage.parse_subinterfaces("") == {}


SUBINTERFACES_V6 = """
       MTU  MediaSenseState      Bytes In     Bytes Out  Interface
----------  ---------------  ------------  ------------  -------------
      1440                1     455983696      52170470  Wi-Fi
      1440                1     809209316      66709945  Ethernet
"""


def test_parse_subinterfaces_adds_ipv6_to_ipv4():
    """Regression 2026-12-13: Windows sent IPv6 over the hotspot (its route won on metric)
    and ~500 MB went uncounted, because only the IPv4 table was read."""
    t = usage.parse_subinterfaces(SUBINTERFACES + SUBINTERFACES_V6)
    assert t["Wi-Fi"] == 2121438 + 2378554 + 455983696 + 52170470
    assert t["Ethernet"] == 156296374 + 55100210 + 809209316 + 66709945


def test_update_counts_only_backups_between_two_readings():
    first = usage.update(
        usage.Ledger(), "2026-12-13", {"Wi-Fi": 100, "Ethernet": 5}, {"Wi-Fi"}, CAPS
    )
    assert first.day_bytes == 0  # first sight of a counter adds nothing
    second = usage.update(first, "2026-12-13", {"Wi-Fi": 400, "Ethernet": 9999}, {"Wi-Fi"}, CAPS)
    assert (second.day_bytes, second.month_bytes) == (300, 300)


def test_update_ignores_a_counter_that_went_backwards():
    led = usage.Ledger(day="2026-12-13", month="2026-12", counters={"Wi-Fi": 500})
    after = usage.update(led, "2026-12-13", {"Wi-Fi": 20}, {"Wi-Fi"}, CAPS)
    assert after.day_bytes == 0
    assert after.counters == {"Wi-Fi": 20}


def test_update_rolls_day_and_month():
    led = usage.Ledger(
        day="2026-12-31",
        day_bytes=50,
        month="2026-12",
        month_bytes=900,
        over_cap_bytes=7,
        counters={"Wi-Fi": 0},
    )
    new_day = usage.update(led, "2027-01-01", {"Wi-Fi": 10}, {"Wi-Fi"}, CAPS)
    assert (new_day.day_bytes, new_day.month_bytes, new_day.over_cap_bytes) == (10, 10, 0)
    same_month = usage.update(
        usage.Ledger(
            day="2026-12-12", day_bytes=50, month="2026-12", month_bytes=900, counters={"Wi-Fi": 0}
        ),
        "2026-12-13",
        {"Wi-Fi": 10},
        {"Wi-Fi"},
        CAPS,
    )
    assert (same_month.day_bytes, same_month.month_bytes) == (10, 910)


def test_bytes_after_a_cap_are_recorded_as_over_cap():
    led = usage.Ledger(
        day="2026-12-13",
        day_bytes=100 * MB,
        month="2026-12",
        month_bytes=100 * MB,
        counters={"Wi-Fi": 0},
    )
    after = usage.update(led, "2026-12-13", {"Wi-Fi": 3 * MB}, {"Wi-Fi"}, CAPS)
    assert after.over_cap_bytes == 3 * MB


def test_exhausted_names_the_cap():
    assert usage.exhausted(usage.Ledger(day_bytes=99 * MB, month_bytes=99 * MB), CAPS) is None
    assert "daily" in usage.exhausted(usage.Ledger(day_bytes=100 * MB), CAPS)
    assert "monthly" in usage.exhausted(usage.Ledger(month_bytes=1000 * MB), CAPS)
    assert "daily" in usage.exhausted(
        usage.Ledger(), usage.Caps(0, 0)
    ) or "monthly" in usage.exhausted(usage.Ledger(), usage.Caps(0, 0))


def test_backup_bytes_split_into_game_and_other():
    """Video on the hotspot is what the owner forbade: it lands in other_bytes."""
    led = usage.Ledger(
        day="2026-12-18", month="2026-12", counters={"Wi-Fi": 0, "pathswitch": 0, "USB": 0}
    )
    sent = usage.Routing(carrying="Wi-Fi", tunnel="pathswitch", probing_s=5.0)
    totals = {"Wi-Fi": 3 * MB, "pathswitch": 1 * MB, "USB": 10_000}
    after = usage.update(led, "2026-12-18", totals, {"Wi-Fi", "USB"}, CAPS, sent)
    assert after.game_bytes == 2 * MB  # the tunnel's MB with WireGuard's overhead
    probes = 5 * usage.PROBE_BYTES_PER_S
    assert after.other_bytes == (1 * MB - probes) + (10_000 - probes)
    assert after.month_bytes == 3 * MB + 10_000


def test_game_tunnel_and_probes_alone_are_no_other_traffic():
    sent = usage.Routing("Wi-Fi", "pathswitch", probing_s=5.0)
    game, other = usage.attribute({"Wi-Fi": 3000 + 2 * 1000}, 1000, sent)
    assert (game, other) == (2000, 0)


def test_backup_traffic_with_no_routed_game_is_all_other():
    """Between games nothing of pathswitch's crosses a backup: Windows' own use counts."""
    assert usage.attribute({"Wi-Fi": 500}, 9999, usage.Routing(tunnel="pathswitch")) == (0, 500)


def test_split_restarts_with_the_month():
    led = usage.Ledger(
        day="2026-12-31", month="2026-12", game_bytes=5, other_bytes=7, counters={"Wi-Fi": 0}
    )
    after = usage.update(led, "2027-01-01", {"Wi-Fi": 0}, {"Wi-Fi"}, CAPS)
    assert (after.game_bytes, after.other_bytes) == (0, 0)
    same = usage.update(led, "2026-12-31", {"Wi-Fi": 0}, {"Wi-Fi"}, CAPS)
    assert (same.game_bytes, same.other_bytes) == (5, 7)


def test_ledger_json_round_trip_and_garbage():
    led = usage.Ledger("2026-12-13", 1, "2026-12", 2, 3, {"Wi-Fi": 4}, 5, 6)
    assert usage.Ledger.from_json(led.to_json()) == led
    assert usage.Ledger.from_json({"day": "2026-12-13"}).other_bytes == 0  # an older ledger
    assert usage.Ledger.from_json(None) == usage.Ledger()
    assert usage.Ledger.from_json({"day_bytes": "lots"}) == usage.Ledger()


# ---- config caps ----

GOOD = {"relay": "203.0.113.7", "peer_public_key": "K=", "games": {"Game.exe": ["198.51.100.0/24"]}}


def test_caps_default_and_custom():
    assert parse_config(dict(GOOD)).caps == usage.Caps(500 * MB, 3000 * MB)
    cfg = parse_config({**GOOD, "backup_daily_mb": 0, "backup_monthly_mb": 10})
    assert cfg.caps == usage.Caps(0, 10 * MB)


@pytest.mark.parametrize("value", [-1, 1.5, "500", True])
def test_caps_reject_bad_values(value):
    with pytest.raises(ValueError, match="backup_daily_mb"):
        parse_config({**GOOD, "backup_daily_mb": value})


# ---- tray view ----

NOW = dt.datetime(2026, 12, 13, 22, 0, 0)


def status(**kw):
    base = {
        "time": "2026-12-13T21:59:58",
        "enabled": True,
        "game": False,
        "active": None,
        "primary": "Ethernet",
        "budget": None,
        "backup_mb_today": 1.5,
        "cap_mb_today": 500,
    }
    return {**base, **kw}


def test_view_off_wins_over_everything():
    assert traystate.view(None, switch_on=False, now=NOW).kind == traystate.OFF


def test_view_stale_or_missing_status_is_a_problem():
    assert traystate.view(None, True, NOW).kind == traystate.PROBLEM
    assert traystate.view(status(time="2026-12-13T21:59:00"), True, NOW).kind == traystate.PROBLEM
    assert traystate.view(status(time="garbage"), True, NOW).kind == traystate.PROBLEM


def test_problem_reason_says_why_the_watcher_looks_unresponsive():
    """2026-12-19: a 'not responding' notice left nothing to say which cause it was."""
    unreadable = traystate.problem_reason(None, NOW, "PermissionError: [WinError 32] in use")
    assert unreadable == "status.json unreadable: PermissionError: [WinError 32] in use"
    assert traystate.problem_reason(None, NOW) == "status.json unreadable: no status"
    stale = traystate.problem_reason(status(time="2026-12-13T21:59:00"), NOW)
    assert stale == "status.json last written 2026-12-13T21:59:00, 60 s ago (limit 30 s)"
    garbled = traystate.problem_reason(status(time="garbage"), NOW)
    assert garbled == "status.json has no valid time: 'garbage'"
    assert "no valid time" in traystate.problem_reason({}, NOW)


def test_view_normal_backup_and_limit():
    ok = traystate.view(status(), True, NOW)
    assert ok.kind == traystate.OK
    assert "Ethernet" in ok.tip and "1.5/500 MB" in ok.tip
    on_backup = traystate.view(status(game=True, active="Wi-Fi"), True, NOW)
    assert on_backup.kind == traystate.BACKUP
    assert "Wi-Fi" in on_backup.tip
    limit = traystate.view(status(budget="daily backup data cap reached (500 MB)"), True, NOW)
    assert limit.kind == traystate.LIMIT


def test_tips_fit_the_tray():
    long = status(primary="x" * 200, budget="y" * 200)
    for s in (status(), long):
        assert len(traystate.view(s, True, NOW).tip) > 0


def titles(before, after):
    return [t for t, _ in traystate.notices(before, after)]


def test_view_carries_active_and_primary():
    v = traystate.view(status(game=True, active="Wi-Fi"), True, NOW)
    assert v == traystate.View(traystate.BACKUP, v.tip, "Wi-Fi", "Ethernet")


def test_notices_on_moves_caps_problems_and_primary_change():
    ok = traystate.view(status(game=True, active="Ethernet"), True, NOW)
    backup = traystate.view(status(game=True, active="Wi-Fi"), True, NOW)
    assert titles(ok, backup) == ["Game moved to Wi-Fi"]
    assert titles(backup, ok) == ["Game back on Ethernet"]
    assert titles(backup, backup) == []
    limit = traystate.view(status(budget="cap"), True, NOW)
    assert titles(ok, limit) == ["Backup data cap reached"]
    problem = traystate.view(None, True, NOW)
    assert titles(ok, problem) == ["pathswitch is not responding"]
    moved = traystate.view(status(primary="Wi-Fi"), True, NOW)
    assert titles(ok, moved) == ["All traffic now on Wi-Fi"]
    assert traystate.notices(None, ok) == []


def told_over(views, every_s=traystate.READ_S):
    """The notice titles the owner gets as the tray reads ``views`` one after another."""
    told, outage, out = None, None, []
    for i, v in enumerate(views):
        before = told
        told, outage = traystate.settle(before, v, outage, 1000.0 + i * every_s)
        out += titles(before, told)
    return out


OK_VIEW = traystate.view(status(), True, NOW)
PROBLEM_VIEW = traystate.view(None, True, NOW)
FULL_WAIT = int(traystate.PATIENCE_S // traystate.READ_S) + 1  # problem reads within the wait


def test_a_short_problem_raises_no_notice():
    """2026-12-22: 'turn off or restart' for a watcher that was back 8 s later."""
    blip = [OK_VIEW] + [PROBLEM_VIEW] * FULL_WAIT + [OK_VIEW]
    assert told_over(blip * 3) == []


def test_the_wait_outlasts_every_false_alarm_seen():
    assert 19 < traystate.PATIENCE_S < traystate.STALE_S


def test_slow_reads_do_not_stretch_the_wait():
    """2026-12-23 15:50: 30 s without an answer and no notice, as the wait was counted in
    reads and a PC short of memory delays them (on the 24th the thirteenth came at 38 s)."""
    assert told_over([OK_VIEW] + [PROBLEM_VIEW] * 11, every_s=2.8) == [
        "pathswitch is not responding"
    ]
    assert told_over([OK_VIEW, PROBLEM_VIEW, PROBLEM_VIEW], every_s=28.0) == [
        "pathswitch is not responding"
    ]


def test_an_outage_says_how_it_was_read():
    outage = None
    for at in (10.0, 12.0, 21.5):
        _, outage = traystate.settle(OK_VIEW, PROBLEM_VIEW, outage, at)
    assert outage == traystate.Outage(since=10.0, last=21.5, reads=3, gap=9.5)
    assert outage.describe(24.0) == "14 s awake, 3 reads, longest gap 9.5 s"
    assert outage.describe(40.0) == "30 s awake, 3 reads, longest gap 18.5 s"
    assert traystate.settle(OK_VIEW, OK_VIEW, outage, 24.0) == (OK_VIEW, None)


def test_a_lasting_problem_is_told_once():
    lasting = [OK_VIEW] + [PROBLEM_VIEW] * (FULL_WAIT + 1)
    assert told_over(lasting) == ["pathswitch is not responding"]
    assert told_over([*lasting, PROBLEM_VIEW, PROBLEM_VIEW, OK_VIEW]) == [
        "pathswitch is not responding"
    ]


def test_a_change_during_a_short_problem_is_still_told():
    moved = traystate.view(status(primary="Wi-Fi"), True, NOW)
    assert told_over([OK_VIEW, PROBLEM_VIEW, moved]) == ["All traffic now on Wi-Fi"]
    backup = traystate.view(status(game=True, active="Wi-Fi"), True, NOW)
    assert told_over([backup, PROBLEM_VIEW, backup]) == []


def test_a_problem_at_the_trays_start_is_not_a_change():
    assert told_over([PROBLEM_VIEW, OK_VIEW]) == []


def test_view_says_how_the_game_travels():
    direct = traystate.view(status(session="direct"), True, NOW)
    assert "game direct" in direct.tip
    assert direct.session == "direct"
    wary = traystate.view(status(game=True, active="Ethernet", wary=True), True, NOW)
    assert "quick to switch" in wary.tip
    assert "game protected;" in traystate.view(status(game=True, active="Ethernet"), True, NOW).tip


def test_notices_other_traffic_on_the_backup_every_25_mb():
    """Nothing may use up mobile data silently: the owner is told as it grows."""
    low = traystate.view(status(backup_other_mb_month=20.0), True, NOW)
    high = traystate.view(status(backup_other_mb_month=26.0), True, NOW)
    assert high.other_mb == 26.0
    assert titles(low, high) == ["Mobile data used by other traffic"]
    assert titles(high, high) == []
    garbled = traystate.view(status(backup_other_mb_month="lots"), True, NOW)
    assert garbled.other_mb == 0.0


def test_no_other_traffic_notice_after_the_watcher_was_unreadable():
    high = traystate.view(status(backup_other_mb_month=30.0), True, NOW)
    problem = traystate.view(None, True, NOW)
    assert "Mobile data used by other traffic" not in titles(problem, high)


def test_notices_a_direct_start_once():
    idle = traystate.view(status(), True, NOW)
    direct = traystate.view(status(session="direct"), True, NOW)
    assert titles(idle, direct) == ["Game started direct"]
    assert titles(direct, direct) == []


def test_toggle_label():
    assert "OFF" in traystate.toggle_label(True)
    assert "ON" in traystate.toggle_label(False)


def test_a_quit_is_marked_beside_the_switch_and_cleared_by_the_next_write(tmp_path):
    p = tmp_path / "control.json"
    assert quit_asked(p) is False
    p.write_text(control_text(False, quitting=True), encoding="utf-8")
    assert quit_asked(p) is True
    assert read_enabled(p, last=True) is False  # the switch itself is kept
    p.write_text(control_text(False), encoding="utf-8")
    assert quit_asked(p) is False
    p.write_text("{", encoding="utf-8")
    assert quit_asked(p) is False


def test_a_starting_watcher_is_no_problem_until_the_owner_is_told():
    starting = traystate.View(traystate.STARTING, "pathswitch: starting")
    problem = traystate.View(traystate.PROBLEM, "x")
    ok = traystate.View(traystate.OK, "on", primary="Ethernet", session="direct", other_mb=490.0)
    assert traystate.shown(starting, problem) is starting
    assert traystate.shown(problem, problem) is problem
    assert traystate.shown(starting, ok) is ok
    assert traystate.notices(starting, ok) == []  # nothing changed: the tray only just opened
    assert traystate.notices(starting, problem)[0][0] == "pathswitch is not responding"


def test_stale_is_a_missing_or_old_status():
    now = dt.datetime(2026, 12, 24, 12, 0, 0)
    assert traystate.stale(None, now) is True
    assert traystate.stale({"time": "2026-12-24T11:59:55"}, now) is False
    assert traystate.stale({"time": "2026-12-24T11:59:00"}, now) is True


def test_quit_label_warns_of_the_running_game():
    assert traystate.quit_label(False) == "Quit pathswitch"
    assert "disconnects the running game" in traystate.quit_label(True)
