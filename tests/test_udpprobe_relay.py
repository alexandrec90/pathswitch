import importlib.util
import socket
import threading
from pathlib import Path

from pathswitch import udpprobe

ROOT = Path(__file__).resolve().parent.parent


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


udpecho = load("udpecho", "relay/udpecho.py")
setup = load("relay_setup", "relay/setup.py")

# ---- probe format ----


def test_pack_unpack_round_trip():
    assert udpprobe.unpack(udpprobe.pack(42)) == 42
    assert len(udpprobe.pack(1)) == udpprobe.SIZE == 16


def test_unpack_rejects_other_packets():
    assert udpprobe.unpack(b"\x01\x00\x00\x00" + bytes(144)) is None  # WireGuard initiation
    assert udpprobe.unpack(b"PSWECHO2" + bytes(8)) is None
    assert udpprobe.unpack(udpprobe.pack(1) + b"x") is None


def test_relay_echo_agrees_with_client_format():
    probe = udpprobe.pack(9)
    assert udpecho.echo_reply(probe) == probe
    assert udpecho.SIZE == udpprobe.SIZE
    assert udpecho.MAGIC == udpprobe.MAGIC == setup.MAGIC.encode()
    assert udpecho.echo_reply(probe[:-1]) is None
    assert udpecho.echo_reply(b"X" * udpprobe.SIZE) is None


# ---- UdpPinger against a local echo ----


def start_echo(drop_first=0, stale_first=False):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    seen = {"n": 0}

    def loop():
        while True:
            try:
                data, addr = sock.recvfrom(64)
            except OSError:
                return
            seen["n"] += 1
            if seen["n"] <= drop_first:
                continue
            if stale_first:
                sock.sendto(udpprobe.pack(udpprobe.unpack(data) - 1), addr)
            sock.sendto(data, addr)

    threading.Thread(target=loop, daemon=True).start()
    return sock


def test_pinger_measures_echo():
    echo = start_echo()
    try:
        p = udpprobe.UdpPinger(port=echo.getsockname()[1])
        rtt = p.ping("127.0.0.1", "127.0.0.1", 1000)
        assert rtt is not None
        assert 0 <= rtt < 1000
    finally:
        echo.close()


def test_pinger_times_out_then_recovers():
    echo = start_echo(drop_first=1)
    try:
        p = udpprobe.UdpPinger(port=echo.getsockname()[1])
        assert p.ping("127.0.0.1", "127.0.0.1", 100) is None
        assert p.ping("127.0.0.1", "127.0.0.1", 1000) is not None
    finally:
        echo.close()


def test_pinger_ignores_stale_echo():
    echo = start_echo(stale_first=True)
    try:
        p = udpprobe.UdpPinger(port=echo.getsockname()[1])
        assert p.ping("127.0.0.1", "127.0.0.1", 1000) is not None
    finally:
        echo.close()


def test_pinger_bad_source_returns_none():
    p = udpprobe.UdpPinger(port=9)
    assert p.ping("203.0.113.250", "127.0.0.1", 100) is None  # not this host's address


# ---- relay setup ----


def test_unit_runs_installed_script():
    text = setup.unit_text()
    assert f"ExecStart=/usr/bin/python3 {setup.INSTALL}" in text
    assert "Restart=always" in text


def test_redirect_rule_matches_magic_at_payload_start_only():
    rule = setup.redirect_rule()
    assert rule[0] == "PREROUTING"
    assert rule[rule.index("--dport") + 1] == "51820"
    assert rule[rule.index("--string") + 1] == "PSWECHO1"
    assert rule[rule.index("--from") + 1] == "28"
    assert rule[rule.index("--to") + 1] == "36"
    assert rule[-1] == "51821"


def test_ensure_cmds_inserts_input_rule_and_appends_nat():
    check, add = setup.ensure_cmds("filter", setup.accept_rule(), insert=True)
    assert check[:4] == ["iptables", "-t", "filter", "-C"]
    assert add[3] == "-I"
    _, add_nat = setup.ensure_cmds("nat", setup.redirect_rule(), insert=False)
    assert add_nat[3] == "-A"
