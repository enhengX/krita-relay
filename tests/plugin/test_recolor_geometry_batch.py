"""Geometry operations in recolor+export batches must stay verified end to end."""
import json
import sys
from types import SimpleNamespace

import pytest

from krita_relay import app, kernel
from krita_relay_bridge import protocol
from krita_relay_bridge.ops import build_ops

from .fakes import FakeDocument, FakeInfoObject, FakeNode, Selection, make_context, single_document, write_valid_image
from .test_cli_bridge_integration import _LocalOpsClient


def _crop_pixels(raw, bounds, rect, bpp=4):
    bx, by, bw, bh = bounds
    rx, ry, rw, rh = rect
    left, top = max(bx, rx), max(by, ry)
    right, bottom = min(bx + bw, rx + rw), min(by + bh, ry + rh)
    if left >= right or top >= bottom:
        return b"", (0, 0, 0, 0)
    out = bytearray()
    for row in range(top, bottom):
        start = ((row - by) * bw + (left - bx)) * bpp
        out.extend(raw[start:start + (right - left) * bpp])
    return bytes(out), (left - rx, top - ry, right - left, bottom - top)


def _install_real_geometry(doc):
    def apply_rect(rx, ry, rw, rh, *, crop):
        def walk(node):
            if node.type() == "transparencymask" and node.source is not None:
                sel = node.source
                sx, sy, sw, sh = sel._v
                if crop:
                    if sel.mask is not None:
                        data, (nx, ny, nw, nh) = _crop_pixels(sel.mask, (sx, sy, sw, sh), (rx, ry, rw, rh), bpp=1)
                        sel._v = (nx, ny, nw, nh)
                        sel.mask = data
                    else:
                        left, top = max(sx, rx), max(sy, ry)
                        right, bottom = min(sx + sw, rx + rw), min(sy + sh, ry + rh)
                        sel._v = (0, 0, 0, 0) if left >= right or top >= bottom else (left - rx, top - ry, right - left, bottom - top)
                else:
                    sel._v = (sx - rx, sy - ry, sw, sh)
            elif node.type() == "paintlayer" and node.bounds().width() > 0:
                bx, by, bw, bh = node._bounds
                if crop:
                    data, new_bounds = _crop_pixels(node.pixels, (bx, by, bw, bh), (rx, ry, rw, rh))
                    node.pixels, node._bounds = data, new_bounds
                else:
                    node._bounds = (bx - rx, by - ry, bw, bh)
            for child in node.childNodes():
                walk(child)

        walk(doc.rootNode())
        doc._w, doc._h = rw, rh

    orig_crop = doc.crop
    orig_resize = doc.resizeImage

    def crop(x, y, w, h):
        apply_rect(x, y, w, h, crop=True)
        orig_crop(x, y, w, h)

    def resize(x, y, w, h):
        apply_rect(x, y, w, h, crop=False)
        orig_resize(x, y, w, h)

    doc.crop = crop
    doc.resizeImage = resize


@pytest.fixture
def geom_batch(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=Selection, InfoObject=FakeInfoObject))
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    red = bytes([0, 0, 255, 128])
    blue = bytes([255, 0, 0, 255])
    # 4x4 image with a 2x2 red block at (1, 1) so partial/full/empty/shift crops are distinct.
    pixels = []
    for y in range(4):
        for x in range(4):
            pixels.append(red if 1 <= x <= 2 and 1 <= y <= 2 else blue)
    source = FakeNode("Photo", bounds=(0, 0, 4, 4), pixels=b"".join(pixels))
    source.layerStyleToAsl = lambda: ""
    doc = FakeDocument(width=4, height=4, layers=[source], active_node=source)
    _install_real_geometry(doc)
    ctx = make_context(single_document(doc), confine_cache_paths=True)
    client = _LocalOpsClient(build_ops(ctx))
    monkeypatch.setattr(kernel, "OpsClient", client)
    dest = tmp_path / "out.png"
    dest.write_bytes(b"old")
    doc.batchmode = lambda: doc._batch
    doc.setBatchmode = lambda flag: setattr(doc, "_batch", flag)
    attempts = []
    written = []

    def export(path, info):
        attempts.append(path)
        written.append(write_valid_image(path, doc.width(), doc.height(), color=0xFF00FF00))
        return True

    doc.exportImage = export

    def run(steps):
        code = app.main(["batch", "--steps", json.dumps(steps)])
        reply = json.loads(capsys.readouterr().out)
        assert code == int(not reply["ok"])
        return reply

    return SimpleNamespace(doc=doc, source=source, ctx=ctx, client=client, dest=dest, attempts=attempts, written=written, run=run)


