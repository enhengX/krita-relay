from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QModelIndex

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.documents import DocumentRegistry
from krita_relay_bridge.ops import OpContext, build_ops
from krita_relay_bridge.ops import undo

from .fakes import (FakeApp, FakeDocument, FakeLayerWindow, FakeNode, FakeUndoStack, FakeUndoView, FakeView,
                    FakeWindow, KisNodeModel, make_context, make_ops, single_document)


def setup(done=("Rotate Image", "Apply Filter")):
    doc, other = FakeDocument("a.png"), FakeDocument("b.png")
    view = FakeView(doc)
    window = FakeWindow([FakeView(other), view])
    app = FakeApp([doc, other], active=other, windows=[window])
    stack = FakeUndoStack(done)
    stack.install(app)
    ops = build_ops(OpContext(app=lambda: app, documents=DocumentRegistry(lambda: app),
                              plugin_version="0.1.0"))
    doc_id = ops["status"]({})["documents"][0]["document_id"]
    return ops, doc_id, window, view, stack


def _history_dock(view):
    return SimpleNamespace(objectName=lambda: "History", inherits=lambda kind: kind == "HistoryDock",
                           widget=lambda: view)


def test_native_history_uses_current_history_dock_without_full_widget_traversal():
    doc = FakeDocument()
    app = single_document(doc)
    window = app.windows()[0]
    window.findChildren = lambda kind: pytest.fail("unexpected full widget scan")
    view = FakeUndoView(["Crop"], [])
    docks = [SimpleNamespace(objectName=lambda: "PresetHistory"), _history_dock(view)]
    window.dockers = lambda: docks
    assert undo.native_history(app, doc) == (1, "Crop", 1)
    view.done.append("Rotate")
    assert undo.native_history(app, doc) == (2, "Rotate", 2)
    docks[-1] = _history_dock(FakeUndoView(["Add Layer"], ["Filter"]))
    assert undo.native_history(app, doc) == (1, "Add Layer", 2)
    assert undo.native_history(app, FakeDocument()) is None


@pytest.mark.parametrize("bad", ["name", "kind", "duplicate", "widget", "index", "deleted", "unavailable"])
def test_native_history_falls_back_when_the_dock_cannot_be_verified(bad):
    doc = FakeDocument()
    app = single_document(doc, FakeUndoStack(["Crop"]))
    window = app.windows()[0]
    view = FakeUndoView(["Stale"], [])
    dock = _history_dock(view)

    def deleted():
        raise RuntimeError("wrapped object was deleted")

    window.dockers = lambda: [dock]
    if bad == "name":
        dock.objectName = lambda: "PresetHistory"
    elif bad == "kind":
        dock.inherits = lambda kind: False
    elif bad == "duplicate":
        window.dockers = lambda: [dock, _history_dock(view)]
    elif bad == "widget":
        view.inherits = lambda kind: False
    elif bad == "index":
        view.currentIndex = QModelIndex
    elif bad == "deleted":
        dock.widget = deleted
    elif bad == "unavailable":
        window.dockers = deleted
    assert undo.native_history(app, doc) == (1, "Crop", 1)


def _layer_dock(model):
    return SimpleNamespace(objectName=lambda: "KisLayerBox", inherits=lambda kind: kind == "LayerBox",
                           children=lambda: [object(), model])


@pytest.mark.parametrize("change", ["replace_model", "switch_view", "detached", "missing_slot", "deleted"])
def test_layer_flush_rechecks_view_and_uses_only_a_live_model_after_sync(change):
    doc = FakeDocument()
    app = single_document(doc)
    window = app.windows()[0]
    target = window.activeView()
    old, current = KisNodeModel(window, []), KisNodeModel(window, [])
    flushed = []
    old.rowCount = lambda: 1
    old.processUpdateQueue = lambda: pytest.fail("used the model from before synchronization")
    current.rowCount = lambda: 0 if change == "detached" else 1
    if change != "missing_slot":
        current.processUpdateQueue = lambda: flushed.append(current)
    window.dockers = lambda: [_layer_dock(old)]

    def synchronize():
        window.dockers = lambda: [_layer_dock(current)]
        if change == "switch_view":
            window.addView(doc)
        if change == "deleted":
            raise RuntimeError("wrapped object was deleted")

    doc.activeNode = synchronize
    undo.flush_layer_updates(app, doc, target)
    assert flushed == ([current] if change == "replace_model" else [])


