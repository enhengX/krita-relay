"""Synchronous Bridge client. A command or batch shares one connection and deadline."""
from __future__ import annotations

from contextlib import suppress
import json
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


def successful_write(response, op_id):
    """Keep the Bridge's verified lower bound separate from the public undo count."""
    result = response["result"]
    count = response.get("confirmed_undo_steps")
    limit = result.get("undo_steps", 0)
    valid = type(count) is int and type(limit) is int and 0 <= count <= limit <= 50
    details = protocol.write_details({
        "phase": "finish", "outcome": "applied", "document_id": result.get("document_id"),
        "created_uuids": [result[key] for key in ("uuid", "source_mask") if result.get(key)],
        "confirmed_undo_steps": count if valid else 0,
        "undo_steps_unknown": not valid or response.get("undo_steps_unknown") is not False,
    })
    return dict(details, op_id=op_id, business_sent=True)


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
        self.last_write = None
        self._buffer = bytearray()
        self._sequence = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        stream, self.socket = self.socket, None
        self._buffer.clear()
        if stream is not None:
            # Cleanup must not replace a write response or its loss. Windows
            # pipe handles can also raise pywintypes.error, outside OSError.
            with suppress(Exception):
                stream.close()

    def handshake(self) -> dict:
        self._connect()
        return self.plugin_info

    def call(self, op, params=None):
        params = params or {}
        op_id = None
        try:
            self._connect()
            # A failed hello may have sent bytes without ever starting the requested edit.
            op_id = f"{self.request_id}:{self._sequence + 1}"
            return self._roundtrip(op, params)
        except protocol.OpError as exc:
            if op not in protocol.WRITE_OPS:
                raise
            sent = op_id is not None and getattr(exc, "business_sent", False)
            if isinstance(exc, ClientError):
                exc.business_sent = sent
                exc.unknown_result = sent and exc.unknown_result
            phase = "connect" if op_id is None else ("response" if sent else "send")
            raw_details = (
                exc.details if sent
                else ({"reason": exc.details.get("reason")} if isinstance(exc.details, dict) else None)
            )
            exc.details = protocol.write_details(
                raw_details, fallback="unknown" if sent else "not_applied",
                phase=phase, document_id=params.get("document_id"))
            exc.details.update(op_id=op_id, business_sent=sent)
            raise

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
                import socket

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
            message = protocol.request(req_id, op, params, self.deadline_mono)
            if is_write:
                message["with_write_evidence"] = True
            payload = protocol.encode(message)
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
        except TimeoutError:  # socket.timeout is an alias on all supported Python versions.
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
        except (OSError, ValueError, EOFError, RecursionError):
            self.close()
            raise ClientError(protocol.KRITA_NOT_CONNECTED,
                              unknown_hint if is_write and started_send else NOT_CONNECTED_HINT,
                              business_sent=started_send, unknown_result=is_write and started_send) from None
        if valid_error:
            remote = response["error"]
            raw = remote.get("details")
            error = protocol.OpError(remote["code"], remote["message"],
                                     details=protocol.write_details(raw) if raw is not None else None)
            error.business_sent = started_send
            raise error
        if is_write:
            self.last_write = successful_write(response, req_id)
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
