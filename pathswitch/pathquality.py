"""Path quality measurement and the choice of which network carries the game's tunnel.

Pure logic only: no I/O, no clock reads. The watcher feeds it probe results per network
and the current time, and acts on the path it returns. Stdlib only, because the watcher
runs as SYSTEM under a bare interpreter with no virtualenv.

A *path* is one network this PC is connected to (an adapter with a default gateway):
home Ethernet, a hotel's Wi-Fi, a phone on USB tethering, a second Wi-Fi adapter. The
*primary* is the one Windows itself uses for everything (lowest metric). The tunnel
follows the primary unless another path earns the game, and everything else on the PC
always stays on the primary, so data-heavy traffic never touches a backup network.

What is compared is the round trip from this PC to the relay over each path. The relay's
onward leg to the game server is identical either way, so it cancels out.

Rules, in order of precedence:

1. Tunnel blocked: the active path answers pings but the tunnel has been silent for
   ``tunnel_dead_s`` (a network that drops WireGuard's UDP, as some hotels do). Move to
   another live path and keep off this one for ``ban_s``. A blocking network blocks for
   good, so this rule can wait out a glitch; a network that actually drops is the
   outage rule's, two seconds.
2. Outage: the active path has had no reply for ``outage_s``. Move at once, to the
   primary when it is alive, else to the best live path.
3. Return: on a backup, go back to the primary once it is within ``return_margin_ms``
   of the backup continuously for ``return_hold_s``. The primary is preferred whenever
   it is good enough.
4. Quality: another path is clearly better, on both an absolute margin and a ratio,
   continuously for ``switch_hold_s``, and the current path has been held at least
   ``min_dwell_s``. A few milliseconds never moves the game.

*Wary* (``Selector.wary``, set by the watcher from pathswitch.launchmode): the primary
has had bad spells in the last half hour. Rule 4 then waits ``wary_hold_s`` instead of
``switch_hold_s`` and ``wary_dwell_s`` instead of ``min_dwell_s``, and rule 3 waits
``wary_return_hold_s``: on a night when Rogers spiked to 130-220 ms every 10-15 minutes
(2026-12-14) the game sat out 20 s of every spike, and leaving fast is only safe if
coming back is slow.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Policy:
    window_s: float = 30.0
    min_samples: int = 40
    loss_ms_per_pct: float = 20.0
    outage_s: float = 2.0
    alive_s: float = 5.0
    # 50 until 2026-12-16: Rogers at 56 beside Wi-Fi at 12 kept the game on Rogers.
    switch_margin_ms: float = 25.0
    switch_ratio: float = 0.6
    switch_hold_s: float = 20.0
    return_margin_ms: float = 15.0
    return_hold_s: float = 60.0
    min_dwell_s: float = 120.0
    tunnel_dead_s: float = 8.0
    ban_s: float = 300.0
    wary_hold_s: float = 3.0
    wary_dwell_s: float = 10.0
    wary_return_hold_s: float = 300.0


@dataclass(frozen=True)
class PathStats:
    samples: int
    loss: float  # fraction 0..1
    p50: float | None
    p90: float | None
    last_ok: float | None  # time of the newest reply

    def score(self, policy: Policy) -> float | None:
        """Lower is better: p90 latency plus a penalty per percent of loss."""
        if self.samples < policy.min_samples or self.p90 is None:
            return None
        return self.p90 + self.loss * 100.0 * policy.loss_ms_per_pct


def percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        raise ValueError("no values")
    k = max(0, min(len(sorted_values) - 1, round(pct / 100.0 * (len(sorted_values) - 1))))
    return sorted_values[k]


@dataclass
class PathWindow:
    """Rolling window of probe results: (time, rtt_ms) with rtt None for a lost probe."""

    window_s: float
    samples: deque[tuple[float, float | None]] = field(default_factory=deque)
    last_ok: float | None = None

    def add(self, t: float, rtt: float | None) -> None:
        self.samples.append((t, rtt))
        if rtt is not None:
            self.last_ok = t
        self.trim(t)

    def trim(self, now: float) -> None:
        while self.samples and self.samples[0][0] < now - self.window_s:
            self.samples.popleft()

    def clear(self) -> None:
        self.samples.clear()
        self.last_ok = None

    def stats(self, now: float) -> PathStats:
        self.trim(now)
        n = len(self.samples)
        ok = sorted(r for _, r in self.samples if r is not None)
        loss = (n - len(ok)) / n if n else 0.0
        return PathStats(
            samples=n,
            loss=loss,
            p50=percentile(ok, 50) if ok else None,
            p90=percentile(ok, 90) if ok else None,
            last_ok=self.last_ok,
        )


def alive(stats: PathStats, now: float, within_s: float) -> bool:
    return stats.last_ok is not None and now - stats.last_ok <= within_s


def _rank(stats: PathStats, policy: Policy) -> float:
    s = stats.score(policy)
    return float("inf") if s is None else s


# (current, reason): reason is None when nothing changed.
Decision = tuple[str | None, str | None]


@dataclass(frozen=True)
class _View:
    """One decision's inputs, resolved once: the active path and its rivals."""

    now: float
    primary: str | None
    act: str
    a: PathStats
    others: dict[str, PathStats]
    on_path_s: float


