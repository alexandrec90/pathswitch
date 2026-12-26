import dataclasses
import threading
import time
import types

import pytest
from scriptload import load_script

from pathswitch import launchmode, lifetime, usage, winnet
from pathswitch.config import parse_config
from pathswitch.control import control_text
from pathswitch.guard import Guard, load_ledger, now_iso, save_json
from pathswitch.ipv6switch import binding_cmd

watcher = load_script("watcher", "scripts/watcher.py")


@pytest.fixture
def w(tmp_path, monkeypatch):
    cfg = parse_config(
        {
            "relay": "203.0.113.7",
            "peer_public_key": "K=",
            "games": {"Game.exe": ["198.51.100.0/24"]},
            "log_dir": str(tmp_path),
        }
    )
    obj = watcher.Watcher(cfg, dry_run=True)
    obj.guard.control_path = tmp_path / "control.json"
    obj.guard.usage_path = tmp_path / "usage.json"
    obj.guard.ledger = usage.Ledger()  # never this machine's real ledger
    obj.guard.budget = None
    obj.status_path = tmp_path / "status.json"
    obj.calls = []
    monkeypatch.setattr(obj, "run", lambda argv, change=True: obj.calls.append(argv) or "")
    monkeypatch.setattr(obj, "batch", lambda cmds: [obj.run(argv) for argv in cmds] and None)
    obj.cover.path, obj.cover.learned = tmp_path / "learned.json", []
    obj.paths = [
        winnet.NetPath("Hotel", 7, "10.20.0.5", "10.20.0.1", 25),
        winnet.NetPath("Phone", 21, "192.168.42.10", "192.168.42.129", 35),
    ]
    return obj


def test_sync_route_adds_then_moves_then_removes_override(w):
    rebind = winnet.wg_rebind_cmd(w.cfg.wg_exe, "pathswitch")
    w.selector.current = "Phone"
    w.sync_route("test")
    assert w.calls == [winnet.add_route_cmd("203.0.113.7/32", "Phone", "192.168.42.129"), rebind]
    w.calls.clear()
    w.sync_route(None)
    assert w.calls == []  # already in place
    w.selector.current = None
    w.sync_route("back")
    assert w.calls == [
        winnet.delete_route_cmd("203.0.113.7/32", "Phone", "192.168.42.129"),
        rebind,
    ]
    assert w.override is None


def test_every_path_change_makes_wireguard_reopen_its_socket(w):
    """Regression 2026-12-13 (live D2R, relay delaying Rogers by 200 ms): pathswitch added
    the relay /32 via the hotspot, but WireGuard kept sending from the Ethernet source it
    had cached while Ethernet still answered, so the game stayed on the slow path until
    the listen port was changed by hand. Each route change must end with that rebind."""
    rebind = winnet.wg_rebind_cmd(w.cfg.wg_exe, "pathswitch")
    for current in ("Phone", None, "Phone"):
        w.calls.clear()
        w.selector.current = current
        w.sync_route("change")
        assert w.calls[-1] == rebind


def test_sync_route_readds_when_gateway_changes(w):
    w.selector.current = "Phone"
    w.sync_route(None)
    w.paths[1] = winnet.NetPath("Phone", 21, "192.168.42.11", "192.168.42.1", 35)
    w.calls.clear()
    w.sync_route(None)
    assert w.calls == [
        winnet.delete_route_cmd("203.0.113.7/32", "Phone", "192.168.42.129"),
        winnet.add_route_cmd("203.0.113.7/32", "Phone", "192.168.42.1"),
        winnet.wg_rebind_cmd(w.cfg.wg_exe, "pathswitch"),
    ]


def test_start_game_without_tunnel_leaves_game_direct(w):
    w.games.update(set())
    w.start_game({42}, now=100.0)
    assert w.game_on is False
    assert w.calls == []
    assert w.games.update({42}) is False


def test_start_game_with_live_tunnel_routes_ranges(w):
    w.tunnel.add(99.0, 50.0)
    w.start_game({42}, now=100.0)
    assert w.game_on is True
    assert winnet.add_route_cmd("198.51.100.0/24", "pathswitch") in w.calls
    assert w.selector.since == 100.0


def test_game_off_clears_override_and_routes(w):
    w.tunnel.add(99.0, 50.0)
    w.start_game({42}, now=100.0)
    w.selector.current = "Phone"
    w.sync_route(None)
    w.calls.clear()
    w.set_game(False, now=200.0)
    assert winnet.delete_route_cmd("203.0.113.7/32", "Phone", "192.168.42.129") in w.calls
    assert winnet.wg_rebind_cmd(w.cfg.wg_exe, "pathswitch") in w.calls
    assert winnet.delete_route_cmd("198.51.100.0/24", "pathswitch") in w.calls
    assert w.game_on is False


class FixedPinger:
    def __init__(self, rtt):
        self.rtt = rtt
        self.calls = []

    def ping(self, src, dst, timeout_ms):
        self.calls.append((src, dst, timeout_ms))
        return self.rtt


