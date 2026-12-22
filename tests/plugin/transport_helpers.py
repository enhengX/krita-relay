"""Helpers for exercising the real Qt transport."""
import select
import socket
import threading
import time

from krita_relay_bridge import protocol


def message(req_id, op, params=None, deadline=None):
    return protocol.encode(protocol.request(
        req_id, op, params or {}, deadline if deadline is not None else time.monotonic() + 10))


def pump(qapp, until, timeout=3):
    end = time.monotonic() + timeout
    while not until():
        assert time.monotonic() < end, "timed out waiting for Qt events"
        qapp.processEvents()
        threading.Event().wait(0.001)


def connect(address):
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.connect(address)
    return client


def receive(qapp, client, count=1):
    data = bytearray()

    def enough():
        if select.select([client], [], [], 0)[0]:
            data.extend(client.recv(65536))
        return data.count(b"\n") >= count

    pump(qapp, enough)
    return [protocol.decode(line) for line in bytes(data).splitlines()[:count]]


def handshake(qapp, client, req_id="hello"):
    client.sendall(message(req_id, "hello", {"protocol_version": protocol.PROTOCOL_VERSION}))
    assert receive(qapp, client)[0]["ok"]
