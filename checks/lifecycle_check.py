"""Measure what pathswitch does to a running game and across a deploy, from its own logs.

``game`` prints, for checks/tray-in-game.toml, from the watcher's log and the tray's:

  games_held       routed games the watcher went on carrying after the tray was gone longer
                   than its grace, until the game exited by itself
  quits_warned     Quits during a routed game whose menu entry said it disconnects the game
  seen             how many of those two have happened at all (0 to 2)
  games_cut        routed games cut off because the tray was gone (tray_check.games_cut)
  quits_unwarned   Quits during a routed game whose menu entry did not say so

``deploy`` prints, for checks/deploy-keeps-choice.toml, from deploy.log and the tray's log:

  kept_on          installs that found the Startup apps entry on and left it on
  hand_restarted   installs that found it off and a tray opened by hand, and restarted it
  seen             how many of those two have happened at all (0 to 2)
  choice_changed   installs that left the entry other than the owner had it
  not_restarted    installs that found a tray open and started none on the new build
  opened_unasked   installs that opened a tray, with the entry off and none open

What was ``seen`` counts from the whole log: it only says that a case has come about. Faults
count from DEVKIT_ACCEPTANCE_SINCE in a game, and in a deploy over the installs of the build
running now, whose own line is written moments before that time.

    python checks/lifecycle_check.py game
    python checks/lifecycle_check.py deploy
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tray_check import TRAY_LOG, WATCHER_LOG, games_cut, installed_since, stamped

DEPLOY_LOG = TRAY_LOG.with_name("deploy.log")
Lines = list[tuple[dt.datetime, str]]

ROUTED = ("GAME ON", "adopted running routed game", "game already running")
QUIT = "QUIT by the owner: "  # with what the menu entry read; older builds logged no label
WARNING = "disconnects the running game"
# The tray reads the watcher's status every 2 s and the watcher writes it every 5 s, so a menu
# opened sooner after the launch cannot know of the game yet.
KNOWN_S = 10.0
FOLLOWS_S = 15.0  # a Quit ends the watcher, and its game's routes, within seconds
RESTART_S = 45.0  # a deploy starts the tray last, just before it writes its line
INSTALLED = re.compile(r"INSTALLED (\S+): Startup apps (\w+) -> (\w+), tray was (\w+)$")


def games_held(watcher: Lines) -> int:
    """Games still routed when they exited, after the watcher had said it was holding them."""
    held = 0
    holding = False
    for _, text in watcher:
        if text.startswith("HOLDING"):
            holding = True
        elif text.startswith("GAME OFF"):
            held += holding
            holding = False
        elif text == "stop" or text.startswith(("ENDING", "start (")):
            holding = False
    return held


def quits_in_game(watcher: Lines) -> Lines:
    """When the watcher ended for a Quit with a game routed for KNOWN_S or more."""
    out: Lines = []
    routed: dt.datetime | None = None
    ending: tuple[dt.datetime, str] | None = None
    for at, text in watcher:
        if text.startswith(ROUTED):
            routed = at
        elif text.startswith("ENDING: the owner quit"):
            ending = at, text
        elif text.startswith("GAME OFF"):
            if ending and routed and (ending[0] - routed).total_seconds() >= KNOWN_S:
                out.append(ending)
            routed = None
        elif text == "stop":
            routed = ending = None
    return out


def warned(tray: Lines, watcher: Lines) -> tuple[int, int]:
    """(warned, unwarned) Quits during a routed game, by what the menu entry read."""
    yes = no = 0
    labels = [(at, text) for at, text in tray if text.startswith(QUIT)]
    for ended, _ in quits_in_game(watcher):
        near = [t for at, t in labels if 0 <= (ended - at).total_seconds() <= FOLLOWS_S]
        if near:
            yes += WARNING in near[-1]
            no += WARNING not in near[-1]
    return yes, no


def in_game(tray: Lines, watcher: Lines, since: dt.datetime | None) -> dict[str, int]:
    """The measures of checks/tray-in-game.toml."""
    held, said = games_held(watcher), warned(tray, watcher)[0]
    recent = [line for line in watcher if since is None or line[0] >= since]
    return {
        "games_held": held,
        "quits_warned": said,
        "seen": (held > 0) + (said > 0),
        "games_cut": games_cut(recent),
        "quits_unwarned": warned(tray, recent)[1],
    }


def quit_before(tray: Lines, at: dt.datetime) -> bool:
    """Whether the tray's own log had ended with a Quit when the deploy at ``at`` started one:
    then none was open, whatever the deploy took for one (2026-12-25: an agent's command line)."""
    events = [(t, text) for t, text in tray if text.startswith(("TRAY START", "QUIT"))]
    starts = [
        i
        for i, (t, text) in enumerate(events)
        if text.startswith("TRAY START") and abs((t - at).total_seconds()) <= RESTART_S
    ]
    return bool(starts and starts[-1] and events[starts[-1] - 1][1].startswith("QUIT"))


def across_deploys(deploys: Lines, tray: Lines) -> dict[str, int]:
    """The measures of checks/deploy-keeps-choice.toml."""
    count = dict.fromkeys(("kept_on", "hand_restarted", "seen"), 0)
    faults = dict.fromkeys(("choice_changed", "not_restarted", "opened_unasked"), 0)
    starts = [at for at, text in tray if text.startswith("TRAY START")]
    installs = [(at, m) for at, text in deploys if (m := INSTALLED.match(text))]
    for at, m in installs:
        version, before, after, was = m.groups()
        near = [(t - at).total_seconds() for t in starts]
        started = any(-RESTART_S <= s <= RESTART_S for s in near)
        mistaken = was == "open" and quit_before(tray, at)
        count["kept_on"] += before == after == "on"
        count["hand_restarted"] += before == "off" and was == "open" and started and not mistaken
        if version != installs[-1][1][1]:
            continue
        faults["choice_changed"] += before != "new" and before != after
        faults["not_restarted"] += was == "open" and not started
        faults["opened_unasked"] += before == "off" and (
            mistaken or (was == "closed" and any(-RESTART_S <= s <= 0 for s in near))
        )
    count["seen"] = (count["kept_on"] > 0) + (count["hand_restarted"] > 0)
    return {**count, **faults}


def read(path: Path) -> Lines:
    try:
        return stamped(path.read_text(encoding="utf-8"))
    except OSError:
        return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("what", choices=("game", "deploy"))
    if ap.parse_args(argv).what == "game":
        since = installed_since(os.environ.get("DEVKIT_ACCEPTANCE_SINCE", ""))
        measures = in_game(read(TRAY_LOG), read(WATCHER_LOG), since)
    else:
        measures = across_deploys(read(DEPLOY_LOG), read(TRAY_LOG))
    for name, value in measures.items():
        print(f"{name} = {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
