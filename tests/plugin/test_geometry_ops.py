import math
import sys
from types import SimpleNamespace

import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.ops import build_ops

from .fakes import (FakeAction, FakeSelection, FakeApp, FakeDocument, FakeLayerWindow, FakeUndoStack,
                    FakeView, FakeWindow, make_context, make_ops, single_document)


def test_crop_is_document_pixels_and_reports_native_undo():
    doc = FakeDocument(width=40, height=20)
    result = make_ops(single_document(doc))["doc.crop"]({"x": 2, "y": 3, "width": 10, "height": 8})
    assert doc.calls == [("crop", 2, 3, 10, 8)]
    assert (doc.width(), doc.height()) == (10, 8)
    assert result["undo_steps"] == 1
    assert result["undo_command"] == "Crop Image"


def test_unchanged_crop_does_not_claim_an_undo_step():
    doc = FakeDocument(width=40, height=20)
    result = make_ops(single_document(doc))["doc.crop"]({"x": 0, "y": 0, "width": 40, "height": 20})
    assert doc.calls == []
    assert result["undo_steps"] == 0


@pytest.mark.parametrize("op,params", [
    ("doc.scale", dict(width=8, height=4)),
    ("doc.rotate", dict(degrees=90)),
    ("doc.mirror", dict(axis="horizontal")),
])
def test_dispatch_stops_expired_geometry_before_native_write(monkeypatch, op, params):
    from krita_relay_bridge.dispatch import Dispatcher

    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=FakeSelection))
    monkeypatch.setattr(protocol, "monotonic", lambda: 3.0)
    selection = FakeSelection(1, 1, 2, 2)
    doc = FakeDocument(selection=selection)
    app = single_document(doc)
    app.actions["mirrorAllNodesX"] = FakeAction(lambda: True, lambda: "Mirror", lambda: pytest.fail("late mirror"))
    reply = Dispatcher(make_ops(app)).handle({"op": op, "params": params}, deadline_mono=2.0)
    assert reply["error"]["code"] == protocol.TIMEOUT
    assert reply["error"]["details"]["outcome"] == "not_applied"
    assert not doc.calls and doc.selection() is selection


def test_mirror_deadline_after_selection_clear_restores_selection_without_flipping(monkeypatch):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=FakeSelection))
    selection = FakeSelection(1, 2, 3, 1)
    doc = FakeDocument(selection=selection)
    app = single_document(doc)
    app.actions["mirrorAllNodesX"] = FakeAction(lambda: True, lambda: "Mirror", lambda: pytest.fail("late mirror"))
    monkeypatch.setattr(protocol, "monotonic", lambda: 3.0 if doc.selection() is None else 1.0)
    with pytest.raises(OpError) as exc:
        make_ops(app)["doc.mirror"]({"axis": "horizontal"}, deadline_mono=2.0)
    assert exc.value.code == protocol.TIMEOUT
    assert doc.selection()._v == selection._v
    assert doc.stack.done == ["", ""]


@pytest.mark.parametrize("override", [{"x": -1}, {"height": 0}, {"width": 100001},
                                      {"x": True}, {"width": 2.5}, {"y": 20}])
def test_crop_invalid_bounds_never_edit(override):
    doc = FakeDocument()
    params = {"x": 0, "y": 0, "width": 10, "height": 10, **override}
    with pytest.raises(OpError) as error:
        make_ops(single_document(doc))["doc.crop"](params)
    assert error.value.code == protocol.INVALID_PARAMS
    assert doc.calls == []


def setup(width=400, height=300):
    doc = FakeDocument(width=width, height=height)
    return make_ops(single_document(doc)), doc


def test_crop_inside_canvas_reports_one_step_and_new_size():
    ops, doc = setup()
    result = ops["doc.crop"]({"x": 10, "y": 20, "width": 160, "height": 90})
    assert doc.calls == [("crop", 10, 20, 160, 90)]
    assert (result["undo_steps"], result["undo_command"]) == (1, "Crop Image")
    assert (result["width"], result["height"]) == (160, 90)


