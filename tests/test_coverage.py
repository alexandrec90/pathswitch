import json
import sys

import pytest

from pathswitch import coverage, processes, winnet
from pathswitch.config import parse_config

RELAY = "203.0.113.7"
BASE = {"relay": RELAY, "peer_public_key": "K=", "games": {"Game.exe": ["34.0.0.0/8"]}}


def conn(local, remote, pid=42, state="ESTABLISHED"):
    return f"  TCP    {local}:5000    {remote}:443    {state}    {pid}\n"


@pytest.fixture
def cover(tmp_path):
    c = coverage.Coverage(
        parse_config({**BASE, "ipv6_refused": ["2001:db8::/32"]}),
        lambda argv: c.ran.append(argv),
        lambda cmds: c.ran.extend(cmds),
        lambda msg: c.logged.append(msg),
        tmp_path / "learned.json",
    )
    c.ran, c.logged = [], []
    return c


@pytest.mark.parametrize("ip", ["136.66.40.191", "8.235.24.82", "136.90.34.173", "136.110.153.89"])
def test_google_cloud_covers_the_servers_the_hand_written_list_missed(ip):
    """Three D2R servers of 2026-12-13 to 15 that ran outside the tunnel, and one inside."""
    assert coverage.covered(ip, coverage.GOOGLE_CLOUD)


def test_google_cloud_is_valid_and_never_holds_the_owners_relay_or_private_space():
    cfg = parse_config({**BASE, "games": {"Game.exe": ["google-cloud"]}})
    assert cfg.game_prefixes == coverage.GOOGLE_CLOUD
    for ip in ("151.145.56.127", "192.168.0.1", "10.66.0.1", "100.100.100.100"):
        assert not coverage.covered(ip, coverage.GOOGLE_CLOUD)


def test_expand_replaces_group_names_only():
    assert coverage.expand(["google-cloud", "192.0.2.0/24"]) == [
        *coverage.GOOGLE_CLOUD,
        "192.0.2.0/24",
    ]


def test_outside_tunnel_sees_only_the_games_public_connections_beside_the_tunnel():
    text = (
        conn("192.168.0.2", "136.66.40.191")
        + conn("10.66.0.2", "136.110.153.89")  # in the tunnel
        + conn("127.0.0.1", "127.0.0.1")
        + conn("192.168.0.2", "136.66.40.192", pid=7)  # another program
        + conn("192.168.0.2", "136.66.40.193", state="TIME_WAIT")
        + conn("[2001:db8::5]", "[2001:db8::6]")
        + "Active Connections\n"
    )
    assert coverage.outside_tunnel(text, {42}, "10.66.0.2") == {"136.66.40.191"}


def test_learn_takes_the_16_unless_the_relay_is_in_it():
    assert coverage.learn("136.66.40.191", RELAY) == "136.66.0.0/16"
    assert coverage.learn("203.0.5.9", RELAY) == "203.0.5.0/24"
    assert coverage.learn("203.0.113.9", RELAY) is None


def test_load_learned_drops_garbage_and_unsafe_ranges(tmp_path):
    p = tmp_path / "learned.json"
    assert coverage.load_learned(p, RELAY) == []
    for bad in ("{", "3", '["x"]'):
        p.write_text(bad, encoding="utf-8")
        assert coverage.load_learned(p, RELAY) == []
    p.write_text(json.dumps(["0.0.0.0/0", "203.0.0.0/16", "136.66.0.0/16"]), encoding="utf-8")
    assert coverage.load_learned(p, RELAY) == ["136.66.0.0/16"]


def test_update_learns_a_server_and_routes_it_once_the_connection_closes(cover):
    cover.start()
    cover.ran.clear()
    live = conn("192.168.0.2", "136.66.40.191")
    cover.update(live, {42})
    cover.update(live, {42})
    assert cover.ran == []
    assert cover.learned == ["136.66.0.0/16"]
    assert json.loads(cover.path.read_text("utf-8")) == ["136.66.0.0/16"]
    assert len(cover.logged) == 1
    cover.update("", {42})
    assert cover.ran[0][-1] == "10.66.0.0/24,34.0.0.0/8,136.66.0.0/16"
    assert cover.ran[1] == winnet.add_route_cmd("136.66.0.0/16", "pathswitch")
    cover.ran.clear()
    cover.update("", {42})
    assert cover.ran == []


