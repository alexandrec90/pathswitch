"""Path watcher: routes configured games into the WireGuard tunnel and picks its network.

Runs as SYSTEM from a scheduled task that the tray starts, for as long as the tray is open
(pathswitch.lifetime), under the machine's Python with no virtualenv, so it
imports only the standard library and this package. Deployed by scripts/deploy.py.

Every five seconds it lists the networks this PC is on (any adapter with a default
gateway: home Ethernet, hotel Wi-Fi, a tethered phone), and probes the main one once a
second, so that a game starting knows how steady it has been (pathswitch.launchmode).
When a game starts, it goes direct (fastest, no failover) if the main network has been
steady for half an hour, and through the relay otherwise. While a routed session runs:
  * the game's server ranges are routed into the tunnel (nothing else ever is), provided
    the tunnel answers; on a network that blocks it the game is left on the direct path;
  * its servers' IPv6 ranges (config ``ipv6_refused``) are made unreachable, so the game
    uses IPv4 and no connection of it goes around the tunnel (winnet.refuse_ipv6_cmd);
  * a server it reaches outside the tunnel anyway is learned and routed from the next
    connection on (pathswitch.coverage);
  * the relay is probed over every network four times a second with UDP to its
    WireGuard port (pathswitch.udpprobe; ICMP is throttled on some links and lies), and
    pathswitch.pathquality decides which one carries the tunnel;
  * a backup network is a /32 route for the relay through that adapter's gateway.
    WireGuard roams, so the game's connection inside the tunnel survives the switch;
  * after bad spells on the main network the selector is *wary*: quick to leave it.
When the game exits, every route added is removed. Idle Wi-Fi rejoins the owner's phone
hotspot whenever it is in range (pathswitch.hotspot), since Windows will not while
Ethernet is up. --dry-run logs decisions and changes
nothing. The owner's safeguards (off switch, backup data budget) are pathswitch.guard's,
shown in the tray (scripts/tray.py); status.json is rewritten every five seconds.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import functools
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pathswitch import hotspot, launchmode, lifetime, processes, usage, winnet
from pathswitch.config import DEFAULT_PATH, STATE_DIR, Config, load_config
from pathswitch.control import quit_asked
from pathswitch.coverage import Coverage
from pathswitch.gamewatch import GameTracker
from pathswitch.guard import Guard, now_iso, save_json
from pathswitch.icmp import Pinger
from pathswitch.pathquality import PathStats, PathWindow, Policy, Selector
from pathswitch.udpprobe import UdpPinger

PROBE_INTERVAL_S = 0.25
IDLE_INTERVAL_S = 1.0  # the main network between routed games: its history for launches
PROBE_TIMEOUT_MS = 1000
TUNNEL_IDLE_INTERVAL_S = 5.0
TUNNEL_FRESH_S = 12.0  # the tunnel counts as working at game start if it answered this recently
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
WAKE_S = 0.05  # how often a prober re-reads its interval


class Prober:
    """A thread probing one destination from one source address into a window.

    ``make_pinger`` builds the probe inside the thread: UdpPinger for the networks (UDP to
    the relay's WireGuard port, the way the tunnel travels), the ICMP Pinger for the
    tunnel itself. ``history`` keeps the last half hour too, for pathswitch.launchmode.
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
        self.history = PathWindow(launchmode.HISTORY_S)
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
                sample = (time.monotonic(), None if rtt is None else float(rtt))
                with self.lock:
                    self.window.add(*sample)
                    self.history.add(*sample)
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


def run_netsh(cmds: list[list[str]]) -> list[str]:
    """Run several netsh argvs in one process; what it said went wrong."""
    r = subprocess.run(
        ["netsh"],
        input=winnet.netsh_script(cmds),
        capture_output=True,
        text=True,
        creationflags=NO_WINDOW,
        check=False,
    )
    return winnet.netsh_errors(r.stdout)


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
        self.health = launchmode.Health()
        self.session: str | None = None  # launchmode.DIRECT or RELAY while a game runs
        self.rejoiner = hotspot.Rejoiner(cfg.hotspots)
        self.last_resort = hotspot.LastResort(cfg.last_resort, cfg.hotspots)
        learned = STATE_DIR / "learned.json"
        self.cover = Coverage(
            cfg, lambda argv: self.run(argv), lambda cmds: self.batch(cmds), self.log, learned
        )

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

    def batch(self, cmds: list[list[str]]) -> None:
        """Run several netsh changes in one process (winnet.netsh_script)."""
        if self.dry or not cmds:
            for argv in cmds:
                self.run(argv)
            return
        if errors := run_netsh(cmds):
            self.log(f"netsh: {len(errors)} of {len(cmds)} changes failed: {errors[0]}")

    def _path_interval(self, name: str | None = None) -> float:
        """The main network always (slowly between routed games, for launchmode's history);
        a backup only during a routed game and within budget."""
        primary = self.paths[0].name if self.paths else None
        if name != primary and (not self.game_on or self.guard.budget is not None):
            return 0.0
        return PROBE_INTERVAL_S if self.game_on else IDLE_INTERVAL_S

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
        # Not the metric: Windows re-rates Wi-Fi every few seconds and it buried the log.
        if [(p.name, p.ip, p.gateway) for p in paths] != [
            (p.name, p.ip, p.gateway) for p in self.paths
        ]:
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
                    functools.partial(self._path_interval, name),
                )
        self.guard.account(
            self.run(["netsh", "interface", "ipv4", "show", "subinterfaces"], change=False)
            + self.run(["netsh", "interface", "ipv6", "show", "subinterfaces"], change=False),
            {p.name for p in paths[1:]},
            time.monotonic(),
            sent_on_backups(self, paths),
        )
        v6 = self.run(["netsh", "interface", "ipv6", "show", "interfaces"], change=False)
        for argv in self.guard.ipv6(time.monotonic(), v6, self.ifaces, configs):
            self.run(argv)

    def rejoin_hotspot(self, now: float) -> None:
        """Join a listed hotspot in range when Wi-Fi sits idle (pathswitch.hotspot). A
        hotspot switched off or left behind is the normal case and costs one netsh call."""
        if not (self.cfg.hotspots or self.cfg.last_resort):
            return
        wlans = hotspot.parse_interfaces(
            self.run(["netsh", "wlan", "show", "interfaces"], change=False)
        )
        visible: dict[str, set[str]] = {}
        if any(w.state == hotspot.IDLE or w.ssid in self.cfg.last_resort for w in wlans.values()):
            scan = self.run(["netsh", "wlan", "show", "networks"], change=False)
            visible = hotspot.parse_networks(scan)
        allowed = self.guard.enabled and self.guard.budget is None
        pick = self.rejoiner.choose(now, wlans, visible, allowed)
        if pick is not None:
            adapter, name = pick
            self.log(f"HOTSPOT: joining {name} on {adapter} (in range, {adapter} idle)")
            self.run(hotspot.connect_cmd(adapter, name))
        ok = main_answers(self, set(wlans), now)
        if cmd := self.last_resort.decide(now, wlans, visible, ok, allowed and self.game_on):
            self.log("LAST RESORT: " + " ".join(cmd[2:]))
            self.run(cmd)

    def game_pids(self) -> set[int]:
        return processes.matching(processes.snapshot(), self.cfg.game_images)

    def tunnel_silent_s(self, now: float) -> float:
        with self.lock:
            last = self.tunnel.last_ok
        return float("inf") if last is None else now - last

    # ---- actions ----
    def start_game(self, pids: set[int], now: float) -> None:
        """Send a new session direct or through the relay, for good (launchmode.py)."""
        if self.tunnel_silent_s(now) > TUNNEL_FRESH_S:
            self.games.skip(pids)
            self.session = launchmode.DIRECT
            self.log(
                f"game started (pid {sorted(pids)}) but the tunnel is not answering: "
                "left on the direct path for this session"
            )
            return
        self.session = launchmode.launch_path(self.health.last, self.cfg.launch)
        self.log(f"LAUNCH {self.session} (pid {sorted(pids)}): {self.health.last.describe()}")
        if self.session == launchmode.DIRECT:
            self.games.skip(pids)
        else:
            self.set_game(True, now)

    def set_game(self, on: bool, now: float) -> None:
        if on:
            self.log("GAME ON: routing game ranges into the tunnel")
            self.cover.start()
            self.selector = Selector(self.policy, since=now)
        else:
            self.log("GAME OFF: removing game routes")
            self.selector.current = None
            self.sync_route("game ended")
            self.cover.stop()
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

    def primary_samples(self) -> list[launchmode.Sample]:
        """The main network's last half hour of probes, for launchmode."""
        prober = self.probers.get(self.paths[0].name) if self.paths else None
        if prober is None:
            return []
        with self.lock:
            return list(prober.history.samples)

    def write_stats(self, stats: dict[str, PathStats], primary: str | None) -> None:
        path = Path(self.cfg.log_dir) / f"pathswitch-{dt.date.today().isoformat()}.csv"
        append_stats(path, stats, self.selector.active(primary), primary)

    def status_doc(self) -> dict:
        """What the tray shows: written every few seconds, game or not."""
        primary = self.paths[0].name if self.paths else None
        return {
            "time": now_iso(),
            "game": self.game_on,
            "session": self.session,
            "wary": self.health.last.wary,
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
            self.rejoin_hotspot(now)
            if change := self.health.update(self.primary_samples(), now):
                self.log(change)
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
        self.selector.wary = self.health.last.wary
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
        if not pids:
            self.session = None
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
        elif self.game_on:
            self.cover.update(self.run(["netstat", "-ano", "-p", "TCP"], change=False), pids)

    def main(self) -> None:
        bring_up(self)
        self.tunnel_prober = Prober(
            self.cfg.tunnel_ip,
            self.cfg.tunnel_peer_ip,
            self.tunnel,
            self.lock,
            self._tunnel_interval,
            Pinger,
        )
        startup(self, time.monotonic())
        self.log(
            f"start (dry={self.dry}, relay={self.cfg.relay}, "
            f"games={', '.join(self.cfg.game_images)})"
        )
        due, follower = Deadlines(), lifetime.Follower()
        try:
            while not ended(self, follower, time.monotonic()):
                self.tick(time.monotonic(), due)
                time.sleep(0.25)
        finally:
            for prober in [*self.probers.values(), self.tunnel_prober]:
                if prober is not None:
                    prober.stop.set()
            if self.game_on:
                self.set_game(False, time.monotonic())
            self.log("stop")
        give_back(self)


# ---- its lifetime, which is the tray's (pathswitch.lifetime) ----
def bring_up(w: Watcher) -> None:
    """Start the tunnel's service, which ``give_back`` stopped the last time, and read the
    networks with it there."""
    if not w.dry:  # it fails when the service runs already, as after a crash
        w.run(lifetime.service_cmd(w.cfg.tunnel, True), change=False)
    w.refresh_interfaces()
    if w.cfg.tunnel not in w.ifaces:
        w.log(f"tunnel {w.cfg.tunnel} did not start: games stay on the direct path")


def ended(w: Watcher, follower: lifetime.Follower, now: float) -> bool:
    """Whether the tray is gone for good, logged, as is holding a game without one
    (checks/lifecycle_check.py reads both). A dry run follows no tray."""
    if w.dry:
        return False
    is_open = lifetime.tray_open()
    asked = not is_open and quit_asked(w.guard.control_path)
    held = follower.holding
    if why := follower.ending(now, is_open, asked, w.game_on):
        w.log(f"ENDING: {why}")
    elif follower.holding and not held:
        w.log("HOLDING: the tray is not open, but a game is routed")
    return why is not None


def give_back(w: Watcher) -> None:
    """Leave nothing of pathswitch in effect: IPv6 bound again, as with the off switch, the
    tunnel's service stopped, and no status for a tray to take for a running watcher."""
    if w.dry:
        return
    w.guard.enabled = False
    w.refresh_interfaces()
    w.run(lifetime.service_cmd(w.cfg.tunnel, False))
    w.status_path.unlink(missing_ok=True)


def sent_on_backups(w: Watcher, paths: list[winnet.NetPath]) -> usage.Routing:
    """What pathswitch itself sends over the backups now, for the ledger's split of their
    bytes into the game's and everything else's (pathswitch.usage.attribute)."""
    if not w.game_on or not paths:
        return usage.Routing(tunnel=w.cfg.tunnel)
    active = w.selector.active(paths[0].name)
    carrying = active if active != paths[0].name else None
    probing = 1.0 if w.guard.budget is None else 0.0
    return usage.Routing(carrying, w.cfg.tunnel, probing)


def main_answers(w: Watcher, wlans: set[str], now: float) -> bool:
    """Whether any network other than the Wi-Fi adapters ``wlans`` is answering."""
    probers = [w.probers[p.name] for p in w.paths if p.name in w.probers and p.name not in wlans]
    with w.lock:
        replies = [p.window.last_ok for p in probers if p.window.last_ok is not None]
    return any(now - last <= w.policy.alive_s for last in replies)


# ---- recovery from an earlier run: its own job, kept out of the running Watcher ----
def startup(w: Watcher, now: float) -> None:
    """Adopt a routed session left by a previous watcher, else clear its leftovers."""
    routes = winnet.parse_netsh_routes(
        w.run(["netsh", "interface", "ipv4", "show", "route"], change=False)
    )
    pids = w.game_pids()
    tunnel_idx = w.ifaces.get(w.cfg.tunnel, (None, False))[0]
    if tunnel_idx is not None:
        v6 = w.run(["netsh", "interface", "ipv6", "show", "route"], change=False)
        w.cover.found(routes, winnet.parse_netsh_routes(v6), tunnel_idx)
    if pids and w.cover.routed:
        w.games.adopt(pids)
        w.game_on = True
        w.session = launchmode.RELAY
        w.selector = Selector(w.policy, since=now)
        relay_route = winnet.find_route(routes, f"{w.cfg.relay}/32")
        name = relay_route and winnet.name_for_index(w.ifaces, relay_route.if_index)
        if relay_route is not None and name:
            w.override = (name, relay_route.target)
            w.selector.current = name
        w.cover.adopt()
        w.log(
            f"adopted running routed game session (pid {sorted(pids)}, "
            f"path {w.selector.current or 'primary'})"
        )
        return
    cleanup_leftovers(w)
    wanted = w.guard.read_switch() and (w.dry or lifetime.tray_open())
    if pids and w.cfg.launch == launchmode.RELAY and wanted and tunnel_answers(w):
        take_over(w, pids)
        return
    w.games.update(pids)
    if w.games.preexisting:
        w.log(
            f"game already running (pid {sorted(w.games.preexisting)}): left alone; "
            "routing applies from the next launch"
        )


def tunnel_answers(w: Watcher, wait_s: float = 5.0) -> bool:
    """Whether the tunnel works, giving its prober, only just started, time to find out."""
    deadline = time.monotonic() + wait_s
    while w.tunnel_silent_s(time.monotonic()) > TUNNEL_FRESH_S:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


def take_over(w: Watcher, pids: set[int]) -> None:
    """Protect a game already running outside the tunnel without cutting it: its open
    connections stay where they are, and what it opens next goes into the tunnel.
    ``Coverage.update``, at the first tick, routes each range once nothing is open to it."""
    w.games.adopt(pids)
    w.game_on = True
    w.session = launchmode.RELAY
    w.selector = Selector(w.policy, since=time.monotonic())
    w.cover.adopt()
    w.log(
        f"game already running (pid {sorted(pids)}): its open connections stay as they "
        "are, new ones go into the tunnel"
    )


def cleanup_leftovers(w: Watcher) -> None:
    """Remove the routes a crashed earlier run left behind (``Coverage.found``)."""
    if w.dry:
        return
    w.run(["route", "delete", w.cfg.relay], change=False)
    w.cover.stop()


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
