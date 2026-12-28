import pytest

from krita_relay.contract.registry.catalog import lookup
from krita_relay import kernel
from krita_relay.contract.wire import protocol


DOC_ID = "doc-" + "a" * 32 + "-1"


class GeometryPeer:
    def __init__(self):
        self.calls = []

    def call(self, op, params):
        self.calls.append((op, params))
        if op == "doc.info":
            return {"document_id": DOC_ID, "width": 400, "height": 300}
        return {"document_id": DOC_ID, "undo_steps": 1}


def run(peer, command, params):
    values = lookup("geometry", command).model.model_validate(params).model_dump()
    return kernel.execute("geometry", command, values, request_id="test", deadline_mono=protocol.monotonic() + 5,
                          config={}, options={}, client=peer)


@pytest.mark.parametrize("command,params,op,expected", [
    ("+crop", {"aspect_ratio": "16:9"}, "doc.crop", {"x": 0, "y": 38, "width": 400, "height": 225}),
    ("+crop", {"x": 100, "y": 100, "width": 500, "height": 500, "coord_space": "norm1000"},
     "doc.crop", {"x": 40, "y": 30, "width": 200, "height": 150}),
    ("+resize-canvas", {"width": 600, "height": 400}, "doc.resize_canvas", {"x": -100, "y": -50, "width": 600, "height": 400}),
    ("+scale", {"width": 200}, "doc.scale", {"width": 200, "height": 150, "strategy": "Bicubic"}),
])
def test_geometry_combination_binds_first_document(command, params, op, expected):
    peer = GeometryPeer()
    run(peer, command, params)
    assert peer.calls == [("doc.info", {"document_id": None, "summary_only": True}), (op, {"document_id": DOC_ID, **expected})]


def test_orient_rotate_and_flip_forward_wire_ops():
    peer = GeometryPeer()
    run(peer, "+orient", {"degrees": 90})
    assert peer.calls[-1] == ("doc.rotate", {"document_id": None, "degrees": 90.0})
    run(peer, "+orient", {"flip": "horizontal"})
    assert peer.calls[-1] == ("doc.mirror", {"document_id": None, "axis": "horizontal"})
