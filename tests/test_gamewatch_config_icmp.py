import ctypes
import json

import pytest

from pathswitch.config import load_config, parse_config
from pathswitch.gamewatch import GameTracker
from pathswitch import icmp
from pathswitch.icmp import Pinger, addr_to_dword, parse_reply

# ---- GameTracker ----


def test_session_running_at_startup_is_never_routed():
    g = GameTracker()
    assert g.update({10696}) is False
    assert g.update({10696}) is False


def test_new_launch_after_startup_is_routed():
    g = GameTracker()
    assert g.update(set()) is False
    assert g.update({500}) is True
    assert g.update(set()) is False


def test_relaunch_after_preexisting_session_exits_is_routed():
    g = GameTracker()
    g.update({10696})
    assert g.update(set()) is False
    assert g.preexisting == set()
    assert g.update({777}) is True


def test_second_instance_beside_preexisting_one_is_routed():
    g = GameTracker()
    g.update({1})
    assert g.update({1, 2}) is True


def test_skip_leaves_session_direct_until_it_exits():
    g = GameTracker()
    g.update(set())
    assert g.update({5}) is True
    g.skip({5})
    assert g.update({5}) is False
    assert g.update(set()) is False
    assert g.update({6}) is True


def test_skip_before_first_update_counts_as_started():
    g = GameTracker()
    g.skip({5})
    assert g.update({5, 6}) is True


def test_adopt_treats_running_session_as_routed():
    g = GameTracker()
    assert g.adopt({10696}) is True
    assert g.update({10696}) is True
    assert g.update(set()) is False


def test_adopt_with_nothing_running():
    assert GameTracker().adopt(set()) is False


# ---- config ----

GOOD = {
    "relay": "203.0.113.7",
    "peer_public_key": "KEY=",
    "games": {"Game.exe": ["198.51.100.0/24", "203.0.113.0/24"], "Other.exe": ["198.51.100.0/24"]},
}


def test_parse_config_defaults_and_games():
    cfg = parse_config(dict(GOOD))
    assert cfg.relay == "203.0.113.7"
    assert cfg.tunnel == "pathswitch"
    assert cfg.game_images == ("Game.exe", "Other.exe")
    assert cfg.game_prefixes == ("198.51.100.0/24", "203.0.113.0/24")
    assert cfg.launch == "auto"
    assert parse_config({**GOOD, "launch": "relay"}).launch == "relay"


@pytest.mark.parametrize(
    ("data", "msg"),
    [
        ({"peer_public_key": "K", "games": GOOD["games"]}, "relay"),
        ({"relay": "203.0.113.7", "games": GOOD["games"]}, "peer_public_key"),
        ({"relay": "203.0.113.7", "peer_public_key": "K"}, "games"),
        ({**GOOD, "relay": "relay.example"}, "IPv4"),
        ({**GOOD, "typo": 1}, "unknown"),
        ({**GOOD, "games": ["Game.exe"]}, "non-empty object"),
        ({**GOOD, "games": {"Game": ["198.51.100.0/24"]}}, "process image"),
        ({**GOOD, "games": {"Game.exe": []}}, "non-empty list"),
        ({**GOOD, "games": {"Game.exe": ["2001:db8::/32"]}}, "IPv4"),
        ({**GOOD, "tunnel_ip": "10.67.0.2"}, "outside"),
        ({**GOOD, "launch": "direct"}, "launch must be one of"),
    ],
)
def test_parse_config_rejects(data, msg):
    with pytest.raises(ValueError, match=msg):
        parse_config(data)


def test_parse_config_rejects_bad_prefix_and_non_object():
    with pytest.raises(ValueError):
        parse_config({**GOOD, "games": {"Game.exe": ["198.51.100.1/24"]}})
    with pytest.raises(ValueError):
        parse_config({**GOOD, "tunnel_subnet": "10.66.0.1/24"})
    with pytest.raises(ValueError):
        parse_config(["not", "a", "dict"])


def test_load_config_reads_file(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(GOOD), encoding="utf-8")
    assert load_config(p).peer_public_key == "KEY="


# ---- icmp helpers ----


def test_addr_to_dword_is_network_order():
    # 1.2.3.4 laid out in memory as bytes 01 02 03 04, read little-endian.
    assert addr_to_dword("1.2.3.4") == 0x04030201


def test_addr_to_dword_rejects_ipv6():
    with pytest.raises(ValueError):
        addr_to_dword("::1")


def reply(status, rtt):
    return (
        b"\x01\x01\x01\x01" + status.to_bytes(4, "little") + rtt.to_bytes(4, "little") + bytes(20)
    )


def test_parse_reply_success():
    assert parse_reply(reply(0, 37)) == 37


def test_parse_reply_failure_status():
    assert parse_reply(reply(11010, 0)) is None  # IP_REQ_TIMED_OUT


def test_parse_reply_short_buffer():
    with pytest.raises(ValueError):
        parse_reply(b"\x00" * 8)


# ---- Pinger ----


def test_pinger_refuses_other_platforms(monkeypatch):
    monkeypatch.setattr(icmp.sys, "platform", "linux")
    with pytest.raises(OSError, match="Windows-only"):
        Pinger()


class FakeIpHelper:
    """IcmpSendEcho2Ex: answers with ``n`` replies and writes ``data`` into the buffer."""

    def __init__(self, n, data=b""):
        self.n, self.data, self.args = n, data, None

    def IcmpSendEcho2Ex(self, *args):
        self.args = args
        ctypes.memmove(args[9], self.data, len(self.data))
        return self.n


def bare_pinger(lib):
    p = object.__new__(Pinger)
    p._lib, p._handle = lib, 7
    p._data = ctypes.create_string_buffer(8)
    p._reply = ctypes.create_string_buffer(128)
    return p


def test_pinger_ping_reads_the_rtt_from_the_reply():
    lib = FakeIpHelper(1, reply(0, 23))
    assert bare_pinger(lib).ping("10.0.0.2", "203.0.113.7", 900) == 23
    assert lib.args[0] == 7
    assert lib.args[4:6] == (addr_to_dword("10.0.0.2"), addr_to_dword("203.0.113.7"))
    assert lib.args[-1] == 900


def test_pinger_ping_no_reply_is_none():
    assert bare_pinger(FakeIpHelper(0)).ping("10.0.0.2", "203.0.113.7", 900) is None


def test_pinger_ping_failed_status_is_none():
    lib = FakeIpHelper(1, reply(11010, 0))
    assert bare_pinger(lib).ping("10.0.0.2", "203.0.113.7", 900) is None