def test_prober_fills_its_window_until_stopped():
    window = watcher.PathWindow(60.0)
    pinger = FixedPinger(12)
    prober = watcher.Prober(
        "10.0.0.2", "203.0.113.7", window, threading.Lock(), lambda: 0.05, lambda: pinger
    )
    deadline = time.monotonic() + 5
    while len(window.samples) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    prober.stop.set()
    assert len(window.samples) >= 2
    assert window.samples[0][1] == 12.0
    assert prober.history.samples[0][1] == 12.0  # kept for launchmode too
    assert pinger.calls[0] == ("10.0.0.2", "203.0.113.7", watcher.PROBE_TIMEOUT_MS)


def test_prober_records_a_lost_probe_as_none():
    window = watcher.PathWindow(60.0)
    prober = watcher.Prober(
        "10.0.0.2", "203.0.113.7", window, threading.Lock(), lambda: 0.05, lambda: FixedPinger(None)
    )
    deadline = time.monotonic() + 5
    while not window.samples and time.monotonic() < deadline:
        time.sleep(0.01)
    prober.stop.set()
    assert window.samples[0][1] is None
    assert window.last_ok is None


def test_prober_does_not_probe_while_interval_is_zero():
    pinger = FixedPinger(12)
    prober = watcher.Prober(
        "10.0.0.2",
        "203.0.113.7",
        watcher.PathWindow(60.0),
        threading.Lock(),
        lambda: 0.0,
        lambda: pinger,
    )
    time.sleep(0.2)
    prober.stop.set()
    assert pinger.calls == []


def test_check_game_starts_and_ends_the_session(w, monkeypatch):
    pids = {42}
    monkeypatch.setattr(w, "game_pids", lambda: set(pids))
    w.games.update(set())  # nothing running at startup
    w.tunnel.add(99.0, 50.0)
    w.check_game(100.0)
    assert w.game_on is True
    pids.clear()
    w.check_game(101.0)
    assert w.game_on is False


def test_tick_runs_each_job_only_when_due(w, monkeypatch):
    seen = []
    monkeypatch.setattr(w, "refresh_interfaces", lambda: seen.append("if"))
    monkeypatch.setattr(w, "check_game", lambda now: seen.append("game"))
    monkeypatch.setattr(w, "rejoin_hotspot", lambda now: seen.append("hotspot"))
    due = watcher.Deadlines()
    w.tick(10.0, due)
    assert seen == ["if", "hotspot", "game"]
    assert (due.interfaces, due.game) == (15.0, 11.0)
    seen.clear()
    w.tick(10.5, due)
    assert seen == []


def test_tick_decides_and_writes_stats_during_a_game(w, monkeypatch):
    monkeypatch.setattr(w, "refresh_interfaces", lambda: None)
    monkeypatch.setattr(w, "check_game", lambda now: None)
    written = []
    monkeypatch.setattr(w, "write_stats", lambda stats, primary: written.append(primary))
    w.game_on = True
    due = watcher.Deadlines()
    w.tick(10.0, due)
    assert written == ["Hotel"]
    assert due.stats == 70.0
    w.tick(11.0, due)
    assert written == ["Hotel"]


def test_tick_idle_writes_nothing(w, monkeypatch):
    monkeypatch.setattr(w, "refresh_interfaces", lambda: None)
    monkeypatch.setattr(w, "check_game", lambda now: None)
    monkeypatch.setattr(w, "write_stats", lambda *a: pytest.fail("no game, no stats"))
    due = watcher.Deadlines()
    w.tick(10.0, due)
    assert due.stats == 0.0


class FakeWatcherFactory:
    """Stands in for the Watcher class: what its loop raises, and what it logged."""

    def __init__(self):
        self.behaviour: BaseException | None = None
        self.logged: list[str] = []

    def __call__(self, cfg, dry_run):
        return self

    def main(self):
        if self.behaviour is not None:
            raise self.behaviour

    def log(self, msg):
        self.logged.append(msg)


@pytest.fixture
def fake_watcher(monkeypatch):
    fake = FakeWatcherFactory()
    monkeypatch.setattr(watcher, "Watcher", fake)
    monkeypatch.setattr(watcher, "load_config", lambda path: None)
    return fake


def test_main_returns_zero_when_the_loop_ends(fake_watcher):
    assert watcher.main(["--dry-run"]) == 0


def test_main_returns_zero_on_ctrl_c(fake_watcher):
    fake_watcher.behaviour = KeyboardInterrupt()
    assert watcher.main([]) == 0


def test_main_logs_a_crash_then_reraises_it(fake_watcher):
    fake_watcher.behaviour = RuntimeError("boom")
    with pytest.raises(RuntimeError, match="boom"):
        watcher.main([])
    assert fake_watcher.logged and fake_watcher.logged[0].startswith("CRASH ")
    assert "boom" in fake_watcher.logged[0]


# ---- probe scheduling ----


def test_probe_due_first_probe_is_immediate():
    assert watcher.probe_due(100.0, None, 5.0) is True


def test_probe_due_paused_never_sends():
    assert watcher.probe_due(100.0, None, 0.0) is False
    assert watcher.probe_due(100.0, 0.0, 0.0) is False


def test_probe_due_waits_out_the_interval():
    assert watcher.probe_due(102.0, 100.0, 5.0) is False
    assert watcher.probe_due(105.0, 100.0, 5.0) is True


