"""P0-3 contracts for native recolor patches and export decisions within one batch."""
import hashlib
import json
import struct
import sys
from types import SimpleNamespace

import pytest

from krita_relay import app, kernel
from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.ops import pixels, recolor
from krita_relay_bridge.ops.recolor import validate_recolor_pixels

from .fakes import SRGB, FakeDocument, FakeInfoObject, FakeNode, FakeSelection, Selection, make_ops, single_document, write_valid_image
from .test_cli_bridge_integration import _LocalOpsClient


@pytest.fixture
def exchange(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=Selection, InfoObject=FakeInfoObject))
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    folder = tmp_path / "cache" / "pixels" / "req-recolor"
    folder.mkdir(parents=True, mode=0o700)
    return folder


def _patch_request(folder, depth, fault=None):
    pack = struct.Struct("<4B" if depth == "U8" else "<4H").pack
    maximum = 255 if depth == "U8" else 65535
    alpha = maximum - 1
    red, green = pack(0, 0, maximum, maximum), pack(0, maximum, 0, maximum)
    original = pack(1, 0, 0, alpha)
    color = ("RGBA", depth, SRGB[2])
    source = FakeNode("Photo", bounds=(-4, -3, 5, 3), color=color, pixels=red * 6 + original * 2 + red * 7)
    source.layerStyleToAsl = lambda: ""
    selection = FakeSelection(-4, -3, 5, 3)
    selection.mask = bytes([255] * 6 + [128, 0] + [255] * 7)
    doc = FakeDocument(layers=[source], active_node=source, selection=selection, color=color)
    ops = make_ops(single_document(doc), confine_cache_paths=True)
    uid = source.uniqueId().toString().strip("{}")
    meta = ops["node.read_pixels"]({
        "layer": uid, "out_path": str(folder / "source.bin"), "selection_path": str(folder / "selection.bin"),
        "guard_source": True, "crop_to_selection": True,
    })
    assert (folder / "source.bin").read_bytes() == source.pixels
    assert (folder / "selection.bin").read_bytes() == selection.mask
    create = ops["node.create_patch"]
    assert meta["source_guard"]["region"] == [-4, -3, 5, 3]
    # The first pixel changes by one native unit. A joint shift lands on the
    # identical neighbor whose selection weight is zero. Keep both files aligned.
    bounds = dict(x=-2 if fault == "hole" else -3, y=-2, width=3, height=2)
    first = {"opaque": pack(0, 0, 0, maximum), "alpha": pack(0, 0, 0, alpha - 1),
             "unchanged": original}.get(fault, pack(0, 0, 0, alpha))
    patch = first + bytes(len(first) * 4) + green
    if fault == "empty":
        patch = bytes(len(patch))
    path = folder / "patch.bin"
    path.write_bytes(patch)
    fmt = {key: meta[key] for key in ("color_model", "color_depth", "channel_order", "color_profile", "bytes_per_pixel")}
    request = dict(document_id=meta["document_id"], above=uid, source_guard=meta["source_guard"],
                   type="recolor_patch", name="Patch",
                   pixels={**fmt, **bounds, "path": str(path), "sha256": hashlib.sha256(patch).hexdigest()})
    if fault not in ("empty", "opaque"):
        mask = folder / "hide.bin"
        mask.write_bytes(bytes([255, 0, 0, 0, 0, 0]))
        request["hide_mask"] = {**bounds, "path": str(mask), "sha256": hashlib.sha256(mask.read_bytes()).hexdigest()}
    return doc, source, create, request, patch


@pytest.mark.parametrize("depth", ["U8", "U16"])
@pytest.mark.parametrize("fault", ["hole", "opaque", "alpha", "unchanged", "empty"])
def test_recolor_patch_rejects_inconsistent_source_pixels(exchange, depth, fault):
    doc, source, create, request, _ = _patch_request(exchange, depth, fault)
    with pytest.raises(OpError, match="Recolor patch") as caught:
        create(request)
    assert caught.value.code == protocol.INVALID_PARAMS
    assert caught.value.details["outcome"] == "not_applied"
    assert source.projection_reads == 2
    assert not doc.stack.done and not source.childNodes() and doc.rootNode().childNodes() == [source]


@pytest.mark.parametrize("depth", ["U8", "U16"])
def test_recolor_patch_accepts_negative_native_subregion(exchange, depth):
    doc, source, create, request, patch = _patch_request(exchange, depth)
    result = create(request)
    assert doc.activeNode().pixels == patch
    assert not result["composite_check_required"] and result["composite_risks"] == []
    mask, = source.childNodes()
    assert bytes(mask.pixelData(-4, -3, 5, 3)) == bytes([255] * 6 + [0] + [255] * 8)
    assert source.projection_reads == 3 and len(doc.stack.done) == result["undo_steps"] == 2


