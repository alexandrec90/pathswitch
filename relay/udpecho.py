"""Echo service on the relay VM for pathswitch's UDP probes (pathswitch/udpprobe.py).

Listens on UDP 51821. Nothing reaches that port from outside (Oracle's security list does
not open it); probes arrive at WireGuard's port 51820 and an iptables rule matching their
magic prefix redirects them here (relay/setup.py). Answers a
well-formed probe with itself, ignores everything else. Python 3 stdlib only, as the VM
has no virtualenv.
"""

from __future__ import annotations

import socket
import struct
import sys

MAGIC = b"PSWECHO1"
SIZE = struct.calcsize("!8sQ")
PORT = 51821


def echo_reply(data: bytes) -> bytes | None:
    """The probe itself, or None: same size as the request, so it can never amplify."""
    if len(data) == SIZE and data[:8] == MAGIC:
        return data
    return None


def serve(port: int = PORT) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", port))  # noqa: S104 - only redirected probes can reach it
    while True:
        data, addr = sock.recvfrom(64)
        reply = echo_reply(data)
        if reply is not None:
            sock.sendto(reply, addr)


if __name__ == "__main__":
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else PORT)