def test_faster_interval_takes_effect_without_waiting_out_the_slow_one():
    # Regression, 2026-12-13: an idle 5 s tunnel check did not speed up at game start
    # until its 5 s sleep ended, so the tunnel looked silent and the game was moved to
    # the hotspot four seconds in. Half a second after the last idle probe, a game
    # start (interval 0.5) must probe now, not 4.5 s later.
    last_idle_probe = 100.0
    assert watcher.probe_due(100.5, last_idle_probe, 5.0) is False
    assert watcher.probe_due(100.5, last_idle_probe, 0.5) is True


def test_prober_rereads_its_interval_often():
    assert watcher.WAKE_S <= 0.1


# ---- off switch ----


def test_switching_off_mid_game_removes_routes(w, monkeypatch):
    monkeypatch.setattr(w, "game_pids", lambda: {42})
    w.games.update(set())
    w.tunnel.add(99.0, 50.0)
    w.check_game(100.0)
    assert w.game_on is True
    w.guard.control_path.write_text('{"enabled": false}', encoding="utf-8")
    w.calls.clear()
    w.check_game(101.0)
    assert w.game_on is False
    assert w.guard.enabled is False
    assert winnet.delete_route_cmd("198.51.100.0/24", "pathswitch") in w.calls


def test_game_started_while_off_stays_direct_after_turning_on(w, monkeypatch):
    pids = set()
    monkeypatch.setattr(w, "game_pids", lambda: set(pids))
    w.tunnel.add(99.0, 50.0)
    w.check_game(100.0)  # startup sight: nothing running
    w.guard.control_path.write_text('{"enabled": false}', encoding="utf-8")
    pids.add(42)
    w.check_game(101.0)
    w.guard.control_path.write_text('{"enabled": true}', encoding="utf-8")
    w.check_game(102.0)
    assert w.game_on is False  # rerouting a connected game would drop it
    pids.clear()
    w.check_game(103.0)
    pids.add(43)
    w.check_game(104.0)
    assert w.game_on is True


def test_switch_change_is_logged(w):
    w.guard.control_path.write_text('{"enabled": false}', encoding="utf-8")
    assert w.guard.read_switch() is False
    assert "turned OFF" in w.log_path.read_text(encoding="utf-8")


# ---- data budget ----

SUBS = (
    "      1500                1  {wifi}  0  Phone\n      1500                1  {eth}  0  Hotel\n"
)


def test_guard_counts_backup_bytes_and_trips_the_cap(tmp_path):
    lines = []
    guard = Guard(usage.Caps(1024 * 1024, 10 * 1024 * 1024), lines.append, dry=False)
    guard.usage_path = tmp_path / "usage.json"
    guard.ledger = usage.Ledger()
    guard.budget = None
    guard.account(SUBS.format(wifi=0, eth=0), {"Phone"})
    assert guard.budget is None
    guard.account(SUBS.format(wifi=2 * 1024 * 1024, eth=999999999), {"Phone"})
    assert guard.ledger.day_bytes == 2 * 1024 * 1024  # the primary's traffic is not counted
    assert "daily" in guard.budget
    assert any("BUDGET" in line for line in lines)
    assert '"updated"' in guard.usage_path.read_text(encoding="utf-8")
    assert guard.summary()["cap_mb_today"] == 1


def test_refresh_interfaces_accounts_only_backups(w, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        w.guard, "account", lambda text, backups, now, sent: seen.update(b=backups, s=sent)
    )
    monkeypatch.setattr(watcher.winnet, "usable_paths", lambda *a, **k: list(w.paths))
    w.refresh_interfaces()
    assert seen["b"] == {"Phone"}
    assert seen["s"] == usage.Routing(tunnel="pathswitch")  # no game: nothing of ours on it
    for p in w.probers.values():
        p.stop.set()


def test_sent_on_backups_names_the_backup_carrying_the_game(w):
    w.game_on = True
    w.selector.current = "Phone"
    sent = watcher.sent_on_backups
    assert sent(w, w.paths) == usage.Routing("Phone", "pathswitch", 1.0)
    w.selector.current = None  # on the primary: probes only
    assert sent(w, w.paths) == usage.Routing(None, "pathswitch", 1.0)
    w.guard.budget = "daily backup data cap reached (500 MB)"  # backups not even probed
    assert sent(w, w.paths).probing_s == 0.0
    assert sent(w, []) == usage.Routing(tunnel="pathswitch")


def test_guard_turns_probing_into_seconds_between_readings(tmp_path):
    guard = Guard(usage.Caps(100 * 1024 * 1024, 1000 * 1024 * 1024), lambda m: None, dry=True)
    guard.ledger = usage.Ledger()
    sent = usage.Routing(None, "pathswitch", 1.0)
    guard.account(SUBS.format(wifi=0, eth=0), {"Phone"}, now=100.0, sent=sent)
    guard.account(SUBS.format(wifi=4096, eth=0), {"Phone"}, now=104.0, sent=sent)
    # four seconds of probes explain 4 kB on the backup; nothing is left as other traffic
    assert guard.ledger.other_bytes == 0
    guard.account(SUBS.format(wifi=4096 + 9000, eth=0), {"Phone"}, now=105.0, sent=sent)
    assert guard.ledger.other_bytes == 9000 - usage.PROBE_BYTES_PER_S
    assert guard.summary()["backup_other_mb_month"] == 0.0


