import json
import threading
from unittest.mock import Mock

import pytest

from krita_relay import app, kernel
from krita_relay.contract.wire import protocol
from krita_relay.ops_client import OpsClient
from socket_bridge import socket_bridge


@pytest.mark.parametrize("response", ["eof", "timeout", "partial"])
def test_close_error_preserves_sent_write_and_remote_evidence(runtime_env, capsys, monkeypatch, response):
    stream = Mock()
    stream.close.side_effect = OSError("close failed")
    doc_id = "doc-" + "c" * 32 + "-1"
    uid = "00000000-0000-0000-0000-0000000000ac"
    calls = []

    def receive(size):
        request = protocol.decode(stream.sendall.call_args.args[0])
        calls.append(request)
        if request["op"] == "doc.info":
            return protocol.encode(protocol.success(request["id"], {"document_id": doc_id}))
        if response == "timeout":
            raise TimeoutError
        if response == "eof":
            return b""
        return protocol.encode(protocol.failure(request["id"], protocol.OPERATION_FAILED, "partly applied", details={
            "outcome": "partial", "phase": "attach_filter_mask", "document_id": doc_id,
            "created_uuids": [uid], "confirmed_undo_steps": 1, "undo_steps_unknown": False,
        }))

    def connect(request_id, deadline_mono):
        client = OpsClient(request_id, deadline_mono)
        client.socket = stream
        return client

    stream.recv.side_effect = receive
    monkeypatch.setattr(kernel, "OpsClient", connect)
    steps = [{"domain": "adjust", "command": "+monochrome"}]
    assert app.main(["batch", "--steps", json.dumps(steps)]) == 1
    details = json.loads(capsys.readouterr().out)["error"]["details"]
    assert [request["op"] for request in calls] == ["doc.info", "filter.create_mask"]
    stream.close.assert_called_once_with()
    failed = details["failed_effect"]
    assert failed["business_sent"] and failed["op_id"] == calls[-1]["id"]
    assert failed["document_id"] == doc_id
    if response == "partial":
        assert failed["outcome"] == "partial" and failed["created_uuids"] == [uid]
        assert details["confirmed_undo_steps"] == 1 and not details["undo_steps_unknown"]
    else:
        assert failed["outcome"] == "unknown" and failed["last_action_unknown"]
        assert details["confirmed_undo_steps"] == 0 and details["undo_steps_unknown"]


def test_valid_timeout_preserves_message_without_resending(tmp_path):
    op = "fill.create"
    params = {"document_id": "fixed", "color": "#ffffff", "position": "bottom"}
    message = "document fixed: native move outcome unknown; observe the fixed target before retrying"

    def bridge_handler(request, conn):
        if request["op"] == "hello":
            return {"protocol_version": 1}
        conn.sendall(protocol.encode(protocol.failure(request["id"], protocol.TIMEOUT, message)))
        return None

    deadline = protocol.monotonic() + 2
    with socket_bridge(tmp_path, bridge_handler) as (discovery, calls):
        with OpsClient("layer", deadline, discovery=discovery) as client:
            with pytest.raises(protocol.OpError) as caught:
                client.call(op, params)
    assert caught.value.code == protocol.TIMEOUT
    assert caught.value.message == message
    assert caught.value.details["outcome"] == "unknown"
    assert caught.value.details["op_id"] == "layer:2"
    assert caught.value.details["business_sent"]
    assert [request["op"] for request in calls] == ["hello", op]
    assert calls[-1]["params"] == params and calls[-1]["deadline_mono"] == deadline