def _steps(dest, middle):
    return [
        dict(domain="adjust", command="+replace-color", layer="Photo",
             params=dict(source_color="#ff0000", target_color="#00ff00")),
        middle,
        dict(domain="file", command="+export", params=dict(path=str(dest), overwrite=True)),
    ]


@pytest.mark.parametrize("command,method,params", [
    ("+crop", "crop", dict(x=0, y=0, width=2, height=2)),
    ("+resize-canvas", "resizeImage", dict(width=2, height=2)),
    ("+scale", "scaleImage", dict(width=2, height=2)),
])
def test_silent_geometry_failure_stops_plain_batch_before_export(geom_batch, command, method, params):
    setattr(geom_batch.doc, method, lambda *args: None)
    reply = geom_batch.run(_steps(geom_batch.dest, dict(domain="geometry", command=command, params=params))[1:])
    assert not reply["ok"] and reply["error"]["code"] == protocol.OPERATION_FAILED
    details = reply["error"]["details"]
    assert details["completed"] == details["confirmed_undo_steps"] == 0
    assert details["failed_effect"]["outcome"] == "unknown"
    assert not geom_batch.doc.stack.done and not geom_batch.attempts and geom_batch.dest.read_bytes() == b"old"


@pytest.mark.parametrize("command,params", [
    ("+crop", dict(x=0, y=0, width=2, height=2)),
    ("+resize-canvas", dict(width=2, height=2)),
])
def test_deadline_expiring_during_recolor_checks_stops_geometry(geom_batch, monkeypatch, command, params):
    from krita_relay_bridge.ops import geometry

    prepare = geometry.prepare_geometry_checks

    def slow_check(*args):
        result = prepare(*args)
        monkeypatch.setattr(protocol, "monotonic", lambda: geom_batch.client.deadline_mono + 1)
        return result

    monkeypatch.setattr(geometry, "prepare_geometry_checks", slow_check)
    reply = geom_batch.run(_steps(geom_batch.dest, dict(domain="geometry", command=command, params=params)))
    assert not reply["ok"] and reply["error"]["code"] == protocol.TIMEOUT
    details = reply["error"]["details"]
    assert details["completed"] == 1 and details["failed_effect"]["outcome"] == "not_applied"
    assert geom_batch.doc.width() == 4 and not geom_batch.attempts
    assert geom_batch.doc.stack.done == ["Add Layer", "Add Layer"]


@pytest.mark.parametrize("middle,expected_steps", [
    (dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=3, height=3)), 3),
    (dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=4, height=4)), 2),
    (dict(domain="geometry", command="+crop", params=dict(x=1, y=1, width=1, height=1)), 3),
    (dict(domain="geometry", command="+crop", params=dict(x=3, y=3, width=1, height=1)), 3),
    (dict(domain="geometry", command="+resize-canvas", params=dict(width=8, height=6, anchor="center")), 3),
])
def test_recolor_with_safe_geometry_and_export_succeeds(geom_batch, middle, expected_steps):
    reply = geom_batch.run(_steps(geom_batch.dest, middle))
    assert reply["ok"] and reply["result"]["completed"] == 3
    assert reply["result"]["undo_steps"] == expected_steps
    assert len(geom_batch.attempts) == 1 and geom_batch.dest.read_bytes() == geom_batch.written[-1]
    assert "export_checks" not in json.dumps(reply) and "_recolor_checks" not in json.dumps(reply)


def _two_patches_then_crop(geom_batch, crop_x):
    steps = [dict(domain="adjust", command="+replace-color", layer="Photo",
                  params=dict(name=f"patch{x}", source_color="#ff0000", target_color="#00ff00",
                              rect=dict(x=x, y=0, width=2, height=4))) for x in (0, 2)]
    steps.extend(_steps(geom_batch.dest, dict(domain="geometry", command="+crop",
                                              params=dict(x=crop_x, y=0, width=2, height=4)))[1:])
    return steps


@pytest.mark.parametrize("crop_x", [0, 2])
@pytest.mark.parametrize("alpha", [255, 128])
@pytest.mark.parametrize("resize", [False, True])
def test_crop_keeps_empty_siblings_and_masks_in_export_order(geom_batch, crop_x, alpha, resize):
    geom_batch.source.pixels = bytes((0, 0, 255, alpha)) * 16
    steps = _two_patches_then_crop(geom_batch, crop_x)
    if resize:
        steps.insert(-1, dict(domain="geometry", command="+resize-canvas", params=dict(width=4, height=6)))
    reply = geom_batch.run(steps)
    assert reply["ok"], reply
    assert reply["result"]["completed"] == len(steps) and len(geom_batch.attempts) == 1


