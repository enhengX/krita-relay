import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError

from .fakes import FakeDocument, FakeNode, FakeSelection, make_ops, single_document


def test_successful_edit_with_broken_undo_metadata_stays_successful():
    node = FakeNode("photo")
    doc = FakeDocument(layers=[node], active_node=node)
    app = single_document(doc)
    app.action = lambda name: (_ for _ in ()).throw(RuntimeError("metadata unavailable"))
    result = make_ops(app)["filter.create_mask"]({"name": "Monochrome"})
    assert len(doc.calls) == 1
    assert result["undo_steps"] == 1
    assert result["undo_command"] is None
    assert "metadata unavailable" in result["undo_note"]


LAYER_UUID = "00000000-0000-0000-0000-0000000000aa"


def setup(selection=None, locked=False, node_type="paintlayer"):
    layer = FakeNode("Photo", node_type, uuid=LAYER_UUID, locked=locked)
    doc = FakeDocument(width=64, height=16, layers=[layer], active_node=layer,
                       selection=selection)
    return make_ops(single_document(doc)), doc, layer


def test_locked_layer_fails_clearly():
    ops, _, _ = setup(locked=True)
    with pytest.raises(OpError) as e:
        ops["filter.create_mask"]({"name": "Monochrome"})
    assert e.value.code == protocol.OPERATION_FAILED


def test_group_layer_is_unsupported():
    ops, _, _ = setup(node_type="grouplayer")
    with pytest.raises(OpError) as e:
        ops["filter.create_mask"]({"name": "Monochrome"})
    assert e.value.code == protocol.UNSUPPORTED_OPERATION


def test_mask_without_selection_covers_the_layer():
    ops, doc, layer = setup()
    result = ops["filter.create_mask"]({"name": "Monochrome"})
    mask = layer.childNodes()[-1]
    assert (mask.type(), mask.name(), mask.source) == ("filtermask", "Monochrome", layer)
    assert mask.filter().name() == "hsvadjustment"
    assert mask.filter().configuration().props["s"] == -100
    assert doc.calls == [("addChildNode", "Monochrome")]
    assert result["uuid"] == mask.uniqueId().toString().strip("{}")
    assert result["undo_command"] == "Add Layer"


def test_mask_duplicates_selection_by_default_and_can_ignore_it():
    sel = FakeSelection(0, 0, 8, 8)
    ops, _, layer = setup(selection=sel)
    ops["filter.create_mask"]({"name": "m"})
    source = layer.childNodes()[-1].source
    assert source is not sel
    assert (source.x(), source.y(), source.width(), source.height()) == (0, 0, 8, 8)
    ops["filter.create_mask"]({"name": "m2", "use_selection": False})
    assert layer.childNodes()[-1].source is layer


def test_mask_selection_overload_missing_on_old_krita():
    ops, doc, _ = setup(selection=FakeSelection(0, 0, 8, 8))
    doc.mask_selection_overload = False
    with pytest.raises(OpError) as e:
        ops["filter.create_mask"]({"name": "m"})
    assert e.value.code == protocol.UNSUPPORTED_OPERATION


def test_mask_needs_a_name():
    ops, _, _ = setup()
    with pytest.raises(OpError) as e:
        ops["filter.create_mask"]({})
    assert e.value.code == protocol.INVALID_PARAMS


@pytest.mark.parametrize("extra", [{"config": {"s": 25}}, {"filter": "other"}, {"use_selection": 1}])
def test_rejects_invalid_parameters_before_adding_a_mask(extra):
    ops, doc, layer = setup()
    with pytest.raises(OpError) as error:
        ops["filter.create_mask"]({"name": "Monochrome", **extra})
    assert error.value.code == protocol.INVALID_PARAMS
    assert not layer.childNodes() and not doc.calls


def test_missing_native_filter_keeps_document_unchanged():
    layer = FakeNode("Source")
    doc = FakeDocument(layers=[layer], active_node=layer)
    app = single_document(doc)
    app.filter_ids.clear()
    with pytest.raises(OpError) as error:
        make_ops(app)["filter.create_mask"]({"name": "Monochrome"})
    assert error.value.code == protocol.UNSUPPORTED_OPERATION
    assert not layer.childNodes() and not doc.calls


@pytest.mark.parametrize('global_selection,local', [(True, False), (False, True), (True, True)])
def test_explicit_nonactive_target_selection_policy(global_selection, local):
    mask = FakeNode('local', 'selectionmask')
    target = FakeNode('target', uuid='target', children=[mask] if local else [])
    decoy = FakeNode('decoy', uuid='decoy')
    selection = FakeSelection(1, 2, 3, 4) if global_selection else None
    doc = FakeDocument(layers=[target, decoy], active_node=decoy, selection=selection)
    ops = make_ops(single_document(doc))
    if local:
        with pytest.raises(OpError) as error:
            ops['filter.create_mask']({'layer': 'target', 'name': 'm'})
        assert error.value.code == protocol.UNSUPPORTED_OPERATION
        assert doc.calls == []
    else:
        result = ops["filter.create_mask"]({"layer": "target", "name": "Monochrome"})
        assert result["layer"] == "target" and result["undo_steps"] == 1
        assert target.childNodes()[-1].source._v == selection._v
    result = ops['filter.create_mask']({'layer': 'target', 'name': 'full', 'use_selection': False})
    assert target.childNodes()[-1].source is target
    assert doc.selection() is selection
    assert result["layer"] == "target"


@pytest.mark.parametrize("fault", ["missing", "type", "parent", "position", "uuid", "duplicate", "replacement"])
def test_filter_attachment_requires_tree_evidence(fault):
    ops, doc, layer = setup()
    add = layer.addChildNode

    def broken(mask, anchor):
        if fault == "missing":
            return True
        if fault == "replacement":
            return add(FakeNode("other", "filtermask", uuid=mask._uuid), anchor)
        add(mask, anchor)
        if fault == "type":
            mask._type = "transparencymask"
        if fault == "parent":
            mask._parent = doc.rootNode()
        if fault == "position":
            layer._children.insert(0, FakeNode("other", uuid="other"))
        if fault == "uuid":
            mask._uuid = "changed"
        if fault == "duplicate":
            doc.rootNode()._children.append(FakeNode("duplicate", uuid=mask._uuid))
        return True

    layer.addChildNode = broken
    with pytest.raises(OpError) as error:
        ops["filter.create_mask"]({"name": "mono"})
    d = error.value.details
    assert d["outcome"] == "unknown" and d["last_action_unknown"]
    assert not d["created_uuids"] and d["confirmed_undo_steps"] == 0


def test_filter_rejected_without_modifying_tree_or_history():
    ops, doc, layer = setup()
    layer.addChildNode = lambda *args: False
    with pytest.raises(OpError) as error:
        ops["filter.create_mask"]({"name": "mono"})
    d = error.value.details
    assert d["outcome"] == "not_applied" and d["phase"] == "attach_filter_mask"
    assert not d["last_action_unknown"] and not d["undo_steps_unknown"]
    assert not layer.childNodes() and not doc.stack.done
