"""Whether a game session runs direct or through the relay, from the main network's history.

Pure logic, stdlib only (see pathquality.py).

The relay costs about 20 ms on every packet: it sits in Montreal, off the straight line to
the game's servers (2026-12-13: 31-36 ms direct, 55 ms through it). What it buys is
failover. Moving a game that is already connected between the direct path and the relay
changes the address its server sees and disconnects it, so the choice is made once, when
the game starts. By default it is always the relay. Until 2026-12-16 it was ``auto``, and
twice that stranded D2R on a main network that had looked steady (45 ms, spikes to 170)
beside a backup at 8 ms, which through the relay is also the faster way. In ``auto``:

  * **direct** when the main network has been steady for the last half hour: the fastest
    route, with no failover for that session;
  * **relay** otherwise, or with less than ten minutes measured (just after boot): slower,
    but the game moves to another network without disconnecting.

The same history drives the selector's *wary* mode (pathquality.Policy): once the main
network has had two bad spells in the half hour, a routed game leaves it within seconds
instead of twenty, and comes back only after five good minutes.

The watcher probes the main network once a second while no routed game runs, and four
times a second during one; ``assess`` reads those samples.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from pathswitch.pathquality import percentile

HISTORY_S = 1800.0  # how far back the main network is judged
MIN_HISTORY_S = 600.0  # less measured than this, and a launch goes through the relay
BUCKET_S = 10.0  # the history is judged in slices this long
MIN_BUCKET_SAMPLES = 3  # a slice with fewer probes is not judged
SPIKE_MS = 60.0  # a slice whose median is this far above the usual is bad
BAD_LOSS = 0.2  # a slice losing this share of its probes is bad (2 s of 10 at idle)
WARY_SPELLS = 2  # this many bad spells in the history make the selector quick

AUTO, RELAY = "auto", "relay"  # launch modes in config.json
DIRECT = "direct"  # a session's path, beside RELAY

Sample = tuple[float, float | None]  # (time, rtt in ms, None when lost)


@dataclass(frozen=True)
class Assessment:
    covered_s: float  # from the oldest sample in the history to now
    spells: int  # runs of bad slices
    usual_ms: float | None  # the median round trip over the history

    @property
    def steady(self) -> bool:
        return self.covered_s >= MIN_HISTORY_S and self.spells == 0

    @property
    def wary(self) -> bool:
        return self.spells >= WARY_SPELLS

    def describe(self) -> str:
        usual = "no replies" if self.usual_ms is None else f"usually {self.usual_ms:.0f} ms"
        return (
            f"main network over the last {self.covered_s / 60:.0f} min: "
            f"{self.spells} bad spell(s), {usual}"
        )


def _bad(rtts: list[float | None], usual: float | None) -> bool:
    ok = sorted(r for r in rtts if r is not None)
    if not ok or (len(rtts) - len(ok)) / len(rtts) >= BAD_LOSS:
        return True
    return usual is not None and percentile(ok, 50) > usual + SPIKE_MS


def assess(samples: Iterable[Sample], now: float) -> Assessment:
    """Judge the main network over the last HISTORY_S from its probe samples."""
    recent = [(t, r) for t, r in samples if 0 <= now - t <= HISTORY_S]
    if not recent:
        return Assessment(0.0, 0, None)
    ok = sorted(r for _, r in recent if r is not None)
    usual = percentile(ok, 50) if ok else None
    buckets: dict[int, list[float | None]] = {}
    for t, r in recent:
        buckets.setdefault(int(t // BUCKET_S), []).append(r)
    spells = 0
    last_bad: int | None = None
    for key in sorted(buckets):
        rtts = buckets[key]
        if len(rtts) < MIN_BUCKET_SAMPLES or not _bad(rtts, usual):
            continue
        if last_bad != key - 1:
            spells += 1
        last_bad = key
    return Assessment(now - min(t for t, _ in recent), spells, usual)


def launch_path(assessment: Assessment, mode: str) -> str:
    """DIRECT or RELAY for a game starting now. Only ``auto`` ever goes direct."""
    return DIRECT if mode == AUTO and assessment.steady else RELAY


@dataclass
class Health:
    """The main network's latest assessment, and the log line when wary mode changes."""

    last: Assessment = Assessment(0.0, 0, None)

    def update(self, samples: Iterable[Sample], now: float) -> str | None:
        before = self.last.wary
        self.last = assess(samples, now)
        if self.last.wary == before:
            return None
        if self.last.wary:
            return f"WARY: {self.last.describe()}: a routed game leaves it within seconds"
        return f"WARY off: {self.last.describe()}"
