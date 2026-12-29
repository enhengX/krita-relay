"""Offline tests for ModalGuard and non-reentrant RequestQueue modal handling."""
from __future__ import annotations

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import Connection, Dispatcher, RequestQueue
from krita_relay_bridge.modal import ModalGuard


def _line(req_id, op, params=None, deadline=100.0):
    return protocol.encode(protocol.request(req_id, op, params or {}, deadline))


def _static_hello(_params):
    return {
        "protocol_version": protocol.PROTOCOL_VERSION,
        "plugin_version": "0.3.0",
        "features": ["modal_guard_v1", "host_capabilities_v1"],
        "krita_version": "5.3.5",
        "qt_api": "PyQt5",
    }


def _make_queue(handlers, modal_box, *, clock=lambda: 1.0, limit=8):
    guard = ModalGuard(lambda: modal_box[0])
    return RequestQueue(
        Dispatcher(handlers),
        limit=limit,
        clock=clock,
        modal_guard=guard,
        blocked_hello=_static_hello,
    )


def test_preexisting_modal_rejects_writes_but_allows_hello_and_status():
    called = []
    modal = [object()]
    q = _make_queue({
        "hello": _static_hello,
        "status": lambda p: {**_static_hello(p), "documents": [], "modal_open": True},
        "doc.crop": lambda p, *, deadline_mono: called.append("crop") or {},
        "node.create": lambda p, deadline_mono=None: called.append("create") or {},
    }, modal)
    replies = []
    for rid, op in (("h", "hello"), ("s", "status"), ("c", "doc.crop"), ("n", "node.create")):
        q.submit(_line(rid, op, {"protocol_version": 1} if op == "hello" else {"document_id": "doc-" + "a" * 32 + "-1"}),
                 lambda raw: replies.append(protocol.decode(raw)))
    assert called == []
    assert replies[0]["ok"] is True
    assert replies[1]["ok"] is True and replies[1]["result"]["modal_open"] is True
    for reply in replies[2:]:
        assert reply["ok"] is False and reply["error"]["code"] == protocol.BUSY
        assert reply["error"]["details"]["outcome"] == "not_applied"
        assert reply["error"]["details"]["phase"] == "modal_guard"
        assert reply["error"]["details"]["reason"] == "modal_open"


def test_modal_opened_during_write_replies_once_unknown_and_suppresses_late_return():
    class FakeSecretDialog:
        title = "SECRET_DIALOG_TITLE"
        text = "SECRET_USER_PATH.kra"

    modal = [None]
    events = []
    replies_by_id: dict[str, list[dict]] = {}

    def record(raw):
        msg = protocol.decode(raw)
        replies_by_id.setdefault(msg["id"], []).append(msg)

    def open_with_modal(params):
        events.append("start-open")
        modal[0] = FakeSecretDialog()
        # Simulate independent QTimer firing twice inside nested modal loop.
        assert q.check_modal() is True
        assert q.check_modal() is True
        modal[0] = None
        events.append("end-open")
        return {"document_id": "doc-" + "a" * 32 + "-1", "undo_steps": 0}

    q = _make_queue({"doc.open": open_with_modal}, modal)
    q.submit(_line("open:1", "doc.open", {"path": "/abs/a.kra"}), record)

    assert events == ["start-open", "end-open"]
    assert len(replies_by_id["open:1"]) == 1
    err = replies_by_id["open:1"][0]["error"]
    assert err["code"] == protocol.BUSY
    assert "SECRET_" not in str(replies_by_id)
    assert err["details"]["outcome"] == "unknown"
    assert err["details"]["phase"] == "modal_open"
    assert err["details"]["reason"] == "modal_open"
    assert err["details"]["last_action_unknown"] is True
    assert err["details"]["undo_steps_unknown"] is True


