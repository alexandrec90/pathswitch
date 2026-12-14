"""Path watcher: routes configured games into the WireGuard tunnel and picks its network.

Runs as SYSTEM from a scheduled task, under the machine's Python with no virtualenv, so it
imports only the standard library and this package. Deployed by scripts/deploy.py.

Every five seconds it lists the networks this PC is on (any adapter with a default
gateway: home Ethernet, hotel Wi-Fi, a tethered phone). While a game session that started
after the watcher is running:
  * the game's server ranges are routed into the tunnel (nothing else ever is), provided
    the tunnel answers; on a network that blocks it the game is left on the direct path;
  * the relay is probed over every network four times a second with UDP to its
    WireGuard port (pathswitch.udpprobe; ICMP is throttled on some links and lies), and
    pathswitch.pathquality decides which one carries the tunnel;
  * a backup network is a /32 route for the relay through that adapter's gateway.
    WireGuard roams, so the game's connection inside the tunnel survives the switch.
When the game exits, every route added is removed. --dry-run logs decisions and changes
nothing.

Two safeguards the owner can see in the tray (scripts/tray.py), both read every few seconds:
  * the off switch (pathswitch.control): while off, every game route is removed and
    nothing is routed;
  * the backup data budget (pathswitch.usage): every byte a backup network carries is
    counted, and at the daily or monthly cap backups are neither probed nor used.
status.json (for the tray) and usage.json (the ledger) are rewritten every five seconds.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pathswitch import usage, winnet
from pathswitch.config import DEFAULT_PATH, STATE_DIR, Config, load_config
from pathswitch.control import CONTROL_PATH, read_enabled
from pathswitch.gamewatch import GameTracker
from pathswitch.icmp import Pinger
from pathswitch.ipv6switch import Ipv6Switch, binding_cmd, parse_bound
from pathswitch.pathquality import PathStats, PathWindow, Policy, Selector
from pathswitch.udpprobe import UdpPinger

PROBE_INTERVAL_S = 0.25
PROBE_TIMEOUT_MS = 1000
TUNNEL_IDLE_INTERVAL_S = 5.0
TUNNEL_FRESH_S = 12.0  # the tunnel counts as working at game start if it answered this recently
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
WAKE_S = 0.05  # how often a prober re-reads its interval


class Prober:
    """A thread probing one destination from one source address into a window.

    ``make_pinger`` builds the probe inside the thread: UdpPinger for the networks (UDP to
    the relay's WireGuard port, the way the tunnel travels), the ICMP Pinger for the
    tunnel itself.
    """

    def __init__(
        self,
        src: str,
        dst: str,
        window: PathWindow,
        lock: threading.Lock,
        interval: Callable[[], float],
        make_pinger: Callable[[], Pinger | UdpPinger] = UdpPinger,
    ) -> None:
        self.src, self.dst, self.window, self.lock = src, dst, window, lock
        self.interval = interval
        self.make_pinger = make_pinger
        self.stop = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        pinger = self.make_pinger()
        last: float | None = None
        while not self.stop.is_set():
            now = time.monotonic()
            if probe_due(now, last, self.interval()):
                last = now
                rtt = pinger.ping(self.src, self.dst, PROBE_TIMEOUT_MS)
                with self.lock:
                    self.window.add(time.monotonic(), None if rtt is None else float(rtt))
            self.stop.wait(WAKE_S)


def probe_due(now: float, last: float | None, interval: float) -> bool:
    """Whether a prober should send now. ``interval`` 0 means paused.

    The prober re-reads its interval every WAKE_S rather than sleeping a whole interval,
    so a change takes effect at once: at a game's start the tunnel check goes from every
    5 s to every 0.5 s, and a thread still asleep in its 5 s wait left the tunnel's last
    reply ~5 s old, which the selector read as a blocked tunnel and moved the game to the
    hotspot four seconds into the session (2026-12-13).
    """
    if not interval:
        return False
    return last is None or now - last >= interval - WAKE_S / 2


def describe(paths: list[winnet.NetPath]) -> str:
    """The networks as the log names them: what changed is worth a line."""
    return (
        ", ".join(f"{p.name} {p.ip} via {p.gateway} (metric {p.metric})" for p in paths) or "none"
    )


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def save_json(path: Path, data: dict) -> None:
    """Write beside the target and rename over it, so a reader (the tray, the checks)
    never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def load_ledger(path: Path) -> usage.Ledger:
    try:
        return usage.Ledger.from_json(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return usage.Ledger()


def append_stats(
    path: Path, stats: dict[str, PathStats], active: str | None, primary: str | None
) -> None:
    """One CSV row per network for the minute: what each measured, which carried the game."""
    new = not path.exists()
    stamp = now_iso()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "path", "active", "primary", "n", "loss", "p50", "p90"])
        for name, s in stats.items():
            w.writerow(
                [
                    stamp,
                    name,
                    int(name == active),
                    int(name == primary),
                    s.samples,
                    f"{s.loss:.3f}",
                    s.p50 or "",
                    s.p90 or "",
                ]
            )


