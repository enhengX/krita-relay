import hashlib
import json
import struct

import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.ops import build_ops
from krita_relay_bridge.qt_compat import QByteArray

from .fakes import (SRGB, FakeDocument, FakeNode, FakeSelection, FakeView,
                    make_context, make_ops, single_document)

RED = bytes((0, 0, 255, 255))
FORMAT = {"color_model": "RGBA", "color_depth": "U8", "color_profile": SRGB[2],
          "channel_order": "BGRA", "bytes_per_pixel": 4}
LAYER_UUID = "00000000-0000-0000-0000-0000000000aa"


def setup(color=SRGB, layer_color=None, bounds=(5, 6, 2, 1), pixels=RED * 2):
    layer = FakeNode("Photo", uuid=LAYER_UUID, bounds=bounds, color=layer_color or color,
                     pixels=pixels)
    doc = FakeDocument(width=64, height=16, layers=[layer], active_node=layer, color=color)
    return make_ops(single_document(doc)), doc, layer


def test_read_pixels_writes_native_bytes_and_format(tmp_path):
    ops, doc, _ = setup()
    out = tmp_path / "px.bin"
    meta = ops["node.read_pixels"]({"out_path": str(out)})
    assert out.read_bytes() == RED * 2
    assert meta["uuid"] == LAYER_UUID and meta["name"] == "Photo"
    assert {k: meta[k] for k in ("x", "y", "width", "height", "color_depth", "channel_order",
                                 "bytes_per_pixel")} == {
        "x": 5, "y": 6, "width": 2, "height": 1, "color_depth": "U8", "channel_order": "BGRA",
        "bytes_per_pixel": 4}
    assert doc.wait_calls == 0  # read ops must never call waitForDone


def test_read_pixels_reads_the_projection_including_masks(tmp_path):
    ops, _, layer = setup()
    ops["node.read_pixels"]({"out_path": str(tmp_path / "px.bin")})
    assert layer.projection_reads == 1






def test_sixteen_bit_layout(tmp_path):
    ops, _, _ = setup(color=("RGBA", "U16", "sRGB-elle-V2-g10.icc"), pixels=bytes(16))
    meta = ops["node.read_pixels"]({"out_path": str(tmp_path / "px.bin")})
    assert (meta["bytes_per_pixel"], meta["channel_order"]) == (8, "BGRA")


@pytest.mark.parametrize("kwargs,code", [
    ({"color": ("CMYKA", "U8", "x")}, protocol.UNSUPPORTED_OPERATION),
    ({"layer_color": ("RGBA", "U16", "other")}, protocol.UNSUPPORTED_OPERATION),
    ({"bounds": (0, 0, 0, 0)}, protocol.INVALID_PARAMS),
])
def test_read_pixels_rejections(tmp_path, kwargs, code):
    ops, _, _ = setup(**kwargs)
    with pytest.raises(OpError) as e:
        ops["node.read_pixels"]({"out_path": str(tmp_path / "px.bin")})
    assert e.value.code == code


def test_relative_out_path_is_rejected():
    ops, _, _ = setup()
    with pytest.raises(OpError) as e:
        ops["node.read_pixels"]({"out_path": "px.bin"})
    assert e.value.code == protocol.INVALID_PARAMS


def test_short_pixel_data_from_krita_fails(tmp_path):
    ops, _, _ = setup(pixels=RED)
    with pytest.raises(OpError) as e:
        ops["node.read_pixels"]({"out_path": str(tmp_path / "px.bin")})
    assert e.value.code == protocol.OPERATION_FAILED


def test_create_writes_pixels_before_adding_above_the_source(tmp_path):
    ops, doc, layer = setup()
    src = tmp_path / "in.bin"
    src.write_bytes(RED * 6)
    result = ops["node.create"]({
        "type": "paintlayer", "name": "Photo (auto)", "above": "{" + LAYER_UUID + "}",
        "pixels": {**FORMAT, "path": str(src), "x": 5, "y": 6, "width": 3, "height": 2}})
    layers = doc.rootNode().childNodes()
    assert [n.name() for n in layers] == ["Photo", "Photo (auto)"]
    new = layers[1]
    assert new.pixels == RED * 6 and new.bounds().x() == 5
    assert new.written_in_tree is False
    assert doc.calls == [("addChildNode", "Photo (auto)")]
    assert doc.refresh_calls == 1
    assert (result["undo_steps"], result["undo_command"]) == (1, "Add Layer")
    assert result["uuid"] == new.uniqueId().toString().strip("{}")


@pytest.mark.parametrize("params", [
    {"type": "paintlayer"},
    {"type": "paintlayer", "position": "bottom"},
])
def test_expiry_while_preparing_node_prevents_first_write(monkeypatch, params, tmp_path):
    now = 1.0
    monkeypatch.setattr(protocol, "monotonic", lambda: now)
    ops, doc, layer = setup()
    doc._selection = original = FakeSelection(1, 2, 3, 4)
    create = FakeDocument.createNode

    def slow_create(document, name, kind):
        nonlocal now
        node = create(document, name, kind)
        now = 3.0
        return node

    monkeypatch.setattr(FakeDocument, "createNode", slow_create)
    data = tmp_path / "in.bin"
    data.write_bytes(RED)
    params["pixels"] = {**FORMAT, "path": str(data), "x": 0, "y": 0, "width": 1, "height": 1}
    with pytest.raises(OpError, match="0 confirmed") as error:
        ops["node.create"]({"name": "New", **params}, deadline_mono=2.0)
    assert error.value.code == protocol.TIMEOUT and now == 3.0
    assert doc.rootNode().childNodes() == [layer] and not layer.childNodes()
    assert doc.selection() is original and not doc.calls and not doc.stack.done


def test_create_rejects_a_wrong_pixel_byte_count(tmp_path):
    ops, doc, _ = setup()
    src = tmp_path / "in.bin"
    src.write_bytes(RED * 5)
    with pytest.raises(OpError) as e:
        ops["node.create"]({"type": "paintlayer", "name": "x",
                            "pixels": {**FORMAT, "path": str(src), "x": 0, "y": 0, "width": 3, "height": 2}})
    assert e.value.code == protocol.INVALID_PARAMS
    assert doc.calls == []


