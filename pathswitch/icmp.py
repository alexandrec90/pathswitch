"""ICMP echo with a chosen source address (IcmpSendEcho2Ex), to probe one path at a time.

Windows uses the strong host model, so binding the source address to one adapter's
address makes the probe leave through that adapter whatever the routing table says.
Stdlib only (ctypes).
"""

from __future__ import annotations

import ctypes
import ipaddress
import sys
from typing import Any

_REPLY_SIZE = 128
_IP_SUCCESS = 0


def addr_to_dword(addr: str) -> int:
    """An IPv4 address as the network-byte-order DWORD the IP Helper API expects."""
    return int.from_bytes(ipaddress.IPv4Address(addr).packed, "little")


def parse_reply(buf: bytes) -> int | None:
    """RTT in ms from an ICMP_ECHO_REPLY, or None when its status is not IP_SUCCESS."""
    if len(buf) < 12:
        raise ValueError("reply buffer too short")
    status = int.from_bytes(buf[4:8], "little")
    if status != _IP_SUCCESS:
        return None
    return int.from_bytes(buf[8:12], "little")


class Pinger:
    """One ICMP handle; one instance per thread."""

    # Declared here, not inferred in __init__: off Windows mypy reads everything after the
    # platform check as unreachable, and `ping` would then use attributes of no type.
    _lib: Any
    _handle: int | None
    _data: ctypes.Array[ctypes.c_char]
    _reply: ctypes.Array[ctypes.c_char]

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("IcmpSendEcho2Ex is Windows-only")
        self._lib = ctypes.WinDLL("iphlpapi.dll")
        self._lib.IcmpCreateFile.restype = ctypes.c_void_p
        f = self._lib.IcmpSendEcho2Ex
        f.restype = ctypes.c_uint32
        f.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint16,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        self._handle = self._lib.IcmpCreateFile()
        self._data = ctypes.create_string_buffer(8)
        self._reply = ctypes.create_string_buffer(_REPLY_SIZE)

    def ping(self, src: str, dst: str, timeout_ms: int) -> int | None:
        n = self._lib.IcmpSendEcho2Ex(
            self._handle,
            None,
            None,
            None,
            addr_to_dword(src),
            addr_to_dword(dst),
            self._data,
            8,
            None,
            self._reply,
            _REPLY_SIZE,
            timeout_ms,
        )
        if n == 0:
            return None
        return parse_reply(self._reply.raw)
