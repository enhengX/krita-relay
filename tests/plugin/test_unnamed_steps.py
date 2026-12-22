from types import SimpleNamespace

import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import Dispatcher, RequestQueue
from krita_relay_bridge.ops import build_ops
from krita_relay_bridge.ops.common import write_result
from krita_relay_bridge.ops.undo import native_history
from krita_relay_bridge.ops.unnamed import state_fingerprint

from .fakes import (FakeApp, FakeDocument, FakeNode, FakeSelection, FakeUndoStack,
                    FakeView, FakeWindow, NativeHistory, confirmed, make_context, single_document)


def setup_history():
    doc = FakeDocument()
    stack = FakeUndoStack()
    app = single_document(doc, stack)
    ctx = make_context(app)
    ops = build_ops(ctx)
    doc_id, _ = ctx.documents.resolve(None)
    return doc, stack, ctx, ops, doc_id


def test_two_confirmed_unnamed_steps_survive_reads_and_can_undo_and_redo():
    doc, stack, ctx, ops, doc_id = setup_history()
    for _ in range(2):
        doc.setSelection(FakeSelection(2, 3, 5, 6))
        assert write_result(ctx, doc_id, doc, 1)["undo_command"] == ""
    for _ in range(2):
        assert ops["undo.state"]({})["undo"]["available"] is True
    assert ops["undo.undo"]({"steps": 2})["performed"] == 2
    assert stack.done == []
    assert ops["undo.redo"]({"steps": 2})["performed"] == 2
    assert stack.done == ["", ""]


def test_named_write_after_unnamed_keeps_both_history_steps():
    doc, stack, ctx, ops, doc_id = setup_history()
    doc.setSelection(FakeSelection(2, 3, 5, 6))
    write_result(ctx, doc_id, doc, 1)
    doc.did("Monochrome", "filter")
    write_result(ctx, doc_id, doc, 1)
    assert ops["undo.undo"]({"steps": 2})["performed"] == 2
    assert ops["undo.redo"]({"steps": 2})["performed"] == 2
    assert stack.done == ["", "Monochrome"]


def native_context(count=1):
    docs = [FakeDocument(f"{i}.png") for i in range(count)]
    window = FakeWindow([FakeView(doc) for doc in docs])
    app = FakeApp(docs, active=docs[0], windows=[window])
    native = NativeHistory(app)
    ctx = make_context(app)
    ops = build_ops(ctx)
    ids = [ctx.documents.id_for(doc) for doc in docs]
    return docs, native, ctx, ops, ids


def test_selection_filter_interleave_and_redo_restores_each_state():
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    selection = FakeSelection(-4, 3, 5, 6)
    confirmed(native, ctx, doc, doc_id, "", selection)
    confirmed(native, ctx, doc, doc_id, "Monochrome", selection)
    assert ops["undo.undo"]({"steps": 2})["performed"] == 2
    assert doc.selection() is None
    assert ops["undo.redo"]({"steps": 2})["performed"] == 2
    assert doc.selection() is selection


def test_new_write_discards_redo_without_losing_previous_named_step():
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    confirmed(native, ctx, doc, doc_id, "Crop", None)
    confirmed(native, ctx, doc, doc_id, "", FakeSelection(1, 2, 3, 4))
    assert ops["undo.undo"]({})["performed"] == 1
    confirmed(native, ctx, doc, doc_id, "", FakeSelection(5, 6, 3, 4))
    assert ops["undo.redo"]({})["performed"] == 0
    assert ops["undo.undo"]({"steps": 2})["performed"] == 2


@pytest.mark.parametrize("read_first", [False, True])
def test_external_named_write_with_same_fingerprint_invalidates_unnamed_redo(read_first):
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    confirmed(native, ctx, doc, doc_id, "", FakeSelection(1, 2, 3, 4))
    assert ops["undo.undo"]({})["performed"] == 1
    native.change(doc, "External named", None)
    done, undone = native.histories[doc]
    assert [item[0] for item in done] == ["External named"] and not undone
    if read_first:
        state = ops["undo.state"]({})
        assert state["undo"]["command"] == "External named"
        assert state["redo"]["available"] is False
    assert ops["undo.redo"]({})["performed"] == 0
    assert not ctx.documents.history.for_document(doc_id).redo