@dataclass
class Selector:
    """Holds the chosen path and the timers behind the hysteresis.

    ``current`` is None while the tunnel follows the primary (no override route), or the
    name of the backup path it is pinned to.
    """

    policy: Policy = field(default_factory=Policy)
    current: str | None = None
    since: float = 0.0
    wary: bool = False
    _better_since: float | None = None
    _ok_since: float | None = None
    _banned: dict[str, float] = field(default_factory=dict)

    def active(self, primary: str | None) -> str | None:
        return self.current if self.current is not None else primary

    def timing(self) -> tuple[float, float, float]:
        """(switch hold, dwell, return hold) in seconds: quicker to leave when wary."""
        p = self.policy
        if self.wary:
            return p.wary_hold_s, p.wary_dwell_s, p.wary_return_hold_s
        return p.switch_hold_s, p.min_dwell_s, p.return_hold_s

    def banned(self, now: float) -> set[str]:
        self._banned = {k: until for k, until in self._banned.items() if until > now}
        return set(self._banned)

    def decide(
        self,
        now: float,
        paths: dict[str, PathStats],
        primary: str | None,
        tunnel_silent_s: float = 0.0,
    ) -> tuple[str | None, str | None]:
        """Return (current, reason): reason is None when nothing changed.

        ``paths`` holds every usable network by name, the primary among them.
        ``tunnel_silent_s`` is how long the tunnel itself has gone without a reply.
        """
        if (gone := self._current_invalid(now, paths, primary)) is not None:
            return gone
        act = self.active(primary)
        if act is None or act not in paths:
            return self.current, None
        banned = self.banned(now)
        v = _View(
            now=now,
            primary=primary,
            act=act,
            a=paths[act],
            others={k: s for k, s in paths.items() if k != act and k not in banned},
            on_path_s=now - self.since,
        )
        if (r := self._tunnel_blocked(v, tunnel_silent_s)) is not None:
            return r
        if (r := self._outage(v)) is not None:
            return r
        if (r := self._return_to_primary(v)) is not None:
            return r
        return self._quality(v)

    def _current_invalid(
        self, now: float, paths: dict[str, PathStats], primary: str | None
    ) -> Decision | None:
        """Rule 0: the pinned backup vanished or is now the primary itself."""
        if self.current is not None and self.current not in paths:
            return self._set(None, now, f"{self.current} gone")
        if self.current is not None and self.current == primary:
            return self._set(None, now, f"{primary} became the primary")
        return None

    def _tunnel_blocked(self, v: _View, tunnel_silent_s: float) -> Decision | None:
        """Rule 1: the path answers but the tunnel over it does not."""
        p = self.policy
        if min(tunnel_silent_s, v.on_path_s) < p.tunnel_dead_s:
            return None
        if not alive(v.a, v.now, p.outage_s):
            return None
        target = self._best_alive(v.now, v.others, v.primary)
        if target is None:
            return None
        self._banned[v.act] = v.now + p.ban_s
        return self._switch(target, v.primary, v.now, f"tunnel blocked on {v.act}")

    def _outage(self, v: _View) -> Decision | None:
        """Rule 2: the active path stopped answering."""
        if alive(v.a, v.now, self.policy.outage_s):
            return None
        target = self._best_alive(v.now, v.others, v.primary)
        if target is None:
            return self.current, None
        return self._switch(target, v.primary, v.now, f"{v.act} outage")

    def _return_to_primary(self, v: _View) -> Decision | None:
        """Rule 3: on a backup, go home once the primary has been good enough for long."""
        if self.current is None or v.primary not in v.others:
            return None
        p = self.policy
        prim = v.others[v.primary]
        ps, cs = prim.score(p), v.a.score(p)
        good_enough = (
            ps is not None
            and alive(prim, v.now, p.outage_s)
            and (cs is None or ps <= cs + p.return_margin_ms)
        )
        if not good_enough:
            self._ok_since = None
            return None
        self._better_since = None
        if self._ok_since is None:
            self._ok_since = v.now
        if v.now - self._ok_since >= self.timing()[2]:
            return self._set(None, v.now, f"{v.primary} good again: {ps:.0f} vs {cs}")
        return self.current, None

    def _quality(self, v: _View) -> Decision:
        """Rule 4: another path clearly better, for long enough, after the dwell time."""
        p = self.policy
        cs = v.a.score(p)
        scored = [(s, k) for k, st in v.others.items() if (s := st.score(p)) is not None]
        if cs is None or not scored:
            self._better_since = None
            return self.current, None
        best_score, best = min(scored)
        if cs - best_score < p.switch_margin_ms or best_score > cs * p.switch_ratio:
            self._better_since = None
            return self.current, None
        if self._better_since is None:
            self._better_since = v.now
        hold, dwell, _ = self.timing()
        if v.now - self._better_since >= hold and v.on_path_s >= dwell:
            return self._switch(
                best, v.primary, v.now, f"{best} better: {v.act} {cs:.0f} vs {best_score:.0f}"
            )
        return self.current, None

    def _best_alive(
        self, now: float, candidates: dict[str, PathStats], primary: str | None
    ) -> str | None:
        live = {k: v for k, v in candidates.items() if alive(v, now, self.policy.alive_s)}
        if not live:
            return None
        if primary in live:
            return primary
        return min(live, key=lambda k: (_rank(live[k], self.policy), k))

    def _switch(
        self, target: str, primary: str | None, now: float, reason: str
    ) -> tuple[str | None, str]:
        return self._set(None if target == primary else target, now, reason)

    def _set(self, current: str | None, now: float, reason: str) -> tuple[str | None, str]:
        self.current = current
        self.since = now
        self._better_since = self._ok_since = None
        return current, reason
