"""Watcher settings, read from a JSON file kept outside the repository.

The relay's address, the tunnel's peer key and the games to protect belong to this
machine, not to the code, so they live in C:\\ProgramData\\pathswitch\\config.json:

    {
      "relay": "203.0.113.7",
      "peer_public_key": "<relay's WireGuard public key>",
      "games": {"Game.exe": ["198.51.100.0/24", "203.0.113.0/24"]}
    }

``games`` maps each game's process image to the IPv4 ranges of its servers. Only those
ranges ever enter the tunnel, plus any server learned while playing (pathswitch/coverage.py,
which also says what the range name "google-cloud" stands for).
``backup_daily_mb`` and ``backup_monthly_mb`` cap what backup networks may carry (0 never
uses a backup). ``ipv6_managed`` lists the adapters whose IPv6 is kept off unless their network needs it (default ["Wi-Fi"]; [] leaves IPv6 alone).
``launch`` is "relay" (default: every game can change network while it runs) or "auto" (a
game goes direct when the main network has been steady, and stays there). ``hotspots`` lists saved Wi-Fi profiles (the phone
hotspot) that idle Wi-Fi rejoins whenever one is in range (pathswitch/hotspot.py; default
[]: none). ``last_resort`` lists those used only in an emergency (default []: none).
``ipv6_refused`` lists the games' IPv6 server ranges, which a routed session
makes unreachable so the game uses the IPv4 the tunnel carries (winnet.refuse_ipv6_cmd;
default []: none).
Stdlib only (see pathquality.py).
"""

from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass, field
from pathlib import Path

from pathswitch.coverage import expand
from pathswitch.usage import MB, Caps

DEFAULT_PATH = Path(r"C:\ProgramData\pathswitch\config.json")
STATE_DIR = DEFAULT_PATH.parent
LAUNCH_MODES = ("auto", "relay")  # launchmode.AUTO, launchmode.RELAY


@dataclass(frozen=True)
class Config:
    relay: str
    peer_public_key: str
    games: dict[str, tuple[str, ...]] = field(default_factory=dict)
    tunnel: str = "pathswitch"
    tunnel_subnet: str = "10.66.0.0/24"
    tunnel_ip: str = "10.66.0.2"
    tunnel_peer_ip: str = "10.66.0.1"
    wg_exe: str = r"C:\Program Files\WireGuard\wg.exe"
    log_dir: str = r"C:\ProgramData\netlog"
    # Data budget for backup networks (pathswitch/usage.py). D2R uses roughly 50-100 MB an
    # hour, so a day's cap is a few hours on the hotspot.
    backup_daily_mb: int = 500
    backup_monthly_mb: int = 3000
    # Adapters whose IPv6 is unbound unless their network needs it (pathswitch/ipv6switch.py).
    ipv6_managed: tuple[str, ...] = ("Wi-Fi",)
    # How a game session starts (pathswitch/launchmode.py): "relay" always routes through
    # the relay, "auto" goes direct, without failover, when the main network looks steady.
    launch: str = "relay"
    # Saved Wi-Fi profiles an idle Wi-Fi adapter rejoins when in range (pathswitch/hotspot.py).
    hotspots: tuple[str, ...] = ()
    # Saved Wi-Fi profiles joined only when the main network is down during a game and no
    # hotspot is in range, and left again after (pathswitch/hotspot.py).
    last_resort: tuple[str, ...] = ()
    # IPv6 ranges a routed session refuses, so the game stays inside the IPv4 tunnel.
    ipv6_refused: tuple[str, ...] = ()

    @property
    def caps(self) -> Caps:
        return Caps(self.backup_daily_mb * MB, self.backup_monthly_mb * MB)

    @property
    def game_images(self) -> tuple[str, ...]:
        return tuple(self.games)

    @property
    def game_prefixes(self) -> tuple[str, ...]:
        """Every game's ranges, deduplicated, in a stable order."""
        seen: dict[str, None] = {}
        for prefixes in self.games.values():
            for p in prefixes:
                seen.setdefault(p, None)
        return tuple(seen)


