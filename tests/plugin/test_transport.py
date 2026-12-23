import json
import os
import socket
import sys
import tempfile
import threading
import uuid
from pathlib import Path

import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import Dispatcher, RequestQueue
from krita_relay_bridge.qt_compat import QT_API
from krita_relay_bridge.transport import BridgeTransport
from krita_relay_bridge.version import PLUGIN_VERSION

from .transport_helpers import connect, handshake, message, pump, receive


@pytest.fixture
def address():
    if sys.platform == "win32":
        yield "\\\\.\\pipe\\krita-relay-" + uuid.uuid4().hex
        return
    with tempfile.TemporaryDirectory(prefix="krita-relay-", dir="/tmp") as directory:
        yield str(Path(directory) / "b.sock")


def make_transport(address, discovery, ops=None, limit=8):
    return BridgeTransport(RequestQueue(Dispatcher({
        "hello": lambda p: {"protocol_version": protocol.PROTOCOL_VERSION},
        "echo": lambda p: p, **(ops or {})}), limit=limit),
        address=address, discovery=discovery)


def test_transport_uses_pyqt5():
    assert QT_API == "PyQt5"


def test_two_requests_in_one_write_get_ordered_replies(qapp, address, tmp_path):
    transport = make_transport(address, tmp_path / "config/bridge.json")
    assert transport.start()
    try:
        with connect(transport) as client:
            handshake(qapp, client)
            client.sendall(message(1, "echo", {"n": 1}) + message(2, "echo", {"n": 2}))
            replies = receive(qapp, client, 2)
            assert [(r["id"], r["result"]) for r in replies] == [(1, {"n": 1}), (2, {"n": 2})]
    finally:
        transport.stop()


def test_business_runs_after_native_socket_finishes_ready_read(qapp, address, tmp_path):
    from PyQt5.QtNetwork import QAbstractSocket

    order = []
    transport = make_transport(address, tmp_path / "bridge.json",
                               {"target": lambda p: order.append("business") or {}})
    assert transport.start()
    try:
        with connect(transport) as client:
            handshake(qapp, client)
            server_socket = next(iter(transport._clients))
            if sys.platform == "win32":
                server_socket.readyRead.connect(lambda: order.append("native-read-finished"))
            else:
                native_socket = server_socket.findChild(QAbstractSocket)
                assert native_socket is not None
                native_socket.channelReadyRead.connect(lambda channel: order.append("native-read-finished"))
            client.sendall(message("target", "target"))
            assert receive(qapp, client)[0]["ok"]
            assert order == ["native-read-finished", "business"]
    finally:
        transport.stop()


def test_request_split_across_writes(qapp, address, tmp_path):
    transport = make_transport(address, tmp_path / "config/bridge.json")
    assert transport.start()
    try:
        with connect(transport) as client:
            handshake(qapp, client)
            data = message(5, "echo", {"k": "v"})
            client.sendall(data[:7])
            qapp.processEvents()
            client.sendall(data[7:])
            assert receive(qapp, client)[0]["result"] == {"k": "v"}
    finally:
        transport.stop()


def test_discovery_file_and_socket_permissions(qapp, address, tmp_path):
    discovery = tmp_path / "config/bridge.json"
    transport = make_transport(address, discovery)
    assert transport.start()
    info = json.loads(discovery.read_text())
    assert info["pid"] == os.getpid()
    assert info["protocol_version"] == protocol.PROTOCOL_VERSION
    assert info["plugin_version"] == PLUGIN_VERSION
    if sys.platform != "win32":
        assert discovery.stat().st_mode & 0o777 == 0o600
        assert discovery.parent.stat().st_mode & 0o777 == 0o700
        assert Path(info["address"]).stat().st_mode & 0o777 == 0o600
    transport.stop()
    assert not discovery.exists()


def test_second_instance_does_not_serve(qapp, address, tmp_path):
    discovery = tmp_path / "config/bridge.json"
    first = make_transport(address, discovery)
    assert first.start()
    try:
        assert make_transport(address, discovery).start() is False
    finally:
        first.stop()


def test_stale_discovery_is_replaced(qapp, address, tmp_path):
    discovery = tmp_path / "bridge.json"
    discovery.write_text(json.dumps({"address": address + "-dead", "pid": os.getpid() + 10000}))
    transport = make_transport(address, discovery)
    assert transport.start()
    try:
        assert json.loads(discovery.read_text())["address"] == address
    finally:
        transport.stop()


@pytest.mark.skipif(sys.platform == "win32", reason="named pipes have no socket file")
def test_leftover_socket_file_is_removed(qapp, address, tmp_path):
    Path(address).write_text("leftover")
    transport = make_transport(address, tmp_path / "bridge.json")
    assert transport.start()
    try:
        with connect(transport):
            pass
    finally:
        transport.stop()