def test_active_layer_uses_fresh_dock_model_and_preserves_activation_order(monkeypatch):
    layer = FakeNode("Only")
    doc = FakeDocument(layers=[layer], active_node=layer)
    trace = []
    window = FakeLayerWindow([FakeView(doc)], trace)
    window.findChildren = lambda kind: pytest.fail("unexpected full widget scan")
    app = FakeApp([doc], windows=[window])
    monkeypatch.setattr(undo, "_sync_tool_canvas", lambda win: trace.append(("sync", win, doc.activeNode())))
    for _ in range(2):
        trace = []
        dock = _layer_dock(KisNodeModel(window, trace))
        window.dockers = lambda: [dock]
        undo.sync_active_view(app)
        assert trace == [("clear", doc, QModelIndex(), False, 0x0101), ("sync", window, None)]
        assert doc.activeNode() is layer


@pytest.mark.parametrize("bad", ["name", "type", "duplicate", "missing", "ambiguous", "deleted"])
def test_active_layer_scans_window_if_dock_or_model_is_unreliable(bad):
    layer = FakeNode("Only")
    doc = FakeDocument(layers=[layer], active_node=layer)
    trace, wrong = [], []
    window = FakeLayerWindow([FakeView(doc)], trace)
    model = KisNodeModel(window, wrong)
    dock = _layer_dock(model)
    window.dockers = lambda: [dock]

    def deleted():
        raise RuntimeError("wrapped object was deleted")

    if bad == "name":
        dock.objectName = lambda: "Other"
    elif bad == "type":
        dock.inherits = lambda kind: False
    elif bad == "duplicate":
        window.dockers = lambda: [dock, _layer_dock(model)]
    elif bad == "missing":
        dock.children = lambda: []
    elif bad == "ambiguous":
        dock.children = lambda: [model, KisNodeModel(window, wrong)]
    elif bad == "deleted":
        dock.children = deleted
    undo.sync_active_view(FakeApp([doc], windows=[window]))
    assert trace == [("clear", doc, QModelIndex(), False, 0x0101)] and not wrong
    assert doc.activeNode() is layer


def test_state_shows_target_view_then_restores_previous_and_shows_command_names():
    ops, doc_id, window, view, _ = setup()
    prev = window.activeView()
    state = ops["undo.state"]({"document_id": doc_id})
    assert window.shown == [view, prev]
    assert window.activeView() is prev
    assert state["undo"] == {"available": True, "command": "Apply Filter",
                              "text": "Undo Apply Filter"}
    assert state["redo"] == {"available": False, "command": "", "text": "Redo "}


def test_undo_two_steps_then_redo_one():
    ops, doc_id, _, _, stack = setup()
    result = ops["undo.undo"]({"document_id": doc_id, "steps": 2})
    assert result["performed"] == 2
    assert stack.done == []
    assert result["redo"]["command"] == "Rotate Image"
    assert result["undo"]["available"] is False
    assert ops["undo.redo"]({"document_id": doc_id})["performed"] == 1
    assert stack.done == ["Rotate Image"]