def test_a_learned_server_is_routed_from_the_next_launch(cover):
    cover.update(conn("192.168.0.2", "136.66.40.191"), {42})
    cover.stop()
    again = coverage.Coverage(cover.cfg, cover.run, cover.batch, cover.log, cover.path)
    cover.ran.clear()
    again.start()
    assert winnet.add_route_cmd("136.66.0.0/16", "pathswitch") in cover.ran


def test_found_then_stop_removes_what_is_really_there(cover):
    v4 = [
        winnet.Route("136.110.0.0/16", 42, "pathswitch"),  # an older config's range
        winnet.Route("10.66.0.0/24", 42, "pathswitch"),
        winnet.Route("224.0.0.0/4", 42, "pathswitch"),
        winnet.Route("136.110.255.255/32", 42, "pathswitch"),
        winnet.Route("0.0.0.0/0", 6, "192.168.0.1"),
    ]
    cover.found(v4, [winnet.Route("2001:db8::/32", 42, "pathswitch")], 42)
    assert cover.routed == ["136.110.0.0/16"]
    cover.adopt()
    assert cover.ran == []  # IPv6 already refused
    cover.stop()
    assert cover.ran[:2] == [
        winnet.refuse_ipv6_cmd("2001:db8::/32", "pathswitch", on=False),
        winnet.delete_route_cmd("136.110.0.0/16", "pathswitch"),
    ]
    assert cover.routed == cover.refused == []


def test_adopt_refuses_ipv6_the_earlier_watcher_did_not(cover):
    cover.found([], [], 42)
    cover.adopt()
    assert cover.ran == [winnet.refuse_ipv6_cmd("2001:db8::/32", "pathswitch", on=True)]


def test_matching_is_case_insensitive():
    running = [("D2R.exe", 10696), ("game.EXE", 222), ("chrome.exe", 4)]
    assert processes.matching(running, ("Game.exe", "d2r.exe")) == {222, 10696}
    assert processes.matching(running, ("Other.exe",)) == set()


class FakeKernel:
    """kernel32 with two processes, or refusing the snapshot."""

    def __init__(self, handle=5):
        self.names, self.closed = [("Game.exe", 42), ("other.exe", 7)], []
        self.CreateToolhelp32Snapshot = self.fn(lambda *a: handle)
        self.Process32FirstW = self.fn(self.step)
        self.Process32NextW = self.fn(self.step)
        self.CloseHandle = self.fn(self.closed.append)

    @staticmethod
    def fn(f):
        def call(*args):
            return f(*args)

        return call

    def step(self, handle, entry):
        if not self.names:
            return 0
        entry._obj.szExeFile, entry._obj.th32ProcessID = self.names.pop(0)
        return 1


def test_snapshot_lists_processes_and_closes_its_handle(monkeypatch):
    kernel = FakeKernel()
    monkeypatch.setattr(processes.sys, "platform", "win32")
    monkeypatch.setattr(processes.ctypes, "WinDLL", lambda *a, **k: kernel, raising=False)
    assert list(processes.snapshot()) == [("Game.exe", 42), ("other.exe", 7)]
    assert kernel.closed == [5]


def test_snapshot_refused_is_an_error_not_an_empty_list(monkeypatch):
    kernel = FakeKernel(handle=processes.INVALID_HANDLE)
    monkeypatch.setattr(processes.sys, "platform", "win32")
    monkeypatch.setattr(processes.ctypes, "WinDLL", lambda *a, **k: kernel, raising=False)
    monkeypatch.setattr(processes.ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(processes.ctypes, "WinError", lambda code: OSError(code), raising=False)
    with pytest.raises(OSError, match="5"):
        list(processes.snapshot())


def test_snapshot_refuses_other_platforms(monkeypatch):
    monkeypatch.setattr(processes.sys, "platform", "linux")
    with pytest.raises(OSError, match="Windows-only"):
        list(processes.snapshot())


def test_process_entry_has_the_layout_windows_expects():
    if sys.maxsize > 2**32:
        assert processes.ctypes.sizeof(processes.ProcessEntry) in (568, 1088)  # wchar_t 2 or 4
