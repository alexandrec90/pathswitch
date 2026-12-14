"""UDP round-trip probes to the relay, the way the tunnel itself travels.

ICMP is the wrong yardstick: on the home 5G link plain pings lost 17-20% while the tunnel's
UDP lost nothing over the same minute (2026-12-13), so a ping-based score sent the game
away from a network that was fine. These probes go to the relay's WireGuard port, 51820,
so every network treats them exactly like the tunnel's packets. On the relay an iptables
rule matching the MAGIC prefix redirects them to a small echo service (``udpecho.py``);
WireGuard's own packets never start with it.

Binding the socket to one adapter's address makes Windows (strong host model) send the
probe out of that adapter whatever the routing table says. Stdlib only.
"""

from __future__ import annotations

import socket
import struct
import time

MAGIC = b"PSWECHO1"
PORT = 51820
_FMT = "!8sQ"  # magic, sequence
SIZE = struct.calcsize(_FMT)


def pack(seq: int) -> bytes:
    return struct.pack(_FMT, MAGIC, seq & 0xFFFFFFFFFFFFFFFF)


def unpack(data: bytes) -> int | None:
    """The sequence number of a probe or its echo, None for anything else."""
    if len(data) != SIZE:
        return None
    magic, seq = struct.unpack(_FMT, data)
    return seq if magic == MAGIC else None


class UdpPinger:
    """One socket per source address; one instance per thread."""

    def __init__(self, port: int = PORT) -> None:
        self.port = port
        self._sock: socket.socket | None = None
        self._src: str | None = None
        self._seq = 0

    def _socket(self, src: str) -> socket.socket:
        if self._sock is None or self._src != src:
            if self._sock is not None:
                self._sock.close()
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._sock.bind((src, 0))
            self._src = src
        return self._sock

    def ping(self, src: str, dst: str, timeout_ms: int) -> int | None:
        """RTT in ms of one probe, or None when no echo came back in time."""
        try:
            sock = self._socket(src)
            self._seq += 1
            want = self._seq
            start = time.perf_counter()
            deadline = start + timeout_ms / 1000.0
            sock.sendto(pack(want), (dst, self.port))
            while True:
                left = deadline - time.perf_counter()
                if left <= 0:
                    return None
                sock.settimeout(left)
                data, _ = sock.recvfrom(64)
                if unpack(data) == want:  # late echoes of earlier probes are dropped
                    return max(0, round((time.perf_counter() - start) * 1000))
        except OSError:  # timeout, address gone, network unreachable
            if self._sock is not None:
                self._sock.close()
            self._sock = None
            return None