def test_queued_and_new_requests_fail_fast_while_hello_and_status_stay_responsive():
    modal = [None]
    calls = []
    replies = []

    def record(raw):
        replies.append(protocol.decode(raw))

    def blocked_open(params):
        calls.append("open")
        # Request queued before modal appeared.
        q.submit(_line("queued-write", "doc.crop"), record)
        # Disconnected client must be skipped cleanly.
        dead = Connection(lambda: False, handshaken=True)
        q.submit(_line("dead-write", "doc.crop"), record, conn=dead)
        # Now modal appears!
        modal[0] = object()
        assert q.check_modal() is True
        # New connection arriving while modal blocks: hello + status(include_capabilities=True) + write.
        fresh = Connection(lambda: True)
        q.submit(_line("fresh-hello", "hello", {"protocol_version": 1}), record, conn=fresh)
        q.submit(_line("fresh-status", "status", {"include_capabilities": True}), record, conn=fresh)
        q.submit(_line("fresh-write", "doc.crop"), record, conn=fresh)
        modal[0] = None
        return {}

    q = _make_queue({
        "doc.open": blocked_open,
        "doc.crop": lambda p, *, deadline_mono: calls.append("crop") or {"ok": 1},
    }, modal)
    q.submit(_line("open:1", "doc.open"), record)

    # Next write after modal closes executes normally and exactly once.
    q.submit(_line("after-close", "doc.crop"), record)
    assert calls == ["open", "crop"]

    by_id = {r["id"]: r for r in replies}
    assert "dead-write" not in by_id
    assert by_id["open:1"]["error"]["details"]["outcome"] == "unknown"
    assert by_id["queued-write"]["error"]["details"]["outcome"] == "not_applied"
    assert by_id["queued-write"]["error"]["details"]["reason"] == "modal_open"
    assert by_id["fresh-hello"]["ok"] is True and by_id["fresh-hello"]["result"]["modal_open"] is True
    assert by_id["fresh-status"]["ok"] is True
    assert by_id["fresh-status"]["result"]["modal_open"] is True
    assert by_id["fresh-status"]["result"]["blocked_op"] == "doc.open"
    assert len(by_id["fresh-status"]["result"]["host_capabilities"]["unchecked"]) == 9
    assert by_id["fresh-write"]["error"]["details"]["outcome"] == "not_applied"
    assert by_id["after-close"]["ok"] is True


def test_write_details_reason_allowlist():
    assert protocol.write_details({"outcome": "not_applied", "reason": "modal_open"})["reason"] == "modal_open"
    assert protocol.write_details({"outcome": "not_applied", "reason": "queue_full"})["reason"] == "queue_full"
    stripped = protocol.write_details({"outcome": "not_applied", "reason": "/secret/dialog text"})
    assert "reason" not in stripped


def test_hard_hang_without_modal_timer_keeps_timeout():
    now = [1.0]
    called = []
    replies = []
    modal = [None]

    def slow(_):
        q.submit(_line("late-write", "doc.crop", deadline=2.0), lambda raw: replies.append(protocol.decode(raw)))
        now[0] = 5.0
        return {}

    q = _make_queue({"echo": slow, "doc.crop": lambda p, *, deadline_mono: called.append(1) or {}}, modal, clock=lambda: now[0])
    q.submit(_line("echo:1", "echo", deadline=10.0), lambda raw: replies.append(protocol.decode(raw)))
    assert called == []
    by_id = {r["id"]: r for r in replies}
    assert by_id["late-write"]["error"]["code"] == protocol.TIMEOUT


def test_modal_opened_during_before_next_drains_cleanly_without_index_error():
    modal = [None]
    called = []
    replies = []

    def record(raw):
        replies.append(protocol.decode(raw))

    q = _make_queue({"doc.crop": lambda p, *, deadline_mono: called.append("crop") or {}}, modal)
    fired = [False]

    def pump_events():
        if not fired[0]:
            fired[0] = True
            modal[0] = object()
            assert q.check_modal() is True
            q.submit(_line("new-write", "doc.crop"), record)
            modal[0] = None

    q.before_next = pump_events
    q.submit(_line("first-write", "doc.crop"), record)
    assert called == []
    by_id = {r["id"]: r for r in replies}
    assert by_id["first-write"]["error"]["code"] == protocol.BUSY
    assert by_id["first-write"]["error"]["details"]["reason"] == "modal_open"
    assert by_id["new-write"]["error"]["code"] == protocol.BUSY
    assert by_id["new-write"]["error"]["details"]["outcome"] == "not_applied"


def test_blocked_hello_none_and_non_dict_params():
    modal = [None]
    replies = []
    guard = ModalGuard(lambda: modal[0])
    q = RequestQueue(Dispatcher({}), modal_guard=guard, blocked_hello=None, clock=lambda: 1.0)

    def holder(params):
        modal[0] = object()
        fresh = Connection(lambda: True)
        q.submit(_line("h", "hello", {"protocol_version": 1}), lambda r: replies.append(protocol.decode(r)), conn=fresh)
        q.submit(protocol.encode({"id": "bad", "op": "status", "params": "nope", "deadline_mono": 100.0}),
                 lambda r: replies.append(protocol.decode(r)), conn=fresh)
        modal[0] = None
        return {}

    q._dispatcher = Dispatcher({"doc.open": holder})
    q.submit(_line("o", "doc.open"), lambda r: replies.append(protocol.decode(r)))
    by_id = {r["id"]: r for r in replies}
    assert by_id["h"]["error"]["code"] == protocol.BUSY
    assert by_id["h"]["error"]["details"]["reason"] == "modal_open"
    assert by_id["bad"]["error"]["code"] == protocol.INVALID_PARAMS


