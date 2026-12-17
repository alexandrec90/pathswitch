"""Rejoin the owner's phone hotspot when it is in range and Wi-Fi sits idle. Pure logic.

Why (2026-12-14): the hotspot was on and in range, but the PC's Wi-Fi had stayed
disconnected since the night before. With Ethernet up, Windows does not bring Wi-Fi back
on its own, so the watcher had a single network and the game nowhere to fail over to
while Ethernet lost 11-16% of its packets.

Rule, each refresh, for the hotspots listed in config ``hotspots`` (saved Wi-Fi profile
names, which Windows names after the network's SSID), in the owner's order:
  * a Wi-Fi adapter that is ``disconnected`` while a listed hotspot is visible to it
    joins that hotspot (``connect_cmd``);
  * an adapter on any network, or joining one, is left alone: it is never moved off
    hotel Wi-Fi, or off a network the owner picked;
  * a hotspot that is off or out of range is the normal case when travelling: nothing
    is tried and nothing is logged until it appears again;
  * a join that does not take is retried after ``retry_s``, doubling up to
    ``max_retry_s``, and promptly again once the hotspot has been gone and comes back;
  * pathswitch switched off in the tray, or the backup data budget spent: nothing is
    joined.

Networks in config ``last_resort`` are for emergencies (``LastResort``): the neighbour's
Wi-Fi carried D2R on 2026-12-16 while the main network worked and the owner's phone was in
range. One is joined only while a game runs, the main network has stopped answering and no
listed hotspot is in range, and is left as soon as either is back.

The watcher reads ``netsh wlan show interfaces`` and ``show networks``. Stdlib only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

IDLE = "disconnected"
RETRY_S = 60.0
MAX_RETRY_S = 600.0
DOWN_S = 5.0  # the main network silent this long, on top of its 5 s of no replies
BACK_S = 60.0  # the main network answering this long before a last resort is dropped


@dataclass(frozen=True)
class Wlan:
    """One Wi-Fi adapter as ``netsh wlan show interfaces`` reports it."""

    state: str
    ssid: str | None = None


def parse_interfaces(text: str) -> dict[str, Wlan]:
    """{adapter: Wlan} from ``netsh wlan show interfaces``."""
    fields: dict[str, dict[str, str]] = {}
    name = None
    for line in text.splitlines():
        m = re.match(r"\s*(Name|State|SSID)\s*:\s*(.*?)\s*$", line)
        if not m:
            continue
        key, value = m.groups()
        if key == "Name":
            name = value
            fields[name] = {}
        elif name is not None:
            fields[name][key] = value
    return {
        n: Wlan(f.get("State", ""), f.get("SSID") or None)
        for n, f in fields.items()
        if "State" in f
    }


def parse_networks(text: str) -> dict[str, set[str]]:
    """{adapter: visible SSIDs} from ``netsh wlan show networks`` (hidden ones left out)."""
    out: dict[str, set[str]] = {}
    seen: set[str] | None = None
    for line in text.splitlines():
        if m := re.match(r"\s*Interface name\s*:\s*(.*?)\s*$", line):
            seen = out.setdefault(m.group(1), set())
        elif (m := re.match(r"\s*SSID \d+\s*:\s*(.*?)\s*$", line)) and seen is not None:
            if m.group(1):
                seen.add(m.group(1))
    return out


def connect_cmd(adapter: str, profile: str) -> list[str]:
    """argv joining the saved Wi-Fi profile ``profile`` on ``adapter``."""
    return ["netsh", "wlan", "connect", f"name={profile}", f"interface={adapter}"]


def disconnect_cmd(adapter: str) -> list[str]:
    """argv taking ``adapter`` off its Wi-Fi network."""
    return ["netsh", "wlan", "disconnect", f"interface={adapter}"]


class LastResort:
    """When to join a network kept for emergencies, and when to leave it."""

    def __init__(self, names: tuple[str, ...], hotspots: tuple[str, ...]) -> None:
        self.names = names
        self.hotspots = hotspots
        self.main_ok: bool | None = None
        self.since = 0.0  # when main_ok last changed
        self.next_try = 0.0

    def decide(
        self,
        now: float,
        wlans: dict[str, Wlan],
        visible: dict[str, set[str]],
        main_ok: bool,
        needed: bool,
    ) -> list[str] | None:
        """The netsh argv to run now, or None. ``needed``: a game runs and may use a
        backup. Call it at every refresh, so it knows how long the main network was down."""
        if main_ok != self.main_ok:
            self.main_ok, self.since = main_ok, now
        for adapter, wlan in wlans.items():
            seen = visible.get(adapter, set())
            own = next((h for h in self.hotspots if h in seen), None)
            cmd = None
            if wlan.ssid in self.names:
                cmd = self._leave(now, adapter, own)
            elif wlan.state == IDLE and own is None and needed:
                cmd = self._join(now, adapter, seen)
            if cmd is not None:
                return cmd
        return None

    def _leave(self, now: float, adapter: str, own: str | None) -> list[str] | None:
        """Off a last-resort network: to the owner's hotspot ``own`` at once, or to
        nothing once the main network has held for ``BACK_S``."""
        if own is not None and (cmd := self._connect(now, adapter, own)):
            return cmd
        if self.main_ok and now - self.since >= BACK_S:
            return disconnect_cmd(adapter)
        return None

    def _join(self, now: float, adapter: str, seen: set[str]) -> list[str] | None:
        """Onto a last-resort network in range, once the main one was down ``DOWN_S``."""
        spare = next((n for n in self.names if n in seen), None)
        if spare is None or self.main_ok or now - self.since < DOWN_S:
            return None
        return self._connect(now, adapter, spare)

    def _connect(self, now: float, adapter: str, profile: str) -> list[str] | None:
        """argv joining ``profile``, or None within ``RETRY_S`` of the last try."""
        if now < self.next_try:
            return None
        self.next_try = now + RETRY_S
        return connect_cmd(adapter, profile)


class Rejoiner:
    def __init__(
        self,
        hotspots: tuple[str, ...],
        retry_s: float = RETRY_S,
        max_retry_s: float = MAX_RETRY_S,
    ) -> None:
        self.hotspots = hotspots
        self.retry_s = retry_s
        self.max_retry_s = max_retry_s
        self.next_try: dict[str, float] = {}
        self.fails: dict[str, int] = {}

    def _reset(self, adapter: str) -> None:
        self.next_try.pop(adapter, None)
        self.fails.pop(adapter, None)

    def choose(
        self,
        now: float,
        wlans: dict[str, Wlan],
        visible: dict[str, set[str]],
        allowed: bool,
    ) -> tuple[str, str] | None:
        """(adapter, hotspot) to join now, or None. Records the attempt for backoff."""
        if not allowed or not self.hotspots:
            return None
        for adapter, wlan in wlans.items():
            if wlan.state != IDLE:  # joined (ours or the owner's pick) or joining
                self._reset(adapter)
                continue
            seen = visible.get(adapter, set())
            hotspot = next((h for h in self.hotspots if h in seen), None)
            if hotspot is None:  # off or out of range: try at once when it is back
                self._reset(adapter)
                continue
            if adapter in self.next_try and now < self.next_try[adapter]:
                continue
            fails = self.fails.get(adapter, 0)
            self.next_try[adapter] = now + min(self.retry_s * 2**fails, self.max_retry_s)
            self.fails[adapter] = fails + 1
            return adapter, hotspot
        return None