def test_append_stats_writes_a_header_once(tmp_path):
    path = tmp_path / "s.csv"
    s = watcher.PathStats(samples=10, loss=0.0, p50=40.0, p90=50.0, last_ok=1.0)
    watcher.append_stats(path, {"Hotel": s}, "Hotel", "Hotel")
    watcher.append_stats(path, {"Hotel": s}, "Hotel", "Hotel")
    rows = path.read_text(encoding="utf-8").splitlines()
    assert rows[0].startswith("time,path")
    assert len(rows) == 3
    assert rows[1].endswith(",Hotel,1,1,10,0.000,40.0,50.0")


def test_now_iso_has_seconds_only():
    assert len(now_iso()) == 19


def test_backups_are_not_probed_or_used_over_budget(w):
    w.game_on = True
    assert w._path_interval("Phone") == watcher.PROBE_INTERVAL_S
    w.guard.budget = "daily backup data cap reached (500 MB)"
    assert w._path_interval("Phone") == 0.0
    assert w._path_interval("Hotel") == watcher.PROBE_INTERVAL_S
    w.game_on = False
    w.guard.budget = None
    # Between games the main network is probed slowly, for launchmode; a backup never.
    assert w._path_interval("Hotel") == watcher.IDLE_INTERVAL_S
    assert w._path_interval("Phone") == 0.0


def test_over_budget_the_game_returns_to_the_primary(w, monkeypatch):
    monkeypatch.setattr(w, "refresh_interfaces", lambda: None)
    monkeypatch.setattr(w, "check_game", lambda now: None)
    monkeypatch.setattr(w, "write_stats", lambda *a: None)
    w.game_on = True
    w.selector.current = "Phone"
    w.override = ("Phone", "192.168.42.129")
    w.guard.budget = "monthly backup data cap reached (3000 MB)"
    w.tick(10.0, watcher.Deadlines())
    assert w.selector.current is None
    assert winnet.delete_route_cmd("203.0.113.7/32", "Phone", "192.168.42.129") in w.calls


def test_status_doc_reports_switch_budget_and_paths(w):
    w.guard.budget = None
    doc = w.status_doc()
    assert doc["enabled"] is True
    assert doc["primary"] == "Hotel"
    assert doc["backups"] == ["Phone"]
    assert doc["cap_mb_today"] == 500
    assert doc["active"] is None  # no game
    assert doc["session"] is None
    assert doc["wary"] is False


def test_save_json_replaces_atomically(tmp_path):
    p = tmp_path / "sub" / "x.json"
    save_json(p, {"a": 1})
    save_json(p, {"a": 2})
    assert p.read_text(encoding="utf-8") == '{"a": 2}'
    assert not (tmp_path / "sub" / "x.json.tmp").exists()


def test_describe_names_each_network():
    paths = [winnet.NetPath("Hotel", 7, "10.20.0.5", "10.20.0.1", 25)]
    assert watcher.describe(paths) == "Hotel 10.20.0.5 via 10.20.0.1 (metric 25)"
    assert watcher.describe([]) == "none"


def test_guard_ipv6_unbinds_wifi_on_an_ipv4_network_and_logs():
    lines = []
    guard = Guard(usage.Caps(1, 1), lines.append, dry=True, ipv6_managed=("Wi-Fi",))
    v6 = "  14          55        1500  connected     Wi-Fi\n"
    ifaces = {"Wi-Fi": (14, True), "Ethernet": (6, True)}
    configs = {
        "Wi-Fi": winnet.IfaceConfig("10.97.41.172", "10.97.41.0/24", "10.97.41.207", 55),
        "Ethernet": winnet.IfaceConfig("192.168.0.246", "192.168.0.0/24", "192.168.0.1", 25),
    }
    cmds = guard.ipv6(0.0, v6, ifaces, configs)
    assert cmds == [binding_cmd("Wi-Fi", False)]
    assert lines == ["IPV6 off for Wi-Fi (network has IPv4)"]
    guard.enabled = False
    assert guard.ipv6(1.0, "", ifaces, configs) == [binding_cmd("Wi-Fi", True)]
    assert lines[-1] == "IPV6 on for Wi-Fi (pathswitch off)"


def test_guard_ipv6_treats_a_stale_gateway_without_an_ip_as_no_ipv4():
    guard = Guard(usage.Caps(1, 1), lambda m: None, dry=True, ipv6_managed=("Wi-Fi",))
    stale = {"Wi-Fi": winnet.IfaceConfig(None, None, "10.97.41.207", 55)}
    assert guard.ipv6(0.0, "", {"Wi-Fi": (14, True)}, stale) == []
    assert guard.ipv6(30.0, "", {"Wi-Fi": (14, True)}, stale) == [binding_cmd("Wi-Fi", True)]


def test_load_ledger_tolerates_missing_and_garbled(tmp_path):
    assert load_ledger(tmp_path / "none.json") == usage.Ledger()
    bad = tmp_path / "u.json"
    bad.write_text("{", encoding="utf-8")
    assert load_ledger(bad) == usage.Ledger()


# ---- auto mode: direct or relay at launch (launchmode.py) ----

STEADY = launchmode.Assessment(1800.0, 0, 50.0)
SPIKY = launchmode.Assessment(1800.0, 1, 50.0)


