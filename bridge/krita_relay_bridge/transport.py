"""QLocalServer JSON Lines transport, owned by Krita's main Qt thread."""
from __future__ import annotations

from functools import partial
import json
import logging
import os
import secrets
import sys
from pathlib import Path

from . import protocol
from .dispatch import Connection, RequestQueue
from .qt_compat import (CONNECTED_STATE, USER_ACCESS_OPTION, QCoreApplication, QLocalServer,
                        QLocalSocket, QObject, QTimer, Qt, pyqtSlot)
from .version import PLUGIN_VERSION

log = logging.getLogger("krita_relay_bridge")


def default_address() -> str:
    address = protocol.socket_address()
    if sys.platform != "win32" and not os.environ.get("XDG_RUNTIME_DIR"):
        for directory in (protocol.cache_dir(), Path(address).parent):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            directory.chmod(0o700)
    return address


class BridgeTransport(QObject):
    def __init__(self, queue: RequestQueue, address: str | None = None,
                 discovery: Path | None = None):
        super().__init__()
        self._queue = queue
        self._queue.before_next = QCoreApplication.processEvents
        self.address = address or default_address()
        self._discovery = discovery or protocol.discovery_path()
        self._server = QLocalServer(self)
        self._server.setSocketOptions(USER_ACCESS_OPTION)
        self._server.newConnection.connect(self._on_new_connection)
        self._clients: dict = {}
        self._connections: dict = {}

    def start(self) -> bool:
        if self._other_instance_serving():
            log.warning("another Krita instance already serves krita-relay")
            return False
        QLocalServer.removeServer(self.address)
        if not self._server.listen(self.address):
            raise RuntimeError(f"cannot listen on {self.address}: {self._server.errorString()}")
        try:
            if sys.platform != "win32":
                os.chmod(self._server.fullServerName(), 0o600)
            self._write_discovery()
        except BaseException:
            self._server.close()
            raise
        log.info("listening on %s", self._server.fullServerName())
        return True

    def stop(self) -> None:
        for sock in list(self._clients):
            self._clients.pop(sock, None)
            self._connections.pop(sock, None)
            sock.abort()
        self._server.close()
        info = self._read_discovery()
        if info and info.get("pid") == os.getpid():
            self._discovery.unlink(missing_ok=True)

    def _other_instance_serving(self) -> bool:
        addresses = []
        info = self._read_discovery()
        # On Windows probe only our own local pipe. Qt also accepts remote UNC names.
        if sys.platform != "win32" and info and info.get("address"):
            addresses.append(str(info["address"]))
        if self.address and self.address not in addresses:
            addresses.append(self.address)
        for address in addresses:
            probe = QLocalSocket()
            probe.connectToServer(address)
            serving = probe.waitForConnected(300)
            probe.abort()
            if serving:
                return True
        return False

    def _read_discovery(self) -> dict | None:
        try:
            info = json.loads(self._discovery.read_text("utf-8"))
        except (OSError, ValueError):
            return None
        return info if isinstance(info, dict) else None

    def _write_discovery(self) -> None:
        self._discovery.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if sys.platform != "win32":
            self._discovery.parent.chmod(0o700)
        payload = {"address": self._server.fullServerName(), "pid": os.getpid(),
                   "protocol_version": protocol.PROTOCOL_VERSION,
                   "plugin_version": PLUGIN_VERSION}
        tmp = self._discovery.with_name(f"{self._discovery.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        created = False
        try:
            fd = os.open(tmp, flags, 0o600)
            created = True
            try:
                if sys.platform != "win32":
                    os.fchmod(fd, 0o600)
            except Exception:
                os.close(fd)
                raise
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream)
            os.replace(tmp, self._discovery)
        except BaseException:
            if created:
                tmp.unlink(missing_ok=True)
            raise

    def _on_new_connection(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            self._clients[sock] = bytearray()
            self._connections[sock] = Connection(
                is_alive=lambda s=sock: s in self._clients and s.state() == CONNECTED_STATE)
            # Handlers pump Qt and may delete a disconnected socket. Let its native
            # readyRead/channelReadyRead emission finish before running business.
            # Bind Qt slots to the transport so a closing Windows pipe cannot
            # call a Python closure while its captured socket is being collected.
            sock.readyRead.connect(self._socket_ready, Qt.QueuedConnection)
            sock.disconnected.connect(self._socket_disconnected)
            if sock.bytesAvailable():
                QTimer.singleShot(0, partial(self._on_ready_read, sock))

    @pyqtSlot()
    def _socket_ready(self) -> None:
        self._on_ready_read(self.sender())

    @pyqtSlot()
    def _socket_disconnected(self) -> None:
        sock = self.sender()
        if sock is not None:
            self._on_disconnected(sock)

    def _reject_oversized(self, sock, buf: bytearray) -> None:
        self._reply(sock, protocol.encode(protocol.failure(
            None, protocol.INVALID_PARAMS, "request exceeds the message size limit")))
        buf.clear()
        self._clients.pop(sock, None)
        self._connections.pop(sock, None)
        sock.disconnectFromServer()

    def _on_ready_read(self, sock) -> None:
        buf = self._clients.get(sock)
        if buf is None:
            return
        while True:
            buf += bytes(sock.readAll())
            newline = buf.find(b"\n")
            if newline < 0:
                if len(buf) > protocol.MAX_MESSAGE_BYTES:
                    self._reject_oversized(sock, buf)
                return
            if newline > protocol.MAX_MESSAGE_BYTES:
                self._reject_oversized(sock, buf)
                return
            line = bytes(buf[:newline])
            del buf[:newline + 1]
            if line.strip():
                self._queue.submit(line, lambda data, s=sock: self._reply(s, data),
                                   conn=self._connections[sock])
            if sock not in self._clients:
                return

    def _reply(self, sock, data: bytes) -> None:
        if sock in self._clients and sock.state() == CONNECTED_STATE:
            sock.write(data)
            sock.flush()

    def _on_disconnected(self, sock) -> None:
        self._clients.pop(sock, None)
        self._connections.pop(sock, None)
        sock.deleteLater()
