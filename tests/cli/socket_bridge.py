"""Bounded Qt JSON Lines peer for native Unix socket and Windows pipe clients."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import threading
import uuid

from PyQt5.QtNetwork import QLocalServer, QLocalSocket

from krita_relay.contract.wire import protocol


class _Peer:
    def __init__(self, sock):
        self.sock = sock

    def sendall(self, data):
        assert self.sock.write(data) == len(data)
        while self.sock.bytesToWrite():
            assert self.sock.waitForBytesWritten(2000)

    def shutdown(self, how):
        self.sock.abort()


@contextmanager
def socket_bridge(tmp_path, handler):
    done, ready = threading.Event(), threading.Event()
    discovery = tmp_path / "bridge.json"
    calls, errors = [], []

    def serve():
        server = QLocalServer()
        server.setSocketOptions(QLocalServer.UserAccessOption)
        try:
            address = ("krita-relay-" + uuid.uuid4().hex if os.name == "nt"
                       else str(Path(short_root) / "bridge.sock"))
            assert server.listen(address), server.errorString()
            if os.name != "nt":
                Path(address).chmod(0o600)
            discovery.write_text(json.dumps({"address": server.fullServerName()}), encoding="utf-8")
            if os.name != "nt":
                discovery.chmod(0o600)
            ready.set()
            while not done.is_set():
                if not server.waitForNewConnection(50)[0]:
                    continue
                sock = server.nextPendingConnection()
                conn = _Peer(sock)
                while sock.state() == QLocalSocket.ConnectedState:
                    if not sock.canReadLine():
                        if not sock.waitForReadyRead(2000):
                            break
                        continue
                    message = protocol.decode(bytes(sock.readLine()))
                    calls.append(message)
                    response = handler(message, conn)
                    if response is None:
                        break
                    conn.sendall(protocol.encode(protocol.success(message["id"], response)))
                sock.disconnectFromServer()
        except BaseException as exc:
            errors.append(exc)
        finally:
            ready.set()
            server.close()

    with tempfile.TemporaryDirectory(prefix="krita-relay-peer-", dir=None if os.name == "nt" else "/tmp") as short_root:
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            assert ready.wait(3) and not errors, errors
            yield discovery, calls
        finally:
            done.set()
            thread.join(3)
            assert not thread.is_alive()
            assert not errors, errors