def test_create_above_a_mask_is_rejected():
    ops, doc, layer = setup()
    mask = FakeNode("m", "filtermask", uuid="mask")
    layer.addChildNode(mask, None)
    doc.calls.clear()
    with pytest.raises(OpError) as e:
        ops["node.create"]({"type": "paintlayer", "name": "x", "above": "m"})
    assert e.value.code == protocol.INVALID_PARAMS and doc.calls == []


def test_create_above_missing_layer_adds_nothing():
    ops, doc, _ = setup()
    with pytest.raises(OpError) as e:
        ops["node.create"]({"type": "paintlayer", "name": "x", "above": "nope"})
    assert e.value.code == protocol.NODE_NOT_FOUND and doc.calls == []


def test_missing_pixel_file_and_unwritable_out_path(tmp_path):
    ops, _, _ = setup()
    missing = str(tmp_path / "nope.bin")
    with pytest.raises(OpError) as e:
        ops["node.create"]({"type": "paintlayer", "name": "x",
                            "pixels": {**FORMAT, "path": missing, "x": 0, "y": 0, "width": 1, "height": 1}})
    assert e.value.code == protocol.INVALID_PARAMS and missing in e.value.message
    bad = str(tmp_path / "no-dir" / "px.bin")
    with pytest.raises(OpError) as e:
        ops["node.read_pixels"]({"out_path": bad})
    assert e.value.code == protocol.INVALID_PARAMS and bad in e.value.message


@pytest.mark.parametrize('node_type', ['filllayer', 'vectorlayer'])
def test_unsupported_node_types_reject_without_creating_any_node(node_type):
    ops, doc, _ = setup()
    doc.createNode = lambda *args: pytest.fail('unsupported types must not create a node')
    with pytest.raises(OpError) as error:
        ops['node.create']({'type': node_type, 'name': 'forbidden'})
    assert error.value.code == protocol.INVALID_PARAMS and doc.calls == []


@pytest.mark.parametrize("depth,size,bpp,order", [
    ("U8", (8193, 8192), 4, "BGRA"),
    ("F32", (6000, 4000), 16, "RGBA"),
])
def test_oversize_layer_and_seed_reject_before_native_read_or_file_access(tmp_path, depth, size, bpp, order):
    color = ("RGBA", depth, SRGB[2])
    ops, doc, layer = setup(color=color, bounds=(-32, -16, *size), pixels=b'')
    output = tmp_path / "data.bin"
    with pytest.raises(OpError) as error:
        ops['node.read_pixels']({'out_path': str(output)})
    assert error.value.code == protocol.UNSUPPORTED_OPERATION
    assert layer.projection_reads == 0 and doc.wait_calls == 0
    assert not output.exists()
    doc.createNode = lambda *args: pytest.fail("oversize seed reached native creation")
    with pytest.raises(OpError) as seed:
        ops["node.create"]({"type": "paintlayer", "name": "Too big", "pixels": {
            **FORMAT, "color_depth": depth, "channel_order": order, "bytes_per_pixel": bpp,
            "path": str(output), "x": -32, "y": -16, "width": size[0], "height": size[1],
        }})
    assert seed.value.code == protocol.UNSUPPORTED_OPERATION and not doc.calls


def test_read_pixels_clips_signed_roi_before_the_budget_and_returns_its_origin(tmp_path):
    ops, _, layer = setup(color=("RGBA", "F32", SRGB[2]), bounds=(-4, -2, 6000, 4000))
    reads = []
    pixels = bytes(range(32))
    layer.projectionPixelData = lambda *area: reads.append(area) or QByteArray(pixels)
    params = {"out_path": str(tmp_path / "roi.bin"), "region": {"x": -5, "y": -3, "width": 3, "height": 2}}
    meta = ops["node.read_pixels"](params)
    assert tuple(meta[key] for key in ("x", "y", "width", "height")) == (-4, -2, 2, 1)
    assert reads == [(-4, -2, 2, 1)] and (tmp_path / "roi.bin").read_bytes() == pixels
    with pytest.raises(OpError) as error:
        ops["node.read_pixels"]({**params, "region": {"x": -5, "y": -3, "width": 1, "height": 2}})
    assert error.value.code == protocol.INVALID_PARAMS and len(reads) == 1


@pytest.mark.parametrize('depth,size,order', [('U8',4,'BGRA'), ('U16',8,'BGRA'), ('F16',8,'RGBA'), ('F32',16,'RGBA')])
def test_native_depth_and_negative_bounds_are_preserved(tmp_path, depth, size, order):
    color = ('RGBA', depth, 'native-profile')
    ops, _, _ = setup(color=color, bounds=(-5,-6,2,1), pixels=bytes(range(size * 2)))
    meta = ops['node.read_pixels']({'out_path': str(tmp_path / 'src.bin')})
    result = ops['node.create']({'type': 'paintlayer', 'name': 'new', 'above': meta['uuid'],
        'pixels': {**meta, 'path': str(tmp_path / 'src.bin')}})
    assert (meta['x'],meta['y'],meta['channel_order'],meta['bytes_per_pixel']) == (-5,-6,order,size)
    assert result['undo_steps'] == 1


def test_new_layer_goes_into_source_group_and_becomes_active(tmp_path):
    group = FakeNode('group', 'grouplayer', uuid='group')
    source = FakeNode('source', uuid='source', pixels=RED * 2, bounds=(-1,2,2,1))
    group.addChildNode(source, None)
    doc = FakeDocument(layers=[group], active_node=source)
    ops = make_ops(single_document(doc))
    data = tmp_path / 'data.bin'
    data.write_bytes(RED * 2)
    ops['node.create']({'type':'paintlayer','name':'result','above':'source',
        'pixels':{**FORMAT,'path':str(data),'x':-1,'y':2,'width':2,'height':1}})
    new = group.childNodes()[1]
    assert group.childNodes()[0] is source and doc.activeNode() is new
    assert new.written_in_tree is False and new.pixels == source.pixels


