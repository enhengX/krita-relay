"""A bounded Unix JSON Lines peer for real client/entry-point contract tests."""
from contextlib import contextmanager
import json
import socket
import threading
import tempfile
from pathlib import Path
from krita_relay.contract.wire import protocol


@contextmanager
def socket_bridge(tmp_path, handler):
    short_root = tempfile.TemporaryDirectory(prefix='krita-relay-peer-', dir='/tmp')
    address = str(Path(short_root.name) / 'bridge.sock')
    server = socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    server.bind(address)
    server.listen()
    server.settimeout(0.1)
    discovery = tmp_path / 'bridge.json'
    discovery.write_text(json.dumps({'address':address}))
    done = threading.Event()
    calls, errors = [], []
    def serve():
        try:
            while not done.is_set():
                try:
                    conn,_ = server.accept()
                except socket.timeout:
                    continue
                with conn:
                    conn.settimeout(2)
                    reader = conn.makefile('rb')
                    while True:
                        line = reader.readline()
                        if not line:
                            break
                        message = protocol.decode(line)
                        calls.append(message)
                        response = handler(message, conn)
                        if response is None:
                            break
                        conn.sendall(protocol.encode(protocol.success(message['id'],response)))
                    reader.close()
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=serve,daemon=True)
    thread.start()
    try:
        yield discovery,calls
    finally:
        done.set()
        thread.join(3)
        server.close()
        short_root.cleanup()
        assert not thread.is_alive()
        assert not errors, errors