@pytest.mark.parametrize("direction,expected", [
    ("undo", [["Rotate Image"], []]),
    ("redo", [["Rotate Image"], ["Rotate Image", "Crop Image"]]),
])
def test_each_step_processes_canvas_events_before_the_next(direction, expected):
    doc = FakeDocument()
    stack = FakeUndoStack(("Rotate Image", "Crop Image"))
    app = single_document(doc, stack)
    if direction == "redo":
        stack.done, stack.undone = [], ["Crop Image", "Rotate Image"]
    observed = []
    ctx = OpContext(app=lambda: app, documents=DocumentRegistry(lambda: app),
                    plugin_version="0.1.0",
                    process_events=lambda: observed.append(list(stack.done)))
    result = build_ops(ctx)[f"undo.{direction}"]({"steps": 2})
    assert result["performed"] == 2
    assert observed == expected


@pytest.mark.parametrize("direction", ["undo", "redo"])
def test_each_step_waits_for_completion_then_processes_events(direction):
    trace = []
    doc = FakeDocument()
    stack = FakeUndoStack(("Crop", "Monochrome"))
    app = single_document(doc, stack)
    if direction == "redo":
        stack.done, stack.undone = [], ["Monochrome", "Crop"]
    window = FakeLayerWindow([FakeView(doc)], [])
    app._windows = [window]
    window.model.rowCount = lambda: 1
    window.model.processUpdateQueue = lambda: trace.append("flush")
    doc.activeNode = lambda: trace.append("sync") if trace else None
    action = app.actions[f"edit_{direction}"]
    trigger = action.trigger

    def observed_trigger():
        trace.append("trigger")
        trigger()

    action.trigger = observed_trigger
    doc.waitForDone = lambda: trace.append("wait")
    ctx = OpContext(app=lambda: app, documents=DocumentRegistry(lambda: app),
                    plugin_version="0.1.0", process_events=lambda: trace.append("events"))
    result = build_ops(ctx)[f"undo.{direction}"]({"steps": 2})
    assert result["performed"] == 2
    assert trace == ["wait"] + ["trigger", "wait", "events", "sync", "flush"] * 2


@pytest.mark.parametrize("direction", ["undo", "redo"])
def test_history_flushes_a_failed_trigger_before_restoring_the_previous_view(direction):
    doc, other = FakeDocument("target"), FakeDocument("front")
    app = single_document(doc, FakeUndoStack(["Mirror"]))
    if direction == "redo":
        doc.stack.done, doc.stack.undone = [], ["Mirror"]
    app.docs.append(other)
    window = FakeLayerWindow([FakeView(other), FakeView(doc)], [])
    app._windows = [window]
    observed = []
    window.model.rowCount = lambda: 1
    window.model.processUpdateQueue = lambda: observed.append(app.activeDocument())
    action = app.action(f"edit_{direction}")
    trigger = action.trigger

    def fail_after_trigger():
        trigger()
        raise RuntimeError("failed after native action")

    action.trigger = fail_after_trigger
    with pytest.raises(RuntimeError, match="failed after native action"):
        make_ops(app)[f"undo.{direction}"]({"document_id": "target"})
    assert observed == [doc] and app.activeDocument() is other


def test_history_rechecks_target_after_node_synchronization():
    doc, other = FakeDocument(), FakeDocument("other")
    app = single_document(doc, FakeUndoStack(["Crop", "Mirror"]))
    window = app.windows()[0]
    app.docs.append(other)

    def switch_after_undo():
        if doc.stack.undone:
            window.addView(other)

    doc.activeNode = switch_after_undo
    ctx = make_context(app)
    with pytest.raises(OpError, match="0 confirmed step.*unknown"):
        build_ops(ctx)["undo.undo"]({"steps": 2})
    assert doc.stack.undone == ["Mirror"] and not other.calls
    assert ctx.documents.history.for_document(ctx.documents.id_for(doc)).unknown_undo


def test_undo_stops_when_history_is_exhausted():
    ops, doc_id, _, _, _ = setup(done=("Crop",))
    assert ops["undo.undo"]({"document_id": doc_id, "steps": 5})["performed"] == 1


@pytest.mark.parametrize("steps", [0, 51, "2", True, 1.5])
def test_steps_validation(steps):
    ops, doc_id, _, _, _ = setup()
    with pytest.raises(OpError) as e:
        ops["undo.undo"]({"document_id": doc_id, "steps": steps})
    assert e.value.code == protocol.INVALID_PARAMS


