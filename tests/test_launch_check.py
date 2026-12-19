import datetime as dt

from scriptload import load_script

launch_check = load_script("launch_check", "checks/launch_check.py")

SINCE = dt.datetime(2026, 12, 14, 0, 0, 0)
DIRECT_OK = (
    "2026-12-14 02:30:00.123 LAUNCH direct (pid [1]): "
    "main network over the last 30 min: 0 bad spell(s), usually 50 ms"
)
DIRECT_SPIKY = (
    "2026-12-14 03:00:00.000 LAUNCH direct (pid [2]): "
    "main network over the last 30 min: 1 bad spell(s), usually 50 ms"
)
DIRECT_SHORT = (
    "2026-12-14 03:10:00.000 LAUNCH direct (pid [3]): "
    "main network over the last 4 min: 0 bad spell(s), usually 50 ms"
)
RELAY = (
    "2026-12-14 04:00:00.000 LAUNCH relay (pid [4]): "
    "main network over the last 30 min: 3 bad spell(s), usually 52 ms"
)
OLD = DIRECT_SPIKY.replace("2026-12-14 03", "2026-12-13 03")


def test_measure_counts_launches_and_direct_ones():
    m = launch_check.measure([DIRECT_OK, RELAY, "unrelated line"], SINCE)
    assert m == {
        "launches": 2,
        "direct_launches": 1,
        "direct_when_unsteady": 0,
        "relay_when_steady": 0,
    }


def test_relay_on_a_steady_main_network_is_counted():
    """The launch-mode owner's symptom: the relay's 20 ms paid while Rogers was steady."""
    steady = DIRECT_OK.replace("LAUNCH direct", "LAUNCH relay")
    short = DIRECT_SHORT.replace("LAUNCH direct", "LAUNCH relay")
    m = launch_check.measure([steady, short, RELAY], SINCE)
    assert m["relay_when_steady"] == 1
    assert m["direct_launches"] == 0


def test_direct_after_a_spell_or_on_short_history_is_unsteady():
    m = launch_check.measure([DIRECT_SPIKY, DIRECT_SHORT], SINCE)
    assert m["direct_when_unsteady"] == 2


def test_lines_before_the_window_are_ignored():
    assert launch_check.measure([OLD], SINCE)["launches"] == 0


def test_read_missing_log_reports_no_launches(tmp_path):
    assert launch_check.read(tmp_path, SINCE)["launches"] == 0


def test_read_and_main_report_from_the_log(tmp_path, capsys):
    (tmp_path / "pathswitch.log").write_text(DIRECT_OK + "\n" + RELAY + "\n", encoding="utf-8")
    assert launch_check.read(tmp_path, SINCE)["launches"] == 2
    assert launch_check.main(["report", str(tmp_path), "--days", "100000"]) == 0
    assert "launches = 2" in capsys.readouterr().out