def test_queue_rejection_survives_new_client(tmp_path):
    def handler(request, conn):
        if request["op"] == "hello":
            return {"protocol_version": 1}
        reply = protocol.failure(request["id"], protocol.TIMEOUT, "expired")
        reply["error"]["details"] = {"outcome": "not_applied", "phase": "queue",
                                      "path": "private", "op_id": "fake"}
        conn.sendall(protocol.encode(reply))

    with socket_bridge(tmp_path, handler) as (discovery, calls):
        with OpsClient("a", protocol.monotonic() + 2, discovery=discovery) as client:
            with pytest.raises(protocol.OpError) as error:
                client.call("node.create", {"document_id": "/private/doc.kra"})
    details = error.value.details
    assert details["outcome"] == "not_applied" and details["business_sent"]
    assert details["op_id"] == "a:2" and details["phase"] == "queue"
    assert "private" not in str(details) and len(calls) == 2


def test_expired_budget_after_handshake_never_sends_the_write(tmp_path):
    with socket_bridge(tmp_path, lambda request, conn: {"protocol_version": 1}) as (discovery, calls):
        with OpsClient("a", protocol.monotonic() + 2, discovery=discovery) as client:
            client.call("status")
            client.deadline_mono = protocol.monotonic() - 1
            with pytest.raises(protocol.OpError) as error:
                client.call("node.create")
    details = error.value.details
    assert details["phase"] == "send" and details["op_id"] == "a:3"
    assert details["outcome"] == "not_applied" and not details["business_sent"]
    assert [request["op"] for request in calls] == ["hello", "status"]


@pytest.mark.parametrize("verified", [None, 0, 1])
def test_success_evidence_is_opt_in_and_private(tmp_path, verified):
    def handler(request, conn):
        if request["op"] == "hello":
            return {"protocol_version": 1}
        reply = protocol.success(request["id"], {"undo_steps": 1})
        if verified is not None:
            reply.update(confirmed_undo_steps=verified, undo_steps_unknown=verified == 0)
        conn.sendall(protocol.encode(reply))

    with socket_bridge(tmp_path, handler) as (discovery, calls):
        with OpsClient("a", protocol.monotonic() + 2, discovery=discovery) as client:
            assert client.call("node.create") == {"undo_steps": 1}
            assert "with_write_evidence" not in calls[0]
            assert calls[1]["with_write_evidence"] is True
            assert client.last_write["op_id"] == "a:2" and client.last_write["outcome"] == "applied"
            assert client.last_write["confirmed_undo_steps"] == (verified or 0)
            assert client.last_write["undo_steps_unknown"] is (verified != 1)


def test_batch_reports_partial_write_after_a_step_without_history_evidence(runtime_env, capsys):
    doc_id = "doc-" + "b" * 32 + "-1"
    uid = "00000000-0000-0000-0000-0000000000aa"

    def handler(request, conn):
        op = request["op"]
        if op == "hello":
            return {"protocol_version": 1}
        if op == "doc.info":
            return {"document_id": doc_id}
        if op == "doc.crop":
            return {"document_id": doc_id, "undo_steps": 1}
        assert op == "fill.create"
        reply = protocol.failure(request["id"], protocol.OPERATION_FAILED, "Generator rejected", details={
            "outcome": "partial", "phase": "set_generator", "document_id": doc_id,
            "created_uuids": [uid], "confirmed_undo_steps": 1, "undo_steps_unknown": False,
        })
        conn.sendall(protocol.encode(reply))

    steps = [
        {"domain": "geometry", "command": "+crop", "params": {"x": 0, "y": 0, "width": 1, "height": 1}},
        {"domain": "layer", "command": "+fill", "params": {"color": "#ff0000"}},
        {"domain": "adjust", "command": "+monochrome"},
    ]
    with socket_bridge(protocol.config_dir(), handler) as (_, calls):
        assert app.main(["batch", "--steps", json.dumps(steps)]) == 1
    response = json.loads(capsys.readouterr().out)
    assert [r["op"] for r in calls] == ["hello", "doc.info", "doc.crop", "doc.info", "fill.create"]
    details = response["error"]["details"]
    assert details["completed"] == len(details["results"]) == details["undo_steps"] == 1
    assert details["failed_step"] == 2 and details["confirmed_undo_steps"] == 1
    assert details["undo_steps_unknown"]
    effect = details["failed_effect"]
    assert effect["outcome"] == "partial" and effect["phase"] == "set_generator"
    assert effect["op_id"] == f"{response['request_id']}:5" and effect["business_sent"]
    assert effect["created_uuids"] == [uid] and not effect["undo_steps_unknown"]