def test_undo_restores_previous_view_too():
    ops, doc_id, window, _, _ = setup()
    prev = window.activeView()
    ops["undo.undo"]({"document_id": doc_id})
    assert window.activeView() is prev


@pytest.mark.parametrize("direction,node_type,switch_view", [
    ("undo", "paintlayer", True),
    ("undo", "paintlayer", False),
    ("redo", "grouplayer", False),
    ("undo", "selectionmask", False),
    ("redo", None, False),
])
def test_undo_rebinds_active_layers_without_extra_history(direction, node_type, switch_view, monkeypatch):
    trace = []
    active = FakeNode("Only", node_type) if node_type is not None else None
    doc = FakeDocument("a.png", layers=[active] if active is not None else [], active_node=active)
    group = FakeNode("Group", "grouplayer")
    prev = FakeDocument("b.png", layers=[group], active_node=group)
    target_view, prev_view = FakeView(doc), FakeView(prev)
    window = FakeLayerWindow([prev_view, target_view] if switch_view else [target_view], trace)
    app = FakeApp([doc, prev], windows=[window])
    stack = FakeUndoStack(("Crop",) if direction == "undo" else ())
    if direction == "redo":
        stack.undone = ["Crop"]
    stack.install(app)
    action = app.action(f"edit_{direction}")
    trigger = action.trigger

    def observed_trigger():
        trace.append(("trigger", app.activeDocument(), doc.activeNode()))
        trigger()

    monkeypatch.setattr(action, "trigger", observed_trigger)
    if active is None:
        monkeypatch.setattr(doc, "setActiveNode", lambda node: pytest.fail("restored a null node"))
    ops = make_ops(app, process_events=lambda: trace.append(("events", app.activeDocument())))
    result = ops[f"undo.{direction}"]({"document_id": "a.png"})

    during = [("clear", doc, QModelIndex(), False, 0x0101), ("trigger", doc, active), ("events", doc)]
    if switch_view:
        assert trace == [("events", doc), *during, ("events", prev),
                         ("clear", prev, QModelIndex(), False, 0x0101)]
        assert window.shown == [target_view, prev_view] and prev.activeNode() is group
    else:
        assert trace == during and window.shown == []
    assert result["performed"] == 1 and doc.activeNode() is active
    assert (stack.done, stack.undone) == (([], ["Crop"]) if direction == "undo" else (["Crop"], []))


@pytest.mark.parametrize("docker_focus", [False, True])
def test_background_window_notifies_tool_manager_with_canvas_not_docker(docker_focus, monkeypatch):
    trace = []
    layer = FakeNode("Only")
    doc = FakeDocument(layers=[layer], active_node=layer)
    window = FakeLayerWindow([FakeView(doc)], trace)
    canvas = SimpleNamespace(inherits=lambda name: name == "KisQPainterCanvas")
    docker = SimpleNamespace(inherits=lambda name: False)
    window.isActiveWindow = lambda: False
    window.focusWidget = lambda: docker if docker_focus else canvas
    window.centralWidget = lambda: SimpleNamespace(focusWidget=lambda: canvas)

    class QtApp:
        focusChanged = SimpleNamespace(emit=lambda old, new: trace.append(("focus", old, new, doc.activeNode())))

        @classmethod
        def instance(cls):
            return cls()

    monkeypatch.setattr(undo, "QApplication", QtApp, raising=False)
    app = FakeApp([doc], windows=[window])
    FakeUndoStack(("Crop",)).install(app)
    action = app.action("edit_undo")
    trigger = action.trigger

    def observed_trigger():
        trace.append(("trigger", doc.activeNode()))
        trigger()

    monkeypatch.setattr(action, "trigger", observed_trigger)
    result = make_ops(app)["undo.undo"]({})
    assert result["performed"] == 1
    assert trace == [("clear", doc, QModelIndex(), False, 0x0101),
                     ("focus", None, canvas, None), ("trigger", layer)]