class Guard:
    """The owner's two safeguards: the off switch and the backup data budget."""

    def __init__(
        self,
        caps: usage.Caps,
        log: Callable[[str], None],
        dry: bool,
        ipv6_managed: tuple[str, ...] = (),
    ) -> None:
        self.caps = caps
        self.v6 = Ipv6Switch(ipv6_managed)
        self.log = log
        self.dry = dry
        self.control_path = CONTROL_PATH
        self.usage_path = STATE_DIR / "usage.json"
        self.enabled = True
        self.ledger = load_ledger(self.usage_path)
        self.budget: str | None = usage.exhausted(self.ledger, caps)

    def read_switch(self) -> bool:
        """The off switch (control.py), logged when it changes."""
        enabled = read_enabled(self.control_path, self.enabled)
        if enabled != self.enabled:
            self.log(
                "SWITCH: turned on by the owner"
                if enabled
                else "SWITCH: turned OFF by the owner: game routes removed, nothing routed"
            )
            self.enabled = enabled
        return enabled

    def account(self, subinterfaces: str, backups: set[str]) -> None:
        """Count what the backup networks carried since the last reading (usage.py), from
        the IPv4 and IPv6 ``netsh interface ... show subinterfaces`` tables together:
        whatever crosses a backup counts, IPv6 included, though pathswitch routes only
        IPv4, because Windows may send IPv6 over it on its own (2026-12-13)."""
        totals = usage.parse_subinterfaces(subinterfaces)
        self.ledger = usage.update(
            self.ledger, dt.date.today().isoformat(), totals, backups, self.caps
        )
        budget = usage.exhausted(self.ledger, self.caps)
        if budget != self.budget:
            self.log(f"BUDGET: {budget}: backup networks off" if budget else "BUDGET: within caps")
            self.budget = budget
        if not self.dry:
            save_json(self.usage_path, {"updated": now_iso(), **self.ledger.to_json()})

    def ipv6(
        self,
        now: float,
        ipv6_interfaces: str,
        ifaces: dict[str, tuple[int, bool]],
        configs: dict[str, winnet.IfaceConfig],
    ) -> list[list[str]]:
        """Commands binding or unbinding IPv6 on managed adapters (ipv6switch.py), logged."""
        changes = self.v6.changes(
            now,
            parse_bound(ipv6_interfaces),
            {name: up for name, (_, up) in ifaces.items()},
            {name for name, c in configs.items() if c.ip and c.gateway},
            self.enabled,
        )
        for adapter, on in changes:
            why = (
                "pathswitch off"
                if not self.enabled
                else ("no IPv4 on this network" if on else "network has IPv4")
            )
            self.log(f"IPV6 {'on' if on else 'off'} for {adapter} ({why})")
        return [binding_cmd(adapter, on) for adapter, on in changes]

    def summary(self) -> dict:
        """The safeguards' part of status.json."""
        return {
            "enabled": self.enabled,
            "budget": self.budget,
            "backup_mb_today": round(self.ledger.day_bytes / usage.MB, 1),
            "backup_mb_month": round(self.ledger.month_bytes / usage.MB, 1),
            "cap_mb_today": self.caps.daily_bytes // usage.MB,
            "cap_mb_month": self.caps.monthly_bytes // usage.MB,
        }


