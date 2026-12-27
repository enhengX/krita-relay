import sys
import types

import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.ops import build_ops

from .fakes import FakeDocument, FakeInfoObject, FakeNode, FakeRect, FakeView, Selection, make_context, single_document


@pytest.fixture
def fill_ops(monkeypatch):
    monkeypatch.setitem(sys.modules, "krita", types.SimpleNamespace(Selection=Selection,
                                                                    InfoObject=FakeInfoObject))
    doc = FakeDocument()
    doc.bounds = lambda: FakeRect(-3, -2, 40, 20)
    doc.fill_calls = []

    def create_fill(name, generator, info, selection):
        node = FakeNode(name, "filllayer", uuid="00000000-0000-0000-0000-0000000000fe")
        node.setGenerator = lambda kind, config: doc.fill_calls.append(
            ("setGenerator", node.parentNode() is not None, node.opacity(), kind, config)) or True
        doc.fill_calls.append((node, generator, info, selection))
        return node

    doc.createFillLayer = create_fill
    ctx = make_context(single_document(doc))
    doc.context = ctx
    return doc, build_ops(ctx)


def test_fill_uses_rgba_opacity_and_document_bounds_before_one_add(fill_ops):
    doc, ops = fill_ops
    result = ops["fill.create"]({"name": "Color", "color": "#0a141e4d"})
    node, generator, info, selection = doc.fill_calls[0]
    assert generator == "color" and node.opacity() == 77
    assert info.props["color"].getRgb() == (10, 20, 30, 255)
    assert selection._v == (-3, -2, 40, 20)
    assert result["canvas_selection_rect"] == {"x": -3, "y": -2, "width": 40, "height": 20}
    assert node in doc.rootNode().childNodes()
    assert result["undo_steps"] == 1 and len(doc.stack.done) == 1
    assert doc.fill_calls[1] == ("setGenerator", True, 77, "color", info)


@pytest.mark.parametrize("original", [Selection(1, 2, 3, 4), Selection(default_pixel=255)])
def test_fill_duplicates_global_selection(fill_ops, original):
    doc, ops = fill_ops
    doc._selection = original
    ops["fill.create"]({"name": "Color", "color": "#112233", "use_selection": True})
    selection = doc.fill_calls[0][3]
    assert selection is not original and selection._v == original._v
    assert selection.default_pixel == original.default_pixel
    assert doc.selection() is original


@pytest.mark.parametrize("selection", [None, Selection()])
def test_fill_requires_nonempty_selection_when_requested(fill_ops, selection):
    doc, ops = fill_ops
    doc._selection = selection
    with pytest.raises(OpError, match="--use-selection") as error:
        ops["fill.create"]({"name": "Color", "color": "#112233", "use_selection": True})
    assert error.value.code == protocol.INVALID_PARAMS
    assert not doc.fill_calls and not doc.stack.done and not doc.rootNode().childNodes()


def test_fill_without_global_selection_does_not_use_local_mask(fill_ops):
    doc, ops = fill_ops
    layer = FakeNode("Layer")
    local = FakeNode("Local", "selectionmask")
    layer.addChildNode(local, None)
    doc.rootNode().addChildNode(layer, None)
    ops["fill.create"]({"name": "Color", "color": "#112233"})
    assert doc.fill_calls[0][3]._v == (-3, -2, 40, 20)
    assert layer.childNodes() == [local] and doc.selection() is None


def test_fill_ignores_global_selection_by_default(fill_ops):
    doc, ops = fill_ops
    original = Selection(1, 2, 3, 4)
    doc._selection = original
    ops["fill.create"]({"name": "Color", "color": "#112233"})
    assert doc.fill_calls[0][3]._v == (-3, -2, 40, 20)
    assert doc.selection() is original


@pytest.mark.parametrize("position", ["top", "bottom"])
@pytest.mark.parametrize("expire_after", ["prepare", "add"])
def test_fill_deadline_preserves_required_initialization(fill_ops, monkeypatch, position, expire_after):
    doc, ops = fill_ops
    anchor = doc.createNode("Anchor", "paintlayer")
    doc.rootNode().addChildNode(anchor, None)
    doc.setActiveNode(anchor)
    doc._selection = original = Selection(1, 2, 3, 4)
    doc.stack.done.clear()
    doc.calls.clear()
    marker = doc.fill_calls if expire_after == "prepare" else doc.calls
    monkeypatch.setattr(protocol, "monotonic", lambda: 3.0 if marker else 1.0)
    params = {"name": "Color", "color": "#112233", "position": position, "use_selection": True}
    with pytest.raises(OpError) as error:
        ops["fill.create"](params, deadline_mono=2.0)
    assert error.value.code == protocol.TIMEOUT and doc.context.documents.id_for(doc) in error.value.message
    assert doc.activeNode() is anchor and doc.selection() is original
    node, _, info, _ = doc.fill_calls[0]
    effect = error.value.details
    expected = ("not_applied" if expire_after == "prepare"
                else "partial" if position == "bottom" else "applied")
    assert effect["outcome"] == expected and not effect["last_action_unknown"]
    assert effect["confirmed_undo_steps"] == int(expire_after == "add")
    if expire_after == "prepare":
        assert "0 confirmed" in error.value.message and len(doc.fill_calls) == 1
        assert doc.rootNode().childNodes() == [anchor] and not doc.calls and not doc.stack.done
    else:
        assert "1 confirmed" in error.value.message
        assert doc.rootNode().childNodes() == [anchor, node] and doc.stack.done == ["Add Layer"]
        assert doc.fill_calls[1:] == [("setGenerator", True, 255, "color", info)]


