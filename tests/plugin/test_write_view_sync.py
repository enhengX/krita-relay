import sys
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QModelIndex

from krita_relay_bridge import protocol
from krita_relay_bridge.ops import build_ops, undo

from .fakes import (FakeAction, FakeApp, FakeDocument, FakeInfoObject, FakeLayerWindow,
                    FakeNode, FakeRect, FakeUndoStack, FakeView, Selection, make_context)


@pytest.fixture
def writing_context(monkeypatch):
    trace = []
    layer = FakeNode("Layer")
    stack = FakeUndoStack()
    doc = FakeDocument(layers=[layer], active_node=layer, stack=stack)
    doc.bounds = lambda: FakeRect(0, 0, doc.width(), doc.height())
    window = FakeLayerWindow([FakeView(doc)], trace)
    app = FakeApp([doc], windows=[window])
    stack.install(app)
    canvas = SimpleNamespace(inherits=lambda name: name == "KisQPainterCanvas")
    window.focusWidget = lambda: canvas
    window.isActiveWindow = lambda: False

    class QtApp:
        @classmethod
        def instance(cls):
            return cls()

        focusChanged = SimpleNamespace(emit=lambda old, new: trace.append(
            ("focus", old, new, app.activeDocument().activeNode())))

    monkeypatch.setattr(undo, "QApplication", QtApp)
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Krita=object, Selection=Selection,
                                                            InfoObject=FakeInfoObject))
    ctx = make_context(app, process_events=lambda: trace.append(("events", app.activeDocument())))
    return app, window, ctx, trace, canvas


def observe_write(monkeypatch, owner, method, app, trace):
    native = getattr(owner, method)

    def observed(*args):
        active = app.activeDocument()
        trace.append((method, active, active.activeNode()))
        return native(*args)

    monkeypatch.setattr(owner, method, observed)


@pytest.mark.parametrize("op,params,owner,method", [
    ("fill.create", {"name": "Color", "color": "#102030"}, "doc", "createFillLayer"),
    ("filter.create_mask", {"name": "Monochrome"}, "doc", "createFilterMask"),
    ("doc.crop", {"x": 0, "y": 0, "width": 20, "height": 10}, "doc", "crop"),
    ("doc.resize_canvas", {"x": 0, "y": 0, "width": 50, "height": 25}, "doc", "resizeImage"),
    ("doc.scale", {"width": 60, "height": 30}, "doc", "scaleImage"),
    ("doc.rotate", {"degrees": 90}, "doc", "rotateImage"),
    ("doc.mirror", {"axis": "horizontal"}, "action", "trigger"),
])
def test_native_write_starts_with_rebound_layer_and_tool_canvas(writing_context, monkeypatch,
                                                                op, params, owner, method):
    app, window, ctx, trace, canvas = writing_context
    doc = app.activeDocument()
    layer = doc.activeNode()
    action = FakeAction(lambda: True, lambda: "Mirror", lambda: doc.did("Mirror", "mirror"))
    app.actions["mirrorAllNodesX"] = action

    def create_fill(name, generator, config, selection):
        fill = FakeNode(name, "filllayer", uuid="00000000-0000-0000-0000-0000000000fe")
        fill.setGenerator = lambda *args: True
        return fill

    doc.createFillLayer = create_fill
    native_owner = {"doc": doc, "action": action}[owner]
    observe_write(monkeypatch, native_owner, method, app, trace)

    result = build_ops(ctx)[op](params)

    before_write = [("clear", doc, QModelIndex(), False, 0x0101), ("focus", None, canvas, None)]
    if op == "doc.mirror":
        before_write.append(("events", doc))
    assert trace == [*before_write, (method, doc, layer), ("events", doc)] and window.shown == []
    assert result["undo_steps"] == len(doc.stack.done) == 1


def test_background_write_aligns_the_current_canvas_before_editing_target(writing_context, monkeypatch):
    app, window, ctx, trace, canvas = writing_context
    front = app.activeDocument()
    layer = front.activeNode()
    target_layer = FakeNode("Target")
    target = FakeDocument("background.png", layers=[target_layer], active_node=target_layer)
    app.docs.append(target)
    window._views.append(FakeView(target))
    observe_write(monkeypatch, target, "crop", app, trace)

    result = build_ops(ctx)["doc.crop"]({"document_id": "background.png", "x": 0, "y": 0, "width": 20, "height": 10})

    assert trace[:3] == [("clear", front, QModelIndex(), False, 0x0101),
                        ("focus", None, canvas, None), ("crop", front, layer)]
    assert [entry[1] for entry in trace if entry[0] == "clear"] == [front, target, front]
    assert app.activeDocument() is front and target.activeNode() is target_layer
    assert front.width() == 40 and target.width() == 20 and result["undo_steps"] == 1


@pytest.mark.parametrize("op,params,code", [
    ("node.create", {"type": "paintlayer", "name": "P", "position": "bottom", "above": "Layer"},
     protocol.INVALID_PARAMS),
    ("fill.create", {"name": "Color", "color": "red"}, protocol.INVALID_PARAMS),
    ("fill.create", {"name": "Color", "color": "#112233", "position": "top", "below": "Layer"},
     protocol.INVALID_PARAMS),
    ("filter.create_mask", {"name": ""}, protocol.INVALID_PARAMS),
    ("doc.mirror", {"axis": "diagonal"}, protocol.INVALID_PARAMS),
])
def test_rejected_write_does_not_touch_qt_model(writing_context, op, params, code):
    app, window, ctx, trace, _ = writing_context

    with pytest.raises(protocol.OpError) as error:
        build_ops(ctx)[op](params)

    assert error.value.code == code
    assert not trace and not window.shown and not app.activeDocument().calls
    assert not app.created_documents


@pytest.mark.parametrize("op,params", [
    ("doc.crop", {"x": 0, "y": 0, "width": 40, "height": 20}),
    ("doc.resize_canvas", {"x": 0, "y": 0, "width": 40, "height": 20}),
    ("doc.scale", {"width": 40, "height": 20}),
])
def test_background_noop_does_not_touch_qt_model_even_when_reading_undo(writing_context, op, params):
    app, window, ctx, trace, _ = writing_context
    front = app.activeDocument()
    layer = FakeNode("Target")
    target = FakeDocument("background.png", layers=[layer], active_node=layer)
    app.docs.append(target)
    window._views.append(FakeView(target))
    front.stack.push("Existing")

    result = build_ops(ctx)[op]({"document_id": "background.png", **params})

    assert result["undo_steps"] == 0 and not target.calls
    assert result["undo_command"] is None
    assert app.activeDocument() is front and all(entry[0] == "events" for entry in trace)