def test_real_qt_timer_fires_inside_nested_event_loop_with_transport(tmp_path, monkeypatch, qapp):
    from contextlib import nullcontext
    from pathlib import Path
    import sys
    import tempfile
    import time
    import uuid
    from PyQt5.QtCore import QEventLoop, QTimer
    from PyQt5.QtNetwork import QLocalSocket
    from krita_relay_bridge.transport import BridgeTransport

    sock_ctx = (nullcontext(None) if sys.platform == "win32"
                else tempfile.TemporaryDirectory(prefix="krita-relay-", dir="/tmp"))
    with sock_ctx as sock_dir:
        address = ("krita-relay-modal-" + uuid.uuid4().hex if sys.platform == "win32"
                   else str(Path(sock_dir) / "m.sock"))
        modal = [None]
        replies = {}
        second_replies = {}
        second_buf = bytearray()
        second_ref = [None]
        timer_tripped = [False]
        loop = QEventLoop()

        def finish():
            poll.stop()
            loop.quit()

        def drain_second():
            sock = second_ref[0]
            if sock is None:
                return
            if sock.bytesAvailable():
                second_buf.extend(bytes(sock.readAll()))
                while b"\n" in second_buf:
                    line, _, rest = second_buf.partition(b"\n")
                    second_buf[:] = rest
                    if line.strip():
                        msg = protocol.decode(line)
                        second_replies[msg["id"]] = msg
            if len(second_replies) >= 2:
                finish()

        def check_progress():
            if not timer_tripped[0]:
                cur = q._modal_guard.current
                if cur is not None and cur.blocked:
                    timer_tripped[0] = True
                    second = QLocalSocket()
                    second_ref[0] = second
                    second.connectToServer(transport.address)
                    if second.waitForConnected(2000):
                        second.write(_line("h2", "hello", {"protocol_version": 1}))
                        second.write(_line("s2", "status", {"include_capabilities": True}))
                        second.flush()
                    else:
                        finish()
            else:
                drain_second()

        poll = QTimer()
        poll.timeout.connect(check_progress)

        def write_that_nests(params):
            modal[0] = object()
            poll.start(10)
            QTimer.singleShot(2000, finish)
            try:
                loop.exec_()
            finally:
                poll.stop()
                if second_ref[0] is not None:
                    second_ref[0].abort()
                    second_ref[0] = None
                modal[0] = None
            return {"ok": True}

        q = _make_queue({"hello": _static_hello, "doc.open": write_that_nests}, modal)
        transport = BridgeTransport(q, address=address, discovery=tmp_path / "bridge.json")
        timer = QTimer()
        timer.timeout.connect(q.check_modal)
        assert transport.start()
        timer.start(20)
        try:
            client = QLocalSocket()
            client.connectToServer(transport.address)
            assert client.waitForConnected(2000)
            client.write(_line("h1", "hello", {"protocol_version": 1}))
            client.write(_line("o1", "doc.open"))
            client.flush()
            buf = bytearray()
            deadline = time.monotonic() + 3.0
            while len(replies) < 2 and time.monotonic() < deadline:
                qapp.processEvents()
                if client.bytesAvailable():
                    buf.extend(bytes(client.readAll()))
                    while b"\n" in buf:
                        line, _, rest = buf.partition(b"\n")
                        buf = bytearray(rest)
                        msg = protocol.decode(line)
                        replies[msg["id"]] = msg
            client.abort()
        finally:
            poll.stop()
            timer.stop()
            transport.stop()

    assert timer_tripped[0] is True
    assert replies["o1"]["error"]["code"] == protocol.BUSY
    assert replies["o1"]["error"]["details"]["outcome"] == "unknown"
    assert replies["o1"]["error"]["details"]["reason"] == "modal_open"
    assert second_replies["h2"]["ok"] is True
    assert second_replies["h2"]["result"]["modal_open"] is True
    assert second_replies["s2"]["ok"] is True
    assert second_replies["s2"]["result"]["modal_open"] is True
    assert second_replies["s2"]["result"]["blocked_op"] == "doc.open"