@pytest.mark.parametrize("placement", [{"above": "group"}, {"position": "bottom"}])
def test_seeded_paint_layer_accepts_group_anchor_or_bottom(tmp_path, placement):
    group = FakeNode("group", "grouplayer", uuid="group")
    portrait = FakeNode("portrait", uuid="portrait")
    doc = FakeDocument(layers=[group, portrait], active_node=group)
    ctx = make_context(single_document(doc))
    data = tmp_path / "data.bin"
    data.write_bytes(RED)
    result = build_ops(ctx)["node.create"]({"type": "paintlayer", "name": "new", **placement,
        "pixels": {**FORMAT, "path": str(data), "x": -1, "y": 2, "width": 1, "height": 1}})
    new = doc.activeNode()
    assert new.pixels == RED and new.written_in_tree is False
    if "position" in placement:
        assert doc.rootNode().childNodes() == [new, group, portrait]
        assert result["undo_steps"] == len(doc.stack.done) == 2
    else:
        assert doc.rootNode().childNodes() == [group, new, portrait]
        assert result["undo_steps"] == len(doc.stack.done) == 1


@pytest.mark.parametrize("blocked_by", ["dual", "cursor", "budget"])
def test_bottom_paint_preflights_before_native_creation(blocked_by, tmp_path):
    layer = FakeNode("Layer")
    doc = FakeDocument(layers=[layer], active_node=layer)
    app = single_document(doc)
    window = app.windows()[0]
    if blocked_by == "dual":
        window._views.append(FakeView(doc))
    elif blocked_by == "cursor":
        window.findChildren = lambda model: []
    creates = []
    create = doc.createNode
    doc.createNode = lambda *args: creates.append(args) or create(*args)
    ctx = make_context(app)
    op = build_ops(ctx)["node.create"]
    params = {"type": "paintlayer", "name": "New", "position": "bottom"}
    data = tmp_path / "in.bin"
    data.write_bytes(RED)
    params["pixels"] = {**FORMAT, "path": str(data), "x": 0, "y": 0, "width": 1, "height": 1}
    with pytest.raises(OpError) as error:
        if blocked_by == "budget":
            op(params, deadline_mono=0)
        else:
            op(params)
    assert error.value.code == (protocol.TIMEOUT if blocked_by == "budget" else protocol.OPERATION_FAILED)
    assert not (creates or doc.calls or doc.stack.done or window.shown)
    assert not ctx.documents.history.for_document(ctx.documents.id_for(doc)).undo


def test_read_pixels_merged_reads_root_projection_and_rejects_layer(tmp_path):
    layer = FakeNode("Photo", uuid=LAYER_UUID, bounds=(0, 0, 4, 2), pixels=RED * 8)
    doc = FakeDocument(width=4, height=2, layers=[layer], active_node=layer)
    # Distinct per-pixel composite bytes on root
    composite = b"".join(bytes((i, 10, 20, 255)) for i in range(8))
    doc.rootNode().pixels = composite
    ops = make_ops(single_document(doc))

    out = tmp_path / "merged.bin"
    meta = ops["node.read_pixels"]({"out_path": str(out), "merged": True})
    assert out.read_bytes() == composite
    assert meta["uuid"] == "root" and meta["name"] == "merged"
    assert (meta["x"], meta["y"], meta["width"], meta["height"]) == (0, 0, 4, 2)
    assert doc.rootNode().projection_reads == 1 and layer.projection_reads == 0
    assert doc.wait_calls == 0

    roi_out = tmp_path / "merged-roi.bin"
    roi_meta = ops["node.read_pixels"]({
        "out_path": str(roi_out), "merged": True,
        "region": {"x": 2, "y": 1, "width": 5, "height": 5},
    })
    assert (roi_meta["x"], roi_meta["y"], roi_meta["width"], roi_meta["height"]) == (2, 1, 2, 1)
    assert roi_out.read_bytes() == composite[6 * 4:8 * 4]

    with pytest.raises(OpError) as err_layer:
        ops["node.read_pixels"]({"out_path": str(out), "merged": True, "layer": "Photo"})
    assert err_layer.value.code == protocol.INVALID_PARAMS

    with pytest.raises(OpError) as err_non_overlap:
        ops["node.read_pixels"]({
            "out_path": str(out), "merged": True,
            "region": {"x": 10, "y": 0, "width": 2, "height": 2},
        })
    assert err_non_overlap.value.code == protocol.INVALID_PARAMS


def test_read_pixels_accepts_group_clone_fill_layers_and_rejects_mask(tmp_path):
    group = FakeNode("Group", "grouplayer", uuid="group", bounds=(1, 1, 2, 1), pixels=RED * 2)
    empty_group = FakeNode("EmptyGroup", "grouplayer", uuid="empty-group", bounds=(0, 0, 0, 0))
    clone = FakeNode("Clone", "clonelayer", uuid="clone", bounds=(0, 0, 2, 1), pixels=RED * 2)
    fill = FakeNode("Fill", "filllayer", uuid="fill", bounds=(0, 0, 2, 1), pixels=RED * 2)
    tmask = FakeNode("TMask", "transparencymask", uuid="tmask", bounds=(0, 0, 2, 1))
    fmask = FakeNode("FMask", "filtermask", uuid="fmask", bounds=(0, 0, 2, 1))
    doc = FakeDocument(
        width=8, height=8,
        layers=[group, empty_group, clone, fill, tmask, fmask],
        active_node=group,
    )
    ops = make_ops(single_document(doc))

    for uuid, expected_bounds in (("group", (1, 1, 2, 1)), ("clone", (0, 0, 2, 1)), ("fill", (0, 0, 2, 1))):
        out = tmp_path / f"{uuid}.bin"
        meta = ops["node.read_pixels"]({"out_path": str(out), "layer": uuid})
        assert meta["uuid"] == uuid
        assert (meta["x"], meta["y"], meta["width"], meta["height"]) == expected_bounds
        assert out.read_bytes() == RED * 2

    with pytest.raises(OpError) as err_empty:
        ops["node.read_pixels"]({"out_path": str(tmp_path / "empty.bin"), "layer": "empty-group"})
    assert err_empty.value.code == protocol.INVALID_PARAMS

    for rejected in ("tmask", "fmask", "root"):
        with pytest.raises(OpError) as err_bad:
            ops["node.read_pixels"]({"out_path": str(tmp_path / f"{rejected}.bin"), "layer": rejected})
        assert err_bad.value.code == protocol.UNSUPPORTED_OPERATION


