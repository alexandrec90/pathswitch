"""The off switch: one small file the tray icon writes and the watcher obeys.

C:\\ProgramData\\pathswitch\\control.json holds ``{"enabled": false}`` while the owner has
turned pathswitch off. deploy.py creates it and lets local users write it, and nothing
else there, so the tray runs with no elevation. While off, the watcher removes every route
it added and adds none; a game started while off stays on the direct path even after it
is turned back on, because rerouting a connected game would drop it. The setting survives
a reboot. ``"quit": true`` beside it says the owner closed pathswitch from the tray, so the
watcher ends too (pathswitch/lifetime.py); the next tray clears it. Stdlib only.
"""

from __future__ import annotations

import json
from pathlib import Path

from pathswitch.config import STATE_DIR

CONTROL_PATH = STATE_DIR / "control.json"


def parse_control(text: str) -> bool | None:
    """``enabled`` from the file's text; None when it is not a valid switch."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool):
        return None
    return data["enabled"]


def read_enabled(path: Path, last: bool) -> bool:
    """On when the file is absent (never turned off); the previous state when the file is
    unreadable or half written, so a write in progress never flips it."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return True
    except OSError:
        return last
    parsed = parse_control(text)
    return last if parsed is None else parsed


def quit_asked(path: Path) -> bool:
    """Whether the owner quit pathswitch and has not opened it since."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("quit") is True


def control_text(enabled: bool, quitting: bool = False) -> str:
    return json.dumps({"enabled": enabled, "quit": True} if quitting else {"enabled": enabled})
