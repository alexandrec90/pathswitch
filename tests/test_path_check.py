import csv
import datetime as dt
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("path_check", ROOT / "checks" / "path_check.py")
path_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(path_check)

FIELDS = ["time", "path", "active", "primary", "n", "loss", "p50", "p90"]


def row(t, path, active, p90, loss="0.000", n="120"):
    return {
        "time": t,
        "path": path,
        "active": "1" if active else "0",
        "primary": "0",
        "n": n,
        "loss": loss,
        "p50": p90,
        "p90": p90,
    }


def test_score_matches_watcher():
    assert path_check.score("120", "0.010", "50") == 70.0
    assert path_check.score("10", "0", "50") is None
    assert path_check.score("", "", "") is None


def test_judge_counts_minutes_on_clearly_worse_network():
    rows = [
        row("t1", "Ethernet", True, "50"),
        row("t1", "Wi-Fi", False, "60"),
        row("t2", "Ethernet", True, "200"),
        row("t2", "Wi-Fi", False, "60"),
    ]
    assert path_check.judge(rows) == (2, 1, 2)


def test_judge_uses_best_of_several_others():
    rows = [
        row("t1", "Hotel", True, "120"),
        row("t1", "Phone", False, "100"),
        row("t1", "USB", False, "60"),
    ]
    assert path_check.judge(rows) == (1, 1, 3)


def test_judge_skips_minutes_with_one_network_or_unmeasured():
    rows = [
        row("t1", "Ethernet", True, "50"),
        row("t2", "Ethernet", True, "50"),
        row("t2", "Wi-Fi", False, "60", n="5"),
    ]
    assert path_check.judge(rows) == (0, 0, 1)


def test_loss_counts_toward_worse():
    rows = [row("t1", "Ethernet", True, "50", loss="0.050"), row("t1", "Wi-Fi", False, "60")]
    assert path_check.judge(rows) == (1, 1, 2)


def write(path, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


def test_read_rows_filters_by_day_and_name(tmp_path):
    today = dt.date.today()
    old = today - dt.timedelta(days=30)
    write(tmp_path / f"pathswitch-{today.isoformat()}.csv", [row("t", "A", True, "50")])
    write(tmp_path / f"pathswitch-{old.isoformat()}.csv", [row("t", "B", True, "50")])
    write(tmp_path / "pathswitch-garbage.csv", [row("t", "C", True, "50")])
    rows = path_check.read_rows(tmp_path, today - dt.timedelta(days=7))
    assert [r["path"] for r in rows] == ["A"]


def test_main_prints_measures(tmp_path, capsys):
    today = dt.date.today().isoformat()
    write(
        tmp_path / f"pathswitch-{today}.csv",
        [row("t1", "Ethernet", True, "50"), row("t1", "Wi-Fi", False, "60")],
    )
    assert path_check.main(["report", str(tmp_path)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["game_minutes = 1", "worse_minutes_pct = 0.0", "networks_seen = 2"]


def test_main_with_no_data_reports_failure_values(tmp_path, capsys):
    path_check.main(["report", str(tmp_path)])
    assert "worse_minutes_pct = 100.0" in capsys.readouterr().out