@pytest.mark.parametrize("change", ["paint", "remove", "mask"])
def test_export_rechecks_cropped_out_patch(geom_batch, change):
    call = geom_batch.client.call
    changed = []

    def inject(op, params=None):
        if op == "doc.export":
            empty = geom_batch.doc.rootNode().childNodes()[1]
            assert empty.bounds().width() == 0
            if change == "paint":
                empty.setPixelData(bytes([1, 2, 3, 255]), 0, 0, 1, 1)
            elif change == "remove":
                empty.remove()
            else:
                geom_batch.source.childNodes()[-1].source.setPixelData(b"\x00", 0, 0, 1, 1)
            changed.append(change)
        return call(op, params)

    geom_batch.client.call = inject
    reply = geom_batch.run(_two_patches_then_crop(geom_batch, 0))
    assert changed == [change]
    assert not reply["ok"] and not geom_batch.attempts and geom_batch.dest.read_bytes() == b"old"
    assert reply["error"]["details"]["failed_effect"]["phase"] == "check_composite"


def test_unexpected_external_crop_before_export_still_blocks(geom_batch):
    call = geom_batch.client.call

    def inject(op, params=None):
        if op == "doc.export":
            geom_batch.doc.crop(0, 0, 2, 2)
        return call(op, params)

    geom_batch.client.call = inject
    reply = geom_batch.run(_steps(geom_batch.dest, dict(domain="canvas", command="+analyze", layer="Photo")))
    assert not reply["ok"] and not geom_batch.attempts and geom_batch.dest.read_bytes() == b"old"
    assert reply["error"]["details"]["failed_effect"]["phase"] == "check_composite"


def test_tampering_before_crop_blocks_crop_itself(geom_batch):
    call = geom_batch.client.call

    def inject(op, params=None):
        if op == "doc.crop":
            geom_batch.doc.rootNode().childNodes()[1].pixels = bytes(16)
        return call(op, params)

    geom_batch.client.call = inject
    reply = geom_batch.run(_steps(geom_batch.dest, dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=3, height=3))))
    assert not reply["ok"] and geom_batch.doc.width() == 4 and not geom_batch.attempts
    assert reply["error"]["details"]["failed_step"] == 2
    assert reply["error"]["details"]["failed_effect"]["outcome"] == "not_applied"


def test_foreign_history_during_crop_blocks_export(geom_batch):
    orig_crop = geom_batch.doc.crop

    def crop_with_stroke(x, y, w, h):
        orig_crop(x, y, w, h)
        geom_batch.doc.stack.push("User stroke")

    geom_batch.doc.crop = crop_with_stroke
    reply = geom_batch.run(_steps(geom_batch.dest, dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=3, height=3))))
    assert not reply["ok"] and not geom_batch.attempts and geom_batch.dest.read_bytes() == b"old"
    details = reply["error"]["details"]
    assert details["failed_step"] == 3
    assert details["failed_effect"]["phase"] == "check_composite"
    assert details["results"][1]["undo_command"] is None
    assert details["confirmed_undo_steps"] == 2
    assert details["undo_steps_unknown"] is True


@pytest.mark.parametrize("middle", [
    dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=3, height=3)),
    dict(domain="geometry", command="+resize-canvas", params=dict(width=8, height=6, anchor="center")),
])
def test_batch_export_failure_keeps_confirmed_geometry_undo_steps(geom_batch, middle):
    steps = _steps(geom_batch.dest, middle)
    steps[2]["params"]["overwrite"] = False
    reply = geom_batch.run(steps)
    assert not reply["ok"] and not geom_batch.attempts and geom_batch.dest.read_bytes() == b"old"
    details = reply["error"]["details"]
    assert details["completed"] == 2
    assert details["undo_steps"] == 3
    assert details["confirmed_undo_steps"] == 3
    assert details["undo_steps_unknown"] is False


