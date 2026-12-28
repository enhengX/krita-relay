"""Exercise user edits that occur while the Bridge pumps Qt events."""
import sys
from types import SimpleNamespace

import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import Dispatcher, RequestQueue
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


def test_attachment_reads_one_history_snapshot_per_side_of_event_pump(monkeypatch):
    from krita_relay_bridge.ops import undo

    app, doc, _ = _document()
    trace = []
    read = undo.native_history

    def snapshot(current, target):
        trace.append(("history", len(target.stack.done)))
        return read(current, target)

    monkeypatch.setattr(undo, "native_history", snapshot)
    ctx = make_context(app, lambda: trace.append(("events", len(doc.stack.done))))
    reply = _write(ctx, doc)
    assert reply["ok"] and reply["confirmed_undo_steps"] == 1
    assert trace == [("history", 0), ("events", 1), ("history", 1)]
    assert ctx.documents.history.for_document(ctx.documents.id_for(doc)).confirmed_cursor == 1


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
    assert reply["result"]["undo_command"] is None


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


@pytest.mark.parametrize("capacity", [1, 10])
def test_same_named_user_edit_can_displace_a_filter_entry_at_capacity(capacity):
    app, doc, layer = _document()
    doc.stack.limit = capacity
    doc.stack.done = ["Earlier"] * (capacity - 1)

    def events():
        doc.rootNode().addChildNode(doc.createNode("User layer", "paintlayer"), None)

    ctx = make_context(app, events)
    reply = _write(ctx, doc)
    assert reply["ok"] and reply["result"]["uuid"] == node_uuid(layer.childNodes()[0])
    assert doc.stack.done[-1] == "Add Layer" and len(doc.stack.done) == capacity
    assert doc.rootNode().childNodes()[-1].name() == "User layer"
    assert reply["confirmed_undo_steps"] == 0 and reply["undo_steps_unknown"]
    assert reply["result"]["undo_command"] is None
    history = ctx.documents.history.for_document(ctx.documents.id_for(doc))
    assert not history.undo and history.unknown_undo and history.confirmed_cursor is None


def test_no_capacity_observation_cannot_rule_out_an_evicted_entry():
    app, doc, _ = _document()
    ctx = make_context(app)
    ctx.undo_capacity = None
    reply = _write(ctx, doc)
    assert reply["ok"] and reply["confirmed_undo_steps"] == 0 and reply["undo_steps_unknown"]
    assert not ctx.documents.history.for_document(ctx.documents.id_for(doc)).undo


def test_filter_expiring_during_preparation_cannot_attach(monkeypatch):
    app, doc, layer = _document()
    ctx = make_context(app)
    time = 1.0
    monkeypatch.setattr(protocol, "monotonic", lambda: time)
    queue = RequestQueue(Dispatcher(build_ops(ctx)), clock=protocol.monotonic)
    create = doc.createFilterMask

    def slow_create(*args):
        nonlocal time
        time = 3.0
        return create(*args)

    monkeypatch.setattr(doc, "createFilterMask", slow_create)
    responses = []
    request = protocol.request("edit:2", "filter.create_mask", {"name": "Result"}, 2.0)
    queue.submit(protocol.encode(request), responses.append)
    reply = protocol.decode(responses[0])
    assert not layer.childNodes() and not doc.stack.done
    assert reply["error"]["code"] == protocol.TIMEOUT
    details = reply["error"]["details"]
    assert details["outcome"] == "not_applied" and not details["last_action_unknown"]
    assert not details["created_uuids"] and details["confirmed_undo_steps"] == 0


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