def test_equal_state_writes_are_distinct_tokens():
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    cursors = [native_history(ctx.app(), doc)[0]]
    for _ in range(2):
        confirmed(native, ctx, doc, doc_id, "", None)
        cursors.append(native_history(ctx.app(), doc)[0])
    history = ctx.documents.history.for_document(doc_id)
    assert [token.id for token in history.undo] == [1, 2]
    assert history.undo[0].state_fingerprint == history.undo[1].state_fingerprint

    def observe():
        cursors.append(native_history(ctx.app(), doc)[0])

    ctx.process_events = observe
    assert ops["undo.undo"]({"steps": 2})["performed"] == 2
    assert ops["undo.redo"]({"steps": 2})["performed"] == 2
    assert cursors == [0, 1, 2, 1, 0, 1, 2]


def test_retained_tree_digest_has_fixed_size_for_small_and_large_documents():
    for count in (1, 100):
        layers = [FakeNode("Paint", uuid=str(index)) for index in range(count)]
        tree = state_fingerprint(FakeDocument(layers=layers))[2]
        assert isinstance(tree, bytes) and len(tree) == 32


def test_tree_digest_distinguishes_identity_type_blending_order_and_parent():
    def tree(*nodes):
        return state_fingerprint(FakeDocument(layers=nodes))[2]

    group = FakeNode("Group", "grouplayer", uuid="group")
    paint = FakeNode("Paint", uuid="paint")
    original = tree(group, paint)
    assert tree(group, FakeNode("Renamed", uuid="paint")) == original
    assert tree(group, FakeNode("Paint", uuid="other")) != original
    assert tree(group, FakeNode("Paint", "clonelayer", uuid="paint")) != original
    assert tree(paint, group) != original
    assert tree(FakeNode("Group", "grouplayer", uuid="group", children=[paint])) != original
    paint.setBlendingMode("multiply")
    assert tree(group, paint) != original


def test_document_isolation_after_close():
    (first, second), native, ctx, ops, (first_id, second_id) = native_context(2)
    confirmed(native, ctx, first, first_id, "", FakeSelection(1, 2, 3, 4))
    confirmed(native, ctx, second, second_id, "", FakeSelection(7, 8, 9, 10))
    assert ops["undo.undo"]({"document_id": first_id})["performed"] == 1
    assert second.selection().x() == 7
    assert ops["undo.state"]({"document_id": second_id})["undo"]["available"]
    history = ctx.documents.history.for_document(first_id)
    second.close()
    ctx.documents.open_documents()
    assert second_id not in ctx.documents.history._documents
    assert ctx.documents.history.for_document(first_id) is history


def test_external_state_change_does_not_consume_unknown_unnamed_step():
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    confirmed(native, ctx, doc, doc_id, "", FakeSelection(1, 2, 3, 4))
    native.change(doc, "", FakeSelection(11, 12, 3, 4))
    side = ops["undo.state"]({})["undo"]
    assert side["available"] is False and side["command"] is None
    assert "unknown" in side["note"]
    assert not ctx.documents.history.for_document(doc_id).undo
    assert ops["undo.state"]({})["undo"]["command"] is None
    assert ops["undo.undo"]({})["performed"] == 0
    assert doc.selection().x() == 11


def test_external_selection_default_change_with_identical_bounds_invalidates_unnamed_history():
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    confirmed(native, ctx, doc, doc_id, "", FakeSelection(0, 0, 0, 0))
    assert ops["undo.state"]({})["undo"]["available"] is True

    full_plane = FakeSelection(0, 0, 0, 0, default_pixel=255)
    native.change(doc, "", full_plane)

    assert ops["undo.state"]({})["undo"]["available"] is False
    assert ops["undo.undo"]({})["performed"] == 0
    assert doc.selection() is full_plane


def test_untracked_named_top_can_be_undone_before_known_unnamed_step():
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    selection = FakeSelection(1, 2, 3, 4)
    confirmed(native, ctx, doc, doc_id, "", selection)
    native.change(doc, "External named", FakeSelection(9, 8, 3, 4))
    assert ops["undo.undo"]({"steps": 2})["performed"] == 2
    assert doc.selection() is None