def test_steady_main_network_launches_direct_and_routes_nothing(w):
    w.cfg = dataclasses.replace(w.cfg, launch="auto")
    w.games.update(set())
    w.tunnel.add(99.0, 50.0)
    w.health.last = STEADY
    w.start_game({42}, now=100.0)
    assert w.game_on is False
    assert w.calls == []
    assert w.session == launchmode.DIRECT
    assert w.games.update({42}) is False  # direct for the whole session
    assert "LAUNCH direct (pid [42]): main network over the last 30 min" in w.log_path.read_text(
        encoding="utf-8"
    )


def test_spiky_main_network_launches_through_the_relay(w):
    w.tunnel.add(99.0, 50.0)
    w.health.last = SPIKY
    w.start_game({42}, now=100.0)
    assert w.game_on is True
    assert w.session == launchmode.RELAY
    assert "LAUNCH relay" in w.log_path.read_text(encoding="utf-8")


def test_a_steady_main_network_is_protected_too_by_default(w):
    """Regression 2026-12-16: launched direct, D2R sat on Rogers beside a better Wi-Fi."""
    w.tunnel.add(99.0, 50.0)
    w.health.last = STEADY
    w.start_game({42}, now=100.0)
    assert w.game_on is True


def test_session_clears_when_the_game_exits(w, monkeypatch):
    monkeypatch.setattr(w, "game_pids", set)
    w.session = launchmode.DIRECT
    w.check_game(200.0)
    assert w.session is None


def test_primary_samples_reads_the_main_network_history(w):
    class Fake:
        history = watcher.PathWindow(launchmode.HISTORY_S)

    Fake.history.add(5.0, 40.0)
    assert w.primary_samples() == []  # no prober yet
    w.probers["Hotel"] = Fake()
    assert w.primary_samples() == [(5.0, 40.0)]


def test_tick_makes_the_selector_wary_after_spells(w, monkeypatch):
    spiky = [(float(t), 200.0 if 400 <= t < 460 or 1200 <= t < 1240 else 50.0) for t in range(1800)]
    monkeypatch.setattr(w, "refresh_interfaces", lambda: None)
    monkeypatch.setattr(w, "check_game", lambda now: None)
    monkeypatch.setattr(w, "write_stats", lambda *a: None)
    monkeypatch.setattr(w, "primary_samples", lambda: spiky)
    w.game_on = True
    w.tick(1800.0, watcher.Deadlines())
    assert w.health.last.wary
    assert w.selector.wary
    assert "WARY:" in w.log_path.read_text(encoding="utf-8")


def test_game_routes_let_wireguard_in_first_and_out_last(w):
    w.set_game(True, 100.0)
    on = list(w.calls)
    w.calls.clear()
    w.set_game(False, 200.0)
    off = list(w.calls)
    assert on[0] == winnet.wg_allowed_ips_cmd(
        w.cfg.wg_exe, "pathswitch", "K=", ["10.66.0.0/24", "198.51.100.0/24"]
    )
    assert on[1] == winnet.add_route_cmd("198.51.100.0/24", "pathswitch")
    assert off[0] == winnet.delete_route_cmd("198.51.100.0/24", "pathswitch")
    assert off[-1] == winnet.wg_allowed_ips_cmd(w.cfg.wg_exe, "pathswitch", "K=", ["10.66.0.0/24"])


# ---- hotspot rejoining (pathswitch.hotspot) ----

WLAN_IDLE = """
    Name                   : Wi-Fi
    State                  : disconnected
"""
WLAN_JOINED = """
    Name                   : Wi-Fi
    State                  : connected
    SSID                   : My Phone
"""
NETWORKS_PHONE = """
Interface name : Wi-Fi
SSID 1 : My Phone
SSID 2 : Neighbour
"""


@pytest.fixture
def hw(w, monkeypatch):
    """The watcher with a hotspot listed and netsh wlan answers it can change."""
    w.cfg = dataclasses.replace(w.cfg, hotspots=("My Phone",))
    w.rejoiner = watcher.hotspot.Rejoiner(w.cfg.hotspots)
    w.wlan = {"interfaces": WLAN_IDLE, "networks": NETWORKS_PHONE}

    def run(argv, change=True):
        w.calls.append(argv)
        if argv[:3] == ["netsh", "wlan", "show"]:
            return w.wlan[argv[3]]
        return ""

    monkeypatch.setattr(w, "run", run)
    return w


def joins(w):
    return [c for c in w.calls if c[:3] == ["netsh", "wlan", "connect"]]


def test_rejoin_joins_the_hotspot_in_range_and_logs_it(hw):
    hw.rejoin_hotspot(0.0)
    assert joins(hw) == [watcher.hotspot.connect_cmd("Wi-Fi", "My Phone")]
    assert "HOTSPOT: joining My Phone on Wi-Fi" in hw.log_path.read_text(encoding="utf-8")


def test_rejoin_with_hotspot_off_does_nothing_and_logs_nothing(hw):
    hw.wlan["networks"] = "Interface name : Wi-Fi\nSSID 1 : Neighbour\n"
    for t in range(0, 600, 5):
        hw.rejoin_hotspot(float(t))
    assert joins(hw) == []
    assert not hw.log_path.exists() or "HOTSPOT" not in hw.log_path.read_text(encoding="utf-8")


def test_rejoin_skips_the_scan_while_wifi_is_on_a_network(hw):
    hw.wlan["interfaces"] = WLAN_JOINED
    hw.rejoin_hotspot(0.0)
    assert [c[3] for c in hw.calls] == ["interfaces"]


