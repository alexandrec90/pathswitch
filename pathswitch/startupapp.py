"""pathswitch's entry in Windows' Startup apps list, which the owner switches on and off.

It starts the tray, and the tray starts the rest (pathswitch/lifetime.py), so off means that
nothing of pathswitch runs until the owner opens it.

That list (Settings > Apps > Startup, and Task Manager) shows ``Run`` registry values and
Startup folders, never a scheduled task, so the tray starts from a ``Run`` value: under
HKLM, because the deploy that writes it may run as another account than the owner's.
Windows keeps the owner's choice apart from the entry, in ``StartupApproved\\Run``: a binary
value whose first byte is odd while the entry is off, and no value until it was ever
switched. Everything goes through reg.exe. Stdlib only.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable

NAME = "pathswitch"
OLD_NAME = "pathswitch tray"  # until 2026-12-24, when the entry was the icon's alone
# Registry paths, which the secret scan takes for base64.
RUN_KEY = r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Run"  # pragma: allowlist secret
APPROVED_KEY = r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"  # pragma: allowlist secret
OFF = "03" + "00" * 11  # what Windows writes for off, its time of switching left at zero

Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def query_cmd(key: str, name: str = NAME) -> list[str]:
    return ["reg", "query", key, "/v", name]


def delete_cmd(key: str, name: str) -> list[str]:
    return ["reg", "delete", key, "/v", name, "/f"]


def add_cmd(key: str, kind: str, data: str) -> list[str]:
    return ["reg", "add", key, "/v", NAME, "/t", kind, "/d", data, "/f"]


def value(answer: subprocess.CompletedProcess[str], name: str = NAME) -> str | None:
    """The entry's data from what ``reg query`` answered, None when there is no such value."""
    if answer.returncode != 0:
        return None
    for line in answer.stdout.splitlines():
        found, kind, data = line.strip().partition("    REG_")
        if found == name and kind:
            return data.partition("    ")[2].strip()
    return None


def switched_off(approval: str | None) -> bool:
    """Whether a ``StartupApproved`` value, as hex, says off. Never switched is on."""
    try:
        first = bytes.fromhex(approval or "")[:1]
    except ValueError:
        return False
    return bool(first) and first[0] % 2 == 1


def is_off(run: Run) -> bool:
    """Whether the owner has pathswitch switched off in Startup apps."""
    return switched_off(value(run(query_cmd(APPROVED_KEY))))


def is_listed(run: Run) -> bool:
    """Whether pathswitch has an entry in Startup apps at all."""
    return value(run(query_cmd(RUN_KEY))) is not None


def ensure(command: str, run: Run) -> None:
    """Point the entry at ``command``. A new one starts switched off, as the owner asked
    (2026-12-24: this PC is short of memory); one already switched either way is left so, under its old name too."""
    if value(run(query_cmd(APPROVED_KEY))) is None:
        old = value(run(query_cmd(APPROVED_KEY, OLD_NAME)), OLD_NAME)
        _add(add_cmd(APPROVED_KEY, "REG_BINARY", old or OFF), run)
    _add(add_cmd(RUN_KEY, "REG_SZ", command), run)
    for key in (RUN_KEY, APPROVED_KEY):
        run(delete_cmd(key, OLD_NAME))  # fails when there is none, which is as good


def _add(cmd: list[str], run: Run) -> None:
    r = run(cmd)
    if r.returncode != 0:
        raise RuntimeError(f"reg add {cmd[2]} failed: {r.stdout}{r.stderr}")
