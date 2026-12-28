"""Resolve exact layer IDs with libkis while retaining the original name and root rules."""
from types import SimpleNamespace

from PyQt5.QtCore import QUuid
import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.ops.common import find_node
from krita_relay_bridge.ops.pixels import _readable_layer
from krita_relay_bridge.ops.source_guard import resolve_guard

from .fakes import FakeDocument, FakeNode


UID = "b231e86a-b1f1-4b01-b8bc-0e7aecd089ab"


@pytest.mark.parametrize("layer", [UID, "{" + UID + "}"])
def test_lookup_uses_native_uuid_and_rechecks_every_time(layer):
    original = FakeNode("Source", uuid=UID)
    group = FakeNode("Group", "grouplayer", children=[original])
    doc = FakeDocument(layers=[group, FakeNode(UID)])
    seen = []

    def lookup(uid):
        assert isinstance(uid, QUuid)
        seen.append(uid)
        return original

    doc.nodeByUniqueID = lookup
    doc.rootNode().childNodes = lambda: pytest.fail("Native UUID lookup must not wrap siblings")
    assert find_node(doc, layer) is original
    assert find_node(doc, layer) is original
    assert seen == [QUuid(UID), QUuid(UID)]


def test_native_lookup_resolves_new_state_after_document_changes():
    original = FakeNode("Source", uuid=UID)
    doc = FakeDocument(layers=[original])
    doc.nodeByUniqueID = lambda uid: next(iter(doc.rootNode().childNodes()), None)
    assert find_node(doc, UID) is original
    doc.rootNode()._children.clear()
    with pytest.raises(OpError) as error:
        find_node(doc, UID)
    assert error.value.code == protocol.NODE_NOT_FOUND


@pytest.mark.parametrize("mode", ["unsupported", "empty", "wrong", "broken", "type", "runtime", "value"])
def test_absent_or_unusable_native_lookup_falls_back_to_exact_id_before_name(mode):
    source, decoy = FakeNode("Source", uuid=UID), FakeNode(UID)
    doc = FakeDocument(layers=[source, decoy])

    def lookup(uid):
        if mode in ("type", "runtime", "value"):
            raise {"type": TypeError, "runtime": RuntimeError, "value": ValueError}[mode]()
        return {"wrong": decoy, "empty": None, "broken": object()}[mode]

    if mode != "unsupported":
        doc.nodeByUniqueID = lookup
    assert find_node(doc, UID) is source


@pytest.mark.parametrize("name", ["Background", UID.upper(), "x" * 36, "00000000-0000-0000-0000-000000000000"])
def test_names_are_not_coerced_into_uuid_lookups(name):
    source, named = FakeNode("Source", uuid=UID), FakeNode(name)
    doc = FakeDocument(layers=[source, named], active_node=source)
    doc.nodeByUniqueID = lambda uid: pytest.fail("Expected a legacy name or active layer lookup")
    assert find_node(doc, None) is source
    assert find_node(doc, name) is named


def test_missing_uuid_keeps_legacy_name_rules_but_a_guard_rejects_the_decoy():
    named = FakeNode(UID)
    doc = FakeDocument(layers=[named])
    doc.nodeByUniqueID = lambda uid: None
    assert find_node(doc, UID) is named
    ctx = SimpleNamespace(documents=SimpleNamespace(resolve=lambda key: (key, doc)))
    with pytest.raises(OpError) as error:
        resolve_guard(ctx, {"document_id": "original", "layer_uuid": UID}, pixels=False)
    assert error.value.code == protocol.STALE_SOURCE
    doc.rootNode()._children.append(FakeNode(UID))
    with pytest.raises(OpError) as error:
        find_node(doc, UID)
    assert error.value.code == protocol.INVALID_PARAMS


def test_root_uuid_keeps_lookup_precedence_and_remains_unreadable_as_a_layer():
    doc = FakeDocument(layers=[FakeNode(UID)])
    doc.rootNode()._uuid = UID
    doc.nodeByUniqueID = lambda uid: pytest.fail("Root is handled before the native shortcut")
    assert find_node(doc, UID) is doc.rootNode()
    with pytest.raises(OpError) as error:
        _readable_layer(doc, UID)
    assert error.value.code == protocol.UNSUPPORTED_OPERATION
