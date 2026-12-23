"""Synchronous Bridge client. Each business request owns its connection."""
from __future__ import annotations

import json
import socket
import sys
from krita_relay.contract.wire import protocol

UNKNOWN_HINT = ("The result is unknown; the edit may already have taken effect. "
                "Observe the document and undo state before deciding what to do; do not resend the edit.")
NOT_CONNECTED_HINT = ("Cannot connect to Krita. Start Krita, enable KritaRelay Bridge "
                      "in Python Plugin Manager, and restart Krita.")


def unknown_edit_hint(document_id):
    if document_id:
        return (f"Document {document_id}: the edit outcome is unknown and may already have taken effect. "
                "Observe this document and its undo state before deciding what to do; do not resend the edit.")
    return UNKNOWN_HINT


class ClientError(protocol.OpError):
    def __init__(self, code, message, *, business_sent=False, unknown_result=False):
        super().__init__(code, message)
        self.business_sent = business_sent
        self.unknown_result = unknown_result


class OpsClient:
    def __init__(self, request_id, deadline_mono, *, discovery=None):
        self.request_id, self.deadline_mono = request_id, deadline_mono
        self.discovery = discovery or protocol.discovery_path()
        self.socket = None
        self.plugin_info = None
        self._buffer = bytearray()
        self._sequence = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.socket is not None:
            self.socket.close()
            self.socket = None

    def call(self, op, params=None):
        self._connect()
        params = params or {}
        return self._roundtrip(op, params)

    def _connect(self):
        if self.socket is not None:
            return
        protocol.remaining(self.deadline_mono)
        try:
            address = json.loads(self.discovery.read_text("utf-8"))["address"]
            if sys.platform == "win32":
                from .windows import NamedPipe
                self.socket = NamedPipe(address)
            else:
                self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.socket.settimeout(protocol.remaining(self.deadline_mono))
                self.socket.connect(address)
            self.plugin_info = self._roundtrip(
                "hello", {"protocol_version": protocol.PROTOCOL_VERSION})
            if self.plugin_info.get("protocol_version") != protocol.PROTOCOL_VERSION:
                raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge protocol differs; install the matching KritaRelay Bridge")
        except protocol.OpError:
            self.close()
            raise
        except (OSError, ValueError, KeyError, TypeError):
            self.close()
            raise ClientError(protocol.KRITA_NOT_CONNECTED, NOT_CONNECTED_HINT) from None

    def _roundtrip(self, op, params):
        self._sequence += 1
        req_id = f"{self.request_id}:{self._sequence}"
        is_write = op in protocol.WRITE_OPS
        unknown_hint = unknown_edit_hint(params.get("document_id"))
        started_send = False
        try:
            self.socket.settimeout(protocol.remaining(self.deadline_mono))
            payload = protocol.encode(protocol.request(req_id, op, params, self.deadline_mono))
            started_send = True
            self.socket.sendall(payload)
            while True:
                response = self._read_response()
                if response.get("id") == req_id:
                    break
            valid_error = (response.get("ok") is False and isinstance(response.get("error"), dict)
                           and isinstance(response["error"].get("code"), str)
                           and isinstance(response["error"].get("message"), str))
            if not (response.get("ok") is True and isinstance(response.get("result"), dict) or valid_error):
                raise ValueError("invalid response envelope")
        except (socket.timeout, TimeoutError):
            self.close()
            raise ClientError(protocol.TIMEOUT, unknown_hint if is_write and started_send else
                              "The request deadline expired before a valid response arrived",
                              business_sent=started_send, unknown_result=is_write and started_send) from None
        except protocol.OpError as exc:
            if exc.code == protocol.TIMEOUT and is_write and started_send:
                self.close()
                raise ClientError(protocol.TIMEOUT, unknown_hint, business_sent=True,
                                  unknown_result=True) from None
            raise
        except (OSError, ValueError, EOFError):
            self.close()
            raise ClientError(protocol.KRITA_NOT_CONNECTED,
                              unknown_hint if is_write and started_send else NOT_CONNECTED_HINT,
                              business_sent=started_send, unknown_result=is_write and started_send) from None
        if valid_error:
            raise protocol.OpError(response["error"]["code"], response["error"]["message"])
        return response["result"]

    def _read_response(self):
        while b"\n" not in self._buffer:
            self.socket.settimeout(protocol.remaining(self.deadline_mono))
            chunk = self.socket.recv(65536)
            if not chunk:
                raise EOFError("Krita closed the connection")
            self._buffer.extend(chunk)
            if len(self._buffer) > protocol.MAX_MESSAGE_BYTES:
                raise ValueError("response exceeds the maximum message size")
        line, _, rest = self._buffer.partition(b"\n")
        self._buffer = bytearray(rest)
        return protocol.decode(bytes(line))
