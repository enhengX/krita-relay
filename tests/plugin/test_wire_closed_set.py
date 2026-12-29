import pytest

from krita_relay.contract.wire import protocol as wire_contract
from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import Dispatcher
from krita_relay_bridge.documents import DocumentRegistry
from krita_relay_bridge.ops import OpContext, build_ops


def test_real_dispatcher_mounts_wire_operations():
    def no_libkis():
        raise AssertionError("an unknown op must not reach libkis")

    dispatcher = Dispatcher(build_ops(OpContext(
        app=no_libkis, documents=DocumentRegistry(no_libkis), plugin_version="0.1.0")))
    expected = {
        "hello", "status", "doc.info", "doc.render", "doc.crop",
        "undo.state", "undo.undo", "undo.redo", "doc.resize_canvas", "doc.scale", "doc.rotate", "doc.mirror",
        "filter.create_mask", "node.read_pixels", "node.create", "node.create_patch", "fill.create",
        "doc.open", "doc.export", "doc.save_copy", "annotate.render",
    }
    assert set(dispatcher._ops) == expected == protocol.WIRE_OPS == wire_contract.WIRE_OPS


def test_wire_contract_keeps_read_ops_out_of_write_ops():
    assert wire_contract.PROTOCOL_VERSION == protocol.PROTOCOL_VERSION == 1
    assert wire_contract.WRITE_OPS == protocol.WRITE_OPS
    reads = {"hello", "status", "doc.info", "doc.render", "node.read_pixels", "undo.state"}
    assert protocol.WRITE_OPS == protocol.WIRE_OPS - reads


@pytest.mark.parametrize("op", ["filter.raw", "doc.list", "unknown"])
def test_unmounted_wire_operations_never_call_libkis(op):
    calls = []

    def app():
        calls.append(1)
        raise AssertionError("unmounted op reached libkis")

    dispatcher = Dispatcher(build_ops(OpContext(
        app=app, documents=DocumentRegistry(app), plugin_version="0.1.0")))
    response = dispatcher.handle({"id": "negative", "op": op, "params": {}})
    assert response["error"]["code"] == protocol.UNSUPPORTED_OPERATION
    assert calls == []
