"""Globally serialized request execution, with deadline and connection ownership."""
from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass
from typing import Callable

from . import protocol
from .protocol import OpError

log = logging.getLogger("krita_relay_bridge")
REJECTED = {"outcome": "not_applied", "phase": "queue"}
Op = Callable[[dict], dict]
DEADLINE_OPS = frozenset({"node.create", "node.create_patch", "fill.create", "annotate.render", "doc.export",
                         "filter.create_mask", "undo.undo", "undo.redo"})


class Dispatcher:
    def __init__(self, ops: dict[str, Op]):
        self._ops = ops

    def handle(self, message: dict, *, deadline_mono=None) -> dict:
        req_id, op = message.get("id"), message.get("op")
        params = message.get("params", {})
        if not isinstance(op, str) or not isinstance(params, dict):
            return protocol.failure(req_id, protocol.INVALID_PARAMS,
                                    "request needs a string 'op' and an object 'params'",
                                    details={"outcome": "not_applied", "phase": "dispatch"})
        handler = self._ops.get(op)
        if handler is None:
            return protocol.failure(req_id, protocol.UNSUPPORTED_OPERATION, f"unknown op: {op}",
                                    details={"outcome": "not_applied", "phase": "dispatch"})
        try:
            result = (handler(params, deadline_mono=deadline_mono) if op in DEADLINE_OPS
                      else handler(params))
            reply = protocol.success(req_id, result)
            if message.get("with_write_evidence") is True and hasattr(result, "confirmed_undo_steps"):
                reply.update(confirmed_undo_steps=result.confirmed_undo_steps,
                             undo_steps_unknown=result.undo_steps_unknown)
            return reply
        except OpError as error:
            return protocol.failure(req_id, error.code, error.message, details=error.details)
        except Exception:
            log.error("Bridge handler failed")
            details = protocol.write_details(None) if op in protocol.WRITE_OPS else None
            return protocol.failure(req_id, protocol.OPERATION_FAILED,
                                    "Bridge operation failed", details=details)


@dataclass
class Connection:
    is_alive: Callable[[], bool]
    handshaken: bool = False


@dataclass
class QueueItem:
    request_id: object
    conn: Connection | None
    deadline: float
    payload: dict
    reply: Callable[[bytes], None]


class RequestQueue:
    def __init__(self, dispatcher: Dispatcher, limit: int = 8, *,
                 before_next: Callable[[], None] = lambda: None,
                 clock: Callable[[], float] = protocol.monotonic):
        self._dispatcher = dispatcher
        self._limit = limit
        self.before_next = before_next
        self._clock = clock
        self._pending: deque[QueueItem] = deque()
        self._draining = False

    def submit(self, line: bytes, reply: Callable[[bytes], None],
               conn: Connection | None = None) -> None:
        req_id = None
        try:
            message = protocol.decode(line)
            req_id = message.get("id")
            deadline = protocol.validate_deadline(message.get("deadline_mono"))
        except (ValueError, RecursionError, OpError) as error:
            self._deliver(reply, protocol.failure(req_id, protocol.INVALID_PARAMS,
                                                 f"malformed request: {error}", details=REJECTED))
            return
        if len(self._pending) >= self._limit:
            self._deliver(reply, protocol.failure(req_id, protocol.BUSY,
                                                 "queue_full: request has not executed", details=REJECTED))
            return
        self._pending.append(QueueItem(req_id, conn, deadline, message, reply))
        if self._draining:
            return
        self._draining = True
        try:
            while self._pending:
                # A previous handler may have pumped Qt and then returned before a
                # ready peer-close notifier ran. Consume ready I/O under the same
                # reentrancy guard before deciding whether the next edit may run.
                self.before_next()
                item = self._pending.popleft()
                if item.conn is not None and not item.conn.is_alive():
                    continue
                if item.deadline <= self._clock():
                    response = protocol.failure(item.request_id, protocol.TIMEOUT,
                                                "The request expired before execution", details=REJECTED)
                elif (item.conn is not None and not item.conn.handshaken
                      and item.payload.get("op") != "hello"):
                    response = protocol.failure(item.request_id, protocol.PROTOCOL_MISMATCH,
                                                "hello is required before a business request", details=REJECTED)
                else:
                    response = self._dispatcher.handle(item.payload, deadline_mono=item.deadline)
                    if (item.conn is not None and item.payload.get("op") == "hello"
                            and response["ok"]):
                        item.conn.handshaken = True
                self._deliver(item.reply, response)
        finally:
            self._draining = False

    @staticmethod
    def _deliver(reply: Callable[[bytes], None], response: dict) -> None:
        try:
            data = protocol.encode(response)
        except (ValueError, TypeError, RecursionError):
            data = protocol.encode(protocol.failure(
                response.get("id"), protocol.OPERATION_FAILED,
                "Bridge could not encode the response"))
        try:
            reply(data)
        except Exception:
            log.exception("failed to deliver reply")