@pytest.mark.parametrize("op,params,expected_cmd,localized_cmd", [
    ("doc.crop", dict(x=0, y=0, width=20, height=10), "Crop Image", "裁剪图像"),
    ("doc.resize_canvas", dict(x=0, y=0, width=50, height=25), "Resize Image", "调整图像大小"),
])
@pytest.mark.parametrize("case", ["normal", "localized", "foreign", "limit", "no_capacity", "noop"])
def test_geometry_undo_evidence(op, params, expected_cmd, localized_cmd, case):
    from krita_relay_bridge.dispatch import Dispatcher

    doc = FakeDocument(width=40, height=20)
    app = single_document(doc)

    def events():
        if case == "foreign" and doc.calls:
            doc.stack.push("User stroke")

    if case == "localized":
        app.krita_i18nc = lambda ctx, cmd: localized_cmd if cmd == expected_cmd else cmd
        orig = doc.crop if op == "doc.crop" else doc.resizeImage

        def localized_edit(*args):
            orig(*args)
            doc.stack.done[-1] = localized_cmd

        if op == "doc.crop":
            doc.crop = localized_edit
        else:
            doc.resizeImage = localized_edit
    elif case == "limit":
        doc.stack.limit = 1
    elif case == "noop":
        params = dict(x=0, y=0, width=40, height=20)

    ctx = make_context(app, process_events=events)
    if case == "no_capacity":
        ctx.undo_capacity = None
    doc_id = ctx.documents.id_for(doc)
    reply = Dispatcher(build_ops(ctx)).handle({
        "id": "g:1", "op": op, "with_write_evidence": True,
        "params": {"document_id": doc_id, **params},
    })
    assert reply["ok"]
    if case in ("normal", "localized"):
        assert reply["confirmed_undo_steps"] == 1
        assert reply["undo_steps_unknown"] is False
        assert reply["result"]["undo_command"] == (localized_cmd if case == "localized" else expected_cmd)
    elif case == "noop":
        assert reply["confirmed_undo_steps"] == 0
        assert reply["undo_steps_unknown"] is False
    else:
        assert reply["confirmed_undo_steps"] == 0
        assert reply["undo_steps_unknown"] is True
        assert reply["result"]["undo_command"] is None
        assert ctx.documents.history.for_document(doc_id).unknown_undo is True


@pytest.mark.parametrize("mode", ["limit", "no_capacity", "desync"])
def test_recolor_crop_export_blocks_when_geometry_undo_unverified(geom_batch, mode):
    if mode == "limit":
        geom_batch.doc.stack.limit = 3
        orig_crop = geom_batch.doc.crop

        def crop_evicting(x, y, w, h):
            geom_batch.doc.stack.push("User stroke")
            orig_crop(x, y, w, h)

        geom_batch.doc.crop = crop_evicting
    elif mode == "no_capacity":
        geom_batch.ctx.undo_capacity = None
    elif mode == "desync":
        orig_call = geom_batch.client.call
        orig_text = geom_batch.ctx.app().actions["edit_undo"].text
        desync = [False]
        geom_batch.ctx.app().actions["edit_undo"].text = (
            lambda: "Undo Foreign" if desync[0] else orig_text()
        )

        def inject_desync(op, params=None):
            if op == "doc.crop":
                desync[0] = True
            return orig_call(op, params)

        geom_batch.client.call = inject_desync

    reply = geom_batch.run(_steps(geom_batch.dest, dict(domain="geometry", command="+crop",
                                                        params=dict(x=0, y=0, width=3, height=3))))
    assert not reply["ok"] and not geom_batch.attempts and geom_batch.dest.read_bytes() == b"old"
    assert reply["error"]["details"]["failed_step"] == 3
    assert reply["error"]["details"]["failed_effect"]["phase"] == "check_composite"


@pytest.mark.parametrize("op,bad_params", [
    ("doc.crop", dict(x=0, y=0, width=100, height=10)),
    ("doc.resize_canvas", dict(x=0, y=0, width=0, height=10)),
])
def test_geometry_preflight_rejection_reports_not_applied(op, bad_params):
    from krita_relay_bridge.dispatch import Dispatcher

    doc = FakeDocument(width=40, height=20)
    ctx = make_context(single_document(doc))
    reply = Dispatcher(build_ops(ctx)).handle({"id": "g:bad", "op": op, "params": bad_params})
    assert not reply["ok"] and reply["error"]["details"]["outcome"] == "not_applied"


def test_geometry_exception_during_edit_reports_unknown():
    from krita_relay_bridge.dispatch import Dispatcher

    doc = FakeDocument(width=40, height=20)

    def boom(x, y, w, h):
        raise RuntimeError("boom")

    doc.crop = boom
    ctx = make_context(single_document(doc))
    reply = Dispatcher(build_ops(ctx)).handle({
        "id": "g:boom", "op": "doc.crop", "params": dict(x=0, y=0, width=10, height=10),
    })
    assert not reply["ok"]
    assert reply["error"]["details"]["outcome"] == "unknown"
    assert reply["error"]["details"]["last_action_unknown"] is True


