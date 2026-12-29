import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.qt_compat import QT_API
from krita_relay_bridge.version import PLUGIN_VERSION

from .fakes import FakeApp, FakeDocument, FakeNode, FakeSelection, make_ops


def test_hello_reports_versions():
    ops = make_ops(FakeApp())
    assert ops["hello"]({"protocol_version": protocol.PROTOCOL_VERSION}) == {
        "protocol_version": protocol.PROTOCOL_VERSION, "plugin_version": PLUGIN_VERSION,
        "krita_version": "5.3.2", "qt_api": QT_API,
        "features": ["source_guard_v1", "local_recolor_v2", "recolor_export_v1", "recolor_geometry_v1",
                     "inline_sample_v1", "fast_png_v1", "modal_guard_v1", "host_capabilities_v1", "save_copy_v1"]}


@pytest.mark.parametrize("version", [3, 999])
def test_hello_rejects_other_protocol_version(version):
    with pytest.raises(OpError) as e:
        make_ops(FakeApp())["hello"]({"protocol_version": version})
    assert e.value.code == protocol.PROTOCOL_MISMATCH


def test_doc_list_marks_active_and_ids_are_stable():
    a, b = FakeDocument("a.png"), FakeDocument("b.png")
    ops = make_ops(FakeApp([a, b], active=b))
    first = ops["status"]({})["documents"]
    assert [(d["name"], d["active"]) for d in first] == [
        ("a.png", False), ("b.png", True)]
    assert first[0]["document_id"] != first[1]["document_id"]
    assert ops["status"]({})["documents"] == first


def test_status_combines_hello_and_documents():
    result = make_ops(FakeApp([FakeDocument()], active=None))["status"]({})
    assert result["krita_version"] == "5.3.2"
    assert len(result["documents"]) == 1


def test_doc_info_describes_active_document_and_layer_tree():
    child = FakeNode("blur", "filtermask", uuid="22222222-0000-0000-0000-000000000000")
    layer = FakeNode("photo", uuid="11111111-0000-0000-0000-000000000000",
                     children=[child], bounds=(-5, 0, 50, 20))
    doc = FakeDocument("p.kra", layers=[layer], selection=FakeSelection(1, 2, 3, 4),
                       active_node=layer)
    ops = make_ops(FakeApp([doc], active=doc))
    info = ops["doc.info"]({})
    assert info["document_id"] == ops["status"]({})["documents"][0]["document_id"]
    assert info["active"] is True
    assert info["active_layer"] == "11111111-0000-0000-0000-000000000000"
    assert info["selection"] == {"x": 1, "y": 2, "width": 3, "height": 4}
    top = info["layers"][0]
    assert top["bounds"] == {"x": -5, "y": 0, "width": 50, "height": 20}
    assert top["children"][0]["type"] == "filtermask"
    assert top["children"][0]["uuid"] == "22222222-0000-0000-0000-000000000000"


def test_doc_info_without_selection_or_active_layer():
    doc = FakeDocument()
    info = make_ops(FakeApp([doc], active=doc))["doc.info"]({})
    assert info["selection"] is None
    assert info["active_layer"] is None


def test_no_active_document():
    with pytest.raises(OpError) as e:
        make_ops(FakeApp([], active=None))["doc.info"]({})
    assert e.value.code == protocol.NO_DOCUMENT


def test_closed_document_reports_document_closed():
    doc = FakeDocument()
    app = FakeApp([doc], active=doc)
    ops = make_ops(app)
    doc_id = ops["doc.info"]({})["document_id"]
    app.docs.remove(doc)  # user closed the document between calls
    app.active = None
    with pytest.raises(OpError) as e:
        ops["doc.info"]({"document_id": doc_id})
    assert e.value.code == protocol.DOCUMENT_CLOSED


def test_empty_document_name_falls_back_to_file_basename():
    doc = FakeDocument("p.png")
    doc.name = lambda: ""
    assert make_ops(FakeApp([doc]))["status"]({})["documents"][0]["name"] == "p.png"


def test_doc_info_never_waits_for_done():
    doc = FakeDocument()
    make_ops(FakeApp([doc], active=doc))["doc.info"]({})
    assert doc.wait_calls == 0


def test_global_null_preserves_local_selectionmask_on_explicit_nonactive_target():
    active = FakeNode("active", uuid="active-layer")
    mask = FakeNode("local selection", "selectionmask", uuid="local-mask")
    mask.setVisible(False)
    target = FakeNode("target", uuid="target-layer", children=[mask])
    doc = FakeDocument(layers=[active, target], active_node=active, selection=None)
    info = make_ops(FakeApp([doc], active=doc))["doc.info"]({})
    assert info["selection"] is None
    assert info["active_layer"] == "active-layer"
    assert info["layers"][0]["children"] == []
    local_target = info["layers"][1]
    assert local_target["uuid"] == "target-layer"
    assert local_target["name"] == "target"
    assert local_target["type"] == "paintlayer"
    assert local_target["visible"] is True
    assert local_target["children"][0]["type"] == "selectionmask"
    assert local_target["children"][0]["visible"] is False


