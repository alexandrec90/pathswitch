"""Install the probe echo service on the relay VM (run there with sudo; Python 3 stdlib).

    scp relay/udpecho.py relay/setup.py ubuntu@<relay>:/tmp/ && ssh ubuntu@<relay> sudo python3 /tmp/setup.py

Idempotent. Installs udpecho.py as the systemd service ``pathswitch-echo``, then adds two
iptables rules, each only when missing, and saves them so they survive a reboot:

* nat PREROUTING: UDP to WireGuard's port 51820 whose payload starts with the probe magic
  is redirected to the echo port. WireGuard's packets start with a message type byte and
  three zero bytes, so they never match.
* filter INPUT: accept the redirected probes on the echo port, ahead of the final REJECT.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
INSTALL = Path("/usr/local/lib/pathswitch/udpecho.py")
UNIT = Path("/etc/systemd/system/pathswitch-echo.service")
WG_PORT = 51820
ECHO_PORT = 51821
MAGIC = "PSWECHO1"
UDP_PAYLOAD_OFFSET = 28  # 20-byte IPv4 header (no options) + 8-byte UDP header


def unit_text(script: Path = INSTALL) -> str:
    return f"""[Unit]
Description=pathswitch UDP probe echo
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 {script}
Restart=always
DynamicUser=yes

[Install]
WantedBy=multi-user.target
"""


def redirect_rule() -> list[str]:
    """nat PREROUTING rule spec (without -A/-C) sending probes to the echo port."""
    return [
        "PREROUTING",
        "-p",
        "udp",
        "--dport",
        str(WG_PORT),
        "-m",
        "string",
        "--algo",
        "bm",
        "--string",
        MAGIC,
        "--from",
        str(UDP_PAYLOAD_OFFSET),
        "--to",
        str(UDP_PAYLOAD_OFFSET + len(MAGIC)),
        "-j",
        "REDIRECT",
        "--to-ports",
        str(ECHO_PORT),
    ]


def accept_rule() -> list[str]:
    return ["INPUT", "-p", "udp", "--dport", str(ECHO_PORT), "-j", "ACCEPT"]


def ensure_cmds(table: str, rule: list[str], insert: bool) -> tuple[list[str], list[str]]:
    """(check argv, add argv) for one rule; INPUT rules are inserted at the top so they
    come before the image's final REJECT."""
    check = ["iptables", "-t", table, "-C", *rule]
    add = ["iptables", "-t", table, "-I" if insert else "-A", *rule]
    return check, add


def main() -> int:
    INSTALL.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(HERE / "udpecho.py", INSTALL)
    UNIT.write_text(unit_text(), encoding="utf-8")
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", "pathswitch-echo"], check=True)
    subprocess.run(["systemctl", "restart", "pathswitch-echo"], check=True)
    for table, rule, insert in (("nat", redirect_rule(), False), ("filter", accept_rule(), True)):
        check, add = ensure_cmds(table, rule, insert)
        if subprocess.run(check, capture_output=True, check=False).returncode != 0:
            subprocess.run(add, check=True)
    if shutil.which("netfilter-persistent"):
        subprocess.run(["netfilter-persistent", "save"], check=True)
    else:
        out = subprocess.run(["iptables-save"], capture_output=True, text=True, check=True)
        Path("/etc/iptables").mkdir(exist_ok=True)
        Path("/etc/iptables/rules.v4").write_text(out.stdout, encoding="utf-8")
    print("pathswitch-echo installed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
