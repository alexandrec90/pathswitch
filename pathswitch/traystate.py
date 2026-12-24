"""What the tray icon shows, decided from the watcher's status.json. Pure logic.

The tray (scripts/tray.py) reads status.json every two seconds and asks ``view`` what to
draw, and ``notices`` what changed enough to pop a notification. Nothing happens
silently that costs mobile data: moving the game to a backup network, reaching a data
cap, and Windows itself putting all traffic on another network each raise one.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, replace

OTHER_STEP_MB = 25.0  # each time this much more non-game data crosses a backup, say so
STALE_S = 30.0  # the watcher writes every 5 s; three times that and more is not answering
READ_S = 2.0  # how often the tray reads the status
# Seconds awake a problem must last before the owner is told. Seven notices from 2026-12-20
# to 2026-12-22 were each over in 2 to 19 s: a PC out of memory or just awake, or one
# refused read. Time awake, so hours asleep do not use the wait up; not a count of reads,
# as it once was: a PC short of memory delays them, and a problem of 30 s went untold
# (2026-12-23). Between two reads, so that one a little early does not cost another.
PATIENCE_S = 23.0

OK, BACKUP, LIMIT, OFF, PROBLEM = "ok", "backup", "limit", "off", "problem"
STARTING = "starting"  # the tray has just started the watcher, which takes some seconds


@dataclass(frozen=True)
class View:
    kind: str
    tip: str
    active: str | None = None
    primary: str | None = None
    session: str | None = None  # "direct" or "relay" while a game runs
    other_mb: float = 0.0  # backup data this month that was not the game's (usage.py)


def _age(status: dict, now: dt.datetime) -> float:
    try:
        return (now - dt.datetime.fromisoformat(status["time"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return float("inf")


def stale(status: dict | None, now: dt.datetime) -> bool:
    """Whether the watcher is not answering: no status, or one it stopped rewriting."""
    return status is None or _age(status, now) > STALE_S


def problem_reason(status: dict | None, now: dt.datetime, read_error: str = "") -> str:
    """Why ``view`` would call the watcher not responding, for the tray's log: the
    notice tells the owner what to do, the log has to tell someone what happened."""
    if status is None:
        return f"status.json unreadable: {read_error or 'no status'}"
    age = _age(status, now)
    if age == float("inf"):
        return f"status.json has no valid time: {status.get('time')!r}"
    return f"status.json last written {status['time']}, {age:.0f} s ago (limit {STALE_S:.0f} s)"


def view(status: dict | None, switch_on: bool, now: dt.datetime) -> View:
    """The icon's state. ``switch_on`` is the off switch as the tray last wrote or read it."""
    if not switch_on:
        return View(OFF, "pathswitch is OFF: games use the normal connection")
    if status is None or stale(status, now):
        return View(PROBLEM, "pathswitch: watcher not responding (Turn off, or restart the PC)")
    v = _view(status)
    try:
        other = float(status.get("backup_other_mb_month") or 0.0)
    except (TypeError, ValueError):
        other = 0.0
    return replace(v, other_mb=other)


def _view(status: dict) -> View:
    primary = status.get("primary")
    active = status.get("active")
    today = (
        f"backup data today {status.get('backup_mb_today', 0)}/{status.get('cap_mb_today', '?')} MB"
    )
    if status.get("budget"):
        return View(
            LIMIT, f"pathswitch: {status['budget']}; game stays on {primary}", active, primary
        )
    if status.get("game") and active and active != primary:
        return View(BACKUP, f"pathswitch: game on {active} (backup); {today}", active, primary)
    tip = f"pathswitch on: {primary or 'no network'}, {_game_text(status)}; {today}"
    return View(OK, tip, active, primary, status.get("session"))


def _game_text(status: dict) -> str:
    """How the running game travels (pathswitch.launchmode decides at its start)."""
    if status.get("session") == "direct":
        return "game direct (fastest; main network steady)"
    if not status.get("game"):
        return "no game running"
    if status.get("wary"):
        return "game protected, quick to switch (main network spiky)"
    return "game protected"