def test_multi_client_requests_during_handler_stay_serial(qapp, address, tmp_path):
    order, clients = [], []

    def slow(_):
        order.append("slow-start")
        clients[1].sendall(message(2, "fast"))
        pump(qapp, lambda: len(transport._queue._pending) == 1)
        order.append("slow-end")
        return {}

    transport = make_transport(address, tmp_path / "bridge.json",
                               {"slow": slow, "fast": lambda p: order.append("fast")})
    assert transport.start()
    try:
        for _ in range(2):
            clients.append(connect(transport))
            handshake(qapp, clients[-1])
        clients[0].sendall(message(1, "slow"))
        receive(qapp, clients[0])
        receive(qapp, clients[1])
        assert order == ["slow-start", "slow-end", "fast"]
    finally:
        for client in clients:
            client.close()
        transport.stop()


@pytest.mark.parametrize("consume_disconnect", [False, True], ids=["ready-not-consumed", "consumed"])
def test_peer_close_cancels_queued_edit_at_real_transport_handoff(
        qapp, address, tmp_path, consume_disconnect):
    clients, order, disconnected = [], [], []
    target_queued, peer_closed = threading.Event(), threading.Event()
    errors = []

    def close_peer():
        try:
            assert target_queued.wait(3)
            if sys.platform != "win32":
                clients[1].shutdown(socket.SHUT_RDWR)
            clients[1].close()
            peer_closed.set()
        except BaseException as error:
            errors.append(error)
            peer_closed.set()

    def slow(_):
        order.append("slow-start")
        clients[1].sendall(message(2, "write"))
        pump(qapp, lambda: len(transport._queue._pending) == 1)
        target_queued.set()
        # Deliberately no processEvents here: peer close completes, but its Qt
        # disconnected callback has not run when the active handler returns.
        assert peer_closed.wait(3)
        if consume_disconnect:
            pump(qapp, lambda: bool(disconnected))
        else:
            assert disconnected == []
            assert len(transport._clients) == 2
        order.append("slow-end")
        return {}

    transport = make_transport(address, tmp_path / "bridge.json",
                               {"slow": slow, "write": lambda p: order.append("write")})
    original = transport._on_disconnected

    def observed_disconnect(sock):
        disconnected.append(sock)
        original(sock)

    transport._on_disconnected = observed_disconnect
    assert transport.start()
    worker = threading.Thread(target=close_peer)
    try:
        for _ in range(2):
            clients.append(connect(transport))
            handshake(qapp, clients[-1])
        worker.start()
        clients[0].sendall(message(1, "slow"))
        assert receive(qapp, clients[0])[0]["ok"]
        worker.join(3)
        assert errors == []
        assert not worker.is_alive()
        assert disconnected
        assert order == ["slow-start", "slow-end"]
        assert not transport._queue._pending
    finally:
        target_queued.set()
        for client in clients:
            client.close()
        worker.join(3)
        transport.stop()


def test_real_transport_queue_full_returns_busy_without_target_handler(qapp, address, tmp_path):
    calls, clients = [], []

    def slow(_):
        clients[1].sendall(message(2, "echo"))
        pump(qapp, lambda: len(transport._queue._pending) == 1)
        clients[2].sendall(message(3, "target"))
        replies.extend(receive(qapp, clients[2]))
        return {}

    replies = []
    transport = make_transport(address, tmp_path / "bridge.json",
                               {"slow": slow, "target": lambda p: calls.append(1)}, limit=1)
    assert transport.start()
    try:
        for _ in range(3):
            clients.append(connect(transport))
            handshake(qapp, clients[-1])
        clients[0].sendall(message(1, "slow"))
        assert receive(qapp, clients[0])[0]["ok"]
        assert replies[0]["error"]["code"] == protocol.BUSY
        assert calls == []
    finally:
        for client in clients:
            client.close()
        transport.stop()


def test_oversized_newline_terminated_request_is_rejected_and_disconnects(qapp, address, tmp_path, monkeypatch):
    monkeypatch.setattr(protocol, "MAX_MESSAGE_BYTES", 1024)
    transport = make_transport(address, tmp_path / "bridge.json")
    assert transport.start()
    try:
        with connect(transport) as client:
            handshake(qapp, client)
            client.sendall(b'{"id":"big","op":"echo","params":{"blob":"' + b"a" * 1088 + b'"}}\n')
            replies = receive(qapp, client)
            assert replies[0]["ok"] is False and replies[0]["error"]["code"] == protocol.INVALID_PARAMS
            pump(qapp, lambda: not transport._clients)
    finally:
        transport.stop()
