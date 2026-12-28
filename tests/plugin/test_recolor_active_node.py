"""Krita activates the newly attached source mask after its Add Layer signal."""
import pytest

from krita_relay_bridge.ops.common import node_uuid

from . import test_recolor_final_state
from .fakes import FakeDocument, FakeNode, FakeUndoStack, FakeView, FakeWindow, new_uuid

batch = test_recolor_final_state.batch


def _activate_masks(batch, *, on_activation=None, after_restore=None):
    activated = []

    def events():
        for node in batch.doc.rootNode().childNodes():
            for mask in node.childNodes():
                if mask not in activated:
                    activated.append(mask)
                    batch.doc._active_node = mask
                    if on_activation:
                        on_activation()
                    return
        if activated and after_restore and batch.doc.activeNode() not in activated:
            after_restore()

    batch.ctx.process_events = events
    return activated


def _other_layer(batch):
    other = FakeNode("Other", uuid=new_uuid(), bounds=(4, 4, 1, 1), pixels=bytes([1, 2, 3, 255]))
    other.layerStyleToAsl = lambda: ""
    batch.doc.rootNode().addChildNode(other, None)
    batch.doc.stack.done.clear()
    return other


def test_active_result_is_the_default_input_for_the_next_recolor(batch):
    activated = _activate_masks(batch)
    batch.steps[1:] = [dict(domain="adjust", command="+replace-color",
                            params=dict(source_color="#00ff00", target_color="#0000ff"))]
    reply = batch.run()
    assert reply["ok"] and len(activated) == 2
    first, last = reply["result"]["results"]
    assert first["uuid"] == last["source_layer"]
    assert node_uuid(batch.doc.activeNode()) == last["uuid"]
    assert batch.doc.activeNode().pixels == bytes([255, 0, 0, 128])
    assert [first["source_mask"], last["source_mask"]] == [node_uuid(mask) for mask in activated]
    assert len(batch.doc.stack.done) == reply["result"]["undo_steps"] == 4


def test_normal_restore_allows_export_and_claims_two_steps(batch):
    activated = _activate_masks(batch)
    reply = batch.run()
    assert reply["ok"] and len(activated) == 1
    assert batch.dest.read_bytes() == batch.written[-1]
    assert batch.doc.stack.done == ["Add Layer", "Add Layer"]
    assert reply["result"]["undo_steps"] == 2
    assert reply["result"]["results"][0]["undo_command"] == "Add Layer"


@pytest.mark.parametrize("when", ["mask_selected", "result_restored", "multiple"])
def test_mask_activation_preserves_deliberate_layer_selection(batch, when):
    doc = batch.doc

    def user_selects_source():
        doc.setActiveNode(batch.source)

    if when == "multiple":
        view = batch.ctx.app().windows()[0].activeView()
        view.selectedNodes = lambda: [doc.activeNode(), batch.source]
    activated = _activate_masks(batch,
                                on_activation=user_selects_source if when == "mask_selected" else None,
                                after_restore=user_selects_source if when == "result_restored" else None)
    reply = batch.run()
    assert reply["ok"] and len(activated) == 1 and len(doc.stack.done) == 2
    assert doc.activeNode() == (activated[0] if when == "multiple" else batch.source)


def test_queued_edits_while_restoring_result_are_rechecked_before_export(batch):
    def paint():
        batch.source.pixels = bytes([255, 0, 0, 128])
        batch.doc.stack.push("User stroke")

    activated = _activate_masks(batch, after_restore=paint)
    reply = batch.run()
    assert len(activated) == 1 and not reply["ok"]
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    assert batch.doc.stack.done == ["Add Layer", "Add Layer", "User stroke"]
    failure = reply["error"]["details"]["failed_effect"]
    assert failure["phase"] == "recheck_attachments" and failure["undo_steps_unknown"]
    assert failure["created_uuids"] == [node_uuid(batch.doc.activeNode()), node_uuid(activated[0])]


def test_ignored_result_activation_does_not_silently_report_success(batch):
    def refuse():
        batch.doc.setActiveNode = lambda node: None

    activated = _activate_masks(batch, on_activation=refuse)
    reply = batch.run()
    assert len(activated) == 1 and not reply["ok"]
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    failure = reply["error"]["details"]["failed_effect"]
    assert failure["outcome"] == "applied" and len(failure["created_uuids"]) == 2
    assert len(batch.doc.stack.done) == 2


@pytest.mark.parametrize("history", ["normal", "no_cursor", "at_capacity"])
def test_other_layer_stroke_during_activation_invalidates_history_and_stops_export(batch, history):
    other = FakeNode("Other", uuid=new_uuid(), bounds=(2, 2, 1, 1), pixels=bytes([255, 0, 0, 255]))
    other.layerStyleToAsl = lambda: ""
    batch.doc.rootNode().addChildNode(other, None)
    if history == "no_cursor":
        batch.ctx.app().windows()[0].qwindow = lambda: None
    elif history == "at_capacity":
        batch.doc.stack.limit = 3

    def paint():
        other.pixels = bytes([0, 255, 0, 255])
        batch.doc.stack.push("User stroke")

    activated = _activate_masks(batch, after_restore=paint)
    reply = batch.run()
    assert len(activated) == 1 and not reply["ok"]
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    assert batch.doc.stack.done[-1] == "User stroke"
    failure = reply["error"]["details"]["failed_effect"]
    assert failure["phase"] == "recheck_attachments" and failure["outcome"] == "applied"
    assert failure["created_uuids"] == [node_uuid(batch.doc.activeNode()), node_uuid(activated[0])]
    assert failure["undo_steps_unknown"]
    assert batch.ctx.documents.history.for_document(failure["document_id"]).unknown_undo


