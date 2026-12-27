import math

import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import Connection, Dispatcher, OpError, RequestQueue


def line(req_id, op="echo", params=None, deadline=100):
    return protocol.encode(protocol.request(req_id, op, params or {}, deadline))


def test_ok_and_unexpected_exception_and_unencodable_result():
    replies = []
    queue = RequestQueue(Dispatcher({"echo": lambda p: p, "bad": lambda p: 1 / 0,
                                     "raw": lambda p: {"bytes": b"x"}}), clock=lambda: 1)
    for name in ("echo", "bad", "raw"):
        queue.submit(line(name, name), lambda raw: replies.append(protocol.decode(raw)))
    assert replies[0] == {"id": "echo", "ok": True, "result": {}}
    assert [r["error"]["code"] for r in replies[1:]] == [protocol.OPERATION_FAILED] * 2


def test_op_error_is_passed_through():
    def fail(_):
        raise OpError(protocol.NODE_NOT_FOUND, "no layer named x")

    response = Dispatcher({"fail": fail}).handle({"id": 4, "op": "fail"})
    assert response == {"id": 4, "ok": False,
                        "error": {"code": "NODE_NOT_FOUND", "message": "no layer named x"}}


@pytest.mark.parametrize("op", ["annotate.render", "node.create", "node.create_patch", "fill.create", "doc.export", "undo.undo", "undo.redo"])
def test_handlers_receive_the_absolute_queue_deadline(op):
    calls, replies = [], []

    def edit(params, *, deadline_mono):
        calls.append((params, deadline_mono))
        return {"undo_steps": 2}

    queue = RequestQueue(Dispatcher({op: edit}), clock=lambda: 55)
    message = line("edit", op, {"document_id": "fixed", "deadline_mono": 999}, deadline=72.625)
    queue.submit(message, lambda raw: replies.append(protocol.decode(raw)))
    assert calls == [({"document_id": "fixed", "deadline_mono": 999}, 72.625)]
    assert replies == [{"id": "edit", "ok": True, "result": {"undo_steps": 2}}]


@pytest.mark.parametrize("deadline", [None, True, "1", math.inf, math.nan])
def test_missing_or_invalid_deadline_never_executes(deadline):
    called, replies = [], []
    queue = RequestQueue(Dispatcher({"echo": lambda p: called.append(1)}))
    request = {"id": 1, "op": "echo", "params": {}, "deadline_mono": deadline}
    import json
    queue.submit(json.dumps(request).encode(), lambda raw: replies.append(protocol.decode(raw)))
    assert called == []
    assert replies[0]["error"]["code"] == protocol.INVALID_PARAMS


def test_malformed_request_has_invalid_params():
    replies = []
    queue = RequestQueue(Dispatcher({}))
    for data in (b"{bad", b"[" * 10000, b"[]"):
        queue.submit(data, lambda raw: replies.append(protocol.decode(raw)))
    assert all(r["error"]["code"] == protocol.INVALID_PARAMS for r in replies)


def test_reentrant_requests_are_serial_and_queue_full_is_busy_without_execution():
    order, replies = [], []

    def reply(raw):
        replies.append(protocol.decode(raw))

    def slow(_):
        order.append("slow-start")
        queue.submit(line(2, "fast"), reply)
        queue.submit(line(3, "forbidden"), reply)
        order.append("slow-end")
        return {}

    queue = RequestQueue(Dispatcher({"slow": slow, "fast": lambda p: order.append("fast"),
                                     "forbidden": lambda p: order.append("forbidden")}),
                         limit=1, clock=lambda: 1)
    queue.submit(line(1, "slow"), reply)
    assert order == ["slow-start", "slow-end", "fast"]
    assert next(r for r in replies if r["id"] == 3)["error"]["code"] == protocol.BUSY


def test_queued_request_expired_before_handler_never_executes():
    now, called, replies = [1], [], []

    def reply(raw):
        replies.append(protocol.decode(raw))

    def slow(_):
        queue.submit(line(2, "write", deadline=2), reply)
        now[0] = 3
        return {}

    queue = RequestQueue(Dispatcher({"slow": slow, "write": lambda p: called.append(1)}),
                         clock=lambda: now[0])
    queue.submit(line(1, "slow"), reply)
    assert called == []
    assert replies[1]["error"]["code"] == protocol.TIMEOUT


def test_raising_reply_does_not_stall_queue():
    replies = []

    def slow(_):
        queue.submit(line(2), lambda raw: replies.append(protocol.decode(raw)))
        return {}

    def bad_reply(_):
        raise OSError("client gone")

    queue = RequestQueue(Dispatcher({"slow": slow, "echo": lambda p: p}), clock=lambda: 1)
    queue.submit(line(1, "slow"), bad_reply)
    assert replies[0]["id"] == 2


def test_business_request_requires_successful_hello():
    calls, replies = [], []
    queue = RequestQueue(Dispatcher({"write": lambda p: calls.append(1)}), clock=lambda: 1)
    queue.submit(line(1, "write"), lambda raw: replies.append(protocol.decode(raw)),
                 Connection(lambda: True))
    assert calls == []
    assert replies[0]["error"]["code"] == protocol.PROTOCOL_MISMATCH


def test_write_error_details_and_queue_expiry():
    def fail(params, *, deadline_mono):
        raise OpError("STALE_SOURCE", "changed", details={
            "outcome": "not_applied", "phase": "check_source", "path": "/secret",
            "pixels": b"private", "op_id": "spoof",
        })

    q = RequestQueue(Dispatcher({"node.create": fail}), clock=lambda: 5)
    replies = []
    for limit in (10, 4):
        q.submit(line("r:2", "node.create", deadline=limit),
                 lambda raw: replies.append(protocol.decode(raw)["error"]))
    assert [e["code"] for e in replies] == ["STALE_SOURCE", "TIMEOUT"]
    for error, phase in zip(replies, ["check_source", "queue"]):
        assert error["details"] == {
            "phase": phase, "outcome": "not_applied", "document_id": None,
            "created_uuids": [], "confirmed_undo_steps": 0,
            "last_action_unknown": False, "undo_steps_unknown": False,
        }


def test_internal_write_error_is_opaque():
    def fail(params, *, deadline_mono):
        raise RuntimeError("/private/user.kra")

    reply = Dispatcher({"node.create": fail}).handle({"op": "node.create"})
    assert "private" not in str(reply)
    assert reply["error"]["details"]["outcome"] == "unknown"
    assert protocol.failure(1, "E", "m")["error"] == {"code": "E", "message": "m"}


@pytest.mark.parametrize("invalid", [
    {"created_uuids": ["private.kra"]},
    {"created_uuids": ["10000000-1234-5678-abcd-000000000000"] * 3},
    {"confirmed_undo_steps": True}, {"confirmed_undo_steps": -1}, {"confirmed_undo_steps": 51},
    {"outcome": "not_applied", "confirmed_undo_steps": 1},
    {"outcome": "unknown", "last_action_unknown": False},
])
def test_untrusted_evidence_cannot_claim_an_edit(invalid):
    raw = {"outcome": "applied", "phase": "/private/path", "document_id": "private.kra", **invalid}
    assert protocol.write_details(raw) == protocol.write_details(None)