def test_stalled_write_response_times_out_without_replaying_edit(tmp_path):
    release = threading.Event()

    def handler(request, conn):
        if request["op"] == "hello":
            return {"protocol_version": 1}
        release.wait(3)
        return None

    with socket_bridge(tmp_path, handler) as (discovery, calls):
        try:
            with OpsClient("crop", protocol.monotonic() + 0.5, discovery=discovery) as client:
                with pytest.raises(protocol.OpError) as error:
                    client.call("doc.crop", {"document_id": "fixed"})
        finally:
            release.set()
    assert error.value.code == protocol.TIMEOUT
    assert error.value.unknown_result and error.value.business_sent
    assert error.value.details["outcome"] == "unknown" and error.value.details["op_id"] == "crop:2"
    assert [call["op"] for call in calls] == ["hello", "doc.crop"]


def test_large_response_across_multiple_reads(tmp_path):
    result = {"data": "x" * 150000}

    def handler(request, conn):
        return {"protocol_version": 1} if request["op"] == "hello" else result

    with socket_bridge(tmp_path, handler) as (discovery, _):
        with OpsClient("large", protocol.monotonic() + 3, discovery=discovery) as client:
            assert client.call("status") == result


def test_patch_preflight_reuses_hello_and_deadline(tmp_path):
    def handler(request, conn):
        return {"protocol_version": 1, "features": ["source_guard_v1"]} if request["op"] == "hello" else {}

    deadline = protocol.monotonic() + 3
    with socket_bridge(tmp_path, handler) as (discovery, calls):
        with OpsClient("batch", deadline, discovery=discovery) as client:
            assert "source_guard_v1" in client.handshake()["features"]
            client.call("doc.info")
            assert client.handshake() == client.plugin_info
    assert [(r["op"], r["id"]) for r in calls] == [("hello", "batch:1"), ("doc.info", "batch:2")]
    assert all(r["deadline_mono"] == deadline for r in calls)


@pytest.mark.parametrize("failure,code", [
    ("old", protocol.PROTOCOL_MISMATCH), ("malformed", protocol.PROTOCOL_MISMATCH), ("timeout", protocol.TIMEOUT),
])
def test_patch_preflight_fails_before_any_batch_operation(runtime_env, capsys, failure, code):
    def handler(request, conn):
        if failure == "timeout":
            conn.sendall(protocol.encode(protocol.failure(request["id"], protocol.TIMEOUT, "expired")))
            return None
        if failure == "malformed":
            return {"protocol_version": 1, "features": "source_guard_v1"}
        return {"protocol_version": 1}

    steps = [
        {"domain": "geometry", "command": "+crop", "params": {"x": 0, "y": 0, "width": 1, "height": 1}},
        {"domain": "adjust", "command": "+replace-color",
         "params": {"source_color": "#ff0000", "target_color": "#00ff00"}},
    ]
    with socket_bridge(protocol.config_dir(), handler) as (_, calls):
        assert app.main(["batch", "--doc", "private.kra", "--steps", json.dumps(steps)]) == 1
    assert [r["op"] for r in calls] == ["hello"]
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == code
    details = error["details"]
    assert details["failed_step"] == 2 and details["results"] == []
    assert details["completed"] == details["undo_steps"] == details["confirmed_undo_steps"] == 0
    effect = details["failed_effect"]
    assert details["document_id"] is effect["document_id"] is None
    assert not details["undo_steps_unknown"] and not effect["business_sent"] and effect["op_id"] is None
    assert effect["phase"] == "prepare_patch" and effect["outcome"] == "not_applied"