def test_rejoin_obeys_the_off_switch_and_the_budget(hw):
    hw.guard.enabled = False
    hw.rejoin_hotspot(0.0)
    hw.guard.enabled = True
    hw.guard.budget = "daily cap 500 MB reached"
    hw.rejoin_hotspot(5.0)
    assert joins(hw) == []
    hw.guard.budget = None
    hw.rejoin_hotspot(10.0)
    assert len(joins(hw)) == 1


@pytest.mark.parametrize(("main_ok", "joined"), [(False, 1), (True, 0)])
def test_the_neighbours_network_is_joined_only_with_the_main_one_down(
    hw, monkeypatch, main_ok, joined
):
    hw.cfg = dataclasses.replace(hw.cfg, hotspots=(), last_resort=("Neighbour",))
    hw.rejoiner = watcher.hotspot.Rejoiner(())
    hw.last_resort = watcher.hotspot.LastResort(("Neighbour",), ())
    hw.game_on = True
    monkeypatch.setattr(watcher, "main_answers", lambda *a: main_ok)
    for t in (0.0, 5.0, 10.0):
        hw.rejoin_hotspot(t)
    assert joins(hw) == [watcher.hotspot.connect_cmd("Wi-Fi", "Neighbour")] * joined


def test_main_answers_ignores_wifi_and_old_replies(w):
    window = watcher.PathWindow(30.0)
    w.probers["Phone"] = types.SimpleNamespace(window=window)
    window.add(100.0, 9.0)
    assert not watcher.main_answers(w, {"Phone"}, 101.0)
    w.probers["Hotel"] = types.SimpleNamespace(window=window)
    assert watcher.main_answers(w, {"Phone"}, 101.0)
    assert not watcher.main_answers(w, {"Phone"}, 106.0)


def test_rejoin_without_hotspots_listed_runs_nothing(w):
    w.rejoin_hotspot(0.0)
    assert w.calls == []


def test_rejoin_in_dry_run_only_logs_the_join(hw, monkeypatch):
    real_run = watcher.Watcher.run.__get__(hw)
    monkeypatch.setattr(
        hw, "run", lambda argv, change=True: hw.wlan[argv[3]] if not change else real_run(argv)
    )
    hw.rejoin_hotspot(0.0)
    assert "DRY netsh wlan connect name=My Phone interface=Wi-Fi" in hw.log_path.read_text(
        encoding="utf-8"
    )


ROUTES_LEFT_ROUTED = """
Publish  Type      Met  Prefix                    Idx  Gateway/Interface Name
-------  --------  ---  ------------------------  ---  ------------------------
No       Manual    0    0.0.0.0/0                   7  10.20.0.1
No       Manual    1    198.51.100.0/24            52  pathswitch
No       Manual    1    203.0.113.7/32             21  192.168.42.129
"""


@pytest.fixture
def restart(w, monkeypatch):
    """A watcher starting over a machine: ``w.routes`` and ``w.pids`` are what it finds."""
    w.ifaces = {"Hotel": (7, True), "Phone": (21, True), "pathswitch": (52, True)}
    w.routes = ""
    w.pids = set()
    monkeypatch.setattr(
        w,
        "run",
        lambda argv, change=True: w.calls.append(argv) or (w.routes if "route" in argv else ""),
    )
    monkeypatch.setattr(w, "game_pids", lambda: set(w.pids))
    return w


def test_startup_adopts_a_routed_session_and_its_backup_path(restart):
    restart.routes, restart.pids = ROUTES_LEFT_ROUTED, {42}
    watcher.startup(restart, 100.0)
    assert restart.game_on and restart.session == launchmode.RELAY
    assert restart.override == ("Phone", "192.168.42.129")
    assert restart.selector.current == "Phone"
    assert restart.games.update({42}) is True  # adopted: still the routed session
    assert "adopted running routed game session (pid [42], path Phone)" in (
        restart.log_path.read_text(encoding="utf-8")
    )


def test_startup_adopts_a_session_on_the_primary_path(restart):
    restart.routes = "\n".join(ROUTES_LEFT_ROUTED.splitlines()[:-1])
    restart.pids = {42}
    watcher.startup(restart, 100.0)
    assert restart.game_on and restart.override is None and restart.selector.current is None


def test_startup_takes_over_a_running_game_without_cutting_it(restart, monkeypatch):
    """Its live server's range waits; the rest goes into the tunnel at the first check."""
    # A public range: connections to documentation addresses are not counted as servers.
    games = {"Game.exe": ("136.66.0.0/16", "198.51.100.0/24")}
    restart.cfg = restart.cover.cfg = dataclasses.replace(restart.cfg, games=games)
    restart.pids = {42}
    monkeypatch.setattr(watcher, "tunnel_answers", lambda w: True)
    watcher.startup(restart, 100.0)
    assert restart.game_on and restart.session == launchmode.RELAY
    live = "  TCP    10.20.0.5:5000    136.66.40.191:443    ESTABLISHED    42\n"
    monkeypatch.setattr(
        restart, "run", lambda argv, change=True: live if argv[0] == "netstat" else ""
    )
    restart.check_game(101.0)
    assert restart.cover.routed == ["198.51.100.0/24"]