@dataclass
class Deadlines:
    """Monotonic times at which the loop's periodic jobs are next due."""

    interfaces: float = 0.0
    game: float = 0.0
    stats: float = 0.0


class Watcher:
    def __init__(self, cfg: Config, dry_run: bool) -> None:
        self.cfg = cfg
        self.dry = dry_run
        self.policy = Policy()
        self.selector = Selector(self.policy)
        self.lock = threading.Lock()
        self.games = GameTracker()
        self.game_on = False
        self.paths: list[winnet.NetPath] = []
        self.ifaces: dict[str, tuple[int, bool]] = {}
        self.probers: dict[str, Prober] = {}
        self.override: tuple[str, str] | None = None  # (adapter, gateway) of the relay /32
        self.tunnel = PathWindow(60.0)
        self.tunnel_prober: Prober | None = None
        log_dir = Path(cfg.log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = log_dir / "pathswitch.log"
        self.status_path = STATE_DIR / "status.json"
        self.last_stats: dict[str, PathStats] = {}
        self.guard = Guard(cfg.caps, self.log, dry_run, cfg.ipv6_managed)

    # ---- plumbing ----
    def log(self, msg: str) -> None:
        line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S.%f}"[:-3] + f" {msg}\n"
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(line)
        if self.dry:
            print(line, end="", flush=True)

    def run(self, argv: list[str], change: bool = True) -> str:
        if change and self.dry:
            self.log("DRY " + " ".join(argv))
            return ""
        r = subprocess.run(
            argv, capture_output=True, text=True, creationflags=NO_WINDOW, check=False
        )
        if change and r.returncode != 0:
            self.log(f"command failed ({r.returncode}): {' '.join(argv)}: {r.stdout.strip()}")
        return r.stdout

    def _path_interval(self, name: str | None = None) -> float:
        """Probe a network only during a routed game, and a backup only within budget."""
        if not self.game_on:
            return 0.0
        primary = self.paths[0].name if self.paths else None
        if name is not None and name != primary and self.guard.budget is not None:
            return 0.0
        return PROBE_INTERVAL_S

    def _tunnel_interval(self) -> float:
        return PROBE_INTERVAL_S * 2 if self.game_on else TUNNEL_IDLE_INTERVAL_S

    # ---- state refresh ----
    def refresh_interfaces(self) -> None:
        self.ifaces = winnet.parse_netsh_interfaces(
            self.run(["netsh", "interface", "ipv4", "show", "interfaces"], change=False)
        )
        configs = winnet.parse_netsh_config(
            self.run(["netsh", "interface", "ipv4", "show", "config"], change=False)
        )
        paths = winnet.usable_paths(configs, self.ifaces, exclude={self.cfg.tunnel})
        if describe(paths) != describe(self.paths):
            self.log("networks: " + describe(paths))
        self.paths = paths
        wanted = {p.name: p.ip for p in paths}
        for name, prober in list(self.probers.items()):
            if wanted.get(name) != prober.src:
                prober.stop.set()
                del self.probers[name]
        for name, ip in wanted.items():
            if name not in self.probers:
                self.probers[name] = Prober(
                    ip,
                    self.cfg.relay,
                    PathWindow(self.policy.window_s),
                    self.lock,
                    lambda n=name: self._path_interval(n),
                )
        self.guard.account(
            self.run(["netsh", "interface", "ipv4", "show", "subinterfaces"], change=False)
            + self.run(["netsh", "interface", "ipv6", "show", "subinterfaces"], change=False),
            {p.name for p in paths[1:]},
        )
        v6 = self.run(["netsh", "interface", "ipv6", "show", "interfaces"], change=False)
        for argv in self.guard.ipv6(time.monotonic(), v6, self.ifaces, configs):
            self.run(argv)

    def game_pids(self) -> set[int]:
        out = self.run(["tasklist", "/FO", "CSV", "/NH"], change=False)
        return winnet.parse_tasklist_pids(out, self.cfg.game_images)

    def tunnel_silent_s(self, now: float) -> float:
        with self.lock:
            last = self.tunnel.last_ok
        return float("inf") if last is None else now - last

    # ---- actions ----
    def start_game(self, pids: set[int], now: float) -> None:
        if self.tunnel_silent_s(now) > TUNNEL_FRESH_S:
            self.games.skip(pids)
            self.log(
                f"game started (pid {sorted(pids)}) but the tunnel is not answering: "
                "left on the direct path for this session"
            )
            return
        self.set_game(True, now)

    def set_game(self, on: bool, now: float) -> None:
        cfg = self.cfg
        if on:
            self.log("GAME ON: routing game ranges into the tunnel")
            self.run(
                winnet.wg_allowed_ips_cmd(
                    cfg.wg_exe,
                    cfg.tunnel,
                    cfg.peer_public_key,
                    [cfg.tunnel_subnet, *cfg.game_prefixes],
                )
            )
            for p in cfg.game_prefixes:
                self.run(winnet.add_route_cmd(p, cfg.tunnel))
            self.selector = Selector(self.policy, since=now)
        else:
            self.log("GAME OFF: removing game routes")
            self.selector.current = None
            self.sync_route("game ended")
            for p in cfg.game_prefixes:
                self.run(winnet.delete_route_cmd(p, cfg.tunnel))
            self.run(
                winnet.wg_allowed_ips_cmd(
                    cfg.wg_exe, cfg.tunnel, cfg.peer_public_key, [cfg.tunnel_subnet]
                )
            )
            with self.lock:
                for prober in self.probers.values():
                    prober.window.clear()
        self.game_on = on

    def sync_route(self, reason: str | None) -> None:
        """Make the relay's /32 match the selector: none on the primary, else via the
        chosen backup's gateway (re-added if that gateway changed)."""
        relay = f"{self.cfg.relay}/32"
        chosen = next((p for p in self.paths if p.name == self.selector.current), None)
        want = None if chosen is None else (chosen.name, chosen.gateway)
        if want == self.override:
            return
        primary = self.paths[0].name if self.paths else "none"
        self.log(
            f"PATH -> {want[0] if want else primary + ' (primary)'}"
            + (f" ({reason})" if reason else "")
        )
        if self.override is not None:
            self.run(winnet.delete_route_cmd(relay, *self.override))
        if want is not None:
            self.run(winnet.add_route_cmd(relay, *want))
        self.run(winnet.wg_rebind_cmd(self.cfg.wg_exe, self.cfg.tunnel))
        self.override = want

    def startup(self, now: float) -> None:
        """Adopt a routed session left by a previous watcher, else clear its leftovers."""
        routes = winnet.parse_netsh_routes(
            self.run(["netsh", "interface", "ipv4", "show", "route"], change=False)
        )
        pids = self.game_pids()
        tunnel_idx = self.ifaces.get(self.cfg.tunnel, (None, False))[0]
        game_route = winnet.find_route(routes, self.cfg.game_prefixes[0], tunnel_idx)
        if pids and tunnel_idx is not None and game_route is not None:
            self.games.adopt(pids)
            self.game_on = True
            self.selector = Selector(self.policy, since=now)
            relay_route = winnet.find_route(routes, f"{self.cfg.relay}/32")
            name = relay_route and winnet.name_for_index(self.ifaces, relay_route.if_index)
            if relay_route is not None and name:
                self.override = (name, relay_route.target)
                self.selector.current = name
            self.log(
                f"adopted running routed game session (pid {sorted(pids)}, "
                f"path {self.selector.current or 'primary'})"
            )
            return
        self.cleanup_leftovers()
        self.games.update(pids)
        if self.games.preexisting:
            self.log(
                f"game already running (pid {sorted(self.games.preexisting)}): left alone; "
                "routing applies from the next launch"
            )

    def cleanup_leftovers(self) -> None:
        # A crashed earlier run may have left routes behind; remove them quietly.
        if self.dry:
            return
        self.run(["route", "delete", self.cfg.relay], change=False)
        for p in self.cfg.game_prefixes:
            self.run(winnet.delete_route_cmd(p, self.cfg.tunnel), change=False)
        self.run(
            winnet.wg_allowed_ips_cmd(
                self.cfg.wg_exe, self.cfg.tunnel, self.cfg.peer_public_key, [self.cfg.tunnel_subnet]
            ),
            change=False,
        )

    def write_stats(self, stats: dict[str, PathStats], primary: str | None) -> None:
        path = Path(self.cfg.log_dir) / f"pathswitch-{dt.date.today().isoformat()}.csv"
        append_stats(path, stats, self.selector.active(primary), primary)

    def status_doc(self) -> dict:
        """What the tray shows: written every few seconds, game or not."""
        primary = self.paths[0].name if self.paths else None
        return {
            "time": now_iso(),
            "game": self.game_on,
            "active": self.selector.active(primary) if self.game_on else None,
            "primary": primary,
            "backups": [p.name for p in self.paths[1:]],
            "paths": {k: v.__dict__ for k, v in self.last_stats.items()} if self.game_on else {},
            **self.guard.summary(),
        }

    # ---- main loop ----
    def tick(self, now: float, due: Deadlines) -> None:
        """One pass of the loop: each job runs when its deadline in ``due`` has come."""
        if now >= due.interfaces:
            self.refresh_interfaces()
            if not self.dry:
                save_json(self.status_path, self.status_doc())
            due.interfaces = now + 5
        if now >= due.game:
            self.check_game(now)
            due.game = now + 1
        if not self.game_on:
            return
        primary = self.paths[0].name if self.paths else None
        with self.lock:
            stats = {
                p.name: self.probers[p.name].window.stats(now)
                for p in self.paths
                if p.name in self.probers and (p.name == primary or self.guard.budget is None)
            }
        self.last_stats = stats
        _, reason = self.selector.decide(now, stats, primary, self.tunnel_silent_s(now))
        self.sync_route(reason)
        if now >= due.stats:
            self.write_stats(stats, primary)
            due.stats = now + 60

    def check_game(self, now: float) -> None:
        """Start or end the routed session as the game's processes come and go, and obey
        the off switch: while off, nothing is routed, and a game started meanwhile stays
        direct for its whole session."""
        pids = self.game_pids()
        if not self.guard.read_switch():
            if self.game_on:
                self.set_game(False, now)
            self.games.update(pids)
            self.games.skip(pids)
            return
        active = self.games.update(pids)
        if active and not self.game_on:
            self.start_game(pids, now)
        elif not active and self.game_on:
            self.set_game(False, now)

    def main(self) -> None:
        self.refresh_interfaces()
        self.tunnel_prober = Prober(
            self.cfg.tunnel_ip,
            self.cfg.tunnel_peer_ip,
            self.tunnel,
            self.lock,
            self._tunnel_interval,
            Pinger,
        )
        self.startup(time.monotonic())
        self.log(
            f"start (dry={self.dry}, relay={self.cfg.relay}, "
            f"games={', '.join(self.cfg.game_images)})"
        )
        due = Deadlines()
        try:
            while True:
                self.tick(time.monotonic(), due)
                time.sleep(0.25)
        finally:
            for prober in [*self.probers.values(), self.tunnel_prober]:
                if prober is not None:
                    prober.stop.set()
            if self.game_on:
                self.set_game(False, time.monotonic())
            self.log("stop")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", type=Path, default=DEFAULT_PATH)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    w = Watcher(load_config(args.config), args.dry_run)
    try:
        w.main()
    except KeyboardInterrupt:
        return 0
    except Exception:
        # Log to the file the task has (no console under SYSTEM), then let it propagate:
        # the interpreter's own exit status and traceback still mark the run as failed.
        w.log("CRASH " + traceback.format_exc().replace("\n", " | "))
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
