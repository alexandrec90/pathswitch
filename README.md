# Pathswitch

Game connection failover: WireGuard relay, best-path selection across any networks

A game's server traffic (and nothing else) rides a WireGuard tunnel to a small relay VM.
Opening pathswitch from the Start menu, or having it on in Windows' Startup apps, starts all
of it, and "Quit pathswitch" in its tray menu ends all of it (`pathswitch/lifetime.py`).
The watcher (`scripts/watcher.py`, a hidden SYSTEM task the tray starts) discovers every network the PC
is on: home Ethernet, a phone hotspot, hotel Wi-Fi, USB tethering, in any combination.
It probes the relay over each one with UDP and moves the tunnel to another network when
the current one fails or another is clearly better. WireGuard roams, so the game stays
connected through the switch. Everything else on the PC stays on the network Windows
picked.

| Piece | Where |
| --- | --- |
| selection rules (thresholds, hysteresis) | `pathswitch/pathquality.py` |
| network discovery, routes | `pathswitch/winnet.py` |
| rejoining the phone hotspot when in range | `pathswitch/hotspot.py`, config `hotspots` |
| borrowing a network only in an emergency | `pathswitch/hotspot.py`, config `last_resort` |
| keeping the game off IPv6, which bypasses the tunnel | `winnet.refuse_ipv6_cmd`, config `ipv6_refused` |
| games and the relay | `C:\ProgramData\pathswitch\config.json` (`pathswitch/config.py` documents it) |
| install on a PC | `python scripts/deploy.py --relay <ip> --peer <key> --game Game.exe=<prefix>,...` (elevated) |
| relay probe echo | `relay/setup.py`, run on the VM with sudo |
| logs | `C:\ProgramData\netlog\pathswitch.log`, per-minute `pathswitch-YYYY-MM-DD.csv` |

Generated from [devkit](https://github.com/alexandrec90/devkit)'s project
template. The agent harness in `scripts/hooks/` is vendored from there — see
`CLAUDE.md`, "Vendored agent harness".

## Quick start

```bash
cp .env.example .env          # then fill in the placeholders
uv sync --all-extras          # creates .venv from the committed uv.lock
# no uv? pip install -e ".[dev]" works, but resolves fresh instead of from the lock
pytest
```

From devkit's checkout, `python scripts/devkit_project.py --project pathswitch <action>`
runs any shared action here (`--help` names them), with its failure kept under `logs/`.


## Layout

```text
pathswitch/                  application code
tests/                tests
scripts/                 project scripts (Python, each with tests)
scripts/hooks/           vendored agent harness — edit upstream in devkit
.devkit.toml      the per-project harness seam (NOT vendored)
```

## CI

`.github/workflows/pr-gate.yml` runs lint, tests, and the harness drift check on
every PR. The drift check is only meaningful when it can see devkit — if it prints
"nothing to do (skipping)", the gate is inert and the wiring needs fixing. Locally,
where `DEVKIT_DIR` is usually unset, `pre-commit run devkit-drift --all-files` is the
same check against the devkit rev pinned in `.pre-commit-config.yaml`.

`.github/dependabot.yml` opens weekly dependency PRs, and
`.github/workflows/dependabot-automerge.yml` merges every one of them once the gate
passes, majors included: the gate is the review, so keep it covering what you care
about. To hold one bump back, close it or comment `@dependabot ignore this major
version`: a removed `automerge` label comes back on Dependabot's next rebase.

That auto-merge workflow is **vendored** from devkit, so `sync-devkit.py --check`
compares it byte-for-byte and editing it here shows up as drift. Keep the gate's title
`PR Gate`: the auto-merge workflow waits on it by name, and a rename makes the merge job
inert without turning anything red.

`.github/actions/setup-python-env/` is **yours**, by contrast. devkit shipped it through
that same channel for one release and pulled it back out when two projects turned out to
install in ways `uv sync` cannot express, so it now arrives from `templates/` as a
one-shot copy: nothing compares it, and rewriting its steps to match how this project
installs is the supported move rather than drift. What owning it costs is the other
direction — later devkit fixes to that file never reach here.
