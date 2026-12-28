"""Krita activates the newly attached source mask after its Add Layer signal."""
import pytest

from krita_relay_bridge.ops.common import node_uuid

from . import test_recolor_final_state
from .fakes import FakeNode, new_uuid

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