def test_active_document_needs_no_view_switch():
    ops, _, window, _, _ = setup()
    other_id = ops["status"]({})["documents"][1]["document_id"]
    ops["undo.state"]({"document_id": other_id})
    assert window.shown == []


def test_other_window_guard_fails_and_still_restores():
    doc, other = FakeDocument("a.png"), FakeDocument("b.png")
    front = FakeWindow([FakeView(other)])
    back = FakeWindow([FakeView(doc)])  # app.activeDocument() checks only front
    prev = back.activeView()
    app = FakeApp([doc, other], active=other, windows=[front, back])
    FakeUndoStack(("Crop",)).install(app)
    ops = build_ops(OpContext(app=lambda: app, documents=DocumentRegistry(lambda: app),
                              plugin_version="0.1.0"))
    doc_id = ops["status"]({})["documents"][0]["document_id"]
    with pytest.raises(OpError) as e:
        ops["undo.undo"]({"document_id": doc_id})
    assert e.value.code == protocol.OPERATION_FAILED
    assert "another Krita window" in e.value.message
    assert back.activeView() is prev


def test_document_without_view_fails_clearly():
    doc, other = FakeDocument("a.png"), FakeDocument("b.png")
    app = FakeApp([doc, other], active=other, windows=[FakeWindow([])])
    FakeUndoStack().install(app)
    ops = build_ops(OpContext(app=lambda: app, documents=DocumentRegistry(lambda: app),
                              plugin_version="0.1.0"))
    doc_id = ops["status"]({})["documents"][0]["document_id"]
    with pytest.raises(OpError) as e:
        ops["undo.state"]({"document_id": doc_id})
    assert e.value.code == protocol.OPERATION_FAILED


def test_empty_history_is_unavailable_and_performs_nothing():
    ops, doc_id, _, _, _ = setup(done=())
    state = ops["undo.state"]({"document_id": doc_id})
    assert state["undo"] == {"available": False, "command": "", "text": "Undo "}
    assert ops["undo.undo"]({"document_id": doc_id, "steps": 5})["performed"] == 0
    assert ops["undo.redo"]({"document_id": doc_id, "steps": 5})["performed"] == 0


def test_unexpected_localization_falls_back_to_available():
    doc = FakeDocument()
    app = FakeApp([doc], active=doc, windows=[FakeWindow([FakeView(doc)])])
    FakeUndoStack(("Crop",)).install(app)
    app.krita_i18n = lambda text: "撤销 %1" if text.startswith("Undo") else "重做 %1"
    ops = build_ops(OpContext(app=lambda: app, documents=DocumentRegistry(lambda: app),
                              plugin_version="0.1.0"))
    assert ops["undo.state"]({})["undo"] == {"available": True, "command": "Undo Crop",
                                             "text": "Undo Crop"}


def _german(done):
    doc = FakeDocument()
    app = FakeApp([doc], active=doc, windows=[FakeWindow([FakeView(doc)])])
    FakeUndoStack(done, "%1 Rückgängig", "%1 wiederherstellen").install(app)
    ops = build_ops(OpContext(app=lambda: app, documents=DocumentRegistry(lambda: app),
                              plugin_version="0.1.0"))
    return ops


def test_template_with_placeholder_first_empty_stack():
    ops = _german(())
    state = ops["undo.state"]({})
    assert state["undo"] == {"available": False, "command": "", "text": " Rückgängig"}
    assert state["redo"]["available"] is False
    assert ops["undo.undo"]({"steps": 5})["performed"] == 0


def test_template_with_placeholder_first_extracts_command():
    ops = _german(("Crop",))
    state = ops["undo.state"]({})
    assert state["undo"] == {"available": True, "command": "Crop", "text": "Crop Rückgängig"}
    assert ops["undo.undo"]({"steps": 5})["performed"] == 1