def test_startup_takes_nothing_over_while_switched_off(restart, monkeypatch):
    restart.pids = {42}
    monkeypatch.setattr(watcher, "tunnel_answers", lambda w: True)
    monkeypatch.setattr(restart.guard, "read_switch", lambda: False)
    watcher.startup(restart, 100.0)
    assert not restart.game_on


def test_tunnel_answers_reads_the_tunnels_last_reply(w):
    assert watcher.tunnel_answers(w, wait_s=0.0) is False
    w.tunnel.add(time.monotonic(), 50.0)
    assert watcher.tunnel_answers(w, wait_s=0.0) is True


def test_take_over_refuses_the_games_ipv6(w):
    w.cfg = w.cover.cfg = dataclasses.replace(w.cfg, ipv6_refused=(V6_RANGE,))
    watcher.take_over(w, {42})
    assert w.calls == [winnet.refuse_ipv6_cmd(V6_RANGE, "pathswitch", on=True)]
    assert w.games.update({42}) is True


def test_startup_leaves_a_running_game_alone_while_the_tunnel_is_dead(restart, monkeypatch):
    restart.pids = {42}
    monkeypatch.setattr(watcher, "tunnel_answers", lambda w: False)
    watcher.startup(restart, 100.0)
    assert not restart.game_on and restart.session is None
    assert restart.games.preexisting == {42}
    assert "game already running (pid [42])" in restart.log_path.read_text(encoding="utf-8")


def test_startup_with_routes_but_no_game_does_not_adopt(restart):
    restart.routes = ROUTES_LEFT_ROUTED
    watcher.startup(restart, 100.0)
    assert not restart.game_on and restart.override is None


# Captured from `netsh interface ipv6 show route` with the route in place (2026-12-14).
V6_REFUSED = "No       Manual    1    2001:db8::/32              52  pathswitch\n"
V6_RANGE = "2001:db8::/32"


def test_a_routed_session_refuses_the_games_ipv6_and_gives_it_back(w):
    """Regression 2026-12-14: D2R's Battle.net login went over Ethernet's IPv6, outside
    the tunnel, and dropped with Rogers in the middle of a routed session."""
    w.cfg = w.cover.cfg = dataclasses.replace(w.cfg, ipv6_refused=(V6_RANGE,))
    w.tunnel.add(99.0, 50.0)
    w.start_game({42}, now=100.0)
    # Before any IPv4 route: on 2026-12-15 it went in last and the login beat it.
    adds = [c for c in w.calls if "add" in c]
    assert adds[0] == winnet.refuse_ipv6_cmd(V6_RANGE, "pathswitch", on=True)
    w.calls.clear()
    w.set_game(False, now=200.0)
    assert winnet.refuse_ipv6_cmd(V6_RANGE, "pathswitch", on=False) in w.calls


def test_a_direct_session_leaves_ipv6_alone(w):
    w.cfg = w.cover.cfg = dataclasses.replace(w.cfg, ipv6_refused=(V6_RANGE,), launch="auto")
    w.tunnel.add(99.0, 50.0)
    w.health.last = STEADY
    w.start_game({42}, now=100.0)
    assert w.calls == []


@pytest.mark.parametrize(("ipv6_routes", "adds"), [("", 1), (V6_REFUSED, 0)])
def test_startup_refuses_ipv6_an_adopted_session_does_not_refuse_yet(restart, ipv6_routes, adds):
    cfg = dataclasses.replace(restart.cfg, ipv6_refused=(V6_RANGE,))
    restart.cfg = restart.cover.cfg = cfg
    restart.routes, restart.pids = ROUTES_LEFT_ROUTED + ipv6_routes, {42}
    watcher.startup(restart, 100.0)
    refuse = winnet.refuse_ipv6_cmd(V6_RANGE, "pathswitch", on=True)
    assert restart.calls.count(refuse) == adds


def test_startup_adopts_a_session_routed_under_an_older_range_list(restart):
    """The ranges in the tunnel are read from Windows: judged by the new config's first
    range, an update in the middle of a game would have removed its routes."""
    games = {"Game.exe": ("192.0.2.0/24", "198.51.100.0/24")}
    restart.cfg = restart.cover.cfg = dataclasses.replace(restart.cfg, games=games)
    restart.routes, restart.pids = ROUTES_LEFT_ROUTED, {42}
    watcher.startup(restart, 100.0)
    assert restart.game_on
    assert restart.cover.routed == ["198.51.100.0/24"]


def test_check_game_covers_a_server_reached_outside_the_tunnel(w, monkeypatch):
    """Regression 2026-12-15: D2R's server was outside the listed ranges, so the game
    stayed on a main network losing 17% while the tunnel sat on a clean backup."""
    monkeypatch.setattr(w, "game_pids", lambda: {42})
    w.games.update(set())
    w.set_game(True, 100.0)
    seen = ["  TCP    10.20.0.5:5000    136.66.40.191:443    ESTABLISHED    42\n", ""]
    monkeypatch.setattr(
        w, "run", lambda argv, change=True: seen.pop(0) if argv[0] == "netstat" else record(w, argv)
    )
    route = winnet.add_route_cmd("136.66.0.0/16", "pathswitch")
    w.calls.clear()
    w.check_game(101.0)
    assert route not in w.calls  # rerouting the live connection would break it
    w.check_game(102.0)
    assert route in w.calls


