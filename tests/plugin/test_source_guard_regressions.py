"""Exercise guarded edits at real CLI, Bridge and event-loop boundaries."""
import json
import sys
from pathlib import Path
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
    assert not reply["ok"]
    assert reply["error"]["code"] == code
    details = reply["error"]["details"]
    assert (details["outcome"], details["phase"]) == (outcome, phase)
    return details


@pytest.mark.parametrize("batch", [False, True])
def test_effect_requires_source_guard_before_any_write(scene, batch):
    scene.client.plugin_info.pop("features", None)
    if batch:
        steps = [dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=4, height=4)),
                 dict(domain="adjust", command="+keep-color", params=dict(source_color="#ff0000"))]
        reply = scene.run("batch", "--steps", json.dumps(steps))
        assert reply["error"]["details"]["completed"] == 0
    else:
        reply = scene.run("adjust", "+keep-color", "--source-color", "#ff0000")
    assert reply["error"]["code"] == protocol.PROTOCOL_MISMATCH
    assert not scene.calls and not scene.doc.stack.done


def test_masked_adjustment_only_needs_source_guard(scene):
    scene.client.plugin_info["features"] = ["source_guard_v1"]
    reply = scene.run("adjust", "+keep-color", "--source-color", "#ff0000")
    assert reply["ok"] and reply["result"]["undo_steps"] == len(scene.doc.stack.done) == 2
    assert scene.calls == ["doc.info", "node.read_pixels", "node.create_patch"]
    assert len(scene.source.childNodes()) == 1


@pytest.mark.parametrize("args", [
    ("adjust", "+enhance", "--mode", "backlight"),
    ("adjust", "+keep-color", "--source-color", "#ff0000"),
    ("layer", "+remove-background", "--color", "#ffffff"),
    ("layer", "+line-art"),
])
def test_effect_rejects_stroke_between_read_and_write(scene, monkeypatch, args):
    scene.source.pixels = bytes([255] * 4) + bytes((0, 0, 255, 255)) * 63

    def stroke():
        scene.source.pixels = bytes((255, 0, 0, 255)) + scene.source.pixels[4:]
        scene.doc.stack.push("User stroke")

    _after_read(scene, monkeypatch, stroke)
    _failure(scene.run(*args), protocol.STALE_SOURCE, "not_applied", "recheck_source")
    assert scene.doc.stack.done == ["User stroke"]
    assert scene.doc.rootNode().childNodes() == [scene.source] and not scene.source.childNodes()


def test_keep_color_rechecks_selection_without_cropping_the_effect(scene, monkeypatch):
    scene.doc._selection = FakeSelection(1, 1, 2, 2)
    _after_read(scene, monkeypatch, lambda: setattr(scene.doc._selection, "mask", bytes(4)))
    _failure(scene.run("adjust", "+keep-color", "--use-selection"), protocol.STALE_SOURCE,
             "not_applied", "recheck_source")
    assert not scene.doc.stack.done


def test_line_art_rechecks_source_before_hiding_it(scene):
    _on_first_attachment(scene, lambda _: setattr(scene.source, "pixels", bytes(256)))
    details = _failure(scene.run("layer", "+line-art"), protocol.STALE_SOURCE, "partial", "recheck_source_mask")
    assert len(details["created_uuids"]) == 1 and not scene.source.childNodes()


def test_source_guard_has_a_distinct_write_operation(scene):
    assert "node.create_patch" in scene.ops
    assert "node.create_patch" in protocol.WRITE_OPS
    assert "source_guard_v1" in scene.client.plugin_info.get("features", [])


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("missing", [
    "a0000000-0000-0000-0000-000000000010", "{A0000000-0000-0000-0000-000000000010}",
])
def test_missing_uuid_never_falls_back_to_a_matching_layer_name(scene, batch, missing):
    scene.source._name = missing
    if batch:
        edit = dict(domain="adjust", command="+recolor", layer=missing,
                    params=dict(source_color="#ff0000", target_color="#00ff00"))
        reply = scene.run("batch", "--steps", json.dumps([edit]))
    else:
        reply = _replace(scene, "--layer", missing)
    assert not reply["ok"] and reply["error"]["code"] == protocol.NODE_NOT_FOUND
    assert scene.calls[-1] == "doc.info" and not scene.doc.stack.done


@pytest.mark.parametrize("layer", ["Photo", "{A0000000-0000-0000-0000-000000000010}"])
def test_guard_accepts_unique_name_and_explicit_uuid(scene, layer):
    scene.source._uuid = "a0000000-0000-0000-0000-000000000010"
    reply = _replace(scene, "--layer", layer)
    assert reply["ok"] and reply["result"]["source_layer"] == scene.source._uuid


@pytest.mark.parametrize("change", ["grow", "shrink", "invert", "remove"])
def test_selection_crop_and_capture_must_agree(scene, monkeypatch, change):
    side = 8 if change == "shrink" else 1
    scene.doc._selection = FakeSelection(0, 0, side, side)
    read = scene.source.projectionPixelData

    def change_selection(*args):
        if change == "remove":
            scene.doc._selection = None
        elif change == "invert":
            scene.doc._selection.default_pixel = 255
        else:
            scene.doc._selection = FakeSelection(0, 0, 9 - side, 9 - side)
        return read(*args)

    monkeypatch.setattr(scene.source, "projectionPixelData", change_selection)
    reply = _replace(scene, "--use-selection")
    assert not reply["ok"] and reply["error"]["code"] == protocol.STALE_SOURCE
    assert scene.calls == ["doc.info", "node.read_pixels"] and not scene.doc.stack.done


