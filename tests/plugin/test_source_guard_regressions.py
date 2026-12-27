"""Exercise guarded edits at real CLI, Bridge and event-loop boundaries."""
import json
import sys
from types import SimpleNamespace

import pytest

from krita_relay import app, kernel
from krita_relay.contract.wire import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.ops import build_ops

from .fakes import FakeDocument, FakeNode, FakeSelection, Selection, make_context, single_document
from .test_cli_bridge_integration import _LocalOpsClient


@pytest.fixture
def scene(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=Selection))
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    source = FakeNode("Photo", bounds=(0, 0, 8, 8), pixels=bytes((0, 0, 255, 128)) * 64)
    doc = FakeDocument(width=8, height=8, layers=[source], active_node=source)
    ctx = make_context(single_document(doc), confine_cache_paths=True)
    ops = build_ops(ctx)
    client = _LocalOpsClient(ops)
    client.plugin_info = ops["hello"]({"protocol_version": protocol.PROTOCOL_VERSION})
    monkeypatch.setattr(kernel, "OpsClient", client)
    calls = []
    call = client.call

    def trace(op, params=None):
        calls.append(op)
        return call(op, params)

    monkeypatch.setattr(client, "call", trace)

    def run(*args):
        code = app.main(list(args))
        reply = json.loads(capsys.readouterr().out)
        assert code == int(not reply["ok"])
        return reply

    return SimpleNamespace(doc=doc, source=source, ctx=ctx, ops=ops, client=client, calls=calls, run=run)


def _replace(scene, *args):
    return scene.run("adjust", "+replace-color", "--source-color", "#ff0000", "--target-color", "#00ff00", *args)


def _after_read(scene, monkeypatch, change):
    call = scene.client.call

    def inject(op, params=None):
        reply = call(op, params)
        if op == "node.read_pixels":
            change()
        return reply

    monkeypatch.setattr(scene.client, "call", inject)


def _on_first_attachment(scene, change):
    def pump():
        children = scene.doc.rootNode().childNodes()
        if len(children) == 2 and not scene.source.childNodes():
            scene.ctx.process_events = lambda: None
            change(children[1])

    scene.ctx.process_events = pump


def _failure(reply, code, outcome, phase):
    if reply["ok"]:
        pytest.fail(f"Write succeeded despite a failure during {phase}")
    assert reply["error"]["code"] == code
    details = reply["error"]["details"]
    assert (details["outcome"], details["phase"]) == (outcome, phase)
    return details


def test_legacy_masked_adjustment_keeps_both_attachments(scene):
    scene.client.plugin_info.pop("features", None)
    reply = scene.run("adjust", "+keep-color", "--source-color", "#ff0000")
    assert reply["ok"] and reply["result"]["undo_steps"] == len(scene.doc.stack.done) == 2
    assert scene.calls == ["doc.info", "node.read_pixels", "node.create"]
    assert len(scene.source.childNodes()) == 1


@pytest.mark.xfail(strict=True, raises=pytest.fail.Exception, reason="P0-2 requires a separately registered patch write")
def test_source_guard_has_a_distinct_write_operation(scene):
    if "node.create_patch" not in scene.ops:
        pytest.fail("The Bridge has no guarded patch operation")
    assert "node.create_patch" in protocol.WRITE_OPS
    assert "source_guard_v1" in scene.client.plugin_info.get("features", [])


@pytest.mark.xfail(strict=True, raises=pytest.fail.Exception, reason="P0-2 must reconcile doc.info with the pixel read")
@pytest.mark.parametrize("drift", ["canvas", "profile"])
def test_guard_rejects_drift_between_info_and_native_read(scene, monkeypatch, drift):
    call = scene.client.call

    def resize_or_convert(op, params=None):
        if op == "node.read_pixels":
            assert params["region"] == dict(x=4, y=0, width=4, height=8)
            if drift == "canvas":
                scene.doc._w = 16
            else:
                scene.doc._color = scene.source._color = ("RGBA", "U8", "other.icc")
        return call(op, params)

    monkeypatch.setattr(scene.client, "call", resize_or_convert)
    reply = _replace(scene, "--coord-space", "norm1000", "--rect", '{"x":500,"y":0,"width":500,"height":1000}')
    if scene.calls[-1] == "node.create":
        pytest.fail(f"CLI sent a write after a change in {drift}")
    assert scene.calls == ["doc.info", "node.read_pixels"]
    d = _failure(reply, "STALE_SOURCE", "not_applied", "prepare_patch")
    assert d["business_sent"] is False and d["op_id"] is None and d["document_id"]
    assert not scene.doc.calls and not scene.doc.stack.done


@pytest.mark.xfail(strict=True, raises=pytest.fail.Exception, reason="P0-2 excludes sources with inherited alpha")
def test_guard_rejects_initial_inherited_alpha(scene):
    scene.source._inherit_alpha = True
    reply = _replace(scene)
    if reply["ok"]:
        pytest.fail("CLI copied a source with inherited alpha")
    assert reply["error"]["code"] == protocol.UNSUPPORTED_OPERATION
    assert not scene.doc.calls


@pytest.mark.xfail(strict=True, raises=pytest.fail.Exception, reason="P0-2 must recheck inherited alpha before attaching")
def test_guard_rechecks_inherited_alpha_before_first_attachment(scene, monkeypatch):
    _after_read(scene, monkeypatch, lambda: setattr(scene.source, "_inherit_alpha", True))
    d = _failure(_replace(scene), "STALE_SOURCE", "not_applied", "recheck_source")
    assert not d["created_uuids"] and not scene.doc.calls and not scene.doc.stack.done