def test_trailing_i18n_marker_is_stripped_from_template():
    doc = FakeDocument()
    app = FakeApp([doc], active=doc, windows=[FakeWindow([FakeView(doc)])])
    FakeUndoStack(("Crop",)).install(app)
    app.krita_i18n = lambda text: "Undo %1 (I18N_ARGUMENT_MISSING)" if text.startswith("Undo") else text
    def stack_text():
        return "Undo Crop"
    app.actions["edit_undo"]._text = stack_text
    ops = build_ops(OpContext(app=lambda: app, documents=DocumentRegistry(lambda: app),
                              plugin_version="0.1.0"))
    assert ops["undo.state"]({})["undo"] == {"available": True, "command": "Crop",
                                             "text": "Undo Crop"}


@pytest.mark.parametrize("expiry", ["before", "wait", "events", "cursor", "wrong-command",
                                    "wrong-index", "wrong-adjacent"])
def test_placement_deadline_distinguishes_confirmed_add_from_unknown_move(monkeypatch, expiry):
    group = FakeNode("Expanded", "grouplayer", uuid="group")
    portrait = FakeNode("Portrait", uuid="portrait")
    doc = FakeDocument("target", layers=[group, portrait], active_node=portrait)
    front = FakeDocument("front")
    app = single_document(doc)
    window = app.windows()[0]
    front_view = window.addView(front)
    app.docs.append(front)
    clock, triggers = [10.0], []
    monkeypatch.setattr(undo, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(protocol, "monotonic", lambda: clock[0])
    action = app.action("move_layer_down")
    trigger = action.trigger

    def fire():
        triggers.append(group.collapsed())
        trigger()
        if expiry == "wrong-command":
            doc.stack.done[-1] = "Unrelated native write"
        if expiry == "wrong-index":
            doc.rootNode()._children.reverse()
        if expiry == "wrong-adjacent":
            children = doc.rootNode()._children
            children[1:] = reversed(children[1:])

    action.trigger = fire
    app.action("edit_undo").trigger = lambda: pytest.fail("must not compensate with undo")

    def events():
        if app.activeDocument() is not doc:
            return
        if (expiry == "before" and doc.stack.done) or (expiry == "events" and triggers):
            clock[0] = 20.0

    waited = doc.waitForDone

    def wait():
        waited()
        if expiry == "wait" and triggers:
            clock[0] = 20.0

    doc.waitForDone = wait
    find = window.findChildren

    def find_children(kind):
        found = find(kind)
        if expiry == "cursor" and triggers and found:
            clock[0] = 20.0
        return found

    window.findChildren = find_children
    ctx = make_context(app, events)
    doc_id, front_id = ctx.documents.id_for(doc), ctx.documents.id_for(front)
    ctx.documents.history.record_write(front_id, "Unrelated", (1,))
    front_history = ctx.documents.history.for_document(front_id)
    front_tokens = list(front_history.undo)
    with pytest.raises(OpError) as error:
        build_ops(ctx)["annotate.render"]({
            "document_id": doc_id, "mode": "shape", "name": "New", "position": "bottom",
            "spec": {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 2, "height": 2}},
        }, deadline_mono=20.0)
    code = protocol.OPERATION_FAILED if expiry.startswith("wrong") else protocol.TIMEOUT
    assert error.value.code == code and doc_id in error.value.message
    history = ctx.documents.history.for_document(doc_id)
    assert window.activeView() is front_view and not group.collapsed()
    assert doc.activeNode().name() == "New"
    assert list(front_history.undo) == front_tokens and not front_history.unknown_undo
    effect = error.value.details
    assert effect["outcome"] == "partial" and effect["confirmed_undo_steps"] == 1
    assert effect["last_action_unknown"] is (expiry != "before")
    assert effect["undo_steps_unknown"] is (expiry != "before")
    if expiry == "before":
        assert "1" in error.value.message and "confirmed" in error.value.message
        assert not triggers and [token.expected_command for token in history.undo] == ["Add Layer"]
        assert not history.unknown_undo
    else:
        assert all(word in error.value.message.lower() for word in ("unknown", "observe"))
        assert triggers == [True] and not history.undo and history.unknown_undo
        assert len(doc.stack.done) == 2


