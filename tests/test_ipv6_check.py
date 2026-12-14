import datetime as dt
import json
import socket

from scriptload import load_script

ipv6_check = load_script("ipv6_check", "checks/ipv6_check.py")

V6 = """
Idx     Met         MTU          State                Name
---  ----------  ----------  ------------  ---------------------------
  6          25        1440  connected     Ethernet
 14          55        1500  connected     Wi-Fi
"""

V4_CONFIG = """
Configuration for interface "Ethernet"
    DHCP enabled:                         Yes
    IP Address:                           192.168.0.246
    Default Gateway:                      192.168.0.1

Configuration for interface "Wi-Fi"
    DHCP enabled:                         Yes
    IP Address:                           10.97.41.172
    Default Gateway:                      10.97.41.207

Configuration for interface "Wi-Fi 2"
    DHCP enabled:                         Yes
"""


def test_ipv6_bound_matches_whole_names():
    assert ipv6_check.ipv6_bound(V6, "Wi-Fi") is True
    assert ipv6_check.ipv6_bound(V6, "Wi") is False
    assert ipv6_check.ipv6_bound(V6.replace("Wi-Fi", "WLAN"), "Wi-Fi") is False


def test_has_ipv4_gateway_reads_the_adapters_block():
    assert ipv6_check.has_ipv4_gateway(V4_CONFIG, "Wi-Fi") is True
    assert ipv6_check.has_ipv4_gateway(V4_CONFIG, "Wi-Fi 2") is False
    assert ipv6_check.has_ipv4_gateway(V4_CONFIG, "Missing") is False


def test_connect_ms_measures_a_local_listener_and_fails_closed():
    with socket.create_server(("127.0.0.1", 0)) as srv:
        port = srv.getsockname()[1]
        assert ipv6_check.connect_ms("127.0.0.1", port, 2.0) < 2000
    assert ipv6_check.connect_ms("127.0.0.1", port, 2.0) == ipv6_check.FAILED_MS


def test_status_age_reads_and_tolerates(tmp_path, monkeypatch):
    p = tmp_path / "status.json"
    monkeypatch.setattr(ipv6_check, "STATUS", p)
    now = dt.datetime(2026, 12, 13, 23, 0, 10)
    assert ipv6_check.status_age(now) == 1e9
    p.write_text(json.dumps({"time": "2026-12-13T23:00:00"}), encoding="utf-8")
    assert ipv6_check.status_age(now) == 10.0


def test_main_reports_the_three_measures(monkeypatch, capsys):
    monkeypatch.setattr(ipv6_check, "_netsh", lambda *a: V6 if a[0] == "ipv6" else V4_CONFIG)
    monkeypatch.setattr(ipv6_check, "connect_ms", lambda host, port: 120)
    monkeypatch.setattr(ipv6_check, "status_age", lambda now: 2.0)
    assert ipv6_check.main(["report"]) == 0
    out = capsys.readouterr().out
    assert "bnet_login_ms = 120" in out
    assert "wifi_ipv6_unneeded = 1" in out
    assert "status_age_s = 2.0" in out
    assert ipv6_check.main([]) == 2