def test_status_capabilities_three_state_and_zero_side_effects():
    from krita_relay_bridge.documents import DocumentRegistry
    from krita_relay_bridge.ops import OpContext, build_ops
    from .fakes import FakeAction, FakeUndoStack, FakeView, FakeWindow

    layer = FakeNode("photo", uuid="11111111-0000-0000-0000-000000000000")
    sel = FakeSelection(1, 2, 3, 4)
    stack = FakeUndoStack()
    doc = FakeDocument("p.kra", layers=[layer], selection=sel, active_node=layer, stack=stack)
    doc.batchmode = lambda: False
    doc.setBatchmode = lambda flag: None
    doc.exportImage = lambda path, info: True
    doc.createFillLayer = lambda *args: None
    doc.nodeByUniqueID = lambda uid: None
    app = FakeApp([doc], active=doc, windows=[FakeWindow([FakeView(doc)])])
    stack.install(app)
    for name in ("mirrorAllNodesX", "mirrorAllNodesY", "move_layer_down"):
        app.actions[name] = FakeAction(lambda: True, lambda: name, lambda: None)

    ops = build_ops(OpContext(app=lambda: app, documents=DocumentRegistry(lambda: app), plugin_version=PLUGIN_VERSION))
    status = ops["status"]({"include_capabilities": True})
    caps = status["host_capabilities"]
    assert status["modal_open"] is False
    assert caps["missing"] == [] and caps["unchecked"] == []
    assert set(caps["available"]) == {
        "undo_actions", "mirror_actions", "move_layer_down_action",
        "history_dock", "document_export", "document_geometry",
        "document_masks", "node_pixels", "node_uuid_lookup",
    }
    assert doc.wait_calls == 0 and doc.calls == [] and app.created_documents == []
    assert stack.done == [] and doc.selection() is sel


def test_status_capabilities_unchecked_missing_modal_and_invalid_flag():
    from krita_relay_bridge.documents import DocumentRegistry
    from krita_relay_bridge.ops import OpContext, build_ops
    from .fakes import FakeAction

    # No open document -> app actions checked, all 6 doc/window checks unchecked.
    empty_app = FakeApp([], active=None)
    empty_app.actions["edit_undo"] = FakeAction(lambda: True, lambda: "Undo", lambda: None)
    empty_app.actions["edit_redo"] = FakeAction(lambda: True, lambda: "Redo", lambda: None)
    ops_empty = build_ops(OpContext(app=lambda: empty_app, documents=DocumentRegistry(lambda: empty_app),
                                    plugin_version=PLUGIN_VERSION))
    caps_empty = ops_empty["status"]({"include_capabilities": True})["host_capabilities"]
    assert "undo_actions" in caps_empty["available"]
    assert "mirror_actions" in caps_empty["missing"]
    assert len(caps_empty["unchecked"]) == 6
    assert all(item["reason"] == "no_open_document" for item in caps_empty["unchecked"])

    # Active modal -> doc/window checks marked unchecked with reason="modal_open".
    doc = FakeDocument("p.kra")
    modal_app = FakeApp([doc], active=doc)
    ops_modal = build_ops(OpContext(app=lambda: modal_app, documents=DocumentRegistry(lambda: modal_app),
                                    plugin_version=PLUGIN_VERSION, active_modal=lambda: object()))
    res_modal = ops_modal["status"]({"include_capabilities": True})
    assert res_modal["modal_open"] is True
    assert len(res_modal["host_capabilities"]["unchecked"]) == 6
    assert all(item["reason"] == "modal_open" for item in res_modal["host_capabilities"]["unchecked"])

    with pytest.raises(OpError) as exc:
        ops_modal["status"]({"include_capabilities": "yes"})
    assert exc.value.code == protocol.INVALID_PARAMS


def test_status_capabilities_no_window_no_view_and_no_layer():
    from krita_relay_bridge.documents import DocumentRegistry
    from krita_relay_bridge.ops import OpContext, build_ops

    # No active window -> 3 action checks are unchecked (not falsely missing).
    app_no_win = FakeApp([], active=None)
    app_no_win.activeWindow = lambda: None
    ops_no_win = build_ops(OpContext(app=lambda: app_no_win, documents=DocumentRegistry(lambda: app_no_win),
                                     plugin_version=PLUGIN_VERSION))
    caps_no_win = ops_no_win["status"]({"include_capabilities": True})["host_capabilities"]
    assert caps_no_win["missing"] == []
    unchecked_map = {item["name"]: item["reason"] for item in caps_no_win["unchecked"]}
    for action_cap in ("undo_actions", "mirror_actions", "move_layer_down_action"):
        assert unchecked_map[action_cap] == "no_active_window"

    # Open doc with no active view and no root node -> no_active_view & no_layer.
    doc = FakeDocument("p.kra")
    doc._root = None
    app_bare = FakeApp([doc], active=doc)
    ops_bare = build_ops(OpContext(app=lambda: app_bare, documents=DocumentRegistry(lambda: app_bare),
                                   plugin_version=PLUGIN_VERSION))
    caps_bare = ops_bare["status"]({"include_capabilities": True})["host_capabilities"]
    bare_map = {item["name"]: item["reason"] for item in caps_bare["unchecked"]}
    assert bare_map["history_dock"] == "no_active_view"
    assert bare_map["node_pixels"] == "no_layer"
