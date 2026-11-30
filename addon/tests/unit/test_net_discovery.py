# SPDX-License-Identifier: GPL-3.0-or-later
"""core/network/discovery.py: reading Bambu announcements and listening for them (over loopback)."""
from __future__ import annotations

import socket

import fake_net
import pytest
from slicewright.core.network import access, discovery as d, errors
from slicewright.core.network.nbsocket import CancelToken

SERIAL = "22E00A000000001"


@pytest.fixture(autouse=True)
def allow():
    access.set_provider(lambda: access.ALLOW)
    yield
    access.set_provider(None)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(gen, send=(), port=0):
    """Drive the listener with a fake clock, sending the datagrams after the sockets are open."""
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    pending = list(send)
    try:
        while True:
            next(gen)
            while pending:
                sender.sendto(pending.pop(0), ("127.0.0.1", port))
    except StopIteration as stop:
        return stop.value
    finally:
        sender.close()
        gen.close()


def listener(port, **kw):
    kw.setdefault("duration_s", 0.3)
    return d.listen(ports=(port,), bind_host="127.0.0.1", **kw)


# -- parsing -----------------------------------------------------------------------------------------------------

def test_an_announcement_is_read():
    data = fake_net.bambu_announcement(SERIAL, name="My P2S", model="N7", connect="lan", location="192.168.1.50")
    assert d.parse_announcement(data, "192.168.1.50") == d.Found(SERIAL, "192.168.1.50", "My P2S", "N7", "lan")


def test_the_sender_address_wins_over_the_location_header():
    data = fake_net.bambu_announcement(SERIAL, location="8.8.8.8")
    assert d.parse_announcement(data, "192.168.1.51").host == "192.168.1.51"


@pytest.mark.parametrize("source", ["8.8.8.8", "239.255.255.250", "0.0.0.0", "255.255.255.255", "not an address", "::1"])
def test_only_local_senders_are_accepted(source):
    assert d.parse_announcement(fake_net.bambu_announcement(SERIAL), source) is None


@pytest.mark.parametrize("data", [
    b"", b"hello", b"M-SEARCH * HTTP/1.1\r\n\r\n",
    b"NOTIFY * HTTP/1.1\r\nNT: upnp:rootdevice\r\nUSN: 22E00A000000001\r\n\r\n",        # some other device
    fake_net.bambu_announcement("no spaces allowed"), fake_net.bambu_announcement("a"),
    fake_net.bambu_announcement(SERIAL, nts="ssdp:byebye"),
    fake_net.bambu_announcement(SERIAL) + b"x" * d.MAX_DATAGRAM])
def test_other_datagrams_are_ignored(data):
    assert d.parse_announcement(data, "192.168.1.50") is None


def test_odd_fields_are_cleaned():
    data = fake_net.bambu_announcement(SERIAL.lower(), name="a\x1bb\x00" + "n" * 200 + "", model="bad model!",
                                       connect="weird")
    found = d.parse_announcement(data, "10.0.0.2")
    assert found.serial == SERIAL and found.model == "" and found.connect == ""
    assert found.name.startswith("abnnn") and len(found.name) == 64
    assert d.parse_announcement(b"NOTIFY * HTTP/1.1\nNT: " + d.SERVICE.encode() + b"1\nUSN: " + SERIAL.encode() + b"\n\xff",
                                "10.0.0.2").serial == SERIAL


# -- listening ---------------------------------------------------------------------------------------------------

def test_listen_returns_each_printer_once_with_its_latest_announcement():
    port, heard = free_port(), []
    send = [b"noise", fake_net.bambu_announcement(SERIAL, name="old"),
            fake_net.bambu_announcement("SECOND123", name="two"), fake_net.bambu_announcement(SERIAL, name="new"),
            fake_net.bambu_announcement(SERIAL, name="new")]
    result = run(listener(port, on_found=heard.append), send, port)
    assert [(f.serial, f.name) for f in result.found] == [(SERIAL, "new"), ("SECOND123", "two")]
    assert [f.name for f in heard] == ["old", "two", "new"] and result.busy == ()


def test_the_number_of_printers_is_bounded(monkeypatch):
    monkeypatch.setattr(d, "MAX_FOUND", 2)
    port = free_port()
    send = [fake_net.bambu_announcement(f"SERIAL{i:03}") for i in range(5)]
    assert len(run(listener(port), send, port).found) == 2


def test_the_sockets_are_closed_afterwards_and_on_cancel():
    port, cancel = free_port(), CancelToken()
    gen = listener(port, duration_s=30, cancel=cancel)
    next(gen)
    cancel.cancel()
    with pytest.raises(errors.Cancelled):
        next(gen)
    gen = listener(port, duration_s=30)
    next(gen)
    gen.close()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", port))                                       # free again


def test_the_announcement_port_held_by_another_program_fails_at_once():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:      # holds it without sharing, like Bambu Studio
        other.bind(("127.0.0.1", 0))
        taken, free = other.getsockname()[1], free_port()
        for ports in ((taken, free), (taken,)):
            with pytest.raises(d.DiscoveryError, match="Quit Bambu Studio"):
                next(d.listen(30, ports=ports, bind_host="127.0.0.1"))   # on the first step, not after the wait
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", free))                                  # what was opened is closed again


def test_a_held_secondary_port_is_only_noted():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
        other.bind(("127.0.0.1", 0))
        taken, free = other.getsockname()[1], free_port()
        result = run(d.listen(0.1, ports=(free, taken), bind_host="127.0.0.1"))
        assert result.busy == (taken,) and result.found == ()


def test_nothing_is_opened_while_offline(monkeypatch):
    access.set_provider(lambda: access.Access(False, "off"))

    def forbidden(*_a, **_k):
        raise AssertionError("a socket was opened")

    monkeypatch.setattr(d.socket, "socket", forbidden)
    with pytest.raises(access.OnlineAccessDenied):
        next(d.listen(0.1))


def test_the_listener_never_sends():
    for name in ("send", "sendto", "sendall", "connect"):
        assert f".{name}(" not in open(d.__file__, encoding="utf-8").read()