@pytest.mark.parametrize("rect", [(-1, 0, 10, 10), (0, 0, 401, 10), (395, 0, 10, 10),
                                  (0, 0, 0, 10)])
def test_crop_outside_canvas_is_rejected(rect):
    ops, doc = setup()
    with pytest.raises(OpError) as e:
        ops["doc.crop"](dict(zip(("x", "y", "width", "height"), rect)))
    assert e.value.code == protocol.INVALID_PARAMS
    assert doc.calls == []


def test_resize_canvas_allows_negative_origin_to_grow_left():
    ops, doc = setup()
    result = ops["doc.resize_canvas"]({"x": -100, "y": 0, "width": 500, "height": 300})
    assert doc.calls == [("resizeImage", -100, 0, 500, 300)]
    assert result["width"] == 500


def test_scale_keeps_resolution_and_validates_strategy():
    ops, doc = setup()
    ops["doc.scale"]({"width": 200, "height": 150})
    assert doc.calls == [("scaleImage", 200, 150, 72, 72, "Bicubic")]
    with pytest.raises(OpError) as e:
        ops["doc.scale"]({"width": 200, "height": 150, "strategy": "Magic"})
    assert e.value.code == protocol.INVALID_PARAMS


@pytest.mark.parametrize("degrees", [0, 361, "90", True, float("nan")])
def test_rotate_validation(degrees):
    ops, _ = setup()
    with pytest.raises(OpError) as e:
        ops["doc.rotate"]({"degrees": degrees})
    assert e.value.code == protocol.INVALID_PARAMS


def test_rotate_passes_radians_and_reports_new_size():
    ops, doc = setup()
    result = ops["doc.rotate"]({"degrees": 90})
    assert doc.calls == [("rotateImage", pytest.approx(math.pi / 2))]
    assert (result["width"], result["height"]) == (300, 400)


@pytest.mark.parametrize("mode", ["plain", "selection", "rejected"])
def test_mirror_drains_layer_updates_before_view_restore_or_immediate_close(monkeypatch, mode):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=FakeSelection))
    selection = None if mode == "plain" else FakeSelection(1, 2, 3, 2)
    doc, other = FakeDocument(selection=selection), FakeDocument("front")
    app = single_document(doc)
    window = FakeLayerWindow([FakeView(doc)], [])
    app._windows = [window]
    front = window.addView(other)
    app.docs.append(other)
    synchronized, flushed = [], []

    def active_node():
        # libkis exposes queued node changes to the model at this point.
        synchronized[:] = doc.stack.done
        return None

    def flush():
        current = doc.selection()
        flushed.append((window.activeView().document(), current.x() if current else None, synchronized.copy()))

    doc.activeNode = active_node
    window.model.rowCount = lambda: 1
    window.model.processUpdateQueue = flush
    app.actions["mirrorAllNodesX"] = FakeAction(
        lambda: mode != "rejected" or doc.selection() is not None, lambda: "Mirror",
        lambda: doc.did("Mirror Layers", "mirror"))
    ctx = make_context(app)
    mirror = build_ops(ctx)["doc.mirror"]
    params = {"document_id": ctx.documents.id_for(doc), "axis": "horizontal"}
    if mode == "rejected":
        with pytest.raises(OpError, match="unavailable"):
            mirror(params)
        assert flushed == [(doc, 1, ["", ""])]
    else:
        result = mirror(params)
        assert result["undo_steps"] == (3 if selection else 1)
        assert flushed == [(doc, 36, ["", "Mirror Layers", ""]) if selection else (doc, None, ["Mirror Layers"])]
    assert window.activeView() is front


