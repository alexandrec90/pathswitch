import csv
import datetime as dt

from scriptload import load_script

game_check = load_script("game_check", "checks/game_check.py")

T0 = dt.datetime(2026, 12, 18, 20, 0, 0)


def rows(*servers: str, start: dt.datetime = T0) -> list[dict]:
    return [
        {"time": (start + dt.timedelta(seconds=i)).isoformat(timespec="seconds"), "servers": s}
        for i, s in enumerate(servers)
    ]


def test_best_answering_server_is_the_second_latency():
    out = game_check.seconds(rows("1.1.1.1=50 2.2.2.2=30", "1.1.1.1=-1 2.2.2.2=40"))
    assert [ms for _, ms in out] == [30, 40]


def test_a_server_that_never_answers_is_left_out():
    """Some D2R servers block ICMP all day; their -1 is no stall."""
    out = game_check.seconds(rows("9.9.9.9=-1 1.1.1.1=50", "9.9.9.9=-1"))
    assert [ms for _, ms in out] == [50]


def test_no_answering_server_is_a_lost_second():
    out = game_check.seconds(rows("1.1.1.1=50", "1.1.1.1=-1", "", "junk=x"))
    assert [ms for _, ms in out] == [50, None]


def test_rows_with_bad_times_are_skipped():
    assert game_check.seconds([{"time": "nope", "servers": "1.1.1.1=5"}]) == []


def test_measure_counts_stalls_of_two_seconds_or_more():
    t = [T0 + dt.timedelta(seconds=i) for i in range(10)]
    ms = [30, None, 30, 200, None, 30, 30, 160, 170, 180]  # one 1 s blip, two stalls
    m = game_check.measure(list(zip(t, ms, strict=True)))
    assert m["play_minutes"] == 10 / 60
    assert m["stall_pct"] == 60.0
    assert m["stalls_per_hour"] == 2 / (10 / 3600)
    assert m["game_rtt_p50_ms"] == 95.0  # median of the eight answers


def test_a_gap_in_sampling_breaks_a_run():
    samples = [(T0, None), (T0 + dt.timedelta(seconds=30), None)]
    assert game_check.measure(samples)["stalls_per_hour"] == 0.0


def test_nothing_measured_prints_failing_values():
    m = game_check.measure([])
    assert m["play_minutes"] == 0.0
    assert m["game_rtt_p50_ms"] == game_check.UNMEASURED
    assert m["stall_pct"] == game_check.UNMEASURED
    assert m["stalls_per_hour"] == game_check.UNMEASURED


def test_all_lost_has_no_median():
    m = game_check.measure([(T0, None)])
    assert m["game_rtt_p50_ms"] == game_check.UNMEASURED
    assert m["stall_pct"] == 100.0


def write(path, data):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["time", "inet_ms", "router_ms", "servers"])
        w.writeheader()
        w.writerows(data)


def test_read_filters_by_day_and_main_prints(tmp_path, capsys):
    today = dt.date.today()
    now = dt.datetime.combine(today, dt.time(12))
    old = today - dt.timedelta(days=30)
    write(tmp_path / f"d2r-{today.isoformat()}.csv", rows("1.1.1.1=40", start=now))
    write(tmp_path / f"d2r-{old.isoformat()}.csv", rows("1.1.1.1=-1 2.2.2.2=9"))
    write(tmp_path / "d2r-notes.csv", rows("1.1.1.1=1"))
    assert [ms for _, ms in game_check.read(tmp_path, today - dt.timedelta(days=1))] == [40]
    assert game_check.main(["report", str(tmp_path), "--days", "1"]) == 0
    names = [line.split(" = ")[0] for line in capsys.readouterr().out.splitlines()]
    assert names == ["play_minutes", "game_rtt_p50_ms", "stall_pct", "stalls_per_hour"]