@pytest.mark.parametrize("fault", ["pixels", "weights", "frame", "parents", "layer", "selection_digest", "rect"])
def test_unbound_inputs_are_rejected_before_patch_write(scene, monkeypatch, fault):
    scene.source.pixels = bytes((255, 0, 0, 255) if fault == "pixels" else (0, 0, 255, 255)) * 64
    scene.doc._selection = selection = FakeSelection(0, 0, 8, 8)
    selection.mask = bytes([1]) * 64
    call = scene.client.call

    def inject(op, params=None):
        if op != "node.read_pixels":
            return call(op, params)
        result = call(op, dict(params, region=None) if fault == "rect" else params)
        guard = result["source_guard"]
        if fault == "pixels":
            Path(params["out_path"]).write_bytes(bytes((0, 0, 255, 255)) * 64)
        elif fault == "weights":
            Path(params["selection_path"]).write_bytes(bytes([255]) * 64)
        elif fault == "selection_digest":
            del guard["selection"]["digest"]
        elif fault != "rect":
            del guard[fault]
        return result

    monkeypatch.setattr(scene.client, "call", inject)
    args = []
    if fault == "rect":
        args = ["--rect", '{"x":0,"y":0,"width":1,"height":1}']
    elif fault in ("weights", "selection_digest"):
        args = ["--use-selection"]
    d = _failure(_replace(scene, *args), protocol.PROTOCOL_MISMATCH, "not_applied", "prepare_patch")
    assert d["business_sent"] is False and d["op_id"] is None
    assert scene.calls == ["doc.info", "node.read_pixels"] and not scene.doc.stack.done


def test_render_uses_verified_pixels_and_weights_without_reopening_exchange_files(scene, monkeypatch):
    from krita_relay import effects

    scene.source.pixels = bytes((0, 0, 255, 255)) * 64
    scene.doc._selection = FakeSelection(0, 0, 8, 8)
    call = scene.client.call
    digest = effects.sha256
    files = {}

    def observe(op, params=None):
        result = call(op, params)
        if op == "node.read_pixels":
            files[256] = Path(params["out_path"])
            files[64] = Path(params["selection_path"])
        return result

    def replace_after_digest(data):
        result = digest(data)
        size = memoryview(data).nbytes
        files.pop(size).write_bytes(bytes(size))
        return result

    monkeypatch.setattr(scene.client, "call", observe)
    monkeypatch.setattr(effects, "sha256", replace_after_digest)
    reply = _replace(scene, "--use-selection")
    assert not files and reply["ok"] and reply["result"]["changed_pixels"] == 64
    assert scene.doc.activeNode().pixels == bytes((0, 255, 0, 255)) * 64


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
    assert scene.calls == ["doc.info", "node.read_pixels"]
    d = _failure(reply, "STALE_SOURCE", "not_applied", "prepare_patch")
    assert d["business_sent"] is False and d["op_id"] is None and d["document_id"]
    assert not scene.doc.calls and not scene.doc.stack.done


def test_guard_rejects_initial_inherited_alpha(scene):
    scene.source._inherit_alpha = True
    reply = _replace(scene)
    assert not reply["ok"]
    assert reply["error"]["code"] == protocol.UNSUPPORTED_OPERATION
    assert not scene.doc.calls


def test_guard_rechecks_inherited_alpha_before_first_attachment(scene, monkeypatch):
    _after_read(scene, monkeypatch, lambda: setattr(scene.source, "_inherit_alpha", True))
    d = _failure(_replace(scene), "STALE_SOURCE", "not_applied", "recheck_source")
    assert not d["created_uuids"] and not scene.doc.calls and not scene.doc.stack.done


@pytest.mark.parametrize("conflict", [False, True])
def test_guard_stays_private_across_batch_boundary(scene, monkeypatch, conflict):
    captured = []
    original = scene.client.call

    def observe(op, params=None):
        result = original(op, params)
        if op == "node.read_pixels":
            captured.append(result["source_guard"]["projection"])
            if conflict:
                scene.source.pixels = bytes(4) + scene.source.pixels[4:]
        return result

    monkeypatch.setattr(scene.client, "call", observe)
    edit = dict(domain="adjust", command="+replace-color",
                params=dict(source_color="#ff0000", target_color="#00ff00"))
    reply = scene.run("batch", "--steps", json.dumps([edit]))
    assert len(captured) == 1
    output = json.dumps(reply)
    assert captured[0] not in output and "source_guard" not in output
    if conflict:
        assert not reply["ok"] and reply["error"]["code"] == protocol.STALE_SOURCE
        details = reply["error"]["details"]
        assert details["completed"] == details["confirmed_undo_steps"] == 0
        assert details["failed_effect"]["outcome"] == "not_applied"
        assert not scene.doc.stack.done and scene.source.pixels[:4] == bytes(4)
    else:
        assert reply["ok"] and reply["result"]["completed"] == 1
        assert len(scene.doc.stack.done) == 2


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


def test_guard_rejects_short_result_read_before_mask(scene):
    def unreadable(result):
        result.pixelData = lambda *args: b""

    _on_first_attachment(scene, unreadable)
    d = _failure(_replace(scene), protocol.OPERATION_FAILED, "partial", "recheck_source_mask")
    assert len(d["created_uuids"]) == 1 and not scene.source.childNodes()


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


@pytest.mark.parametrize("opening", [False, True])
def test_guarded_batch_checks_plugin_before_first_write(scene, tmp_path, opening):
    scene.client.plugin_info.pop("features", None)
    first = (dict(domain="file", command="+open", params=dict(path=str(tmp_path / "unopened.kra"))) if opening
             else dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=4, height=8)))
    edit = dict(domain="adjust", command="+recolor", params=dict(source_color="#ff0000", target_color="#00ff00"))
    reply = scene.run("batch", "--steps", json.dumps([first, edit]))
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
