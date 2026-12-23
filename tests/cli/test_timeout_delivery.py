import threading

import pytest

from krita_relay.contract.wire import protocol
from krita_relay.ops_client import OpsClient
from socket_bridge import socket_bridge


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
    assert [request["op"] for request in calls] == ["hello", op]
    assert calls[-1]["params"] == params and calls[-1]["deadline_mono"] == deadline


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
    assert [call["op"] for call in calls] == ["hello", "doc.crop"]


def test_large_response_across_multiple_reads(tmp_path):
    result = {"data": "x" * 150000}

    def handler(request, conn):
        return {"protocol_version": 1} if request["op"] == "hello" else result

    with socket_bridge(tmp_path, handler) as (discovery, _):
        with OpsClient("large", protocol.monotonic() + 3, discovery=discovery) as client:
            assert client.call("status") == result