def test_mirror_brings_target_view_to_front_then_restores():
    doc, other = FakeDocument("a.png"), FakeDocument("b.png")
    stack = FakeUndoStack()
    doc.stack = stack
    app = FakeApp([doc, other], windows=[FakeWindow([FakeView(other), FakeView(doc)])])
    stack.install(app)
    app.actions["mirrorAllNodesX"] = FakeAction(
        lambda: True, lambda: "Mirror",
        lambda: app.activeDocument().did("Mirror All Layers Horizontally", "mirror", "x"))
    events = []
    ops = make_ops(app, process_events=lambda: events.append(1))
    doc_id = ops["status"]({})["documents"][0]["document_id"]
    result = ops["doc.mirror"]({"document_id": doc_id, "axis": "horizontal"})
    assert doc.calls == [("mirror", "x")] and other.calls == []
    assert result["undo_command"] == "Mirror All Layers Horizontally"
    assert app.activeDocument() is other
    assert events


def test_mirror_rejects_unknown_axis():
    ops, _ = setup()
    with pytest.raises(OpError) as e:
        ops["doc.mirror"]({"axis": "diagonal"})
    assert e.value.code == protocol.INVALID_PARAMS


def test_mirror_vertical():
    doc = FakeDocument("a.png")
    stack = FakeUndoStack()
    doc.stack = stack
    app = FakeApp([doc], windows=[FakeWindow([FakeView(doc)])])
    stack.install(app)
    app.actions["mirrorAllNodesY"] = FakeAction(
        lambda: True, lambda: "Mirror",
        lambda: app.activeDocument().did("Mirror All Layers Vertically", "mirror", "y"))
    ops = make_ops(app)
    result = ops["doc.mirror"]({"axis": "vertical"})
    assert doc.calls == [("mirror", "y")]
    assert result["undo_command"] == "Mirror All Layers Vertically"


def test_resize_canvas_to_the_current_rect_is_a_noop():
    ops, doc = setup()
    result = ops["doc.resize_canvas"]({"x": 0, "y": 0, "width": 400, "height": 300})
    assert doc.calls == []
    assert result["undo_steps"] == 0 and "nothing changed" in result["note"]


def test_scale_to_the_current_size_and_resolution_is_a_noop():
    ops, doc = setup()
    result = ops["doc.scale"]({"width": 400, "height": 300})
    assert doc.calls == []
    assert result["undo_steps"] == 0 and "nothing changed" in result["note"]


@pytest.mark.parametrize("axis,native,reflected,expected", [
    ("horizontal", "mirrorAllNodesX", (39, -1, 3, 2), b"\x30\x20\x10\x60\x50\x40"),
    ("vertical", "mirrorAllNodesY", (-2, 19, 3, 2), b"\x40\x50\x60\x10\x20\x30"),
])
@pytest.mark.parametrize("default_pixel", [0, 255])
def test_mirror_restores_reflected_signed_selection_in_three_steps(
        monkeypatch, axis, native, reflected, expected, default_pixel):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=FakeSelection))
    original = FakeSelection(-2, -1, 3, 2, default_pixel=default_pixel)
    original.mask = b"\x10\x20\x30\x40\x50\x60"
    doc, front = FakeDocument("target", selection=original), FakeDocument("front")
    app = single_document(doc)
    window = app.windows()[0]
    target_view = window.activeView()
    front_view = window.addView(front)
    app.docs.append(front)

    def mirror():
        assert app.activeDocument() is doc and doc.selection() is None
        doc.did("Mirror Layers", "mirror")

    app.actions[native] = FakeAction(lambda: True, lambda: "Mirror", mirror)
    ctx = make_context(app)
    doc_id = ctx.documents.id_for(doc)
    result = build_ops(ctx)["doc.mirror"]({"document_id": doc_id, "axis": axis})
    assert window.shown == [target_view, front_view] and result["undo_steps"] == 3
    assert doc.selection()._v == reflected and bytes(doc.selection().pixelData(*reflected)) == expected
    assert doc.selection().default_pixel == default_pixel
    assert [token.expected_command for token in ctx.documents.history.for_document(doc_id).undo] == [
        "", "Mirror Layers", ""]