@pytest.mark.parametrize("symlink", [False, True])
def test_read_pixels_confines_output_to_cache_and_rejects_symlinks(monkeypatch, tmp_path, make_symlink, assert_private, symlink):
    cache = tmp_path / "cache"
    (cache / "pixels").mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(cache))
    layer = FakeNode("Layer", bounds=(0, 0, 40, 20), pixels=b"\x00" * (40 * 20 * 4))
    doc = FakeDocument(width=40, height=20, layers=[layer], active_node=layer)
    ops = make_ops(single_document(doc), confine_cache_paths=True)
    outside = tmp_path / "outside.bin"
    with pytest.raises(OpError) as err:
        ops["node.read_pixels"]({"out_path": str(outside)})
    assert err.value.code == protocol.INVALID_PARAMS and not outside.exists()
    if symlink:
        link = cache / "pixels" / "link.bin"
        make_symlink(link, outside)
        with pytest.raises(OpError) as err:
            ops["node.read_pixels"]({"out_path": str(link)})
        assert err.value.code == protocol.INVALID_PARAMS
    inside = cache / "pixels" / "ok.bin"
    meta = ops["node.read_pixels"]({"out_path": str(inside)})
    assert meta["width"] == 40
    assert_private(inside, 0o600)


@pytest.mark.parametrize("depth,code,gray,linear,alpha", [
    ("U16", "H", 32896, 14146, 1),
    ("F32", "f", 0.501960813999176, 0.21585412323474884, 2**-22),
])
def test_create_from_srgb_converts_before_attachment(tmp_path, depth, code, gray, linear, alpha):
    ops, doc, _ = setup(color=("RGBA", depth, "sRGB-elle-V2-g10.icc"))
    path = tmp_path / "source"
    data = struct.pack("<4" + code, gray, gray, gray, alpha)
    path.write_bytes(data)
    meta = {**FORMAT, "color_depth": depth, "channel_order": "BGRA" if depth == "U16" else "RGBA",
            "path": str(path), "x": 0, "y": 0, "width": 1, "height": 1, "bytes_per_pixel": len(data)}
    params = {"type": "paintlayer", "name": "Imported", "pixels": meta}
    with pytest.raises(OpError, match="profile"):
        ops["node.create"](params)
    assert not doc.calls
    result = ops["node.create"]({**params, "convert_from_srgb": True})
    assert result["undo_steps"] == 1 and doc.stack.done == ["Add Layer"]
    assert doc.activeNode().pixels == struct.pack("<4" + code, linear, linear, linear, alpha)


@pytest.mark.parametrize("mode", ["missing", "jump", "stale", "throw", "false_success", "reject"])
def test_source_mask_preserves_first_attachment(tmp_path, monkeypatch, mode):
    import sys
    from types import SimpleNamespace
    from krita_relay_bridge.ops import pixels, undo
    from .fakes import Selection

    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=Selection))
    ops, doc, layer = setup()
    path = tmp_path / "in.bin"
    path.write_bytes(RED)
    if mode == "missing":
        monkeypatch.setattr(undo, "native_history", lambda app, target: None)
    if mode == "jump":
        add = doc.rootNode().addChildNode

        def extra(*args):
            ok = add(*args)
            doc.stack.push("User stroke")
            return ok

        doc.rootNode().addChildNode = extra
    if mode == "stale":
        insert = pixels.insert_node

        def stale(*args, **kwargs):
            insert(*args, **kwargs)
            raise OpError("STALE_SOURCE", "changed", details={
                "outcome": "not_applied", "phase": "recheck_source_mask",
            })

        monkeypatch.setattr(pixels, "insert_node", stale)
    attempts = []

    def attach(mask, anchor):
        attempts.append(mask.type())
        if mode == "throw":
            raise RuntimeError("private path in host error")
        return mode == "false_success"

    layer.addChildNode = attach
    with pytest.raises(OpError) as caught:
        ops["node.create"]({"type": "maskedcopy", "name": "copy", "above": LAYER_UUID,
                            "pixels": {**FORMAT, "path": str(path), "x": 5, "y": 6, "width": 1, "height": 1}})
    d = caught.value.details
    assert attempts == ([] if mode == "stale" else ["transparencymask"])
    assert not layer.childNodes() and "private path" not in caught.value.message
    assert d["outcome"] == "partial" and d["last_action_unknown"] is (mode in ("throw", "false_success"))
    assert d["created_uuids"] == [doc.activeNode().uniqueId().toString().strip("{}")]
    assert d["confirmed_undo_steps"] == int(mode not in ("missing", "jump"))
    assert d["undo_steps_unknown"] is (mode not in ("stale", "reject"))
    assert d["phase"] == ("recheck_source_mask" if mode == "stale" else "attach_source_mask")


def test_guard_records_clipped_native_read_once(tmp_path):
    ops, doc, layer = setup(bounds=(-1, 6, 2, 1))
    doc._selection = FakeSelection(-1, 6, 2, 1, default_pixel=255)
    doc._selection.mask = bytes((64, 192))
    request = {"out_path": str(tmp_path / "read"), "layer": LAYER_UUID,
               "selection_path": str(tmp_path / "sel"), "guard_source": True,
               "region": {"x": -3, "y": 6, "width": 3, "height": 1}}
    meta = ops["node.read_pixels"](request)
    guard = meta["source_guard"]
    assert guard == json.loads(json.dumps(guard))
    assert guard["region"] == [-1, 6, 1, 1] and guard["canvas"] == [64, 16]
    assert guard["document_id"] == meta["document_id"] and guard["layer_uuid"] == LAYER_UUID
    assert guard["parents"][0]["uuid"] == "root" and guard["frame"] == 0
    assert guard["color"] == list(SRGB)
    assert guard["projection"] == hashlib.sha256(RED).hexdigest()
    assert guard["selection"] == {"bounds": [-1, 6, 2, 1], "outside": 255,
                                  "digest": hashlib.sha256(bytes((64,))).hexdigest()}
    assert layer.projection_reads == 1 and doc.wait_calls == 0
    assert "source_guard" not in ops["node.read_pixels"]({"out_path": request["out_path"]})


