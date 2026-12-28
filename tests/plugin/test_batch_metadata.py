"""Cheap metadata reads and one risk traversal per native export attempt."""
from types import SimpleNamespace

import pytest

from krita_relay import domain_helpers, kernel
from krita_relay.contract.wire import protocol as wire
from krita_relay.envelope import DetailedOpError

from krita_relay_bridge import protocol
from krita_relay_bridge.ops import recolor

from . import test_recolor_final_state
from .fakes import FakeApp, FakeDocument, FakeNode, make_ops, new_uuid

batch = test_recolor_final_state.batch


def test_summary_resolves_live_dimensions_without_inspecting_the_layer_tree(monkeypatch):
    doc = FakeDocument("art.kra", width=400, height=300)
    app = FakeApp([doc], active=doc)
    info = make_ops(app)["doc.info"]
    for key in ("selection", "activeNode", "rootNode"):
        monkeypatch.setattr(doc, key, lambda: pytest.fail("unnecessary layer or selection read"))
    first = info(dict(document_id="art.kra", summary_only=True))
    assert first["width"] == 400 and first["height"] == 300 and "layers" not in first
    params = dict(document_id=first["document_id"], summary_only=True)
    doc._w = 200
    assert info(params)["width"] == 200
    app.active = FakeDocument("art.kra")
    app.docs[:] = [app.active]
    with pytest.raises(protocol.OpError) as caught:
        info(params)
    assert caught.value.code == protocol.DOCUMENT_CLOSED


def test_summary_validates_flag_and_preserves_ambiguity_errors():
    docs = [FakeDocument("a.kra"), FakeDocument("a.kra")]
    info = make_ops(FakeApp(docs, active=docs[0]))["doc.info"]
    assert "layers" in info({"summary_only": False})
    for params in (dict(summary_only=True, document_id="a.kra"), dict(summary_only=1)):
        with pytest.raises(protocol.OpError) as caught:
            info(params)
        assert caught.value.code == protocol.INVALID_PARAMS


@pytest.mark.parametrize("legacy", [False, True])
def test_batch_binding_uses_summary_but_effect_still_reads_live_source(batch, legacy):
    requests = []
    call = batch.client.call

    def spy(op, params=None):
        if op == "doc.info":
            requests.append(dict(params))
            if legacy:
                # Earlier Bridge versions ignore the optional field.
                params = {"document_id": params["document_id"]}
        return call(op, params)

    batch.client.call = spy
    reply = batch.run()
    assert reply["ok"]
    doc_id = reply["result"]["document_id"]
    assert requests == [{"document_id": None, "summary_only": True}, {"document_id": doc_id}]
    assert reply["result"]["results"][0]["changed_pixels"] == 1


def _two_sources(batch):
    other = FakeNode("Second", uuid=new_uuid(), bounds=(2, 2, 1, 1), pixels=bytes([0, 0, 255, 255]))
    other.layerStyleToAsl = lambda: ""
    batch.doc.rootNode().addChildNode(other, None)
    batch.steps[1] = dict(batch.steps[0], layer="Second")


@pytest.mark.parametrize("risk", [None, "filtermask", "clonelayer", "inspection_error"])
def test_export_scans_global_risks_once_and_rescans_after_retry_events(batch, monkeypatch, risk):
    _two_sources(batch)
    batch.dest.unlink()
    scans = []
    children = recolor.child_nodes
    export = batch.doc.exportImage

    def visit(parent):
        if batch.doc.batchmode() and parent == batch.doc.rootNode():
            scans.append(len(batch.attempts))
            if risk == "inspection_error" and batch.attempts:
                raise RuntimeError("unreadable tree")
        return children(parent)

    def fail_once(path, info):
        if not batch.attempts:
            batch.attempts.append(path)
            return False
        return export(path, info)

    def events():
        if batch.attempts and risk in ("filtermask", "clonelayer"):
            batch.doc.rootNode().addChildNode(FakeNode("Late risk", risk, uuid=new_uuid()), None)

    monkeypatch.setattr(recolor, "child_nodes", visit)
    batch.doc.exportImage = fail_once
    batch.ctx.process_events = events
    reply = batch.run()
    assert scans == [0, 1]
    assert not batch.doc.batchmode()
    if risk is None:
        assert reply["ok"] and len(batch.attempts) == 2 and batch.dest.read_bytes() == batch.written[-1]
    else:
        assert len(batch.attempts) == 1 and not batch.dest.exists()
        failure = reply["error"]["details"]["failed_effect"]
        assert failure["phase"] == "check_composite" and failure["outcome"] == "not_applied"