@pytest.mark.parametrize("switch", ["document", "window"])
def test_switching_target_during_restore_reports_unknown_history_and_stops_export(batch, switch):
    other = _other_layer(batch)
    app = batch.ctx.app()
    front = FakeDocument("front", stack=FakeUndoStack())
    app.docs.append(front)
    if switch == "document":
        def change():
            other.pixels = bytes([3, 2, 1, 255])
            batch.doc.stack.push("User stroke")
            app.windows()[0].addView(front)
    else:
        second = FakeWindow([FakeView(front)])
        app._windows.append(second)

        def change():
            other.pixels = bytes([3, 2, 1, 255])
            batch.doc.stack.push("User stroke")
            app.activeWindow = lambda: second
            app.activeDocument = lambda: front

    activated = _activate_masks(batch, after_restore=change)
    reply = batch.run()
    assert len(activated) == 1 and not reply["ok"]
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    assert app.activeDocument() is front
    assert batch.doc.stack.done == ["Add Layer", "Add Layer", "User stroke"]
    details = reply["error"]["details"]
    assert details["failed_step"] == 1
    failure = details["failed_effect"]
    assert failure["outcome"] == "applied" and failure["phase"] == "recheck_attachments"
    assert failure["created_uuids"] == [node_uuid(batch.doc.activeNode()), node_uuid(activated[0])]
    assert failure["confirmed_undo_steps"] == 2
    assert not failure["last_action_unknown"] and failure["undo_steps_unknown"]
    assert batch.ctx.documents.history.for_document(failure["document_id"]).unknown_undo


@pytest.mark.parametrize("alpha", [128, 255])
@pytest.mark.parametrize("mode", ["normal", "no_cursor"])
def test_stroke_during_initial_result_activation_stops_before_mask_and_export(batch, alpha, mode):
    other = _other_layer(batch)
    batch.source.pixels = bytes([0, 0, 255, alpha])
    if mode == "no_cursor":
        batch.ctx.app().windows()[0].qwindow = lambda: None
    original = batch.doc.setActiveNode

    def activate(node):
        original(node)
        if node.name() == "Replace color" and not other.pixels.startswith(b"\x03"):
            other.pixels = bytes([3, 2, 1, 255])
            batch.doc.stack.push("User stroke")

    batch.doc.setActiveNode = activate
    reply = batch.run()
    assert not reply["ok"]
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    assert batch.doc.stack.done == ["Add Layer", "User stroke"]
    assert not batch.source.childNodes()
    failure = reply["error"]["details"]["failed_effect"]
    assert failure["outcome"] == ("partial" if alpha < 255 else "applied")
    assert failure["confirmed_undo_steps"] == (1 if mode == "normal" else 0)
    assert not failure["last_action_unknown"] and failure["undo_steps_unknown"]
    assert failure["created_uuids"] == [node_uuid(batch.doc.activeNode())]


def test_activation_stroke_before_refused_source_mask_stops_early(batch):
    other = _other_layer(batch)
    orig = batch.doc.setActiveNode
    refused = []

    def effective(node):
        orig(node)
        if node.name() == "Replace color":
            batch.doc.stack.push("User stroke")
            other.pixels = bytes([3, 2, 1, 255])

            def refuse(*args):
                refused.append(True)
                return False

            batch.source.addChildNode = refuse

    batch.doc.setActiveNode = effective
    reply = batch.run()
    assert not reply["ok"] and not refused
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    assert batch.doc.stack.done == ["Add Layer", "User stroke"]
    failure = reply["error"]["details"]["failed_effect"]
    assert failure["outcome"] == "partial" and failure["confirmed_undo_steps"] == 1
    assert not failure["last_action_unknown"] and failure["undo_steps_unknown"]


@pytest.mark.parametrize("alpha", [128, 255])
def test_foreign_history_during_add_event_pump_is_not_claimed_and_stops_export(batch, alpha):
    other = _other_layer(batch)
    batch.source.pixels = bytes([0, 0, 255, alpha])

    def events():
        if len(batch.doc.stack.done) == (2 if alpha < 255 else 1) and batch.doc.stack.done[-1] == "Add Layer":
            other.pixels = bytes([3, 2, 1, 255])
            batch.doc.stack.push("User stroke")

    batch.ctx.process_events = events
    reply = batch.run()
    assert not reply["ok"]
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    failure = reply["error"]["details"]["failed_effect"]
    assert failure["outcome"] == "applied" and failure["phase"] == "recheck_attachments"
    assert failure["confirmed_undo_steps"] == (1 if alpha < 255 else 0)
    assert not failure["last_action_unknown"] and failure["undo_steps_unknown"]
    assert not reply["error"]["details"]["results"]


def test_no_cursor_without_foreign_edit_still_succeeds(batch):
    batch.ctx.app().windows()[0].qwindow = lambda: None
    reply = batch.run()
    assert reply["ok"] and batch.dest.read_bytes() == batch.written[-1]
    assert batch.doc.stack.done == ["Add Layer", "Add Layer"]


def test_capacity_eviction_without_foreign_edit_still_succeeds_with_unknown_undo(batch):
    batch.doc.stack.limit = 3
    batch.doc.stack.done = ["Earlier 1", "Earlier 2"]
    reply = batch.run()
    assert reply["ok"] and batch.dest.read_bytes() == batch.written[-1]
    assert batch.doc.stack.done == ["Earlier 2", "Add Layer", "Add Layer"]