@pytest.mark.parametrize("failure", [False, RuntimeError("generator failed")])
def test_fill_generator_failure_reports_added_layer_and_records_history(fill_ops, failure):
    doc, ops = fill_ops
    create = doc.createFillLayer

    def failing_create(*args):
        node = create(*args)

        def fail(*args):
            if isinstance(failure, Exception):
                raise failure
            return failure

        node.setGenerator = fail
        return node

    doc.createFillLayer = failing_create
    with pytest.raises(OpError, match="added") as caught:
        ops["fill.create"]({"name": "Color", "color": "#112233"})
    assert len(doc.rootNode().childNodes()) == 1
    assert doc.stack.done == ["Add Layer"]
    assert ops["undo.state"]({})["undo"]["command"] == "Add Layer"
    assert len(doc.context.documents.history.for_document(doc.context.documents.id_for(doc)).undo) == 1
    d = caught.value.details
    assert d["outcome"] == "partial" and d["phase"] == "set_generator"
    assert d["created_uuids"] == [doc.fill_calls[0][0].uniqueId().toString().strip("{}")]
    assert d["confirmed_undo_steps"] == 1
    assert d["last_action_unknown"] is isinstance(failure, Exception)


@pytest.mark.parametrize("extra", [{"color": "red"}, {"use_selection": 1},
                                 {"position": "bottom", "below": "missing"}, {"position": "sideways"}])
def test_fill_rejects_invalid_parameters_before_creation(fill_ops, extra):
    doc, ops = fill_ops
    with pytest.raises(OpError):
        ops["fill.create"]({"name": "Color", "color": "#123456", **extra})
    assert not doc.fill_calls and not doc.calls


@pytest.mark.parametrize("blocked_by", ["", "dual", "cursor", "budget"])
def test_fill_bottom_anchors_first_sibling_and_restores_active_layer(fill_ops, blocked_by):
    doc, ops = fill_ops
    app = doc.context.app()
    group = doc.createNode("Expanded group", "grouplayer")
    portrait = doc.createNode("Portrait", "paintlayer")
    root = doc.rootNode()
    add = root.addChildNode
    add(group, None)
    add(portrait, None)
    doc.setActiveNode(portrait)
    baseline = list(doc.stack.done)
    observed = []

    def add_fill(node, anchor):
        ok = add(node, anchor)
        observed.append((anchor, root.childNodes()))
        return ok

    root.addChildNode = add_fill
    params = {"name": "Bottom", "color": "#123456", "position": "bottom"}
    if blocked_by:
        if blocked_by == "dual":
            app.windows()[0]._views.append(FakeView(doc))
        elif blocked_by == "cursor":
            app.windows()[0].findChildren = lambda kind: []
        with pytest.raises(OpError) as error:
            if blocked_by == "budget":
                ops["fill.create"](params, deadline_mono=0)
            else:
                ops["fill.create"](params)
        assert error.value.code == (protocol.TIMEOUT if blocked_by == "budget" else protocol.OPERATION_FAILED)
        assert not doc.fill_calls and not observed and doc.stack.done == baseline
        return
    result = ops["fill.create"](params)
    node = doc.fill_calls[0][0]
    assert observed == [(group, [group, node, portrait])]
    assert root.childNodes() == [node, group, portrait]
    assert doc.activeNode() is portrait and not group.collapsed()
    assert result["undo_steps"] == 2 and doc.stack.done == baseline + ["Add Layer", "Lower Nodes"]
    history = doc.context.documents.history.for_document(result["document_id"])
    assert [token.expected_command for token in history.undo] == ["Add Layer", "Lower Nodes"]
    assert ops["undo.undo"]({"steps": 2})["performed"] == 2
    assert doc.stack.done == baseline and not history.undo


@pytest.mark.parametrize("late_observer", [False, True], ids=["early-observer", "late-observer"])
@pytest.mark.parametrize("fits", [False, True], ids=["short-by-one", "fits-exactly"])
def test_fill_bottom_reserves_both_steps_before_truncating_redo(fill_ops, late_observer, fits):
    doc, ops = fill_ops
    root = doc.rootNode()
    anchor, portrait = doc.createNode("Anchor", "grouplayer"), doc.createNode("Portrait", "paintlayer")
    root.addChildNode(anchor, None)
    root.addChildNode(portrait, None)
    doc.setActiveNode(portrait)
    stack = doc.stack
    stack.limit = 5
    baseline = ["Existing"] * (3 if fits else 4)
    redo = ["Redo Branch"] * (5 - len(baseline))
    stack.done, stack.undone = list(baseline), list(redo)
    if late_observer:
        doc.context.undo_capacity = None
    doc_id = doc.context.documents.id_for(doc)
    history = doc.context.documents.history.for_document(doc_id)
    params = {"document_id": doc_id, "name": "Placed", "color": "#123456", "position": "bottom"}

    if fits:
        result = ops["fill.create"](params)
        fill = doc.fill_calls[0][0]
        assert root.childNodes() == [fill, anchor, portrait]
        assert result["undo_steps"] == 2 and result["undo_command"] == "Lower Nodes"
        assert stack.done == baseline + ["Add Layer", "Lower Nodes"] and not stack.undone
        assert [token.expected_command for token in history.undo] == ["Add Layer", "Lower Nodes"]
    else:
        with pytest.raises(OpError, match="capacity cannot guarantee") as caught:
            ops["fill.create"](params)
        assert caught.value.code == protocol.OPERATION_FAILED and doc_id in caught.value.message
        assert not doc.fill_calls and root.childNodes() == [anchor, portrait]
        assert stack.done == baseline and stack.undone == redo and not history.undo
    assert doc.activeNode() is portrait and not anchor.collapsed() and not history.unknown_undo
