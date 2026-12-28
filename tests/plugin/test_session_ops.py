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
                     "inline_sample_v1", "fast_png_v1"]}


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