def test_guard_records_no_snapshot_for_short_exterior_read(tmp_path, monkeypatch):
    ops, doc, _ = setup()
    doc._selection = sel = FakeSelection(5, 6, 2, 1)
    read = sel.pixelData

    def read_inside_only(x, y, w, h):
        return b"" if (x, y) == (4, 5) else read(x, y, w, h)

    monkeypatch.setattr(sel, "pixelData", read_inside_only)
    with pytest.raises(OpError) as caught:
        ops["node.read_pixels"]({"out_path": str(tmp_path / "read"), "layer": LAYER_UUID,
                                 "selection_path": str(tmp_path / "sel"), "guard_source": True})
    assert caught.value.code == protocol.OPERATION_FAILED and not doc.calls


@pytest.mark.parametrize("params", [
    {"layer": LAYER_UUID, "guard_source": 1}, {"merged": True}, {"layer": "Photo"}, {},
])
def test_guard_requires_explicit_uuid_before_native_read(tmp_path, params):
    ops, doc, layer = setup()
    with pytest.raises(OpError) as caught:
        ops["node.read_pixels"]({"out_path": str(tmp_path / "read"), "guard_source": True, **params})
    assert caught.value.code == protocol.INVALID_PARAMS
    assert not doc.rootNode().projection_reads and not layer.projection_reads


@pytest.mark.parametrize("change", [
    "pixel", "weights", "exterior", "removed_selection", "parent_lock", "frame",
    "reopen", "same_name", "opacity", "profile", "canvas", "hidden", "blend",
    "inherit_alpha", "parent_alpha",
])
def test_guard_rejects_changed_input(tmp_path, change):
    from krita_relay_bridge.ops.source_guard import resolve_guard

    layer = FakeNode("Photo", uuid=LAYER_UUID, bounds=(5, 6, 2, 1), pixels=RED * 2)
    group = FakeNode("G", "grouplayer", children=[layer])
    doc = FakeDocument(layers=[group], active_node=layer)
    app = single_document(doc)
    ctx = make_context(app)
    doc._selection = sel = FakeSelection(5, 6, 2, 1)
    sel.mask = bytes((64, 192))
    guard = build_ops(ctx)["node.read_pixels"]({
        "out_path": str(tmp_path / "read"), "layer": LAYER_UUID, "guard_source": True,
        "selection_path": str(tmp_path / "sel")})["source_guard"]
    assert resolve_guard(ctx, guard) == (doc, layer)
    if change == "pixel":
        layer.pixels = bytes(4) + RED
    elif change == "weights":
        sel.mask = bytes((192, 64))
    elif change == "exterior":
        sel.default_pixel = 255
    elif change == "removed_selection":
        doc._selection = None
    elif change == "parent_lock":
        group._locked = True
    elif change == "frame":
        doc._frame = 7
    elif change == "reopen":
        replacement = FakeDocument(name=doc.name())
        replacement._file_name = guard["document_id"]
        app.docs, app.active, app._windows = [replacement], replacement, []
        doc.closed = True
    elif change == "same_name":
        layer._uuid, layer._name = "new-id", LAYER_UUID
    elif change == "opacity":
        layer._opacity = 254
    elif change == "profile":
        doc._color = ("RGBA", "U8", "other.icc")
    elif change == "canvas":
        doc._w += 1
    elif change == "hidden":
        layer._visible = False
    elif change == "blend":
        layer._blending = "multiply"
    elif change == "inherit_alpha":
        layer._inherit_alpha = True
    elif change == "parent_alpha":
        group._inherit_alpha = True
    with pytest.raises(OpError) as caught:
        resolve_guard(ctx, guard)
    assert caught.value.code == protocol.STALE_SOURCE
    assert caught.value.details["outcome"] == "not_applied"
    assert not doc.calls and not doc.stack.done


def test_guard_reuses_only_confirmed_bytes_for_patch_checks(tmp_path):
    from krita_relay_bridge.ops.source_guard import resolve_guard

    layer = FakeNode("Photo", uuid=LAYER_UUID, bounds=(5, 6, 2, 1), pixels=RED * 2)
    sel = FakeSelection(5, 6, 2, 1)
    sel.mask = bytes((64, 192))
    doc = FakeDocument(layers=[layer], active_node=layer, selection=sel)
    ctx = make_context(single_document(doc))
    guard = build_ops(ctx)["node.read_pixels"]({
        "out_path": str(tmp_path / "read"), "layer": LAYER_UUID, "guard_source": True,
        "selection_path": str(tmp_path / "sel")})["source_guard"]
    checked = []

    def reject(data, weights):
        checked.append((data, weights))
        raise OpError(protocol.INVALID_PARAMS, "Patch does not match source")

    with pytest.raises(OpError) as caught:
        resolve_guard(ctx, guard, check_patch=reject)
    assert caught.value.code == protocol.INVALID_PARAMS
    assert checked == [(RED * 2, sel.mask)] and layer.projection_reads == 2
    sel.mask = bytes((192, 64))
    with pytest.raises(OpError) as caught:
        resolve_guard(ctx, guard, check_patch=reject)
    assert caught.value.code == protocol.STALE_SOURCE and len(checked) == 1
    assert not doc.calls


def _patch(ops, tmp_path, kind="paintlayer"):
    path = tmp_path / "patch"
    meta = ops["node.read_pixels"]({"out_path": str(path), "guard_source": True, "layer": LAYER_UUID})
    return {"type": kind, "name": "Adjusted", "above": LAYER_UUID,
            "document_id": meta["document_id"], "source_guard": meta["source_guard"],
            "pixels": {**FORMAT, "path": str(path), "x": 5, "y": 6, "width": 2, "height": 1}}


def test_patch_last_check_after_preparing_layer(tmp_path, monkeypatch):
    ops, doc, layer = setup()
    request = _patch(ops, tmp_path)
    create = doc.createNode

    def disturb(name, kind):
        node = create(name, kind)
        layer.pixels = RED + bytes(4)
        return node

    monkeypatch.setattr(doc, "createNode", disturb)
    with pytest.raises(OpError) as caught:
        ops["node.create_patch"](request)
    assert caught.value.code == protocol.STALE_SOURCE
    assert caught.value.details["outcome"] == "not_applied"
    assert doc.rootNode().childNodes() == [layer] and not doc.stack.done


