import pytest

from pathswitch.pathquality import PathStats, PathWindow, Policy, Selector, alive, percentile

P = Policy()


def st(p90, loss=0.0, last_ok=None, samples=120):
    return PathStats(samples=samples, loss=loss, p50=p90, p90=p90, last_ok=last_ok)


def live(p90, loss=0.0):
    """Stats whose last reply is always 'now' (filled in by run())."""
    return ("live", p90, loss)


def dead():
    return ("dead",)


def materialise(spec, t):
    if spec[0] == "live":
        return st(spec[1], spec[2], last_ok=t)
    return st(None, 1.0, last_ok=-1000.0)


def run(sel, start, end, paths, primary, tunnel_silent=0.0, step=1.0):
    """Feed the same paths every `step` seconds; return the first change seen."""
    t = start
    while t <= end:
        stats = {k: materialise(v(t) if callable(v) else v, t) for k, v in paths.items()}
        silent = tunnel_silent(t) if callable(tunnel_silent) else tunnel_silent
        current, reason = sel.decide(t, stats, primary, silent)
        if reason:
            return t, current, reason
        t += step
    return None


# ---- percentile / window ----


def test_percentile_picks_nearest_rank():
    assert percentile([10, 20, 30, 40, 50], 50) == 30
    assert percentile([10, 20, 30, 40, 50], 90) == 50
    assert percentile([7], 90) == 7


def test_percentile_rejects_empty():
    with pytest.raises(ValueError):
        percentile([], 50)


def test_window_trims_and_counts_loss():
    w = PathWindow(window_s=10)
    w.add(0.0, 50.0)
    w.add(5.0, None)
    w.add(12.0, 60.0)  # trims t=0
    s = w.stats(12.0)
    assert s.samples == 2
    assert s.loss == 0.5
    assert s.last_ok == 12.0


def test_window_clear_forgets_last_reply():
    w = PathWindow(window_s=10)
    w.add(1.0, 40.0)
    w.clear()
    assert w.stats(1.0).samples == 0
    assert w.last_ok is None


def test_score_needs_enough_samples_and_counts_loss():
    assert st(50, samples=10).score(P) is None
    assert st(50, loss=0.02).score(P) == 90.0


def test_alive_uses_last_reply():
    assert alive(st(50, last_ok=9.0), 10.0, 2.0)
    assert not alive(st(50, last_ok=7.0), 10.0, 2.0)
    assert not alive(st(None), 10.0, 2.0)


# ---- outage ----


def test_primary_outage_moves_to_live_backup_at_once():
    sel = Selector(P)
    res = run(sel, 0, 10, {"Ethernet": dead(), "Wi-Fi": live(80)}, "Ethernet")
    assert res is not None
    assert res[1] == "Wi-Fi"
    assert "outage" in res[2]


def test_outage_with_no_live_alternative_stays():
    sel = Selector(P)
    assert run(sel, 0, 10, {"Ethernet": dead(), "Wi-Fi": dead()}, "Ethernet") is None
    assert sel.current is None


def test_backup_outage_returns_to_live_primary():
    sel = Selector(P, current="Wi-Fi")
    res = run(sel, 0, 10, {"Ethernet": live(50), "Wi-Fi": dead()}, "Ethernet")
    assert res[1] is None


def test_backup_outage_prefers_primary_over_better_third():
    sel = Selector(P, current="Phone")
    res = run(sel, 0, 5, {"Hotel": live(90), "Phone": dead(), "USB": live(40)}, "Hotel")
    assert res[1] is None


def test_outage_with_dead_primary_picks_best_live_backup():
    sel = Selector(P)
    res = run(sel, 0, 5, {"Hotel": dead(), "Phone": live(90), "USB": live(40)}, "Hotel")
    assert res[1] == "USB"


# ---- quality ----


def test_a_steady_main_network_is_left_for_a_much_faster_one():
    """Regression 2026-12-16: Rogers at 56 ms, Wi-Fi at 12, and the game stayed on Rogers."""
    res = run(Selector(P), 0, 200, {"Ethernet": live(56), "Wi-Fi": live(12)}, "Ethernet")
    assert res is not None and res[1] == "Wi-Fi"


def test_small_difference_never_switches():
    sel = Selector(P)
    assert run(sel, 0, 600, {"Ethernet": live(80), "Wi-Fi": live(60)}, "Ethernet") is None


def test_clear_gain_switches_after_hold_and_dwell():
    sel = Selector(P)
    res = run(sel, 0, 600, {"Ethernet": live(200), "Wi-Fi": live(60)}, "Ethernet")
    assert res is not None
    t, current, reason = res
    assert current == "Wi-Fi"
    assert t >= P.min_dwell_s
    assert "better" in reason


def test_gain_must_hold_continuously():
    sel = Selector(P, since=-1000)
    flapping = lambda t: live(200) if int(t) % 10 < 5 else live(60)
    assert run(sel, 0, 300, {"Ethernet": flapping, "Wi-Fi": live(60)}, "Ethernet") is None


def test_margin_alone_is_not_enough_without_ratio():
    # 300 vs 240: 60 ms better but only 20% better.
    sel = Selector(P, since=-1000)
    assert run(sel, 0, 300, {"Ethernet": live(300), "Wi-Fi": live(240)}, "Ethernet") is None


def test_quality_picks_best_of_many():
    sel = Selector(P, since=-1000)
    res = run(sel, 0, 100, {"Hotel": live(250), "Phone": live(100), "USB": live(50)}, "Hotel")
    assert res[1] == "USB"


