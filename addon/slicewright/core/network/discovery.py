# SPDX-License-Identifier: GPL-3.0-or-later
"""Finding Bambu printers on the local network by their announcements (03 section 8.8). No ``bpy``, no threads.

A printer broadcasts an SSDP-style ``NOTIFY`` datagram every few seconds to UDP port 2021 (``USN`` is its serial number,
``DevModel.bambu.com`` its model code, ``DevName.bambu.com`` its name). :func:`listen` only **receives**: it sends nothing,
scans no address and connects to nothing. It runs only when the user asks, behind the online-access gate. What it hears is
unauthenticated, so it can only *propose* a printer: only a local address is accepted, every field is bounded and cleaned,
and talking to the printer still needs the access code and the trusted certificate. The format is from community captures,
not a Bambu specification.

Another program that holds the port without sharing it (Bambu Studio does) keeps the datagrams to itself: the search
then fails with a message that says to quit it.
"""
from __future__ import annotations

import errno
import ipaddress
import re
import socket
import time
from dataclasses import dataclass
from typing import Callable, Iterator

from ..ticking import IDLE
from .access import require_network
from .errors import NetError
from .nbsocket import CancelToken

BAMBU_PORTS = (2021, 1990)
LISTEN_S = 15.0
MAX_DATAGRAM = 4096
MAX_FOUND = 64
MAX_PER_STEP = 32
SERVICE = "urn:bambulab-com:device:3dprinter:"
_SERIAL = re.compile(r"^[A-Za-z0-9]{4,32}$")
_MODEL = re.compile(r"^[A-Za-z0-9._-]{1,16}$")
_CTL = re.compile(r"[\x00-\x1f\x7f]")


class DiscoveryError(NetError):
    """Nothing could be listened on; the message is for the user."""
    kind = "discovery"


@dataclass(frozen=True)
class Found:
    serial: str
    host: str
    name: str = ""
    model: str = ""                  # the announced model code, e.g. N7
    connect: str = ""                # "lan", "cloud" or ""


@dataclass(frozen=True)
class Result:
    found: tuple[Found, ...]
    busy: tuple[int, ...] = ()       # secondary ports another program holds


def local_address(text: str) -> str | None:
    """``text`` as an IPv4 address of the local network, else ``None``: an access code must never be offered to an address
    out on the internet because a datagram said so."""
    try:
        address = ipaddress.IPv4Address(text.strip())
    except ValueError:
        return None
    if address.is_unspecified or address.is_multicast or address.is_reserved:
        return None
    return str(address) if address.is_private or address.is_link_local else None


def parse_announcement(data: bytes, source: str) -> Found | None:
    """The printer a datagram from ``source`` announces, or ``None`` if it is not a Bambu printer announcement. The
    address is the sender's; the ``Location`` header is not trusted over it."""
    if not data or len(data) > MAX_DATAGRAM:
        return None
    lines = data.decode("utf-8", "replace").split("\n")
    first = lines[0].strip().upper()
    if not (first.startswith("NOTIFY ") or first.startswith("HTTP/1.1 200")):
        return None
    headers: dict[str, str] = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if sep:
            headers.setdefault(key.strip().lower(), value.strip())
    service = headers.get("nt") or headers.get("st") or ""
    if not service.lower().startswith(SERVICE) or headers.get("nts", "").lower() == "ssdp:byebye":
        return None
    serial = headers.get("usn", "").upper()
    host = local_address(source)
    if not _SERIAL.match(serial) or host is None:
        return None
    model = headers.get("devmodel.bambu.com", "")
    connect = headers.get("devconnect.bambu.com", "").lower()
    name = _CTL.sub("", headers.get("devname.bambu.com", "").replace("�", "")).strip()[:64]
    return Found(serial, host, name, model if _MODEL.match(model) else "",
                 connect if connect in ("lan", "cloud") else "")


def _open(port: int, bind_host: str) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):              # shares the port with a program that also asks to share it
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.setblocking(False)
        sock.bind((bind_host, port))
    except OSError:
        sock.close()
        raise
    return sock


def listen(duration_s: float = LISTEN_S, *, ports: tuple[int, ...] = BAMBU_PORTS, bind_host: str = "",
           cancel: CancelToken | None = None, clock: Callable[[], float] = time.monotonic,
           on_found: Callable[[Found], None] | None = None) -> Iterator:
    """Generator: receive announcements for ``duration_s`` seconds and return a :class:`Result` (one entry per serial, the
    latest announcement, in the order first heard). ``on_found`` is told about each new or changed printer. Raises
    :class:`DiscoveryError` at once when the first port (the one printers announce on) or every port is unavailable,
    so the user does not wait for nothing. Closing the generator closes the sockets."""
    require_network()
    cancel = cancel or CancelToken()
    sockets: list[socket.socket] = []
    busy: list[int] = []
    found: dict[str, Found] = {}
    try:
        for port in ports:
            try:
                sockets.append(_open(port, bind_host))
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    raise DiscoveryError(f"Could not listen on UDP port {port} "
                                         f"({errno.errorcode.get(exc.errno, 'error')})") from None
                busy.append(port)
        if not sockets or ports[0] in busy:
            raise DiscoveryError(busy_message(tuple(busy)))
        deadline = clock() + duration_s
        while clock() < deadline:
            cancel.check()
            received = False
            for sock in sockets:
                for _ in range(MAX_PER_STEP):
                    try:
                        data, address = sock.recvfrom(MAX_DATAGRAM + 1)
                    except (BlockingIOError, InterruptedError):
                        break
                    except OSError as exc:
                        raise DiscoveryError(f"Listening for printers failed "
                                             f"({errno.errorcode.get(exc.errno, 'error')})") from None
                    received = True
                    printer = parse_announcement(data, address[0])
                    if printer is None or (printer.serial not in found and len(found) >= MAX_FOUND):
                        continue
                    if found.get(printer.serial) != printer:
                        found[printer.serial] = printer
                        if on_found is not None:
                            on_found(printer)
            yield None if received else IDLE
        return Result(tuple(found.values()), tuple(busy))
    finally:
        for sock in sockets:
            sock.close()


def busy_message(ports: tuple[int, ...]) -> str:
    listed = ", ".join(str(p) for p in ports)
    return (f"Another program is using UDP port {listed}. Quit Bambu Studio or OrcaSlicer and search again, "
            f"or add the printer by hand")