@pytest.mark.parametrize("changed", ["source", "result", "position", "same_name"])
def test_patch_stops_before_second_attachment(tmp_path, monkeypatch, changed):
    import sys
    from types import SimpleNamespace
    from .fakes import Selection

    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=Selection))
    ops, doc, layer = setup()
    request = _patch(ops, tmp_path, "maskedcopy")
    from krita_relay_bridge.ops import pixels
    insert = pixels.insert_node

    def disturb(*args, **kwargs):
        result = insert(*args, **kwargs)
        if changed == "position":
            doc.rootNode()._children.reverse()
        elif changed == "same_name":
            node = doc.rootNode().childNodes()[1]
            node._name, node._uuid = result["uuid"], "replacement"
        else:
            nodes = doc.rootNode().childNodes()
            nodes[int(changed == "result")].pixels = bytes(4) + RED
        return result

    monkeypatch.setattr(pixels, "insert_node", disturb)
    with pytest.raises(OpError) as caught:
        ops["node.create_patch"](request)
    details = caught.value.details
    assert details["outcome"] == "partial" and not layer.childNodes()
    assert len(details["created_uuids"]) == len(doc.stack.done) == 1
    assert caught.value.code == protocol.STALE_SOURCE
    assert details["phase"] == "recheck_source_mask" and not details["last_action_unknown"]


@pytest.mark.parametrize("bad", [
    "missing", "outside", "position", "huge", "wrong_id", "convert", "overflow", "u16_budget",
])
def test_patch_checks_shape_before_native_read(tmp_path, bad):
    ops, doc, layer = setup()
    request = _patch(ops, tmp_path)
    if bad == "missing":
        del request["source_guard"]
    if bad == "outside":
        request["pixels"]["x"] -= 1
    if bad == "position":
        request["position"] = "bottom"
    if bad == "huge":
        request["source_guard"]["region"][2] = 2**30
    if bad == "wrong_id":
        request["above"] = "Photo"
    if bad == "convert":
        request["convert_from_srgb"] = True
    if bad == "overflow":
        request["source_guard"]["region"][0] = request["pixels"]["x"] = 2**31 - 1
    if bad == "u16_budget":
        request["source_guard"]["region"][2:] = [8192, 4097]
        request["source_guard"]["color"][1] = "U16"
    with pytest.raises(OpError) as caught:
        ops["node.create_patch"](request)
    assert caught.value.code in (protocol.INVALID_PARAMS, protocol.UNSUPPORTED_OPERATION)
    assert caught.value.details["outcome"] == "not_applied"
    assert not doc.calls and layer.projection_reads == 1


def test_patch_allows_subregion_and_keeps_legacy_metadata(tmp_path):
    ops, doc, layer = setup()
    request = _patch(ops, tmp_path)
    request["pixels"].update(x=6, width=1)
    (tmp_path / "patch").write_bytes(RED)
    result = ops["node.create_patch"](request)
    assert result["undo_steps"] == 1 and "source_guard" not in result
    assert layer.projection_reads == 2 and len(doc.stack.done) == 1


def test_patch_checks_signed_u16_twice_and_ignores_unused_selection(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from .fakes import Selection

    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=Selection))
    data = bytes(range(16))
    ops, doc, layer = setup(color=("RGBA", "U16", SRGB[2]), bounds=(-5, -6, 2, 1), pixels=data)
    doc._selection = FakeSelection(-5, -6, 2, 1)
    request = _patch(ops, tmp_path, "maskedcopy")
    assert request["source_guard"]["selection"] is None and not doc._selection.pixel_reads
    assert request["source_guard"]["projection"] == hashlib.sha256(data).hexdigest()
    request["pixels"].update(color_depth="U16", bytes_per_pixel=8, x=-5, y=-6)
    doc._selection = None
    result = ops["node.create_patch"](request)
    assert layer.projection_reads == 3 and doc.activeNode().pixels == data
    assert result["undo_steps"] == len(doc.stack.done) == 2
    assert result["source_mask"] == layer.childNodes()[0].uniqueId().toString().strip("{}")


def test_guard_cost(monkeypatch, tmp_path):
    import os
    from statistics import median
    from time import perf_counter

    full = os.getenv("KRITA_RELAY_GUARD_BENCH") == "1"
    sizes = (1024, 4096, 256) if full else (16, 32, 4)
    for name, size in zip(("1K", "4K", "selection"), sizes):
        side = sizes[1] if name == "selection" else size
        data = RED * (size * size)
        layer = FakeNode("Photo", uuid=LAYER_UUID, bounds=(0, 0, side, side))
        doc = FakeDocument(width=side, height=side, layers=[layer], active_node=layer)
        ctx = make_context(single_document(doc))
        ops = build_ops(ctx)
        request = {"layer": LAYER_UUID, "guard_source": True, "out_path": str(tmp_path / "data")}
        if name == "selection":
            doc._selection = FakeSelection(0, 0, size, size)
            request.update(selection_path=str(tmp_path / "sel"),
                           region=dict(x=0, y=0, width=size, height=size))
        reads = []

        def projection(x, y, w, h):
            assert (x, y, w, h) == (0, 0, size, size)
            reads.append(len(data))
            return data

        monkeypatch.setattr(layer, "projectionPixelData", projection)
        guard = ops["node.read_pixels"](request)["source_guard"]
        assert reads == [len(data)]
        from krita_relay_bridge.ops.source_guard import resolve_guard

        times = []
        for _ in range(5):
            start = perf_counter()
            resolve_guard(ctx, guard)
            times.append((perf_counter() - start) * 1000)
        assert reads[1:] == [4 * size * size] * 5
        if name == "selection":
            assert doc._selection.pixel_reads == [(0, 0, size, size), (-1, -1, 1, 1)] * 6
        print(name, "projection_bytes_per_check", reads[1], "median_ms", round(median(times), 3))


@pytest.mark.parametrize("crop,default,expected", [
    (True, 0, [-2, -1, 2, 1]), (False, 0, [-2, -1, 4, 1]),
    (True, 255, [-2, -1, 4, 1]), (True, 64, [-2, -1, 4, 1]),
])
def test_selection_read_scope(tmp_path, crop, default, expected):
    ops, doc, _ = setup(bounds=(-2, -1, 4, 1), pixels=RED * 4)
    doc._selection = FakeSelection(-3, -1, 3, 1, default_pixel=default)
    req = dict(layer=LAYER_UUID, out_path=str(tmp_path / "src.bin"),
               selection_path=str(tmp_path / "sel.bin"), guard_source=True)
    if crop:
        req["crop_to_selection"] = True
    meta = ops["node.read_pixels"](req)
    assert [meta[k] for k in ("x", "y", "width", "height")] == expected
    assert meta["source_guard"]["region"] == expected
    assert (tmp_path / "sel.bin").read_bytes() == bytes([255, 255] + [default] * (expected[2] - 2))