def record(w, argv):
    w.calls.append(argv)
    return ""


def test_batch_runs_one_netsh_and_logs_what_failed(w, monkeypatch):
    runs = []

    def fake(argv, **kw):
        runs.append((argv, kw["input"]))
        return types.SimpleNamespace(stdout="netsh>Ok.\n\nnetsh>The object already exists.\n")

    monkeypatch.setattr(watcher.subprocess, "run", fake)
    w.dry = False
    cmds = [winnet.add_route_cmd(p, "pathswitch") for p in ("192.0.2.0/24", "198.51.100.0/24")]
    watcher.Watcher.batch(w, cmds)
    watcher.Watcher.batch(w, [])
    assert runs == [(["netsh"], winnet.netsh_script(cmds))]
    assert "1 of 2 changes failed: The object already exists." in w.log_path.read_text("utf-8")
    assert watcher.run_netsh(cmds) == ["The object already exists."]


def test_a_wifi_metric_change_alone_is_not_logged(w, monkeypatch):
    moved = [dataclasses.replace(p, metric=p.metric + 15) for p in w.paths]
    monkeypatch.setattr(watcher.winnet, "usable_paths", lambda *a, **k: moved)
    w.refresh_interfaces()
    for p in w.probers.values():
        p.stop.set()
    assert w.paths == moved
    assert not w.log_path.exists() or "networks:" not in w.log_path.read_text("utf-8")


def test_startup_without_a_game_removes_what_a_crashed_run_left(restart):
    restart.dry = False
    restart.routes = ROUTES_LEFT_ROUTED
    watcher.startup(restart, 100.0)
    changes = [c for c in restart.calls if "show" not in c]
    c = restart.cfg
    assert changes == [
        ["route", "delete", "203.0.113.7"],
        winnet.delete_route_cmd("198.51.100.0/24", "pathswitch"),
        winnet.wg_allowed_ips_cmd(c.wg_exe, c.tunnel, c.peer_public_key, [c.tunnel_subnet]),
    ]


def test_cleanup_leftovers_in_dry_run_touches_nothing(restart):
    watcher.cleanup_leftovers(restart)
    assert restart.calls == []


# ---- its lifetime is the tray's ----


def test_ended_follows_the_tray_and_logs_why(w, monkeypatch):
    follower, said = lifetime.Follower(), []
    monkeypatch.setattr(w, "log", said.append)
    assert watcher.ended(w, follower, 0.0) is False  # a dry run follows no tray
    w.dry = False
    monkeypatch.setattr(watcher.lifetime, "tray_open", lambda: True)
    w.guard.control_path.write_text(control_text(True, quitting=True), encoding="utf-8")
    assert watcher.ended(w, follower, 1.0) is False
    monkeypatch.setattr(watcher.lifetime, "tray_open", lambda: False)
    assert watcher.ended(w, follower, 2.0) is True
    assert said == ["ENDING: the owner quit pathswitch"]


def test_ended_says_once_that_it_holds_a_game_without_a_tray(w, monkeypatch):
    follower, said = lifetime.Follower(), []
    monkeypatch.setattr(w, "log", said.append)
    monkeypatch.setattr(watcher.lifetime, "tray_open", lambda: False)
    w.dry, w.game_on = False, True
    assert not any(watcher.ended(w, follower, now) for now in (0.0, 11.0, 12.0))
    assert said == ["HOLDING: the tray is not open, but a game is routed"]
    w.game_on = False
    assert watcher.ended(w, follower, 13.0) is True
    assert said[1:] == ["ENDING: the tray is not open"]


def test_bring_up_starts_the_tunnel_before_reading_the_networks(w, monkeypatch):
    said = []
    monkeypatch.setattr(w, "log", said.append)
    monkeypatch.setattr(w, "refresh_interfaces", lambda: w.calls.append("refresh"))
    watcher.bring_up(w)
    assert w.calls == ["refresh"]  # a dry run starts nothing
    assert said == ["tunnel pathswitch did not start: games stay on the direct path"]
    w.dry, w.ifaces = False, {"pathswitch": (52, True)}
    w.calls.clear()
    watcher.bring_up(w)
    assert w.calls == [lifetime.service_cmd("pathswitch", True), "refresh"]
    assert len(said) == 1


def test_give_back_leaves_nothing_in_effect(w, monkeypatch):
    w.status_path.write_text("{}", encoding="utf-8")
    refreshed = []
    monkeypatch.setattr(w, "refresh_interfaces", lambda: refreshed.append(w.guard.enabled))
    watcher.give_back(w)
    assert w.status_path.exists() and w.calls == []  # a dry run
    w.dry = False
    watcher.give_back(w)
    assert refreshed == [False]  # as when switched off: IPv6 is bound again
    assert w.calls == [lifetime.service_cmd("pathswitch", False)]
    assert not w.status_path.exists()


def test_startup_takes_no_game_over_with_the_tray_closed(restart, monkeypatch):
    """A deploy starts a watcher whether or not the owner has pathswitch open."""
    w = restart
    w.pids, w.dry = {42}, False
    monkeypatch.setattr(watcher.lifetime, "tray_open", lambda: False)
    monkeypatch.setattr(watcher, "tunnel_answers", lambda _w: True)
    watcher.startup(w, 100.0)
    assert w.game_on is False
