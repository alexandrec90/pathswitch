import csv
import datetime as dt

from scriptload import load_script

path_check = load_script("path_check", "checks/path_check.py")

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
    assert out == [
        "game_minutes = 1",
        "worse_minutes_pct = 0.0",
        "networks_seen = 2",
        "switches = 0",
        "small_switches = 0",
    ]


def test_rogers_at_45_beside_a_hotspot_at_8_is_clearly_worse():
    """The always-protected owner's symptom, which the old 50 ms margin let pass."""
    rows = [row("t1", "Ethernet", True, "45"), row("t1", "Wi-Fi", False, "8")]
    assert path_check.judge(rows) == (1, 1, 2)


def test_a_small_difference_is_not_clearly_worse():
    assert not path_check.clearly_worse(60.0, 40.0)  # 20 ms apart
    assert not path_check.clearly_worse(140.0, 110.0)  # 30 ms, but not 40% lower
    assert path_check.clearly_worse(142.0, 80.0)


SINCE = dt.datetime(2026, 12, 16, 0, 0)


def test_switches_counts_moves_and_the_small_ones():
    lines = [
        "2026-12-16 21:16:13.673 PATH -> Wi-Fi (Wi-Fi better: Ethernet 59 vs 15)",
        "2026-12-16 22:03:05.849 PATH -> Wi-Fi (Wi-Fi better: Ethernet 70 vs 50)",
        "2026-12-16 22:04:22.897 PATH -> Ethernet (primary) (Ethernet good again: 74 vs 85.0)",
        "2026-12-16 23:04:47.273 PATH -> Wi-Fi (Ethernet outage)",
        "2026-12-15 22:30:24.066 PATH -> Wi-Fi (Wi-Fi better: Ethernet 61 vs 60)",
        "garbage",
    ]
    assert path_check.switches(lines, SINCE) == (2, 1)


def test_main_reads_switches_from_the_log(tmp_path, capsys):
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    (tmp_path / "pathswitch.log").write_text(
        f"{stamp}.000 PATH -> Hotel (Hotel better: Phone 80 vs 70)\n", encoding="utf-8"
    )
    path_check.main(["report", str(tmp_path)])
    out = capsys.readouterr().out
    assert "switches = 1" in out
    assert "small_switches = 1" in out


def test_main_with_no_data_reports_failure_values(tmp_path, capsys):
    path_check.main(["report", str(tmp_path)])
    assert "worse_minutes_pct = 100.0" in capsys.readouterr().out