@pytest.mark.parametrize("padding", [0, 3])
def test_u16_validation_across_blocks_and_rows(padding):
    # Every native alpha, including low-byte-only and high-byte-only values.
    width = 32768
    source = b"".join(struct.pack("<4H", 0, 0, 0, a) for a in range(65536))
    if padding:
        source = bytes(8 * padding) + source[:8 * width] + bytes(8 * padding) + source[8 * width:]
    patch = bytearray().join(struct.pack("<4H", 1 << (a % 16), 0, 0, a) for a in range(65536))
    hide = bytes(1) + bytes([255]) * 65534 + bytes(1)
    selection = bytearray([1]) * (2 * (width + padding))

    def validate():
        validate_recolor_pixels((-5, -1, width + padding, 2), (-5 + padding, -1, width, 2),
                                "U16", bytes(patch), source, bytes(selection), hide)

    validate()
    for index in (16383, 16384, 32767, 32768, 65535):
        saved = patch[index * 8:index * 8 + 2]
        patch[index * 8:index * 8 + 2] = bytes(2)
        with pytest.raises(OpError, match="conflicts"):
            validate()
        patch[index * 8:index * 8 + 2] = saved
    selection[-1] = 0
    with pytest.raises(OpError, match="conflicts"):
        validate()


@pytest.mark.parametrize(("depth", "width"), [("U16", 1), ("U8", 257)])
def test_narrow_patch_groups_padded_rows_without_losing_pixel_alignment(monkeypatch, depth, width):
    pixel = struct.Struct("<4H" if depth == "U16" else "<4B")
    alpha = 0x100 if depth == "U16" else 128
    rows = 16384 // width
    height = 2 * rows + 3
    region = (-13, 7, width + 5, height + 6)
    bounds = (-11, 11, width, height)
    count = width * height
    source = bytearray(region[2] * region[3] * pixel.size)
    selection = bytearray(region[2] * region[3])
    patch, hide = bytearray(count * pixel.size), bytearray(count)

    def source_index(i):
        y, x = divmod(i, width)
        return (4 + y) * region[2] + 2 + x

    # Only these points are selected. All padding and the intervening holes
    # must stay untouched, even across a group boundary and the short tail.
    boundary = rows * width
    indices = (0, boundary - 1, boundary, boundary * 2, count - 1)
    for i in indices:
        j = source_index(i)
        pixel.pack_into(source, j * pixel.size, 0, 1, 2, alpha)
        selection[j] = 1
        pixel.pack_into(patch, i * pixel.size, 1, 1, 2, alpha)
        hide[i] = 255

    def validate():
        validate_recolor_pixels(region, bounds, depth, bytes(patch), bytes(source), bytes(selection), bytes(hide))

    sizes = []
    original = recolor._validate_block

    def observe(old, new, channel_bytes, selection, hide):
        sizes.append(len(new) // pixel.size)
        return original(old, new, channel_bytes, selection, hide)

    monkeypatch.setattr(recolor, "_validate_block", observe)
    validate()
    assert sum(sizes) == count and max(sizes) <= 16384
    assert len(sizes) < height // 2
    for i in indices:
        j = source_index(i)
        selection[j] = 0
        with pytest.raises(OpError, match="conflicts"):
            validate()
        selection[j] = 1

    hide[-1] = 0
    with pytest.raises(OpError, match="hide_mask"):
        validate()
    hide[-1] = 255
    for changed in ((1, 1, 2, alpha + 1), (0, 1, 2, alpha)):
        pixel.pack_into(patch, (count - 1) * pixel.size, *changed)
        with pytest.raises(OpError, match="conflicts"):
            validate()

    with pytest.raises(OpError, match="no changes"):
        validate_recolor_pixels(region, bounds, depth, bytes(len(patch)), bytes(source), None, None)


def test_recolor_patch_stops_when_source_starts_inheriting_alpha(exchange, monkeypatch):
    doc, source, create, request, _ = _patch_request(exchange, "U16")
    insert = pixels.insert_node

    def toggle_inheritance(*args, **kwargs):
        result = insert(*args, **kwargs)
        source._inherit_alpha = True
        return result

    monkeypatch.setattr(pixels, "insert_node", toggle_inheritance)
    with pytest.raises(OpError) as caught:
        create(request)
    assert caught.value.code == protocol.STALE_SOURCE
    details = caught.value.details
    assert details["outcome"] == "partial" and details["phase"] == "recheck_source_mask"
    assert details["created_uuids"] == [doc.activeNode().uniqueId().toString().strip("{}")]
    assert not source.childNodes() and len(doc.stack.done) == 1


def _export_batch(tmp_path, monkeypatch, capsys, *, styled, unchanged=False, style_during_edit=None):
    layer = FakeNode("Photo", bounds=(0, 0, 1, 1), pixels=bytes([0, 0, 255, 255]))
    layer.layerStyleToAsl = lambda: "<style/>" if styled else ""
    doc = FakeDocument(layers=[layer], active_node=layer)
    dest = tmp_path / "existing.png"
    dest.write_bytes(b"old")
    doc.batchmode = lambda: doc._batch
    doc.setBatchmode = lambda flag: setattr(doc, "_batch", flag)

    written = []

    def export(path, info):
        written.append(write_valid_image(path, doc.width(), doc.height(), color=0xFF00FF00))
        return True

    doc.exportImage = export
    def events():
        if style_during_edit and doc.stack.done:
            node = layer if style_during_edit == "source" else doc.rootNode().childNodes()[1]
            node.layerStyleToAsl = lambda: "<late-style/>"

    client = _LocalOpsClient(make_ops(single_document(doc), events, confine_cache_paths=True))
    original, calls = client.call, []

    def track(op, params=None):
        calls.append(op)
        return original(op, params)

    monkeypatch.setattr(client, "call", track)
    monkeypatch.setattr(kernel, "OpsClient", client)
    steps = [
        dict(domain="adjust", command="+replace-color", layer="Photo",
             params=dict(source_color="#FF0000", target_color="#FF0000" if unchanged else "#00FF00")),
        dict(domain="canvas", command="+analyze", layer="Photo"),
        dict(domain="file", command="+export", params=dict(path=str(dest), overwrite=True)),
    ]
    code = app.main(["batch", "--steps", json.dumps(steps)])
    return code, json.loads(capsys.readouterr().out), calls, dest.read_bytes(), doc, written


@pytest.mark.usefixtures("exchange")
@pytest.mark.parametrize("late_style", [None, "source", "result"])
def test_batch_blocks_risky_export_after_analysis(tmp_path, monkeypatch, capsys, late_style):
    code, reply, calls, data, doc, _ = _export_batch(
        tmp_path, monkeypatch, capsys, styled=not late_style, style_during_edit=late_style,
    )
    assert "doc.export" not in calls and data == b"old"
    assert code == 1 and reply["error"]["code"] == protocol.OPERATION_FAILED
    details = reply["error"]["details"]
    assert details["failed_step"] == 3 and details["completed"] == 2
    edit, analysis = details["results"]
    assert edit["composite_check_required"] and "style" in edit["composite_risks"]
    assert analysis["visible_pixels"] == 1
    assert details["confirmed_undo_steps"] == details["undo_steps"] == len(doc.stack.done) == 1
    failed = details["failed_effect"]
    assert failed["phase"] == "check_composite" and failed["outcome"] == "not_applied"
    assert not failed["business_sent"] and failed["op_id"] is None and failed["confirmed_undo_steps"] == 0


@pytest.mark.usefixtures("exchange")
def test_batch_allows_export_after_safe_edit(tmp_path, monkeypatch, capsys):
    code, reply, calls, data, doc, written = _export_batch(tmp_path, monkeypatch, capsys, styled=False)
    assert code == 0 and reply["result"]["completed"] == 3
    assert calls.count("doc.export") == 1 and data == written[-1] and len(doc.stack.done) == 1


@pytest.mark.usefixtures("exchange")
def test_batch_allows_export_after_no_change_on_styled_layer(tmp_path, monkeypatch, capsys):
    code, reply, calls, data, doc, written = _export_batch(tmp_path, monkeypatch, capsys, styled=True, unchanged=True)
    assert code == 0 and reply["result"]["completed"] == 3
    assert calls.count("doc.export") == 1 and data == written[-1]
    assert not doc.stack.done and not {"node.create", "node.create_patch"}.intersection(calls)
    assert reply["result"]["results"][0]["changed_pixels"] == 0


@pytest.mark.usefixtures("exchange")
def test_batch_requires_local_recolor_support_before_any_edit(monkeypatch, capsys):
    layer = FakeNode("Photo", bounds=(0, 0, 1, 1), pixels=bytes([0, 0, 255, 255]))
    doc = FakeDocument(layers=[layer], active_node=layer)
    client = _LocalOpsClient(make_ops(single_document(doc), confine_cache_paths=True))
    client.plugin_info = {"features": ["source_guard_v1"]}
    monkeypatch.setattr(kernel, "OpsClient", client)
    steps = [
        dict(domain="adjust", command="+enhance", layer="Photo"),
        dict(domain="adjust", command="+recolor", layer="Photo",
             params=dict(source_color="#FF0000", target_color="#00FF00")),
    ]
    code = app.main(["batch", "--steps", json.dumps(steps)])
    reply = json.loads(capsys.readouterr().out)
    assert code == 1 and reply["error"]["code"] == protocol.PROTOCOL_MISMATCH
    details = reply["error"]["details"]
    assert details["failed_step"] == 2 and details["completed"] == 0 and details["results"] == []
    assert details["failed_effect"]["outcome"] == "not_applied" and not details["failed_effect"]["business_sent"]
    assert not doc.stack.done and not layer.projection_reads and doc.rootNode().childNodes() == [layer]
