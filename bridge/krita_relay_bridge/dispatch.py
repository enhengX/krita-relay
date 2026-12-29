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
REJECTED_FULL = {"outcome": "not_applied", "phase": "queue", "reason": "queue_full"}
_ALL_CAPABILITY_NAMES = (
    "undo_actions", "mirror_actions", "move_layer_down_action",
    "history_dock", "document_export", "document_geometry",
    "document_masks", "node_pixels", "node_uuid_lookup",
)


def _item_document_id(message: dict) -> str | None:
    params = message.get("params")
    doc_id = params.get("document_id") if isinstance(params, dict) else None
    return doc_id if isinstance(doc_id, str) else None
Op = Callable[[dict], dict]
DEADLINE_OPS = frozenset({"node.create", "node.create_patch", "fill.create", "annotate.render", "doc.export",
                         "doc.crop", "doc.resize_canvas", "doc.scale", "doc.rotate", "doc.mirror",
                         "doc.save_copy", "filter.create_mask", "undo.undo", "undo.redo"})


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
                 clock: Callable[[], float] = protocol.monotonic,
                 modal_guard=None,
                 blocked_hello: Callable[[dict], dict] | None = None):
        self._dispatcher = dispatcher
        self._limit = limit
        self.before_next = before_next
        self._clock = clock
        self._modal_guard = modal_guard
        self._blocked_hello = blocked_hello
        self._pending: deque[QueueItem] = deque()
        self._draining = False

    def _make_deliver_once(self, reply: Callable[[bytes], None]) -> Callable[[dict], bool]:
        sent = False

        def deliver_once(response: dict) -> bool:
            nonlocal sent
            if sent:
                return False
            sent = True
            self._deliver(reply, response)
            return True

        return deliver_once

    def _answer_blocked_item(self, item: QueueItem) -> None:
        if item.conn is not None and not item.conn.is_alive():
            return
        if item.deadline <= self._clock():
            self._deliver(item.reply, protocol.failure(
                item.request_id, protocol.TIMEOUT,
                "The request expired before execution", details=REJECTED))
            return
        op = item.payload.get("op")
        params = item.payload.get("params", {})
        if not isinstance(params, dict):
            self._deliver(item.reply, protocol.failure(
                item.request_id, protocol.INVALID_PARAMS,
                "request needs a string 'op' and an object 'params'", details=REJECTED))
            return
        if op == "hello":
            if self._blocked_hello is None:
                self._deliver(item.reply, self._modal_guard.reject_not_applied(item.request_id))
                return
            if params.get("protocol_version") != protocol.PROTOCOL_VERSION:
                theirs = params.get("protocol_version")
                self._deliver(item.reply, protocol.failure(
                    item.request_id, protocol.PROTOCOL_MISMATCH,
                    f"Krita plugin speaks protocol {protocol.PROTOCOL_VERSION}, CLI speaks {theirs}; "
                    "install matching versions of krita-relay and the Krita plugin",
                    details=REJECTED))
                return
            if item.conn is not None:
                item.conn.handshaken = True
            info = {**self._blocked_hello(params), "modal_open": True}
            self._deliver(item.reply, protocol.success(item.request_id, info))
            return
        if item.conn is not None and not item.conn.handshaken:
            self._deliver(item.reply, protocol.failure(
                item.request_id, protocol.PROTOCOL_MISMATCH,
                "hello is required before a business request", details=REJECTED))
            return
        if op == "status" and self._blocked_hello is not None:
            include_cap = params.get("include_capabilities", False)
            if not isinstance(include_cap, bool):
                self._deliver(item.reply, protocol.failure(
                    item.request_id, protocol.INVALID_PARAMS,
                    "include_capabilities must be a boolean", details=REJECTED))
                return
            current = self._modal_guard.current if self._modal_guard is not None else None
            status_res = {
                **self._blocked_hello({"protocol_version": protocol.PROTOCOL_VERSION}),
                "documents": [],
                "modal_open": True,
                "blocked_op": current.op if current is not None else None,
            }
            if include_cap:
                status_res["host_capabilities"] = {
                    "available": [],
                    "missing": [],
                    "unchecked": [{"name": name, "reason": "modal_open"} for name in _ALL_CAPABILITY_NAMES],
                    "note": "Method presence does not guarantee every runtime overload works.",
                }
            self._deliver(item.reply, protocol.success(item.request_id, status_res))
            return
        self._deliver(item.reply, self._modal_guard.reject_not_applied(
            item.request_id, document_id=_item_document_id(item.payload)))

    def check_modal(self) -> bool:
        if self._modal_guard is None or not self._draining:
            return False
        if not self._modal_guard.modal_blocking_current():
            return False
        while self._pending:
            self._answer_blocked_item(self._pending.popleft())
        return True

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
        if self._draining and self._modal_guard is not None and self._modal_guard.modal_blocking_current():
            while self._pending:
                self._answer_blocked_item(self._pending.popleft())
            self._answer_blocked_item(QueueItem(req_id, conn, deadline, message, reply))
            return
        if len(self._pending) >= self._limit:
            self._deliver(reply, protocol.failure(req_id, protocol.BUSY,
                                                 "queue_full: request has not executed", details=REJECTED_FULL))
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
                if self._modal_guard is not None:
                    self._modal_guard.begin(None, None, None, lambda _: False)
                try:
                    self.before_next()
                finally:
                    if self._modal_guard is not None:
                        self._modal_guard.end()
                if not self._pending:
                    break
                item = self._pending.popleft()
                if item.conn is not None and not item.conn.is_alive():
                    continue
                if item.deadline <= self._clock():
                    response = protocol.failure(item.request_id, protocol.TIMEOUT,
                                                "The request expired before execution", details=REJECTED)
                    self._deliver(item.reply, response)
                elif (item.conn is not None and not item.conn.handshaken
                      and item.payload.get("op") != "hello"):
                    response = protocol.failure(item.request_id, protocol.PROTOCOL_MISMATCH,
                                                "hello is required before a business request", details=REJECTED)
                    self._deliver(item.reply, response)
                elif (self._modal_guard is not None
                      and item.payload.get("op") in protocol.WRITE_OPS
                      and self._modal_guard.is_open()):
                    response = self._modal_guard.reject_not_applied(
                        item.request_id, document_id=_item_document_id(item.payload))
                    self._deliver(item.reply, response)
                else:
                    deliver_once = self._make_deliver_once(item.reply)
                    if self._modal_guard is not None:
                        self._modal_guard.begin(item.request_id, item.payload.get("op"),
                                                _item_document_id(item.payload), deliver_once)
                    try:
                        response = self._dispatcher.handle(item.payload, deadline_mono=item.deadline)
                    finally:
                        if self._modal_guard is not None:
                            self._modal_guard.end()
                    delivered = deliver_once(response)
                    if (delivered and item.conn is not None and item.payload.get("op") == "hello"
                            and response["ok"]):
                        item.conn.handshaken = True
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