def _parse_games(games: object) -> dict[str, tuple[str, ...]]:
    if not isinstance(games, dict) or not games:
        raise ValueError("games must be a non-empty object of image -> prefixes")
    out: dict[str, tuple[str, ...]] = {}
    for image, prefixes in games.items():
        if not isinstance(image, str) or not image.lower().endswith(".exe"):
            raise ValueError(f"games key must be a process image like Game.exe: {image!r}")
        if not isinstance(prefixes, list) or not prefixes:
            raise ValueError(f"games[{image!r}] must be a non-empty list of prefixes")
        ranges = expand(prefixes)
        for p in ranges:
            net = ipaddress.ip_network(p, strict=True)  # raises ValueError on a bad prefix
            if net.version != 4:
                raise ValueError(f"games[{image!r}]: only IPv4 ranges are tunnelled: {p}")
        out[image] = tuple(ranges)
    return out


def parse_config(data: object) -> Config:
    """Validate a decoded config.json. Raises ValueError naming the bad field."""
    if not isinstance(data, dict):
        raise ValueError("config must be a JSON object")
    for key in ("relay", "peer_public_key", "games"):
        if not data.get(key):
            raise ValueError(f"config is missing {key!r}")
    unknown = set(data) - set(Config.__dataclass_fields__)
    if unknown:
        raise ValueError(f"unknown config keys: {sorted(unknown)}")
    try:
        ipaddress.IPv4Address(data["relay"])
    except ValueError as e:
        raise ValueError(f"relay is not an IPv4 address: {data['relay']!r}") from e
    kwargs = dict(data)
    kwargs["games"] = _parse_games(data["games"])
    subnet = ipaddress.ip_network(kwargs.get("tunnel_subnet", Config.tunnel_subnet), strict=True)
    for key in ("tunnel_ip", "tunnel_peer_ip"):
        addr = ipaddress.ip_address(kwargs.get(key, getattr(Config, key)))
        if addr not in subnet:
            raise ValueError(f"{key} {addr} is outside tunnel_subnet {subnet}")
    for key in ("backup_daily_mb", "backup_monthly_mb"):
        value = kwargs.get(key, getattr(Config, key))
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"{key} must be a whole number of MB, 0 or more: {value!r}")
    managed = kwargs.get("ipv6_managed", list(Config.ipv6_managed))
    kwargs["ipv6_managed"] = _parse_names("ipv6_managed", "adapter", managed)
    kwargs["hotspots"] = _parse_names("hotspots", "Wi-Fi profile", kwargs.get("hotspots", []))
    last = _parse_names("last_resort", "Wi-Fi profile", kwargs.get("last_resort", []))
    if both := set(last) & set(kwargs["hotspots"]):
        raise ValueError(f"a network is either in hotspots or in last_resort: {sorted(both)}")
    kwargs["last_resort"] = last
    refused = _parse_names("ipv6_refused", "IPv6 range", kwargs.get("ipv6_refused", []))
    for p in refused:
        if ipaddress.ip_network(p, strict=True).version != 6:
            raise ValueError(f"ipv6_refused takes IPv6 ranges only: {p}")
    kwargs["ipv6_refused"] = refused
    kwargs["launch"] = _parse_launch(kwargs.get("launch", Config.launch))
    return Config(**kwargs)


def _parse_names(key: str, what: str, names: object) -> tuple[str, ...]:
    if not isinstance(names, list) or not all(isinstance(a, str) and a for a in names):
        raise ValueError(f"{key} must be a list of {what} names: {names!r}")
    return tuple(names)


def _parse_launch(launch: object) -> str:
    if launch not in LAUNCH_MODES:
        raise ValueError(f"launch must be one of {list(LAUNCH_MODES)}: {launch!r}")
    return str(launch)


def load_config(path: Path = DEFAULT_PATH) -> Config:
    return parse_config(json.loads(path.read_text(encoding="utf-8")))
