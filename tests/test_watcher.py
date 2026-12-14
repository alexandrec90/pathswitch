import importlib.util
from pathlib import Path

import pytest

from pathswitch import winnet
from pathswitch.config import parse_config

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("watcher", ROOT / "scripts" / "watcher.py")
watcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watcher)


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
    obj.calls = []
    monkeypatch.setattr(obj, "run", lambda argv, change=True: obj.calls.append(argv) or "")
    obj.paths = [
        winnet.NetPath("Hotel", 7, "10.20.0.5", "10.20.0.1", 25),
        winnet.NetPath("Phone", 21, "192.168.42.10", "192.168.42.129", 35),
    ]
    return obj


def test_sync_route_adds_then_moves_then_removes_override(w):
    w.selector.current = "Phone"
    w.sync_route("test")
    assert w.calls == [winnet.add_route_cmd("203.0.113.7/32", "Phone", "192.168.42.129")]
    w.calls.clear()
    w.sync_route(None)
    assert w.calls == []  # already in place
    w.selector.current = None
    w.sync_route("back")
    assert w.calls == [winnet.delete_route_cmd("203.0.113.7/32", "Phone", "192.168.42.129")]
    assert w.override is None


def test_sync_route_readds_when_gateway_changes(w):
    w.selector.current = "Phone"
    w.sync_route(None)
    w.paths[1] = winnet.NetPath("Phone", 21, "192.168.42.11", "192.168.42.1", 35)
    w.calls.clear()
    w.sync_route(None)
    assert w.calls == [
        winnet.delete_route_cmd("203.0.113.7/32", "Phone", "192.168.42.129"),
        winnet.add_route_cmd("203.0.113.7/32", "Phone", "192.168.42.1"),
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
    assert winnet.delete_route_cmd("198.51.100.0/24", "pathswitch") in w.calls
    assert w.game_on is False
