from pathswitch import launchmode
from pathswitch.launchmode import DIRECT, RELAY, Assessment, Health, assess, launch_path


def steady(start: float, end: float, rtt: float = 50.0) -> list:
    """Idle probing: one reply a second."""
    return [(float(t), rtt) for t in range(int(start), int(end))]


def test_a_steady_half_hour_launches_direct():
    a = assess(steady(0, 1800), 1800.0)
    assert a.spells == 0
    assert a.usual_ms == 50.0
    assert a.steady
    assert launch_path(a, "auto") == DIRECT


def test_not_enough_history_launches_through_the_relay():
    # Just after boot: five minutes measured is not enough to trust the network.
    a = assess(steady(0, 300), 300.0)
    assert not a.steady
    assert launch_path(a, "auto") == RELAY


def test_relay_mode_never_goes_direct():
    assert launch_path(assess(steady(0, 1800), 1800.0), "relay") == RELAY


def test_a_latency_spell_like_2026_12_14_launches_through_the_relay():
    # Rogers that night: ~50 ms, then a couple of minutes at 130-220 ms.
    samples = steady(0, 900) + steady(900, 1020, rtt=180.0) + steady(1020, 1800)
    a = assess(samples, 1800.0)
    assert a.spells == 1
    assert launch_path(a, "auto") == RELAY
    assert not a.wary


def test_a_two_second_outage_counts_as_a_spell():
    samples = [(t, None if t in (600.0, 601.0) else r) for t, r in steady(0, 1800)]
    assert assess(samples, 1800.0).spells == 1


def test_a_single_lost_probe_is_not_a_spell():
    samples = [(t, None if t == 600.0 else r) for t, r in steady(0, 1800)]
    assert assess(samples, 1800.0).spells == 0


def test_two_separate_spells_make_the_selector_wary():
    samples = (
        steady(0, 400) + steady(400, 460, 200.0) + steady(460, 1200) + steady(1200, 1240, 200.0)
    )
    samples += steady(1240, 1800)
    a = assess(samples, 1800.0)
    assert a.spells == 2
    assert a.wary


def test_spells_older_than_the_history_are_forgotten():
    samples = steady(0, 100, 300.0) + steady(100, 2000)
    assert assess(samples, 2000.0).spells == 0


def test_no_samples_is_not_steady():
    a = assess([], 10.0)
    assert a == Assessment(0.0, 0, None)
    assert not a.steady
    assert "no replies" in a.describe()


def test_describe_names_the_minutes_and_spells():
    assert assess(steady(0, 1800), 1800.0).describe() == (
        "main network over the last 30 min: 0 bad spell(s), usually 50 ms"
    )


def test_health_logs_only_when_wary_changes():
    h = Health()
    calm = steady(0, 1800)
    assert h.update(calm, 1800.0) is None
    rough = steady(0, 400) + steady(400, 460, 200.0) + steady(460, 1200)
    rough += steady(1200, 1240, 200.0) + steady(1240, 1800)
    msg = h.update(rough, 1800.0)
    assert msg is not None
    assert msg.startswith("WARY:")
    assert h.update(rough, 1800.0) is None
    off = h.update(calm, 1800.0)
    assert off is not None
    assert off.startswith("WARY off")


def test_constants_are_consistent():
    assert launchmode.MIN_HISTORY_S < launchmode.HISTORY_S
    assert launchmode.AUTO != launchmode.RELAY
