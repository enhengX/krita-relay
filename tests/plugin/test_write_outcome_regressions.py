"""Exercise user edits that occur while the Bridge pumps Qt events."""
import sys
from types import SimpleNamespace

import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import Dispatcher
from krita_relay_bridge.ops import build_ops
from krita_relay_bridge.ops.common import node_uuid

from .fakes import FakeDocument, FakeNode, FakeUndoStack, Selection, make_context, single_document


def _document():
    layer = FakeNode("Photo")
    doc = FakeDocument("target", layers=[layer], active_node=layer)
    return single_document(doc), doc, layer


def _write(ctx, doc, op="filter.create_mask", **params):
    return Dispatcher(build_ops(ctx)).handle({
        "id": "edit:2", "op": op, "with_write_evidence": True,
        "params": {"name": "Result", "document_id": ctx.documents.id_for(doc), **params},
    })


@pytest.mark.parametrize("change", ["replace", "append"])
def test_foreign_history_is_not_attributed_to_attachment(change):
    app, doc, layer = _document()

    def events():
        if doc.stack.done == ["Add Layer"]:
            if change == "replace":
                doc.stack.done.pop()
            doc.stack.push("User stroke")

    ctx = make_context(app, events)
    reply = _write(ctx, doc)
    assert doc.stack.done == (["Add Layer"] if change == "append" else []) + ["User stroke"]
    assert reply["ok"] and reply["result"]["uuid"] == node_uuid(layer.childNodes()[0])
    history = ctx.documents.history.for_document(ctx.documents.id_for(doc))
    assert not history.undo
    assert history.unknown_undo and history.confirmed_cursor is None
    assert reply["confirmed_undo_steps"] == 0 and reply["undo_steps_unknown"]


def test_localized_attachment_owns_the_matching_history_entry():
    app, doc, _ = _document()
    app.krita_i18nc = lambda context, command: "添加图层" if command == "Add Layer" else command

    def events():
        doc.stack.done[-1] = "添加图层"

    ctx = make_context(app, events)
    reply = _write(ctx, doc)
    history = ctx.documents.history.for_document(ctx.documents.id_for(doc))
    assert reply["ok"] and reply["result"]["undo_steps"] == 1
    assert [token.expected_command for token in history.undo] == ["添加图层"]
    assert history.confirmed_cursor == 1 and not history.unknown_undo
    assert reply["confirmed_undo_steps"] == 1 and not reply["undo_steps_unknown"]


def test_closed_document_cannot_be_replaced_by_a_matching_name():
    app, doc, layer = _document()
    ctx = make_context(app)
    original = ctx.documents.id_for(doc)
    decoy = FakeDocument(original)

    def events():
        doc.closed = True
        app.docs.append(decoy)
        app.windows()[0].addView(decoy)

    ctx.process_events = events
    reply = _write(ctx, doc)
    assert doc.closed and len(layer.childNodes()) == 1 and not decoy.calls
    assert reply["error"]["code"] == protocol.DOCUMENT_CLOSED
    d = reply["error"]["details"]
    assert d["document_id"] == original and d["outcome"] == "unknown"
    assert d["last_action_unknown"] and not d["created_uuids"]


@pytest.mark.parametrize("remove_at", [2, 3])
def test_background_attachment_is_checked_after_view_restoration(remove_at):
    app, doc, layer = _document()
    front = FakeDocument("front", stack=FakeUndoStack())
    app.docs.append(front)
    app.windows()[0].addView(front)
    seen = []

    def events():
        seen.append(app.activeDocument())
        if len(seen) == remove_at:
            layer.childNodes()[0].remove()

    ctx = make_context(app, events)
    reply = _write(ctx, doc)
    assert seen == [front, doc, front] and app.activeDocument() is front
    assert not layer.childNodes() and doc.stack.done == ["Add Layer", "Remove Layer"]
    assert not reply["ok"]
    d = reply["error"]["details"]
    assert d["outcome"] == "unknown" and d["last_action_unknown"]
    assert not d["created_uuids"] and d["confirmed_undo_steps"] == 0
    assert not ctx.documents.history.for_document(ctx.documents.id_for(doc)).undo


def test_second_attachment_rechecks_the_result_layer(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=Selection))
    app, doc, source = _document()
    data = tmp_path / "copy.bin"
    data.write_bytes(bytes((0, 255, 0, 128)))
    removed = []

    def events():
        if source.childNodes() and not removed:
            result = doc.activeNode()
            removed.append(node_uuid(result))
            result.remove()

    ctx = make_context(app, events)
    reply = _write(ctx, doc, "node.create", type="maskedcopy", above=node_uuid(source), pixels={
        "x": 0, "y": 0, "width": 1, "height": 1, "path": str(data),
        "color_model": "RGBA", "color_depth": "U8", "color_profile": doc.colorProfile(),
        "channel_order": "BGRA", "bytes_per_pixel": 4,
    })
    assert doc.rootNode().childNodes() == [source] and len(removed) == 1
    assert doc.stack.done == ["Add Layer", "Add Layer", "Remove Layer"]
    mask, = source.childNodes()
    assert not reply["ok"]
    d = reply["error"]["details"]
    assert d["outcome"] == "partial" and d["phase"] == "recheck_attachments"
    assert d["created_uuids"] == [*removed, node_uuid(mask)]
    assert d["confirmed_undo_steps"] == 1 and d["undo_steps_unknown"]
    assert not ctx.documents.history.for_document(ctx.documents.id_for(doc)).undo


@pytest.mark.parametrize("reason", ["disabled", "budget"])
def test_move_refused_before_trigger_is_known(tmp_path, monkeypatch, reason):
    app, doc, _ = _document()
    data = tmp_path / "single.bin"
    data.write_bytes(bytes((255, 0, 0, 255)))
    fired, events = [], []
    move = app.action("move_layer_down")
    move.trigger = lambda: fired.append(True)
    move.isEnabled = lambda: reason != "disabled"
    monkeypatch.setattr(protocol, "monotonic", lambda: 1.5 if reason == "budget" and len(events) == 2 else 0)
    ctx = make_context(app, lambda: events.append(doc.activeNode()))
    with pytest.raises(protocol.OpError) as caught:
        build_ops(ctx)["node.create"]({
            "name": "Bottom", "type": "paintlayer", "position": "bottom",
            "pixels": {"x": 0, "y": 0, "width": 1, "height": 1, "path": str(data),
                       "color_model": "RGBA", "color_depth": "U8", "color_profile": doc.colorProfile(),
                       "channel_order": "BGRA", "bytes_per_pixel": 4},
        }, deadline_mono=2.0)
    assert caught.value.code == (protocol.TIMEOUT if reason == "budget" else protocol.OPERATION_FAILED)
    assert len(events) == 2 and not fired and doc.stack.done == ["Add Layer"]
    d = caught.value.details
    assert d["outcome"] == "partial" and d["phase"] == "lower_layer"
    assert d["confirmed_undo_steps"] == 1 and d["created_uuids"] == [node_uuid(doc.activeNode())]
    assert not d["last_action_unknown"] and not d["undo_steps_unknown"]