def test_selection_read_uncertain_exterior_preserves_explicit_region(tmp_path, monkeypatch):
    ops, doc, _ = setup(bounds=(-4, -3, 6, 1), pixels=RED * 6)
    doc._selection = sel = FakeSelection(-3, -3, 2, 1)
    read = sel.pixelData
    calls = []

    def uncertain(*area):
        calls.append(area)
        return b"" if len(calls) == 1 else read(*area)

    monkeypatch.setattr(sel, "pixelData", uncertain)
    req = dict(layer=LAYER_UUID, out_path=str(tmp_path / "src.bin"), guard_source=True,
               selection_path=str(tmp_path / "sel.bin"), crop_to_selection=True,
               region=dict(x=-2, y=-3, width=5, height=1))
    assert ops["node.read_pixels"](req)["source_guard"]["region"] == [-2, -3, 4, 1]
    assert (tmp_path / "sel.bin").read_bytes() == bytes([255, 0, 0, 0])
    assert ops["node.read_pixels"](req)["source_guard"]["region"] == [-2, -3, 1, 1]


def test_selection_read_budget(tmp_path):
    ops, doc, layer = setup(bounds=(0, 0, 9000, 9000), pixels=RED)
    req = dict(layer=LAYER_UUID, out_path=str(tmp_path / "src.bin"),
               selection_path=str(tmp_path / "sel.bin"), guard_source=True, crop_to_selection=True)
    doc._selection = FakeSelection(8, 10, 1, 1)
    assert ops["node.read_pixels"](req)["source_guard"]["region"] == [8, 10, 1, 1]
    doc._selection = FakeSelection(9001, 0, 1, 1)
    with pytest.raises(OpError, match="no visible"):
        ops["node.read_pixels"](req)
    doc._selection.default_pixel = 255
    with pytest.raises(OpError) as exc:
        ops["node.read_pixels"](req)
    assert exc.value.code == protocol.UNSUPPORTED_OPERATION
    assert layer.projection_reads == 1


@pytest.mark.parametrize("fields", [
    {"crop_to_selection": 1}, {"crop_to_selection": True, "guard_source": True},
    {"crop_to_selection": True, "guard_source": False},
])
def test_selection_read_requires_explicit_safe_request(tmp_path, fields):
    ops, doc, layer = setup()
    doc._selection = FakeSelection(5, 6, 1, 1)
    req = dict(layer=LAYER_UUID, out_path=str(tmp_path / "src.bin"), **fields)
    if fields.get("guard_source") is not True:
        req["selection_path"] = str(tmp_path / "sel.bin")
    with pytest.raises(OpError) as exc:
        ops["node.read_pixels"](req)
    assert exc.value.code == protocol.INVALID_PARAMS and not layer.projection_reads


@pytest.mark.parametrize("fault", ["ok", "short", "long", "gray", "hole", "offset", "missing", "other_request",
                                   "legacy", "paintlayer", "maskedcopy", "outside", "symlink", "relative"])
def test_recolor_mask_protocol(tmp_path, monkeypatch, make_symlink, fault):
    import sys
    from types import SimpleNamespace
    from .fakes import Selection

    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=Selection))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path))
    work = tmp_path / "pixels" / "req-test"
    work.mkdir(parents=True, mode=0o700)
    layer = FakeNode("Photo", uuid=LAYER_UUID, bounds=(5, 6, 3, 1), pixels=bytes([0, 0, 255, 128]) * 2 + RED)
    doc = FakeDocument(layers=[layer], active_node=layer)
    ops = make_ops(single_document(doc), confine_cache_paths=True)
    meta = ops["node.read_pixels"](dict(layer=LAYER_UUID, guard_source=True,
                                        out_path=str(work / "src.bin")))
    dst, hide = work / "out.bin", work / "hide.bin"
    dst.write_bytes(bytes([0, 255, 0, 128]) + bytes(4) + bytes([0, 255, 0, 255]))
    hide.write_bytes({"short": bytes(2), "long": bytes(4), "gray": bytes([255, 128, 0]),
                      "hole": bytes([255, 255, 0])}.get(fault, bytes([255, 0, 0])))
    box = dict(x=5, y=6, width=3, height=1)
    params = dict(document_id=meta["document_id"], source_guard=meta["source_guard"],
                  above=LAYER_UUID, type="recolor_patch", name="Patch",
                  pixels={**FORMAT, **box, "path": str(dst), "sha256": hashlib.sha256(dst.read_bytes()).hexdigest()},
                  hide_mask={**box, "path": str(hide), "sha256": hashlib.sha256(hide.read_bytes()).hexdigest()})
    if fault == "offset":
        params["hide_mask"]["x"] += 1
    if fault == "missing":
        del params["hide_mask"]
    if fault in ("paintlayer", "maskedcopy"):
        params["type"] = fault
    if fault == "relative":
        params["hide_mask"]["path"] = hide.name
    if fault in ("outside", "other_request"):
        outside = (tmp_path if fault == "outside" else work.parent / "req-other") / "outside.bin"
        outside.parent.mkdir(exist_ok=True)
        outside.write_bytes(hide.read_bytes())
        params["hide_mask"]["path"] = str(outside)
    if fault == "symlink":
        link = work / "link.bin"
        make_symlink(link, hide)
        params["hide_mask"]["path"] = str(link)
    if fault != "ok":
        op = "node.create" if fault == "legacy" else "node.create_patch"
        with pytest.raises(OpError) as exc:
            ops[op](params)
        assert exc.value.code == protocol.INVALID_PARAMS
        assert exc.value.details["outcome"] == "not_applied"
        assert not doc.stack.done and not layer.childNodes() and doc.rootNode().childNodes() == [layer]
        return
    result = ops["node.create_patch"](params)
    mask, = layer.childNodes()
    assert bytes(mask.pixelData(4, 6, 5, 1)) == bytes([255, 0, 255, 255, 255])
    assert result["undo_steps"] == 2 and result["composite_check_required"]
    assert "style_unknown" in result["composite_risks"]