def test_untracked_named_between_unnamed_steps_preserves_redo_branch():
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    first = FakeSelection(1, 2, 3, 4)
    second = FakeSelection(5, 6, 3, 4)
    confirmed(native, ctx, doc, doc_id, "", first)
    native.change(doc, "Existing native named", first)
    confirmed(native, ctx, doc, doc_id, "", second)
    assert ops["undo.undo"]({"steps": 3})["performed"] == 3
    assert doc.selection() is None
    assert ops["undo.redo"]({"steps": 3})["performed"] == 3
    assert doc.selection() is second
    done, undone = native.histories[doc]
    assert [item[0] for item in done] == ["", "Existing native named", ""]
    assert not undone


def test_actual_geometry_writes_support_consecutive_undo_and_redo():
    doc, stack, ctx, ops, doc_id = setup_history()
    undo = ctx.app().action("edit_undo")
    redo = ctx.app().action("edit_redo")
    undo_trigger, redo_trigger = undo.trigger, redo.trigger

    def undo_geometry():
        command = stack.done[-1]
        undo_trigger()
        doc._w, doc._h = (30, 15) if command == "Rotate Image" else (40, 20)

    def redo_geometry():
        command = stack.undone[-1]
        redo_trigger()
        doc._w, doc._h = (15, 30) if command == "Rotate Image" else (30, 15)

    undo.trigger, redo.trigger = undo_geometry, redo_geometry
    assert ops["doc.crop"]({"x": 0, "y": 0, "width": 40, "height": 20})["undo_steps"] == 0
    assert not ctx.documents.history.for_document(doc_id).undo
    ops["doc.crop"]({"x": 0, "y": 0, "width": 30, "height": 15})
    ops["doc.rotate"]({"degrees": 90})
    assert ops["undo.undo"]({"steps": 2})["performed"] == 2
    assert (doc.width(), doc.height()) == (40, 20)
    assert ops["undo.redo"]({"steps": 2})["performed"] == 2
    assert (doc.width(), doc.height()) == (15, 30)


def test_missing_fingerprint_reports_unknown_and_does_not_record_token():
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    native.change(doc, "", FakeSelection(1, 2, 3, 4))
    root = doc._root
    doc._root = None
    write_result(ctx, doc_id, doc, 1)
    doc._root = root
    history = ctx.documents.history.for_document(doc_id)
    assert not history.undo
    assert ops["undo.state"]({})["undo"]["command"] is None
    assert ops["undo.undo"]({})["performed"] == 0



@pytest.mark.parametrize("direction", ["undo", "redo"])
@pytest.mark.parametrize("steps", [1, 2])
def test_view_switch_stops_before_reading_other_menu(steps, direction):
    (a, b), native, ctx, ops, (aid, bid) = native_context(2)
    confirmed(native, ctx, a, aid, "A-only", FakeSelection(1, 1, 2, 2))
    confirmed(native, ctx, b, bid, "B-only", FakeSelection(5, 5, 2, 2))
    if direction == "redo":
        for doc_id in (aid, bid):
            assert ops["undo.undo"]({"document_id": doc_id})["performed"] == 1
    window = ctx.app().windows()[0]
    other = ctx.documents.history.for_document(bid)
    before = (list(native.histories[b][0]), list(native.histories[b][1]), b.selection(),
              list(other.undo), list(other.redo), other.redo_undo_command)
    ctx.process_events = lambda: window.showView(window.views()[1])
    with pytest.raises(protocol.OpError) as error:
        ops[f"undo.{direction}"]({"document_id": aid, "steps": steps})
    assert error.value.code == protocol.OPERATION_FAILED
    assert aid in error.value.message and "0 confirmed" in error.value.message
    assert (*native.histories[b], b.selection(), list(other.undo), list(other.redo),
            other.redo_undo_command) == before
    assert ctx.documents.history.for_document(aid).unknown_undo