@pytest.mark.parametrize("middle", [
    dict(domain="geometry", command="+scale", params=dict(width=2, height=2)),
    dict(domain="geometry", command="+orient", params=dict(flip="horizontal")),
])
def test_resampling_geometry_between_recolor_and_export_rejected_before_first_write(geom_batch, middle):
    reply = geom_batch.run(_steps(geom_batch.dest, middle))
    assert not reply["ok"] and reply["error"]["code"] == protocol.UNSUPPORTED_OPERATION
    details = reply["error"]["details"]
    assert details["completed"] == 0 and details["failed_step"] == 2
    assert details["failed_effect"]["outcome"] == "not_applied" and not details["failed_effect"]["business_sent"]
    assert not geom_batch.doc.stack.done and not geom_batch.attempts and geom_batch.dest.read_bytes() == b"old"


def test_old_bridge_without_recolor_geometry_rejected_before_first_write(geom_batch):
    geom_batch.client.plugin_info["features"] = ["source_guard_v1", "local_recolor_v2", "recolor_export_v1"]
    reply = geom_batch.run(_steps(geom_batch.dest, dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=3, height=3))))
    assert not reply["ok"] and reply["error"]["code"] == protocol.PROTOCOL_MISMATCH
    details = reply["error"]["details"]
    assert details["completed"] == 0 and details["failed_step"] == 2
    assert not details["failed_effect"]["business_sent"] and not geom_batch.doc.stack.done


def test_visible_projection_digest_ignores_hidden_rgb_only():
    from krita_relay_bridge.ops.source_guard import _visible_projection_digest

    # U8 mixed: zero alpha RGB differs, opaque pixel matches
    a = bytes([1, 2, 3, 0, 10, 20, 30, 255])
    b = bytes([255, 255, 255, 0, 10, 20, 30, 255])
    c = bytes([255, 255, 255, 0, 11, 20, 30, 255])
    assert _visible_projection_digest(a, "U8") == _visible_projection_digest(b, "U8")
    assert _visible_projection_digest(a, "U8") != _visible_projection_digest(c, "U8")
    assert _visible_projection_digest(bytes([0, 0, 0, 0]), "U8") == _visible_projection_digest(bytes([255, 255, 255, 0]), "U8")
    # U16 mixed: low/high alpha split across pixels stays distinct
    u1 = bytes([1, 2, 3, 4, 5, 6, 0, 0, 10, 0, 20, 0, 30, 0, 1, 0])
    u2 = bytes([255] * 6 + [0, 0, 10, 0, 20, 0, 30, 0, 1, 0])
    u3 = bytes([255] * 6 + [0, 0, 10, 0, 20, 0, 31, 0, 1, 0])
    assert _visible_projection_digest(u1, "U16") == _visible_projection_digest(u2, "U16")
    assert _visible_projection_digest(u1, "U16") != _visible_projection_digest(u3, "U16")


@pytest.mark.parametrize("mode", ["hidden_rgb", "visible_pixel", "raw_source"])
def test_crop_rewriting_hidden_rgb_passes_while_real_changes_block(geom_batch, mode):
    orig_crop = geom_batch.doc.crop
    orig_proj = geom_batch.source.projectionPixelData

    def fake_proj(x, y, w, h):
        raw = bytearray(orig_proj(x, y, w, h))
        # Simulate Krita rewriting RGB under a zero-alpha masked pixel.
        if raw:
            raw[0:4] = bytes([255, 255, 255, 0]) if geom_batch.doc.width() == 3 else bytes([0, 0, 0, 0])
            if mode == "visible_pixel" and geom_batch.doc.width() == 3:
                raw[4:8] = bytes([0, 255, 0, 255])
        return bytes(raw)

    geom_batch.source.projectionPixelData = fake_proj

    def crop(x, y, w, h):
        orig_crop(x, y, w, h)
        if mode == "raw_source":
            buf = bytearray(geom_batch.source.pixels)
            # Pixel (1, 1) lies inside the cropped recolor patch area [1, 1, 2, 2].
            off = (1 * 3 + 1) * 4
            buf[off:off + 4] = bytes([9, 9, 9, 255])
            geom_batch.source.pixels = bytes(buf)

    geom_batch.doc.crop = crop
    reply = geom_batch.run(_steps(geom_batch.dest, dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=3, height=3))))
    if mode == "hidden_rgb":
        assert reply["ok"] and geom_batch.dest.read_bytes() == geom_batch.written[-1]
        assert geom_batch.doc.refresh_calls >= 1
    else:
        assert not reply["ok"] and not geom_batch.attempts and geom_batch.dest.read_bytes() == b"old"
        assert reply["error"]["details"]["failed_effect"]["phase"] == "check_composite"
