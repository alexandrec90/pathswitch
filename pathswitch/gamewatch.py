"""Decide when a game's traffic may be routed into the tunnel.

Rerouting a game that is already connected changes its source address and breaks the
session, so a game process that was running before the watcher started is never routed.
Only processes first seen after startup count. Stdlib only.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class GameTracker:
    preexisting: set[int] = field(default_factory=set)
    _started: bool = False

    def update(self, pids: set[int]) -> bool:
        """Feed the current game PIDs; return True while a routable session is running.

        The first call records whatever is running as preexisting. A PID is never reused
        while its process lives, and preexisting PIDs are forgotten once they exit.
        """
        if not self._started:
            self._started = True
            self.preexisting = set(pids)
            return False
        self.preexisting &= pids
        return bool(pids - self.preexisting)

    def skip(self, pids: set[int]) -> None:
        """Leave these running sessions on the direct path for good (tunnel unusable when
        they started): treated like sessions that predate the watcher."""
        self._started = True
        self.preexisting |= pids

    def adopt(self, pids: set[int]) -> bool:
        """Start in a state where the running PIDs are already routed (watcher restart).

        Used when the game's routes are found in place at startup: those sessions run
        through the tunnel already, and removing the routes is what would break them.
        """
        self._started = True
        self.preexisting = set()
        return bool(pids)
