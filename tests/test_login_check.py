import datetime as dt
import io
import json
import socket

from scriptload import load_script

login_check = load_script("login_check", "checks/login_check.py")

TASKS = '"D2R.exe","31968","Console","1","5,000 K"\n"Battle.net.exe","11648","Console","1","9 K"\n'
OUTSIDE = "  TCP    [2001:db8::5]:50001    [2001:db8:22::1]:1119    ESTABLISHED    31968\n"
INSIDE = "  TCP    10.66.0.2:50002    198.51.100.9:1119    ESTABLISHED    31968\n"
OTHERS = (
    "  TCP    10.66.0.2:50003    198.51.100.9:443    ESTABLISHED    31968\n"
    "  TCP    192.168.0.2:50004    198.51.100.9:1119    ESTABLISHED    11648\n"
    "  TCP    [2001:db8::5]:50005    [2001:db8:22::1]:1119    TIME_WAIT    0\n"
    "  UDP    0.0.0.0:500    *:*    31968\n"
)


def test_game_pids_match_the_configured_images_only():
    assert login_check.game_pids(TASKS, ["d2r.exe"]) == {"31968"}


def test_login_sources_are_the_games_established_login_connections():
    got = login_check.login_sources(OUTSIDE + INSIDE + OTHERS, {"31968"})
    assert got == ["2001:db8::5", "10.66.0.2"]


def test_servers_outside_counts_game_servers_beside_the_tunnel():
    text = (
        "  TCP    192.168.0.2:1    198.51.100.9:443    ESTABLISHED    31968\n"
        "  TCP    192.168.0.2:2    203.0.113.9:443    ESTABLISHED    31968\n"
    )
    ranges = ["198.51.100.0/24"]
    text += INSIDE + OUTSIDE + OTHERS
    assert login_check.servers_outside(text, {"31968"}, "10.66.0.2", ranges) == 1


def test_google_ranges_reads_ipv4_and_fails_to_empty(monkeypatch):
    doc = {"prefixes": [{"ipv4Prefix": "198.51.100.0/24"}, {"ipv6Prefix": "2001:db8::/32"}]}
    body = io.BytesIO(json.dumps(doc).encode())
    monkeypatch.setattr(login_check.urllib.request, "urlopen", lambda *a, **k: body)
    assert login_check.google_ranges() == ["198.51.100.0/24"]

    def offline(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr(login_check.urllib.request, "urlopen", offline)
    assert login_check.google_ranges() == []


def test_connect_ms_measures_a_listener_and_fails_closed():
    with socket.create_server(("127.0.0.1", 0)) as srv:
        port = srv.getsockname()[1]
        assert login_check.connect_ms("127.0.0.1", port, 2.0) < 2000
    assert login_check.connect_ms("127.0.0.1", port, 2.0) == login_check.FAILED_MS


def test_load_and_status_age_tolerate_missing_files(tmp_path, monkeypatch):
    monkeypatch.setattr(login_check, "STATE", tmp_path)
    now = dt.datetime(2026, 12, 14, 23, 0, 10)
    assert login_check.load("status.json") == {}
    assert login_check.status_age({}, now) == 1e9
    assert login_check.status_age({"time": "2026-12-14T23:00:00"}, now) == 10.0


def report(tmp_path, monkeypatch, capsys, game):
    config = {"games": {"D2R.exe": []}, "ipv6_refused": ["2001:db8::/32"]}
    (tmp_path / "config.json").write_text(json.dumps(config), encoding="utf-8")
    status = {"game": game, "time": dt.datetime.now().isoformat()}
    (tmp_path / "status.json").write_text(json.dumps(status), encoding="utf-8")
    monkeypatch.setattr(login_check, "STATE", tmp_path)
    monkeypatch.setattr(login_check, "google_ranges", lambda: ["198.51.100.0/24"])
    monkeypatch.setattr(login_check, "connect_ms", lambda host, port: 120)
    monkeypatch.setattr(
        login_check, "_output", lambda *a: TASKS if a[0] == "tasklist" else OUTSIDE + INSIDE
    )
    assert login_check.main(["report"]) == 0
    return capsys.readouterr().out


def test_main_counts_logins_on_each_side_of_the_tunnel(tmp_path, monkeypatch, capsys):
    out = report(tmp_path, monkeypatch, capsys, game=True)
    assert "routed_session = 1" in out
    assert "logins_seen = 2" in out
    assert "logins_in_tunnel = 1" in out
    assert "logins_outside_tunnel = 1" in out
    assert "ipv6_ranges_refused = 1" in out
    assert "bnet_login_ms = 120" in out


def test_main_counts_nothing_without_a_routed_session(tmp_path, monkeypatch, capsys):
    out = report(tmp_path, monkeypatch, capsys, game=False)
    assert "routed_session = 0" in out
    assert "logins_seen = 0" in out  # nothing to judge: the check's case waits for play
    assert "logins_outside_tunnel = 0" in out
    assert login_check.main([]) == 2
