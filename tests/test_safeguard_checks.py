import datetime as dt
import json

from scriptload import load_script

usage_check = load_script("usage_check", "checks/usage_check.py")
tray_check = load_script("tray_check", "checks/tray_check.py")

NOW = dt.datetime(2026, 12, 13, 22, 0, 0)
MB = 1024 * 1024


def test_usage_measure_reads_ledger():
    ledger = {"updated": "2026-12-13T21:59:30", "month_bytes": 50 * MB, "over_cap_bytes": 2 * MB}
    m = usage_check.measure(ledger, NOW)
    assert m == {"over_cap_mb": 2.0, "ledger_age_s": 30.0, "backup_mb_month": 50.0}


def test_usage_measure_defaults_missing_counters_to_zero():
    m = usage_check.measure({"updated": "2026-12-13T22:00:00"}, NOW)
    assert m["over_cap_mb"] == 0.0
    assert m["backup_mb_month"] == 0.0


def test_usage_read_missing_or_garbled_ledger_fails(tmp_path):
    assert usage_check.read(tmp_path / "nope.json", NOW) == usage_check.MISSING
    bad = tmp_path / "usage.json"
    bad.write_text("{not json", encoding="utf-8")
    assert usage_check.read(bad, NOW)["ledger_age_s"] > 600
    bad.write_text(json.dumps({"month_bytes": 1}), encoding="utf-8")
    assert usage_check.read(bad, NOW) == usage_check.MISSING


def test_usage_main_prints_measures(tmp_path, capsys):
    p = tmp_path / "usage.json"
    p.write_text(json.dumps({"updated": dt.datetime.now().isoformat()}), encoding="utf-8")
    assert usage_check.main(["report", str(p)]) == 0
    names = [line.split(" = ")[0] for line in capsys.readouterr().out.splitlines()]
    assert names == ["over_cap_mb", "ledger_age_s", "backup_mb_month"]


def test_tray_running_matches_only_the_tray_script():
    lines = (
        r'"C:\py\pythonw.exe" "C:\Program Files\pathswitch\scripts\tray.py"'
        "\n"
        r'"C:\py\python.exe" "C:\Program Files\pathswitch\scripts\watcher.py"'
    )
    assert tray_check.tray_running(lines) == 1
    assert tray_check.tray_running(r'"C:\py\python.exe" C:\other\tray.py') == 0
    assert tray_check.tray_running("") == 0


def test_status_age():
    assert tray_check.status_age({"time": "2026-12-13T21:59:50"}, NOW) == 10.0
    assert tray_check.status_age({"time": "2026-12-13T22:00:10"}, NOW) == 0.0