@pytest.mark.parametrize("default_pixel", [0, 255])
def test_mirror_keeps_mounted_empty_selection_without_writing_empty_pixels(monkeypatch, default_pixel):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=FakeSelection))
    doc = FakeDocument(selection=FakeSelection(default_pixel=default_pixel))
    app = single_document(doc)
    app.actions["mirrorAllNodesX"] = FakeAction(lambda: True, lambda: "Mirror",
                                               lambda: doc.did("Mirror Layers", "mirror"))
    result = make_ops(app)["doc.mirror"]({"axis": "horizontal"})
    assert result["undo_steps"] == 3 and doc.stack.done == ["", "Mirror Layers", ""]
    assert doc.selection().default_pixel == default_pixel
    assert doc.selection()._v == (0, 0, 0, 0) and "setPixelData" not in doc.selection().calls


@pytest.mark.parametrize("case,code", [("missing", protocol.OPERATION_FAILED),
                                       ("disabled", protocol.OPERATION_FAILED),
                                       ("size", protocol.INVALID_PARAMS),
                                       ("default", protocol.INVALID_PARAMS),
                                       ("view", protocol.OPERATION_FAILED)])
def test_mirror_rejects_before_clearing_selection(case, code, monkeypatch):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=FakeSelection))
    sel = FakeSelection(0, 0, 8193 if case == "size" else 2, 8192 if case == "size" else 1,
                        default_pixel=127 if case == "default" else 0)
    doc = FakeDocument("target", selection=sel)
    app = single_document(doc)
    doc.stack.undone.append("Artist stroke")
    if case != "missing":
        app.actions["mirrorAllNodesY"] = FakeAction(lambda: case != "disabled", lambda: "Mirror",
                                                   lambda: pytest.fail("unexpected mirror"))
    if case == "view":
        app._windows[0]._views.clear()
        app._windows[0]._active = None
        app.active = None
    ctx = make_context(app)
    doc_id = ctx.documents.id_for(doc)
    with pytest.raises(OpError) as error:
        build_ops(ctx)["doc.mirror"]({"document_id": doc_id, "axis": "vertical"})
    assert error.value.code == code and doc.selection() is sel and not doc.calls
    assert doc.stack.done == [] and doc.stack.undone == ["Artist stroke"]
    if case == "disabled":
        assert error.value.details["outcome"] == "not_applied"
        assert error.value.details["confirmed_undo_steps"] == 0
    assert not ctx.documents.history.for_document(doc_id).undo


@pytest.mark.parametrize("has_selection", [False, True])
def test_mirror_stops_if_events_switch_to_a_different_document(monkeypatch, has_selection):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=FakeSelection))
    saved = FakeSelection(1, 2, 3, 2) if has_selection else None
    doc = FakeDocument("target", selection=saved)
    other = FakeDocument("other", stack=FakeUndoStack(["Existing"]))
    app = single_document(doc)
    window = app.windows()[0]
    other_view = FakeView(other)
    window._views.append(other_view)
    app.docs.append(other)
    app.actions["mirrorAllNodesX"] = FakeAction(
        lambda: True, lambda: "Mirror", lambda: app.activeDocument().did("Mirror Layers", "mirror"))
    switched = []

    def events():
        if not switched and doc.selection() is None:
            switched.append(window.activeView())
            window.showView(other_view)

    ctx = make_context(app, events)
    doc_id = ctx.documents.id_for(doc)
    with pytest.raises(OpError, match=doc_id) as caught:
        build_ops(ctx)["doc.mirror"]({"document_id": doc_id, "axis": "horizontal"})
    assert caught.value.code == protocol.OPERATION_FAILED and switched
    assert other.calls == [] and other.stack.done == ["Existing"]
    assert doc.stack.done == (["", ""] if has_selection else [])
    history = ctx.documents.history.for_document(doc_id)
    assert not history.unknown_undo and len(history.undo) == len(doc.stack.done)
    if has_selection:
        assert doc.selection()._v == saved._v and doc.selection().mask == saved.mask
    else:
        assert doc.selection() is None