@pytest.mark.parametrize("fault", ["ok", "empty_mask", "hole", "reopen"])
def test_recolor_opaque_inverted_selection(tmp_path, fault):
    bounds = dict(x=-3, y=-1, width=3, height=1)
    layer = FakeNode("Photo", uuid=LAYER_UUID, bounds=(-3, -1, 3, 1), pixels=RED * 3)
    selection = FakeSelection(-2, -1, 1, 1, default_pixel=255)
    selection.mask = b"\x00"
    doc = FakeDocument(layers=[layer], active_node=layer, selection=selection)
    app = single_document(doc)
    ops = make_ops(app)
    meta = ops["node.read_pixels"](dict(layer=LAYER_UUID, guard_source=True, crop_to_selection=True,
                                        selection_path=str(tmp_path / "sel.bin"), out_path=str(tmp_path / "src.bin")))
    assert meta["source_guard"]["region"] == [-3, -1, 3, 1]
    assert (tmp_path / "sel.bin").read_bytes() == bytes([255, 0, 255])
    dst = tmp_path / "out.bin"
    green = bytes([0, 255, 0, 255])
    dst.write_bytes(green + (green if fault == "hole" else bytes(4)) + green)
    req = dict(document_id=meta["document_id"], source_guard=meta["source_guard"], above=LAYER_UUID,
               type="recolor_patch", name="Patch",
               pixels={**FORMAT, **bounds, "path": str(dst), "sha256": hashlib.sha256(dst.read_bytes()).hexdigest()})
    if fault == "empty_mask":
        hide = tmp_path / "hide.bin"
        hide.write_bytes(bytes(3))
        req["hide_mask"] = {**bounds, "path": str(hide), "sha256": hashlib.sha256(hide.read_bytes()).hexdigest()}
    if fault == "reopen":
        replacement = FakeDocument(name=doc.name())
        app.docs, app.active, app._windows = [replacement], replacement, []
        doc.closed = True
    if fault == "ok":
        result = ops["node.create_patch"](req)
        assert doc.activeNode().pixels == dst.read_bytes()
        assert result["undo_steps"] == len(doc.stack.done) == 1 and "source_mask" not in result
    else:
        with pytest.raises(OpError) as exc:
            ops["node.create_patch"](req)
        assert exc.value.code == (protocol.STALE_SOURCE if fault == "reopen" else protocol.INVALID_PARAMS)
        assert exc.value.details["outcome"] == "not_applied" and not doc.stack.done
    assert doc.selection() is selection and not selection.calls and not layer.childNodes()


@pytest.mark.parametrize("fault", ["pixels", "exterior"])
def test_recolor_checks_prepared_native_mask(monkeypatch, fault):
    import sys
    from types import SimpleNamespace
    from krita_relay_bridge.ops.pixels import _source_mask
    from .fakes import Selection

    class CorruptSelection(Selection):
        def invert(self):
            super().invert()
            if fault == "pixels":
                self.mask = bytes(2)
            else:
                self.default_pixel = 0

    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=CorruptSelection))
    _, doc, layer = setup()
    with pytest.raises(OpError) as exc:
        _source_mask(doc, layer, (5, 6, 2, 1), hide=bytes([255, 0]))
    assert exc.value.code == protocol.OPERATION_FAILED and not doc.stack.done


@pytest.mark.parametrize("kind", ["filterlayer", "filtermask"])
def test_composite_risks(kind):
    from krita_relay_bridge.ops.recolor import composite_risks
    layer = FakeNode("Photo")
    layer.layerStyleToAsl = lambda: ""
    group = FakeNode("Folder", "grouplayer", children=[layer, FakeNode("Blur", kind)])
    group.layerStyleToAsl = lambda: "<style/>"
    doc = FakeDocument(layers=[group, FakeNode("Clone", "clonelayer")])
    assert composite_risks(doc, layer) == ["clone", "filter", "style"]


def test_recolor_first_exchange_u16(tmp_path, monkeypatch):
    ops, doc, layer = setup(color=("RGBA", "U16", SRGB[2]), bounds=(0, 0, 4096, 4096), pixels=b"")
    doc._selection = FakeSelection(20, 30, 256, 256)
    calls = []

    def project(x, y, w, h):
        calls.append((x, y, w, h))
        assert (w, h) == (256, 256)
        return bytes(w * h * 8)

    monkeypatch.setattr(layer, "projectionPixelData", project)
    src, sel = tmp_path / "src.bin", tmp_path / "sel.bin"
    ops["node.read_pixels"](dict(layer=LAYER_UUID, guard_source=True, crop_to_selection=True,
                                 out_path=str(src), selection_path=str(sel)))
    assert calls == [(20, 30, 256, 256)]
    assert src.stat().st_size == 512 * 1024 == (4096 * 4096 * 8) // 256
    assert sel.stat().st_size == 64 * 1024


def test_patch_guard_passes_verified_projection_without_copying_entire_layer(tmp_path, monkeypatch):
    from krita_relay_bridge.ops.source_guard import resolve_guard

    class Projection(bytearray):
        def __bytes__(self):
            pytest.fail("The guard copied the full projection before validating blocks")

    layer = FakeNode("Photo", uuid=LAYER_UUID, bounds=(0, 0, 2, 1), pixels=RED * 2)
    ctx = make_context(single_document(FakeDocument(layers=[layer], active_node=layer)))
    guard = build_ops(ctx)["node.read_pixels"]({
        "out_path": str(tmp_path / "read"), "layer": LAYER_UUID, "guard_source": True})["source_guard"]
    projection = Projection(RED * 2)
    monkeypatch.setattr(layer, "projectionPixelData", lambda *args: projection)
    seen = []

    def verify(data, weights):
        assert isinstance(data, memoryview) and data.readonly and data.obj is projection
        assert data.format == "B" and weights is None
        seen.append(data.tobytes())

    resolve_guard(ctx, guard, check_patch=verify)
    assert seen == [RED * 2]
    projection.append(0)  # No exported view should survive the synchronous callback.
    projection.pop()
    projection[-1] ^= 1
    with pytest.raises(OpError) as error:
        resolve_guard(ctx, guard, check_patch=verify)
    assert error.value.code == protocol.STALE_SOURCE
    assert len(seen) == 1
