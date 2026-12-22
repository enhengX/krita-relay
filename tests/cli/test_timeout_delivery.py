import time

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

    deadline = time.monotonic() + 2
    with socket_bridge(tmp_path, bridge_handler) as (discovery, calls):
        with OpsClient("layer", deadline, discovery=discovery) as client:
            with pytest.raises(protocol.OpError) as caught:
                client.call(op, params)
    assert caught.value.code == protocol.TIMEOUT
    assert caught.value.message == message
    assert [request["op"] for request in calls] == ["hello", op]
    assert calls[-1]["params"] == params and calls[-1]["deadline_mono"] == deadline
