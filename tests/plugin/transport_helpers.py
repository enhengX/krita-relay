"""Helpers for exercising the real Qt transport."""
import select
import socket
import sys
import threading
import time

from krita_relay_bridge import protocol


def message(req_id, op, params=None, deadline=None):
    return protocol.encode(protocol.request(
        req_id, op, params or {}, deadline if deadline is not None else protocol.monotonic() + 10))


def pump(qapp, until, timeout=3):
    end = time.monotonic() + timeout
    while not until():
        assert time.monotonic() < end, "timed out waiting for Qt events"
        qapp.processEvents()
        threading.Event().wait(0.001)


def connect(transport):
    address = transport.address
    if sys.platform == "win32":
        import win32pipe
        from PyQt5.QtCore import QCoreApplication
        from krita_relay.windows import NamedPipe

        class TestPipe(NamedPipe):
            def readable(self):
                return win32pipe.PeekNamedPipe(self._handle, 0)[1] > 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.close()

        previous = len(transport._clients)
        client = TestPipe(address)
        client.settimeout(2)
        # Qt must accept the pipe and start its first read before a synchronous write.
        pump(QCoreApplication, lambda: len(transport._clients) > previous)
        return client
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.connect(address)
    return client


def receive(qapp, client, count=1):
    data = bytearray()

    def enough():
        readable = client.readable() if sys.platform == "win32" else select.select([client], [], [], 0)[0]
        if readable:
            data.extend(client.recv(65536))
        return data.count(b"\n") >= count

    pump(qapp, enough)
    return [protocol.decode(line) for line in bytes(data).splitlines()[:count]]


def handshake(qapp, client, req_id="hello"):
    client.sendall(message(req_id, "hello", {"protocol_version": protocol.PROTOCOL_VERSION}))
    assert receive(qapp, client)[0]["ok"]
