import datetime as dt
import json

from scriptload import load_script

hotspot_check = load_script("hotspot_check", "checks/hotspot_check.py")

IDLE = """
    Name                   : Wi-Fi
    State                  : disconnected
"""
JOINED = """
    Name                   : Wi-Fi
    State                  : connected
    SSID                   : My Phone
"""
NETWORKS = """
Interface name : Wi-Fi
SSID 1 : My Phone
SSID 2 :
"""


def test_adapter_states_and_visible_ssids():
    assert hotspot_check.adapter_states(IDLE) == {"Wi-Fi": "disconnected"}
    assert hotspot_check.adapter_states(JOINED) == {"Wi-Fi": "connected"}
    assert hotspot_check.visible_ssids(NETWORKS) == {"My Phone"}


def test_stranded_only_when_idle_and_a_listed_hotspot_is_visible():
    assert hotspot_check.is_stranded(IDLE, NETWORKS, ["My Phone"]) is True
    assert hotspot_check.is_stranded(JOINED, NETWORKS, ["My Phone"]) is False
    assert hotspot_check.is_stranded(IDLE, "Interface name : Wi-Fi\n", ["My Phone"]) is False
    assert hotspot_check.is_stranded(IDLE, NETWORKS, []) is False


def test_crashes_counts_recent_crash_lines_only():
    log = "\n".join(
        [
            "2026-12-01 10:00:00.000 CRASH Traceback | old",
            "2026-12-14 10:00:00.000 CRASH Traceback | new",
            "2026-12-14 10:00:01.000 PATH -> Wi-Fi (Ethernet outage)",
            "2026-12-14 10:00:02.000 HOTSPOT: joining CRASH on Wi-Fi",
        ]
    )
    assert hotspot_check.crashes(log, dt.datetime(2026, 12, 7)) == 1


def test_listed_hotspots_reads_config_and_tolerates_bad_files(tmp_path):
    p = tmp_path / "config.json"
    assert hotspot_check.listed_hotspots(p) == []
    p.write_text(json.dumps({"hotspots": ["My Phone", "", 3]}), encoding="utf-8")
    assert hotspot_check.listed_hotspots(p) == ["My Phone"]
    p.write_text(json.dumps({"hotspots": "My Phone"}), encoding="utf-8")
    assert hotspot_check.listed_hotspots(p) == []
    p.write_text("not json", encoding="utf-8")
    assert hotspot_check.listed_hotspots(p) == []
    p.write_text("[]", encoding="utf-8")
    assert hotspot_check.listed_hotspots(p) == []


def test_main_prints_every_measure(monkeypatch, tmp_path, capsys):
    (tmp_path / "config.json").write_text(json.dumps({"hotspots": ["My Phone"]}), "utf-8")
    monkeypatch.setattr(hotspot_check, "CONFIG", tmp_path / "config.json")
    monkeypatch.setattr(hotspot_check, "LOG", tmp_path / "missing.log")
    monkeypatch.setattr(hotspot_check, "STATUS", tmp_path / "missing.json")
    answers = iter([IDLE, NETWORKS, JOINED, NETWORKS])  # stranded, then joined on recheck
    monkeypatch.setattr(hotspot_check, "_wlan", lambda what: next(answers))
    monkeypatch.setattr(hotspot_check.time, "sleep", lambda s: None)
    assert hotspot_check.main(["report"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[:3] == ["hotspots_listed = 1", "stranded = 0", "watcher_crashes = 0"]
    assert out[3].startswith("status_age_s = ")


def test_main_without_report_prints_usage():
    assert hotspot_check.main([]) == 2