@pytest.mark.parametrize("first", ["", "Add Layer"])
def test_evicted_step_is_not_counted(first):
    doc, stack, ctx, ops, doc_id = setup_history()
    stack.limit = 5
    for command in [first, "", "", "", "", ""]:
        doc.did(command, "change")
        write_result(ctx, doc_id, doc, 1)
    assert len(ctx.documents.history.for_document(doc_id).undo) == 5
    assert ops["undo.undo"]({"steps": 5})["performed"] == 5
    assert not ops["undo.state"]({})["undo"]["available"]
    ctx.app().action("edit_undo").trigger = lambda: pytest.fail("empty stack")
    assert ops["undo.undo"]({})["performed"] == 0
    assert ops["undo.redo"]({"steps": 5})["performed"] == 5


def test_missing_native_view_stops_at_ambiguous_unnamed_entry():
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    del ctx.app().windows()[0].histories
    assert native_history(ctx.app(), doc) is None
    confirmed(native, ctx, doc, doc_id, "", None)
    confirmed(native, ctx, doc, doc_id, "Named", None)
    result = ops["undo.undo"]({"steps": 2})
    assert result["performed"] == 1
    assert result["undo"]["command"] is None
    assert "unknown" in result["undo"]["note"]
    assert ops["undo.undo"]({})["performed"] == 0
    assert len(native.histories[doc][0]) == 1
    assert ops["undo.redo"]({})["performed"] == 1


def test_action_with_stationary_cursor_cannot_count_as_performed():
    doc, stack, ctx, ops, doc_id = setup_history()
    doc.did("", "change")
    write_result(ctx, doc_id, doc, 1)
    ctx.app().action("edit_undo").trigger = lambda: None
    with pytest.raises(protocol.OpError) as error:
        ops["undo.undo"]({})
    assert error.value.code == protocol.OPERATION_FAILED
    assert "0 confirmed" in error.value.message
    assert ctx.documents.history.for_document(doc_id).unknown_undo


@pytest.mark.parametrize("direction", ["undo", "redo"])
@pytest.mark.parametrize("steps,allowed", [(1, 0), (1, 1), (2, 1)])
def test_queue_deadline_limits_native_actions(monkeypatch, direction, steps, allowed):
    doc, stack, ctx, ops, doc_id = setup_history()
    stack.done = ["Crop", "Filter"]
    if direction == "redo":
        stack.done, stack.undone = [], stack.done
    now = [1.0]

    def clock():
        return now[0]
    monkeypatch.setattr(protocol, "time", SimpleNamespace(monotonic=clock))

    def expire():
        now[0] = 3.0

    if allowed:
        ctx.process_events = expire
    else:
        doc.waitForDone = expire
    replies = []
    queue = RequestQueue(Dispatcher(ops), clock=clock)
    request = protocol.request("op", f"undo.{direction}", {"steps": steps}, 2.0)
    queue.submit(protocol.encode(request), lambda raw: replies.append(protocol.decode(raw)))
    error = replies[0]["error"]
    assert error["code"] == protocol.TIMEOUT
    assert doc_id in error["message"] and f"{allowed} confirmed" in error["message"]
    assert len(stack.undone if direction == "undo" else stack.done) == allowed



def test_missing_native_view_requires_evidence_of_a_named_action():
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    del ctx.app().windows()[0].histories
    confirmed(native, ctx, doc, doc_id, "Named", None)
    ctx.app().action("edit_undo").trigger = lambda: None
    with pytest.raises(protocol.OpError, match="0 confirmed"):
        ops["undo.undo"]({})
    assert ctx.documents.history.for_document(doc_id).unknown_undo



def test_external_unnamed_entry_with_same_fingerprint_is_not_owned():
    (doc,), native, ctx, ops, (doc_id,) = native_context()
    confirmed(native, ctx, doc, doc_id, "", FakeSelection(1, 2, 3, 3))
    external = FakeSelection(1, 2, 3, 3)
    external.setPixelData(bytes([255] * 4 + [0] + [255] * 4), 1, 2, 3, 3)
    native.change(doc, "", external)
    result = ops["undo.undo"]({})
    assert result["performed"] == 0 and "unknown" in result["undo"]["note"]
    assert doc.selection() is external and len(native.histories[doc][0]) == 2