@pytest.mark.parametrize("index", [0, 1, 2, 3])
def test_export_still_checks_styles_on_every_source_and_result(batch, index):
    _two_sources(batch)
    call = batch.client.call

    def inject(op, params=None):
        if op == "doc.export":
            batch.doc.rootNode().childNodes()[index].layerStyleToAsl = lambda: "<late-style/>"
        return call(op, params)

    batch.client.call = inject
    reply = batch.run()
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    assert reply["error"]["details"]["failed_effect"]["phase"] == "check_composite"


@pytest.mark.parametrize("bad", [None, {}, {"document_id": None}, {"document_id": " "},
                                 {"document_id": "B.kra"},
                                 {"document_id": "doc-" + "b" * 32 + "-2"}])
def test_bad_summary_stops_before_any_export(bad):
    calls = []
    bound = "doc-" + "a" * 32 + "-1"

    def call(op, params):
        calls.append(op)
        assert params == {"document_id": bound, "summary_only": True}
        return bad

    steps = [dict(domain="file", command="+export", layer=None, params={})]
    with pytest.raises(DetailedOpError) as exc:
        kernel.execute("cli", "batch", dict(steps=steps), request_id="test", deadline_mono=wire.monotonic() + 10,
                       config={}, options=dict(doc=bound), client=SimpleNamespace(call=call))
    assert calls == ["doc.info"] and exc.value.code == wire.PROTOCOL_MISMATCH
    assert exc.value.details["completed"] == 0 and exc.value.details["document_id"] == bound
    assert exc.value.details["failed_effect"]["business_sent"] is False


def test_unbound_summary_cannot_redirect_to_another_document_by_filename(batch):
    from .fakes import FakeDocument, FakeUndoStack

    other_source = FakeNode("Photo", uuid=new_uuid(), bounds=(0, 0, 1, 1), pixels=bytes([0, 0, 255, 255]))
    other_source.layerStyleToAsl = lambda: ""
    other = FakeDocument("B.kra", layers=[other_source], active_node=other_source, stack=FakeUndoStack())
    app = batch.ctx.app()
    app.docs.append(other)
    assert app.activeDocument() == batch.doc
    orig = batch.client.call

    def proxy(op, params=None):
        if op == "doc.info" and params.get("summary_only"):
            return {"document_id": "B.kra"}
        return orig(op, params)

    batch.client.call = proxy
    batch.steps[1:] = []
    reply = batch.run()
    assert not reply["ok"] and reply["error"]["code"] == wire.PROTOCOL_MISMATCH
    assert len(batch.doc.rootNode().childNodes()) == 1
    assert len(other.rootNode().childNodes()) == 1
    assert reply["error"]["details"]["failed_effect"]["business_sent"] is False
    assert reply["error"]["details"]["failed_effect"]["outcome"] == "not_applied"


@pytest.mark.parametrize("bad_id", ["B.kra", "", None])
def test_bad_open_document_id_stops_batch_and_preserves_applied_open(bad_id):
    calls = []
    bridge = SimpleNamespace(last_write=None)

    def call(op, params):
        calls.append(op)
        if op == "doc.open":
            bridge.last_write = dict(
                outcome="applied", phase="finish", document_id=None, created_uuids=[],
                confirmed_undo_steps=0, last_action_unknown=False, undo_steps_unknown=False,
                op_id="req:2", business_sent=True,
            )
            return {"document_id": bad_id, "undo_steps": 0}
        pytest.fail(f"unexpected op {op}")

    bridge.call = call
    steps = [
        dict(domain="file", command="+open", layer=None, params={"path": "/abs/in.png"}),
        dict(domain="file", command="+export", layer=None, params={"path": "/abs/out.png"}),
    ]
    with pytest.raises(DetailedOpError) as exc:
        kernel.execute("cli", "batch", dict(steps=steps), request_id="req",
                       deadline_mono=wire.monotonic() + 10, config={}, options={}, client=bridge)
    assert calls == ["doc.open"] and exc.value.code == wire.PROTOCOL_MISMATCH
    effect = exc.value.details["failed_effect"]
    assert effect["outcome"] == "applied" and effect["phase"] == "bind_document"
    assert effect["business_sent"] is True


@pytest.mark.parametrize("bad", [None, 0, True, -1, 1.5, "50"])
def test_geometry_rejects_invalid_summary_dimensions(bad):
    bridge = SimpleNamespace(call=lambda *args: dict(document_id="doc-" + "a" * 32 + "-1", width=bad, height=1))
    with pytest.raises(wire.OpError) as exc:
        domain_helpers.document_summary(bridge, {"document_id": None})
    assert exc.value.code == wire.PROTOCOL_MISMATCH