@dataclass(frozen=True)
class Outage:
    """The problem reads in a row so far, in seconds of the tray's awake clock."""

    since: float
    last: float
    reads: int = 1
    gap: float = 0.0  # the longest wait between two of them

    def read_again(self, now: float) -> Outage:
        return Outage(self.since, now, self.reads + 1, max(self.gap, now - self.last))

    def describe(self, now: float) -> str:
        """For the tray's log once it is over: whether the reads kept up with the clock."""
        gap = max(self.gap, now - self.last)
        return f"{now - self.since:.0f} s awake, {self.reads} reads, longest gap {gap:.1f} s"


def settle(
    told: View | None, new: View, outage: Outage | None, now: float
) -> tuple[View, Outage | None]:
    """(the view the owner should know of now, the problem still going). ``told`` is the one
    they knew of: it stands while a new problem is younger than PATIENCE_S, so a short one
    raises no notice, and what changed during it is still told once it is over. ``now`` is
    in seconds awake."""
    if new.kind != PROBLEM:
        return new, None
    outage = Outage(now, now) if outage is None else outage.read_again(now)
    if told is None or told.kind == PROBLEM or now - outage.since >= PATIENCE_S:
        return new, outage
    return told, outage


def notices(before: View | None, after: View) -> list[tuple[str, str]]:
    """(title, text) notifications for what changed between two views."""
    if before is None or (before.kind == STARTING and after.kind != PROBLEM):
        return []
    out: list[tuple[str, str]] = []
    if after.kind == BACKUP and (before.kind != BACKUP or before.active != after.active):
        out.append(
            (
                f"Game moved to {after.active}",
                f"{after.primary} was down or much worse. Only the game uses {after.active}.",
            )
        )
    elif before.kind == BACKUP and after.kind == OK:
        out.append((f"Game back on {after.primary}", "Backup network no longer in use."))
    out += _session_notices(before, after)
    out += _data_notices(before, after)
    if after.kind == LIMIT and before.kind != LIMIT:
        out.append(("Backup data cap reached", after.tip.removeprefix("pathswitch: ")))
    if after.kind == PROBLEM and before.kind != PROBLEM:
        out.append(
            (
                "pathswitch is not responding",
                "Right-click the icon and Turn off. Restarting the PC also clears its routes.",
            )
        )
    return out + _network_notices(before, after)


def _network_notices(before: View, after: View) -> list[tuple[str, str]]:
    """Windows itself moved everything to another network."""
    if after.kind not in (OK, BACKUP, LIMIT) or before.primary is None or after.primary is None:
        return []
    if after.primary == before.primary:
        return []
    return [
        (
            f"All traffic now on {after.primary}",
            f"Windows moved off {before.primary}. If {after.primary} is your phone, "
            "everything is using mobile data.",
        )
    ]


def _data_notices(before: View, after: View) -> list[tuple[str, str]]:
    """Each OTHER_STEP_MB more of non-game data on a backup this month: the owner is told,
    so nothing runs up mobile data silently below the cap."""
    read = (OK, BACKUP, LIMIT)  # the views drawn from a fresh status, which carry other_mb
    if before.kind not in read or after.kind not in read:
        return []
    if int(after.other_mb // OTHER_STEP_MB) <= int(before.other_mb // OTHER_STEP_MB):
        return []
    return [
        (
            "Mobile data used by other traffic",
            f"{after.other_mb:.0f} MB this month crossed the backup network that was not "
            "the game's. Disconnect it, or turn pathswitch off, if that is unexpected.",
        )
    ]


def _session_notices(before: View, after: View) -> list[tuple[str, str]]:
    """A game started direct: fastest, but unprotected, so the owner is told."""
    if after.session != "direct" or before.session == "direct":
        return []
    return [
        (
            "Game started direct",
            f"{after.primary} has been steady for 30 min: fastest route, no failover this session.",
        )
    ]


def shown(told: View, new: View) -> View:
    """What the icon draws: ``new`` at once, except that a watcher still starting is not a
    problem until the owner is told of it as one (``settle``)."""
    return told if told.kind == STARTING and new.kind == PROBLEM else new


def quit_label(game_on: bool) -> str:
    """Quitting ends the watcher too, and with it a routed game's connection."""
    return "Quit pathswitch (disconnects the running game)" if game_on else "Quit pathswitch"


def toggle_label(switch_on: bool) -> str:
    return "Turn pathswitch OFF" if switch_on else "Turn pathswitch ON"