def test_backup_to_backup_on_quality():
    sel = Selector(P, current="Phone", since=-1000)
    res = run(sel, 0, 100, {"Hotel": live(400), "Phone": live(200), "USB": live(50)}, "Hotel")
    assert res[1] == "USB"


# ---- return ----


def test_returns_to_primary_when_good_enough_for_a_minute():
    sel = Selector(P, current="Wi-Fi")
    res = run(sel, 0, 200, {"Ethernet": live(70), "Wi-Fi": live(60)}, "Ethernet")
    t, current, _ = res
    assert current is None
    assert t >= P.return_hold_s


def test_does_not_return_while_primary_still_worse():
    sel = Selector(P, current="Wi-Fi")
    assert run(sel, 0, 300, {"Ethernet": live(100), "Wi-Fi": live(60)}, "Ethernet") is None


# ---- network changes ----


def test_backup_disappearing_returns_home():
    sel = Selector(P, current="Wi-Fi")
    current, reason = sel.decide(1.0, {"Ethernet": st(50, last_ok=1.0)}, "Ethernet")
    assert current is None
    assert "gone" in reason


def test_backup_becoming_primary_drops_override():
    sel = Selector(P, current="Wi-Fi")
    current, reason = sel.decide(1.0, {"Wi-Fi": st(50, last_ok=1.0)}, "Wi-Fi")
    assert current is None
    assert "primary" in reason


def test_no_networks_at_all_changes_nothing():
    sel = Selector(P)
    assert sel.decide(1.0, {}, None) == (None, None)


# ---- tunnel blocked ----


def test_tunnel_blocked_moves_off_and_bans_path():
    sel = Selector(P, since=-100)
    res = run(sel, 0, 10, {"Hotel": live(50), "Phone": live(90)}, "Hotel", tunnel_silent=10.0)
    assert res[1] == "Phone"
    assert "tunnel blocked" in res[2]
    # The banned primary is not returned to even though it scores better.
    sel.since = -1000
    assert run(sel, 11, 200, {"Hotel": live(50), "Phone": live(90)}, "Hotel") is None


def test_ban_expires():
    sel = Selector(P, since=-100)
    run(sel, 0, 1, {"Hotel": live(50), "Phone": live(90)}, "Hotel", tunnel_silent=10.0)
    res = run(sel, P.ban_s + 1, P.ban_s + 200, {"Hotel": live(50), "Phone": live(90)}, "Hotel")
    assert res[1] is None


def test_tunnel_silence_right_after_a_switch_is_not_blamed_on_new_path():
    sel = Selector(P, since=0.0)
    assert (
        run(
            sel,
            0,
            P.tunnel_dead_s - 1,
            {"Hotel": live(50), "Phone": live(90)},
            "Hotel",
            tunnel_silent=100.0,
        )
        is None
    )


def test_tunnel_silence_of_a_few_seconds_at_game_start_is_not_blocked():
    # Regression, 2026-12-13: four seconds after a game started, a tunnel reply ~5 s
    # old (the idle check's) was read as a blocked tunnel and the game left Ethernet.
    sel = Selector(P, since=0.0)
    assert (
        run(
            sel,
            0,
            6,
            {"Ethernet": live(50), "Wi-Fi": live(90)},
            "Ethernet",
            tunnel_silent=lambda t: 5.0 + t,
        )
        is None
    )


def test_tunnel_blocked_with_nowhere_to_go_stays():
    sel = Selector(P, since=-100)
    assert run(sel, 0, 10, {"Hotel": live(50)}, "Hotel", tunnel_silent=10.0) is None


# ---- wary: the primary keeps spiking (2026-12-14) ----


def test_wary_leaves_a_spiking_primary_within_seconds():
    # Calm, the same spike waits out the 20 s hold; wary, it moves after 3 s.
    calm = run(
        Selector(P, since=-1000), 0, 60, {"Ethernet": live(200), "Wi-Fi": live(70)}, "Ethernet"
    )
    wary = run(
        Selector(P, since=-1000, wary=True),
        0,
        60,
        {"Ethernet": live(200), "Wi-Fi": live(70)},
        "Ethernet",
    )
    assert calm[0] >= P.switch_hold_s
    assert wary[0] <= P.wary_hold_s + 1
    assert wary[1] == "Wi-Fi"


def test_wary_leaves_soon_after_coming_back():
    # Back on the primary 30 s ago: calm waits out the 120 s dwell, wary does not.
    paths = {"Ethernet": live(200), "Wi-Fi": live(70)}
    assert run(Selector(P, since=-30), 0, 60, paths, "Ethernet") is None
    assert run(Selector(P, since=-30, wary=True), 0, 60, paths, "Ethernet") is not None


def test_wary_comes_back_only_after_five_good_minutes():
    paths = {"Ethernet": live(70), "Wi-Fi": live(60)}
    t, current, _ = run(Selector(P, current="Wi-Fi", wary=True), 0, 600, paths, "Ethernet")
    assert current is None
    assert t >= P.wary_return_hold_s


def test_timing_follows_wary():
    assert Selector(P).timing() == (P.switch_hold_s, P.min_dwell_s, P.return_hold_s)
    assert Selector(P, wary=True).timing() == (
        P.wary_hold_s,
        P.wary_dwell_s,
        P.wary_return_hold_s,
    )
