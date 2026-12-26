"""checks/lifecycle_check.py: a game and a deploy, as pathswitch's own logs tell them."""

import datetime as dt
import tomllib

import pytest
from scriptload import ROOT, load_script

check = load_script("lifecycle_check", "checks/lifecycle_check.py")

START = dt.datetime(2026, 12, 26, 3, 0, 0)
WARNED = "QUIT by the owner: Quit pathswitch (disconnects the running game)"
PLAIN = "QUIT by the owner: Quit pathswitch"
HOLDING = "HOLDING: the tray is not open, but a game is routed"
GONE = "ENDING: the tray is not open"
QUIT = "ENDING: the owner quit pathswitch"
ON, OFF = "GAME ON: routing game ranges into the tunnel", "GAME OFF: removing game routes"


def log(*lines):
    """(seconds after START, text) pairs as ``stamped`` reads them."""
    return [(START + dt.timedelta(seconds=s), text) for s, text in lines]


@pytest.mark.parametrize(
    ("lines", "want"),
    [
        ([(0, ON), (40, HOLDING), (99, OFF), (99, GONE), (99, "stop")], 1),
        ([(0, ON), (99, OFF)], 0),  # the tray was there all along
        ([(0, ON), (40, HOLDING), (50, GONE), (50, OFF), (50, "stop")], 0),  # cut after all
        ([(0, ON), (40, HOLDING), (60, "start (dry=False)"), (99, OFF)], 0),  # it crashed
    ],
)
def test_games_held(lines, want):
    assert check.games_held(log(*lines)) == want


def test_a_quit_in_a_game_is_judged_by_what_its_entry_read():
    watcher = log((0, ON), (60, QUIT), (60, OFF), (61, "stop"))
    assert check.warned(log((59, WARNED)), watcher) == (1, 0)
    assert check.warned(log((59, PLAIN)), watcher) == (0, 1)
    assert check.warned(log((59, "QUIT by the owner")), watcher) == (0, 0)  # an older build


@pytest.mark.parametrize(
    "lines",
    [
        [(0, ON), (30, OFF), (60, QUIT), (61, "stop")],  # the game had ended
        [(55, ON), (60, QUIT), (60, OFF)],  # too new for the tray to know of it
        [(0, ON), (60, GONE), (60, OFF)],  # no Quit
    ],
)
def test_a_quit_outside_a_known_game_is_not_judged(lines):
    assert check.warned(log((59, PLAIN)), log(*lines)) == (0, 0)


def test_in_game_keeps_what_was_seen_and_counts_faults_from_the_install():
    held = [(0, ON), (40, HOLDING), (99, OFF), (99, GONE), (99, "stop")]
    cut = [(200, ON), (240, GONE), (240, OFF), (240, "stop")]
    quit_ = [(300, ON), (360, QUIT), (360, OFF), (361, "stop")]
    watcher, tray = log(*held, *cut, *quit_), log((359, WARNED))
    want = {"games_held": 1, "quits_warned": 1, "seen": 2, "games_cut": 1, "quits_unwarned": 0}
    assert check.in_game(tray, watcher, None) == want
    later = START + dt.timedelta(seconds=1000)
    assert check.in_game(tray, watcher, later) == {**want, "games_cut": 0}


def installed(at, before, after, was, version="new"):
    return at, f"INSTALLED {version}: Startup apps {before} -> {after}, tray was {was}"


STARTED = "TRAY START pid 1, notices after 23 s awake: tray.py"


@pytest.mark.parametrize(
    ("line", "tray", "want"),
    [
        (installed(100, "on", "on", "open"), [(99, STARTED)], {"kept_on": 1, "seen": 1}),
        (installed(100, "off", "off", "open"), [(99, STARTED)], {"hand_restarted": 1, "seen": 1}),
        (installed(100, "off", "off", "open"), [(0, STARTED)], {"not_restarted": 1}),
        (installed(100, "off", "off", "closed"), [], {}),
        (installed(100, "off", "off", "closed"), [(99, STARTED)], {"opened_unasked": 1}),
        (installed(100, "off", "off", "closed"), [(120, STARTED)], {}),  # the owner, after it
        # 2026-12-25: the tray's log ends with a Quit, whatever the deploy took for a tray.
        (
            installed(100, "off", "off", "open"),
            [(0, STARTED), (50, PLAIN), (106, STARTED)],
            {"opened_unasked": 1},
        ),
        (  # quit, then opened by hand again just before the deploy
            installed(100, "off", "off", "open"),
            [(50, PLAIN), (70, STARTED), (101, STARTED)],
            {"hand_restarted": 1, "seen": 1},
        ),
        (installed(100, "on", "off", "closed"), [], {"choice_changed": 1}),
        (installed(100, "new", "off", "closed"), [], {}),  # the first install sets it off
    ],
)
def test_across_deploys(line, tray, want):
    found = check.across_deploys(log(line), log(*tray))
    assert {name: n for name, n in found.items() if n} == want


def test_a_fault_of_an_older_build_is_history():
    old = installed(0, "on", "off", "closed", version="old")
    found = check.across_deploys(log(old, installed(500, "on", "on", "closed")), [])
    assert (found["choice_changed"], found["kept_on"]) == (0, 1)


@pytest.mark.parametrize(
    ("what", "name"), [("game", "tray-in-game"), ("deploy", "deploy-keeps-choice")]
)
def test_main_prints_every_measure_its_check_bounds(monkeypatch, tmp_path, capsys, what, name):
    for log_name in ("TRAY_LOG", "WATCHER_LOG", "DEPLOY_LOG"):
        monkeypatch.setattr(check, log_name, tmp_path / log_name)
    assert check.main([what]) == 0
    printed = dict(line.split(" = ") for line in capsys.readouterr().out.splitlines())
    spec = tomllib.loads((ROOT / "checks" / f"{name}.toml").read_text(encoding="utf-8"))
    assert set(spec["measure"]) <= set(printed)
    assert set(printed.values()) == {"0"}
    assert spec["case"] == "seen"