@pytest.mark.parametrize("fits", [False, True])
@pytest.mark.parametrize("preference_changed", [False, True])
@pytest.mark.parametrize("late_observer", [False, True], ids=["early-observer", "late-observer"])
def test_native_move_reserves_capacity_for_all_steps_from_cursor(fits,
                                                                 preference_changed, late_observer):
    anchor = FakeNode("Anchor", uuid="anchor")
    target = FakeNode("Target", uuid="target")
    commands = ["Add Layer", "Lower Nodes"]
    nodes = [anchor, target]
    capacity = 5
    initial_cursor = capacity - len(commands) + (0 if fits else 1)
    stack = FakeUndoStack(["Existing"] * initial_cursor, limit=capacity)
    stack.undone = ["Redo Branch"] * (capacity - initial_cursor)
    doc = FakeDocument(layers=nodes, active_node=target)
    app = single_document(doc, stack)
    if preference_changed:
        app.readSetting = lambda group, key, default: str(capacity + 1)
    ctx = make_context(app)
    if late_observer:
        ctx.undo_capacity = None
    doc_id = ctx.documents.id_for(doc)
    ctx.documents.history.record_write(doc_id, "Existing", (1,))
    history = ctx.documents.history.for_document(doc_id)
    original_tokens, original_redo = list(history.undo), list(stack.undone)
    ops = build_ops(ctx)

    def edit():
        return ops["annotate.render"]({
            "mode": "shape", "name": "New", "position": "bottom",
            "spec": {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 2, "height": 2}},
        })

    if not fits:
        with pytest.raises(OpError, match=r"undo.*(limit|capacity)") as caught:
            edit()
        assert caught.value.code == protocol.OPERATION_FAILED
        assert not doc.calls and stack.done == ["Existing"] * initial_cursor
        assert stack.undone == original_redo and list(history.undo) == original_tokens
        assert doc.rootNode().childNodes() == nodes
    else:
        result = edit()
        assert result["undo_steps"] == len(commands) and result["undo_command"] == commands[-1]
        assert stack.done == ["Existing"] * initial_cursor + commands and len(stack.done) == capacity
        assert not stack.undone
        assert [token.expected_command for token in history.undo] == ["Existing", *commands]
        children = doc.rootNode().childNodes()
        assert children[0].uniqueId().toString().strip("{}") == result["uuid"]
        assert children[1:] == nodes
    assert not history.unknown_undo


def test_background_bottom_layer_removed_while_restoring_view_cannot_report_success():
    anchor = FakeNode("Anchor")
    doc = FakeDocument("target", layers=[anchor], active_node=anchor)
    app = single_document(doc)
    front = FakeDocument("front")
    app.docs.append(front)
    app.windows()[0].addView(front)

    def events():
        if app.activeDocument() is front and doc.stack.done == ["Add Layer", "Lower Nodes"]:
            doc.activeNode().remove()

    ctx = make_context(app, events)
    target = ctx.documents.id_for(doc)
    with pytest.raises(OpError) as caught:
        build_ops(ctx)["annotate.render"]({
            "document_id": target, "mode": "shape", "name": "New", "position": "bottom",
            "spec": {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 2, "height": 2}},
        })
    assert app.activeDocument() is front and doc.rootNode().childNodes() == [anchor]
    assert doc.stack.done == ["Add Layer", "Lower Nodes", "Remove Layer"]
    effect = caught.value.details
    assert effect["phase"] == "recheck_attachments" and effect["outcome"] == "partial"
    assert effect["confirmed_undo_steps"] == 2 and effect["undo_steps_unknown"]
    assert not ctx.documents.history.for_document(target).undo
