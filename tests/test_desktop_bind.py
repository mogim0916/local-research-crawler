"""Binding exclusivity and immediate fixed-port restart without production ports."""
from types import SimpleNamespace
import socket

import pytest

from local_crawler.desktop import sockets


class FakeSocket:
    def __init__(self, *, fail_bind=False):
        self.options = []
        self.fail_bind = fail_bind
        self.closed = False
        self.address = None
        self.blocking = True

    def setsockopt(self, *args):
        self.options.append(args)

    def bind(self, address):
        if self.fail_bind:
            raise OSError("synthetic occupied port")
        self.address = address

    def listen(self, backlog):
        self.backlog = backlog

    def setblocking(self, blocking):
        self.blocking = blocking

    def close(self):
        self.closed = True


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_binding_options_restart_safely_without_listener_sharing(monkeypatch, platform):
    fake = FakeSocket()
    monkeypatch.setattr(sockets, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(socket, "SO_EXCLUSIVEADDRUSE", -5, raising=False)
    monkeypatch.setattr(socket, "socket", lambda family, kind: fake)
    assert sockets.reserve_socket(40000) is fake
    expected = socket.SO_EXCLUSIVEADDRUSE if platform == "win32" else socket.SO_REUSEADDR
    assert fake.options == [(socket.SOL_SOCKET, expected, 1)]
    assert fake.address == ("127.0.0.1", 40000) and fake.blocking is False
    assert not fake.closed


def test_failed_reservation_closes_only_created_socket(monkeypatch):
    fake = FakeSocket(fail_bind=True)
    monkeypatch.setattr(socket, "socket", lambda family, kind: fake)
    with pytest.raises(OSError, match="synthetic occupied port"):
        sockets.reserve_socket(40000)
    assert fake.closed


def test_live_listener_remains_exclusive():
    with sockets.reserve_socket(0) as listener:
        port = listener.getsockname()[1]
        assert port not in {8765, 8766}
        with pytest.raises(OSError):
            sockets.reserve_socket(port)


def test_same_fixed_port_can_rebind_after_server_active_close():
    listener = sockets.reserve_socket(0)
    listener.setblocking(True)
    listener.settimeout(3)
    port = listener.getsockname()[1]
    assert port not in {8765, 8766}
    client = socket.create_connection(("127.0.0.1", port), timeout=3)
    accepted = None
    try:
        accepted, _ = listener.accept()
        accepted.close()
        assert client.recv(1) == b""  # Peer observes the server's FIN first.
    finally:
        if accepted:
            accepted.close()
        client.close()
        listener.close()
    with sockets.reserve_socket(port) as restarted:
        assert restarted.getsockname()[1] == port