@pytest.mark.xfail(strict=True, raises=pytest.fail.Exception, reason="P0-2 must recheck source and result after Qt events")
@pytest.mark.parametrize("change", ["inherit_alpha", "stroke", "reorder"])
def test_guard_handles_changes_during_first_event_pump(scene, change):
    def disturb(result):
        if change == "inherit_alpha":
            result._inherit_alpha = True
        elif change == "stroke":
            scene.source.pixels = bytes(4) + scene.source.pixels[4:]
            scene.doc.stack.push("User stroke")
        else:
            scene.doc.rootNode()._children.reverse()
            scene.doc.stack.push("Move Layer")

    _on_first_attachment(scene, disturb)
    reply = _replace(scene)
    if scene.calls[-1] == "node.create":
        pytest.fail(f"CLI used an unguarded attachment during {change}")
    assert not scene.source.childNodes() and len(scene.doc.rootNode().childNodes()) == 2
    assert scene.calls[-1] == "node.create_patch"
    if change == "reorder":
        d = _failure(reply, protocol.OPERATION_FAILED, "unknown", "attach_layer")
        assert d["last_action_unknown"] and not d["created_uuids"] and d["confirmed_undo_steps"] == 0
    else:
        d = _failure(reply, "STALE_SOURCE", "partial", "recheck_source_mask")
        assert not d["last_action_unknown"]
        assert d["created_uuids"] == [scene.doc.activeNode().uniqueId().toString().strip("{}")]
        if change == "stroke":
            assert d["undo_steps_unknown"] and d["confirmed_undo_steps"] == 0
            assert scene.doc.stack.done == ["Add Layer", "User stroke"]


@pytest.mark.xfail(strict=True, raises=pytest.fail.Exception, reason="P0-2 must verify all result bytes before masking")
def test_guard_rejects_short_result_read_before_mask(scene):
    def unreadable(result):
        result.pixelData = lambda *args: b""

    _on_first_attachment(scene, unreadable)
    d = _failure(_replace(scene), protocol.OPERATION_FAILED, "partial", "recheck_source_mask")
    assert len(d["created_uuids"]) == 1 and not scene.source.childNodes()


@pytest.mark.xfail(strict=True, raises=pytest.fail.Exception, reason="P0-2 must report native read errors at both checks")
@pytest.mark.parametrize("stage", ["before_layer", "before_mask"])
@pytest.mark.parametrize("fault", ["short", "selection", "runtime", "timeout"])
def test_guard_distinguishes_unreadable_input_from_conflict(scene, monkeypatch, stage, fault):
    scene.doc._selection = selection = FakeSelection(0, 0, 8, 8)

    def unreadable(*args):
        if fault == "timeout":
            raise OpError(protocol.TIMEOUT, "Expired while rechecking")
        if fault == "runtime":
            raise RuntimeError("Could not read the paint device")
        return b""

    def inject(*args):
        if fault == "selection":
            selection.pixelData = unreadable
        else:
            scene.source.projectionPixelData = unreadable

    first = stage == "before_layer"
    if first:
        _after_read(scene, monkeypatch, inject)
    else:
        _on_first_attachment(scene, inject)
    reply = _replace(scene, "--use-selection")
    code = protocol.TIMEOUT if fault == "timeout" else protocol.OPERATION_FAILED
    d = _failure(reply, code, "not_applied" if first else "partial",
                 "recheck_source" if first else "recheck_source_mask")
    assert len(d["created_uuids"]) == len(scene.doc.stack.done) == int(not first)
    assert not scene.source.childNodes() and not d["last_action_unknown"]


@pytest.mark.xfail(strict=True, raises=pytest.fail.Exception, reason="P0-2 must preflight mixed batches before opening or cropping")
@pytest.mark.parametrize("opening", [False, True])
def test_guarded_batch_checks_plugin_before_first_write(scene, tmp_path, opening):
    scene.client.plugin_info.pop("features", None)
    first = (dict(domain="file", command="+open", params=dict(path=str(tmp_path / "unopened.kra"))) if opening
             else dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=4, height=8)))
    edit = dict(domain="adjust", command="+recolor", params=dict(source_color="#ff0000", target_color="#00ff00"))
    reply = scene.run("batch", "--steps", json.dumps([first, edit]))
    if ("doc.open" if opening else "doc.crop") in scene.calls:
        pytest.fail(f"CLI attempted {first['command']} before rejecting the old plugin")
    assert not set(scene.calls).intersection(protocol.WRITE_OPS)
    assert not reply["ok"] and reply["error"]["code"] == protocol.PROTOCOL_MISMATCH
    d = reply["error"]["details"]
    assert d["failed_step"] == 2 and d["completed"] == 0 and d["results"] == []
    assert d["failed_effect"]["outcome"] == "not_applied" and not d["failed_effect"]["business_sent"]
    assert not scene.doc.calls and not scene.doc.stack.done


def test_legacy_batch_without_guard_still_crops(scene):
    scene.client.plugin_info.pop("features", None)
    crop = dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=4, height=8))
    reply = scene.run("batch", "--steps", json.dumps([crop]))
    assert reply["ok"] and scene.doc.width() == 4 and scene.doc.stack.done == ["Crop Image"]