@pytest.mark.parametrize("fail_at", [1, 2, 3], ids=["clear", "mirror", "restore"])
def test_mirror_completion_failure_protects_selection_and_invalidates_only_target(monkeypatch, fail_at):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=FakeSelection))
    original = FakeSelection(1, 2, 3, 2)
    doc, other = FakeDocument("target", selection=original), FakeDocument("other")
    app = single_document(doc)
    app.docs.append(other)
    app.actions["mirrorAllNodesX"] = FakeAction(
        lambda: True, lambda: "Mirror", lambda: doc.did("Mirror Layers", "mirror"))
    wait = doc.waitForDone

    def fail_once():
        wait()
        if doc.wait_calls == fail_at:
            raise RuntimeError("injected completion failure")

    doc.waitForDone = fail_once
    ctx = make_context(app)
    doc_id, other_id = ctx.documents.id_for(doc), ctx.documents.id_for(other)
    ctx.documents.history.record_write(other_id, "Existing", (1,))
    with pytest.raises(OpError, match="completion failure") as caught:
        build_ops(ctx)["doc.mirror"]({"document_id": doc_id, "axis": "horizontal"})
    assert caught.value.code == protocol.OPERATION_FAILED
    assert doc.selection().x() == (36 if fail_at == 3 else 1)
    assert doc.stack.done == (["", ""] if fail_at == 1 else ["", "Mirror Layers", ""])
    history = ctx.documents.history.for_document(doc_id)
    other_history = ctx.documents.history.for_document(other_id)
    assert history.unknown_undo and other.calls == []
    assert not other_history.unknown_undo and len(other_history.undo) == 1


@pytest.mark.parametrize("disabled_after_clear", [False, True])
def test_mirror_failure_restores_original_selection_and_records_both_writes(monkeypatch, disabled_after_clear):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=FakeSelection))
    selection = FakeSelection(-2, -1, 3, 2, default_pixel=255)
    selection.mask = b"\x10\x20\x30\x40\x50\x60"
    doc = FakeDocument(selection=selection)
    app = single_document(doc)

    def fail():
        assert doc.selection() is None and not disabled_after_clear
        raise RuntimeError("mirror rejected")

    app.actions["mirrorAllNodesX"] = FakeAction(
        lambda: not disabled_after_clear or doc.selection() is not None, lambda: "Mirror", fail)
    ctx = make_context(app)
    with pytest.raises(OpError, match="unavailable" if disabled_after_clear else "mirror rejected") as error:
        build_ops(ctx)["doc.mirror"]({"axis": "horizontal"})
    assert error.value.code == protocol.OPERATION_FAILED
    assert doc.selection()._v == selection._v and doc.selection().mask == selection.mask
    assert doc.selection().default_pixel == 255 and doc.stack.done == ["", ""]
    assert len(ctx.documents.history.for_document(ctx.documents.id_for(doc)).undo) == 2


@pytest.mark.parametrize('dpi,rounded', [((72.5, 96.25), (73, 96)), ((72, 96.75), (72, 97)),
                                        ((72.25, 96), (72, 96)), ((72, 96), (72, 96))])
def test_scale_rounds_dpi_and_noop_does_not_call_setters(dpi, rounded):
    doc = FakeDocument(width=400, height=300)
    doc.xRes, doc.yRes = lambda: dpi[0], lambda: dpi[1]
    ops = make_ops(single_document(doc))
    assert ops['doc.scale']({'width': 400, 'height': 300})['undo_steps'] == 0
    assert doc.calls == [] and doc.stack.done == []
    result = ops['doc.scale']({'width': 200, 'height': 150})
    assert doc.calls == [('scaleImage', 200, 150, *rounded, 'Bicubic')]
    assert result['undo_steps'] == 1


@pytest.mark.parametrize('op,params', [('doc.scale', {'width': 100000, 'height': 100000}),
    ('doc.resize_canvas', {'x': 0, 'y': 0, 'width': 100000, 'height': 100000}),
    ('doc.rotate', {'degrees': 45})])
def test_known_size_limit_rejects_before_writing(op, params):
    doc = FakeDocument(width=8192, height=8192)
    with pytest.raises(OpError) as error:
        make_ops(single_document(doc))[op](params)
    assert error.value.code == protocol.INVALID_PARAMS
    assert doc.calls == []