@pytest.mark.parametrize("placement", ["bottom", "below_bottom"])
@pytest.mark.parametrize("when", ["front_switch", "before_move"])
def test_bottom_insert_stops_when_anchor_moves(tmp_path, placement, when):
    photo = FakeNode("Photo", uuid="00000000-0000-0000-0000-000000000001")
    top = FakeNode("Top", uuid="00000000-0000-0000-0000-000000000002")
    doc = FakeDocument("target", layers=[photo, top], active_node=photo)
    front = FakeDocument("front", stack=FakeUndoStack())
    app = single_document(doc)
    app.docs.append(front)
    app.windows()[0].addView(front)
    fired = []
    move = app.action("move_layer_down")
    orig_trigger = move.trigger

    def trigger():
        fired.append(True)
        orig_trigger()

    move.trigger = trigger
    reordered = []

    def events():
        if reordered:
            return
        if when == "front_switch" and app.activeDocument() is doc and not doc.stack.done:
            reordered.append("front_switch")
            doc.rootNode()._children.reverse()
            doc.stack.push("Reorder")
        elif (when == "before_move" and app.activeDocument() is doc
              and len(doc.rootNode().childNodes()) == 3
              and doc.activeNode() is not None and doc.activeNode().name() == "Inserted"):
            reordered.append("before_move")
            doc.rootNode()._children.reverse()
            doc.stack.push("Reorder")

    ctx = make_context(app, events)
    data = tmp_path / "px.bin"
    data.write_bytes(bytes((255, 0, 0, 255)))
    params = {
        "document_id": ctx.documents.id_for(doc),
        "type": "paintlayer",
        "name": "Inserted",
        "pixels": {"x": 0, "y": 0, "width": 1, "height": 1, "path": str(data),
                   "color_model": "RGBA", "color_depth": "U8", "color_profile": doc.colorProfile(),
                   "channel_order": "BGRA", "bytes_per_pixel": 4},
    }
    if placement == "bottom":
        params["position"] = "bottom"
    else:
        params["below"] = node_uuid(photo)

    with pytest.raises(protocol.OpError) as caught:
        build_ops(ctx)["node.create"](params)

    assert reordered == [when]
    assert not fired
    d = caught.value.details
    if when == "front_switch":
        assert d["outcome"] == "not_applied" and d["confirmed_undo_steps"] == 0
        assert not d["created_uuids"] and not d["last_action_unknown"]
        assert doc.stack.done == ["Reorder"]
        assert [n.name() for n in doc.rootNode().childNodes()] == ["Top", "Photo"]
    else:
        assert d["outcome"] == "partial" and d["phase"] == "lower_layer"
        assert d["confirmed_undo_steps"] == 1 and not d["last_action_unknown"]
        assert doc.stack.done == ["Add Layer", "Reorder"]


def test_adjacent_insert_rejects_removed_or_reparented_anchor(tmp_path):
    photo = FakeNode("Photo", uuid="00000000-0000-0000-0000-000000000001")
    top = FakeNode("Top", uuid="00000000-0000-0000-0000-000000000002")
    doc = FakeDocument("target", layers=[photo, top], active_node=photo)
    app = single_document(doc)
    ctx = make_context(app)
    orig_create = doc.createNode

    def create_and_remove(name, kind):
        node = orig_create(name, kind)
        top.remove()
        return node

    doc.createNode = create_and_remove
    data = tmp_path / "px.bin"
    data.write_bytes(bytes((255, 0, 0, 255)))
    with pytest.raises(protocol.OpError) as caught:
        build_ops(ctx)["node.create"]({
            "document_id": ctx.documents.id_for(doc),
            "type": "paintlayer",
            "name": "Inserted",
            "above": node_uuid(top),
            "pixels": {"x": 0, "y": 0, "width": 1, "height": 1, "path": str(data),
                       "color_model": "RGBA", "color_depth": "U8", "color_profile": doc.colorProfile(),
                       "channel_order": "BGRA", "bytes_per_pixel": 4},
        })
    assert caught.value.code == protocol.OPERATION_FAILED
    assert caught.value.details["outcome"] == "not_applied"
    assert not caught.value.details["last_action_unknown"]


def test_below_bottom_normal_insert_still_succeeds(tmp_path):
    photo = FakeNode("Photo", uuid="00000000-0000-0000-0000-000000000001")
    top = FakeNode("Top", uuid="00000000-0000-0000-0000-000000000002")
    doc = FakeDocument("target", layers=[photo, top], active_node=top)
    ctx = make_context(single_document(doc))
    data = tmp_path / "px.bin"
    data.write_bytes(bytes((255, 0, 0, 255)))
    result = build_ops(ctx)["node.create"]({
        "document_id": ctx.documents.id_for(doc),
        "type": "paintlayer",
        "name": "Inserted",
        "below": node_uuid(photo),
        "pixels": {"x": 0, "y": 0, "width": 1, "height": 1, "path": str(data),
                   "color_model": "RGBA", "color_depth": "U8", "color_profile": doc.colorProfile(),
                   "channel_order": "BGRA", "bytes_per_pixel": 4},
    })
    assert result["undo_steps"] == 2 and doc.stack.done == ["Add Layer", "Lower Nodes"]
    assert [n.name() for n in doc.rootNode().childNodes()] == ["Inserted", "Photo", "Top"]
