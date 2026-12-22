"""Real offscreen PyQt5 tests for bridge annotate.render op."""
from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import DEADLINE_OPS, OpError
from krita_relay_bridge.ops import build_ops, undo

from .fakes import SRGB, FakeDocument, FakeNode, FakeView, make_context, single_document

pytestmark = pytest.mark.usefixtures("qapp")


def _setup_doc(width=800, height=600, color=SRGB, layers=None, active_node=None):
    if layers is None:
        base = FakeNode("Background", uuid="bg-layer", bounds=(0, 0, width, height), color=color)
        layers = [base]
        active_node = active_node or base
    doc = FakeDocument(width=width, height=height, layers=layers, active_node=active_node, color=color)
    app = single_document(doc)
    ctx = make_context(app)
    return build_ops(ctx), doc, app, ctx


def _unpack_bgra_u8(raw: bytes, width: int, height: int):
    assert len(raw) == width * height * 4
    pixels = []
    for y in range(height):
        row = []
        for x in range(width):
            off = (y * width + x) * 4
            b, g, r, a = raw[off:off + 4]
            row.append((r, g, b, a))
        pixels.append(row)
    return pixels


def _alpha_stats(raw: bytes, width: int, height: int):
    grid = _unpack_bgra_u8(raw, width, height)
    nonzero = 0
    opaque = 0
    antialiased = 0
    max_alpha = 0
    border_nonzero = False
    for y, row in enumerate(grid):
        for x, (_, _, _, a) in enumerate(row):
            if a > 0:
                nonzero += 1
                max_alpha = max(max_alpha, a)
                if a == 255:
                    opaque += 1
                else:
                    antialiased += 1
                if x == 0 or y == 0 or x == width - 1 or y == height - 1:
                    border_nonzero = True
    return {
        "grid": grid,
        "nonzero": nonzero,
        "opaque": opaque,
        "antialiased": antialiased,
        "max_alpha": max_alpha,
        "border_nonzero": border_nonzero,
    }


def test_annotate_text_renders_non_empty_pixels_with_anchor_and_bubble_background():
    ops, doc, app, _ = _setup_doc()
    spec = {
        "text": "Callout",
        "x": 200,
        "y": 150,
        "anchor": "top_left",
        "font_size": 28,
        "color": "#FFFFFF",
        "background_color": "#112233CC",
        "padding": 10,
        "corner_radius": 8,
    }
    res = ops["annotate.render"]({"mode": "text", "name": "Callout", "spec": spec})

    assert res["undo_steps"] == 1
    assert res["undo_command"] == "Add Layer"
    assert res["width"] == 800 and res["height"] == 600
    assert res["name"] == "Callout"
    b = res["bounds"]
    assert b["width"] > 20 and b["height"] > 20
    # 2px AA margin around (200, 150) top-left anchor
    assert b["x"] == 198 and b["y"] == 148

    layer = doc.rootNode().childNodes()[-1]
    assert layer.type() == "paintlayer"
    assert layer.written_in_tree is False
    assert doc.activeNode() is layer
    assert (layer.bounds().x(), layer.bounds().y(), layer.bounds().width(), layer.bounds().height()) == (
        b["x"], b["y"], b["width"], b["height"]
    )
    assert app.created_documents == []

    stats = _alpha_stats(layer.pixels, b["width"], b["height"])
    assert stats["nonzero"] > 0
    assert not stats["border_nonzero"]
    # Corner pixel inside 2px margin / rounded corner should be transparent
    assert stats["grid"][0][0] == (0, 0, 0, 0)
    assert stats["grid"][2][2][3] == 0  # rounded corner clips outer pixel of bubble
    # Interior bubble background pixel near bottom-left padding area should reflect #112233CC
    # (straight alpha ~204, non-premultiplied RGB ~ (17, 34, 51))
    sample = stats["grid"][b["height"] - 6][b["width"] // 2]
    assert abs(sample[3] - 204) <= 2
    assert abs(sample[0] - 0x11) <= 2
    assert abs(sample[1] - 0x22) <= 2
    assert abs(sample[2] - 0x33) <= 2

    # Check center and bottom_right anchors relative to (200, 150)
    res_center = ops["annotate.render"]({
        "mode": "text", "name": "Center",
        "spec": {**spec, "anchor": "center"},
    })
    bc = res_center["bounds"]
    assert abs((bc["x"] + bc["width"] / 2.0) - 200) <= 1.0
    assert abs((bc["y"] + bc["height"] / 2.0) - 150) <= 1.0

    res_br = ops["annotate.render"]({
        "mode": "text", "name": "BottomRight",
        "spec": {**spec, "anchor": "bottom_right"},
    })
    bbr = res_br["bounds"]
    assert abs((bbr["x"] + bbr["width"]) - 202) <= 1.0
    assert abs((bbr["y"] + bbr["height"]) - 152) <= 1.0


def test_annotate_text_cjk_and_multiline_wrapping_with_outer_stroke():
    ops, doc, _, _ = _setup_doc()
    res = ops["annotate.render"]({
        "mode": "text",
        "name": "CJK",
        "spec": {
            "text": "中文标注 Label 123",
            "x": 50,
            "y": 60,
            "max_width": 140.0,
            "font_size": 32,
            "bold": True,
            "align": "center",
            "color": "#FFFFFF",
            "stroke_color": "#101010",
            "stroke_width": 3.0,
        },
    })
    b = res["bounds"]
    layer = doc.rootNode().childNodes()[-1]
    stats = _alpha_stats(layer.pixels, b["width"], b["height"])

    assert not stats["border_nonzero"]
    assert stats["nonzero"] > 500
    assert stats["opaque"] > 100
    assert stats["antialiased"] > 50
    # Must wrap into >= 2 lines so height > single-line font_size + padding
    assert b["height"] >= 55
    # Must respect max_width (+ stroke/AA margin)
    assert b["width"] <= 165

    dark_stroke = 0
    white_fill = 0
    for row in stats["grid"]:
        for r, g, b_ch, a in row:
            if a == 255:
                if r >= 220 and g >= 220 and b_ch >= 220:
                    white_fill += 1
                elif r <= 40 and g <= 40 and b_ch <= 40:
                    dark_stroke += 1
    assert white_fill > 100
    assert dark_stroke > 100

    # Stroke color / width mismatch must reject pre-write
    before_count = len(doc.rootNode().childNodes())
    with pytest.raises(OpError) as err:
        ops["annotate.render"]({
            "mode": "text",
            "name": "BadStroke",
            "spec": {"text": "Hi", "x": 10, "y": 10, "stroke_width": 2.0},
        })
    assert err.value.code == protocol.INVALID_PARAMS
    assert len(doc.rootNode().childNodes()) == before_count


def test_annotate_shape_renders_rect_and_arrow_and_batch_items():
    ops, doc, _, _ = _setup_doc()
    single_specs = [
        {"kind": "rect", "rect": {"x": 20, "y": 30, "width": 80, "height": 50},
         "corner_radius": 10, "stroke_color": "#FF3B30", "stroke_width": 4, "fill_color": "#00AAFF80"},
        {"kind": "arrow", "from_point": {"x": 30, "y": 100}, "to_point": {"x": 140, "y": 120},
         "stroke_color": "#FF3B3080", "stroke_width": 6, "head_size": 22},
    ]
    for idx, spec in enumerate(single_specs):
        res = ops["annotate.render"]({"mode": "shape", "name": f"S{idx}", "spec": spec})
        b = res["bounds"]
        layer = doc.rootNode().childNodes()[-1]
        stats = _alpha_stats(layer.pixels, b["width"], b["height"])
        assert stats["nonzero"] > 0, spec["kind"]
        assert not stats["border_nonzero"], spec["kind"]
        if spec["kind"] == "arrow":
            # Translucent arrow must not double-alpha darken at shaft-arrowhead joint
            assert stats["max_alpha"] <= 129
            # Arrowhead wings overhang vertically around y=120 beyond shaft width
            assert b["y"] <= 120 - 10
            assert b["y"] + b["height"] >= 120 + 10

    # Batch items composited into a single tight layer
    batch_res = ops["annotate.render"]({
        "mode": "shape",
        "name": "Batch",
        "spec": {
            "items": [
                {"kind": "rect", "rect": {"x": 20, "y": 20, "width": 30, "height": 20},
                 "stroke_color": "#FF3B30", "stroke_width": 4},
                {"kind": "arrow", "from_point": {"x": 120, "y": 100}, "to_point": {"x": 180, "y": 130},
                 "stroke_color": "#007AFF", "stroke_width": 4, "head_size": 16},
            ]
        },
    })
    bb = batch_res["bounds"]
    batch_layer = doc.rootNode().childNodes()[-1]
    assert bb["x"] <= 16 and bb["y"] <= 16
    assert bb["x"] + bb["width"] >= 182 and bb["y"] + bb["height"] >= 132
    assert not _alpha_stats(batch_layer.pixels, bb["width"], bb["height"])["border_nonzero"]
    grid = _unpack_bgra_u8(batch_layer.pixels, bb["width"], bb["height"])
    # Pixel on rect border has red ink
    rect_px = grid[20 - bb["y"]][20 - bb["x"]]
    assert rect_px[3] > 0 and rect_px[0] > rect_px[2]
    # Gap between rect and arrow is transparent
    gap_px = grid[70 - bb["y"]][75 - bb["x"]]
    assert gap_px[3] == 0
    # Pixel near arrow tip has blue ink
    tip_px = grid[129 - bb["y"]][177 - bb["x"]]
    assert tip_px[3] > 0 and tip_px[2] > tip_px[0]

    # Invalid shape specs reject with INVALID_PARAMS without adding layers
    before_count = len(doc.rootNode().childNodes())
    bad_specs = [
        {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}, "items": [{"kind": "rect", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}}]},
        {"items": []},
        {"kind": "arrow", "from_point": {"x": 0, "y": 0}, "to_point": {"x": 10, "y": 10}, "fill_color": "#FFFFFF"},
        {"kind": "arrow", "from_point": {"x": 5, "y": 5}, "to_point": {"x": 5, "y": 5}},
        {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}, "head_size": 16},
        {"kind": "other"},
        {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}, "stroke_width": 0},
    ]
    for bad in bad_specs:
        with pytest.raises(OpError) as err:
            ops["annotate.render"]({"mode": "shape", "name": "BadShape", "spec": bad})
        assert err.value.code == protocol.INVALID_PARAMS, bad
    assert len(doc.rootNode().childNodes()) == before_count


def test_annotate_placement_defaults_top_and_supports_bottom_above_below():
    bottom = FakeNode("Bottom", uuid="bottom-id")
    top = FakeNode("Top", uuid="top-id")
    ops, doc, _, _ = _setup_doc(layers=[bottom, top], active_node=bottom)

    r_default = ops["annotate.render"]({
        "mode": "text", "name": "AnnTop",
        "spec": {"text": "Top", "x": 10, "y": 10},
    })
    assert r_default["undo_steps"] == 1
    assert [n.name() for n in doc.rootNode().childNodes()] == ["Bottom", "Top", "AnnTop"]
    assert doc.activeNode().name() == "AnnTop"

    r_above = ops["annotate.render"]({
        "mode": "text", "name": "AnnAbove", "above": "Bottom",
        "spec": {"text": "Above", "x": 10, "y": 10},
    })
    assert r_above["undo_steps"] == 1
    assert [n.name() for n in doc.rootNode().childNodes()] == ["Bottom", "AnnAbove", "Top", "AnnTop"]

    r_below = ops["annotate.render"]({
        "mode": "text", "name": "AnnBelow", "below": "Top",
        "spec": {"text": "Below", "x": 10, "y": 10},
    })
    assert r_below["undo_steps"] == 1
    assert [n.name() for n in doc.rootNode().childNodes()] == ["Bottom", "AnnAbove", "AnnBelow", "Top", "AnnTop"]

    r_bottom = ops["annotate.render"]({
        "mode": "shape", "name": "AnnBottom", "position": "bottom",
        "spec": {"kind": "rect", "rect": {"x": 5, "y": 5, "width": 20, "height": 20}},
    }, deadline_mono=9e12)
    assert r_bottom["undo_steps"] == 2
    assert r_bottom["undo_command"] == "Lower Nodes"
    assert [n.name() for n in doc.rootNode().childNodes()] == [
        "AnnBottom", "Bottom", "AnnAbove", "AnnBelow", "Top", "AnnTop"
    ]
    assert doc.activeNode().name() == "AnnBottom"
    assert doc.stack.done[-2:] == ["Add Layer", "Lower Nodes"]
    assert "annotate.render" in DEADLINE_OPS


@pytest.mark.parametrize("position", ["top", "bottom"])
def test_annotate_expiry_during_color_conversion_prevents_add(monkeypatch, position):
    ops, doc, app, ctx = _setup_doc(color=("RGBA", "U16", "sRGB-elle-V2-g10.icc"))
    background = doc.activeNode()
    clock = SimpleNamespace(monotonic=lambda: 3.0 if app.created_documents else 1.0)
    monkeypatch.setattr(protocol, "time", clock)
    monkeypatch.setattr(undo, "time", clock)
    params = {"mode": "shape", "name": "Mark", "position": position,
              "spec": {"kind": "rect", "rect": {"x": 2, "y": 3, "width": 5, "height": 6}}}
    with pytest.raises(OpError, match="0 confirmed") as error:
        ops["annotate.render"](params, deadline_mono=2.0)
    assert error.value.code == protocol.TIMEOUT and ctx.documents.id_for(doc) in error.value.message
    scratch, = app.created_documents
    assert scratch.closed and scratch.color_space_calls
    assert doc.rootNode().childNodes() == [background] and doc.activeNode() is background
    assert doc.selection() is None and not doc.calls and not doc.stack.done


@pytest.mark.parametrize("color,bpp", [
    (("RGBA", "U16", "sRGB-elle-V2-g10.icc"), 8),
    (("RGBA", "F32", "sRGB-elle-V2-g10.icc"), 16),
    (("RGBA", "U8", "Display P3"), 4),
])
def test_annotate_converts_non_srgb_and_high_depth_via_scratch_document(color, bpp):
    ops, doc, app, _ = _setup_doc(color=color)
    orig_create = app.createDocument

    def create_with_default_bg(*args):
        scratch = orig_create(*args)
        bg = scratch.createNode("Background", "paintlayer")
        scratch.rootNode().addChildNode(bg, None)
        return scratch

    app.createDocument = create_with_default_bg
    hist_before = list(doc.stack.done)
    res = ops["annotate.render"]({
        "mode": "shape",
        "name": "ColorManaged",
        "spec": {
            "kind": "rect",
            "rect": {"x": 20, "y": 20, "width": 30, "height": 20},
            "stroke_color": "#FF3B30",
            "stroke_width": 4,
            "fill_color": "#FF3B3080",
        },
    })
    assert res["undo_steps"] == 1
    assert doc.stack.done == hist_before + ["Add Layer"]
    assert len(app.created_documents) == 1
    scratch = app.created_documents[0]
    assert scratch.closed is True
    assert (scratch._w, scratch._h) == (res["bounds"]["width"], res["bounds"]["height"])
    assert scratch.color_space_calls == [color]
    assert [c.name() for c in scratch.rootNode().childNodes()] == ["annotate"]

    layer = doc.rootNode().childNodes()[-1]
    assert (layer.colorModel(), layer.colorDepth(), layer.colorProfile()) == color
    b = res["bounds"]
    assert len(layer.pixels) == b["width"] * b["height"] * bpp
    # Top-left AA margin corner must remain strictly 0 in target format
    assert layer.pixels[:bpp] == b"\x00" * bpp
    # Center pixel inside filled rect must be non-zero
    cy, cx = b["height"] // 2, b["width"] // 2
    center_off = (cy * b["width"] + cx) * bpp
    center_bytes = layer.pixels[center_off:center_off + bpp]
    assert any(center_bytes)
    if color[1] == "F32":
        r, g, b_ch, a = struct.unpack("<4f", center_bytes)
        assert abs(a - (128 / 255.0)) < 0.01
        assert r > b_ch


def test_annotate_rejects_non_rgba_locked_ancestor_and_over_64mp_prewrite():
    # Non-RGBA rejected before node creation
    for bad_color in (("CMYKA", "U8", "cmyk.icc"), ("GRAYA", "U8", "gray.icc")):
        ops, doc, app, _ = _setup_doc(color=bad_color)
        doc.createNode = lambda *args: pytest.fail("must reject non-RGBA before creating node")
        with pytest.raises(OpError) as err:
            ops["annotate.render"]({
                "mode": "text", "name": "Bad",
                "spec": {"text": "Hi", "x": 10, "y": 10},
            })
        assert err.value.code == protocol.UNSUPPORTED_OPERATION
        assert doc.calls == [] and doc.stack.done == [] and app.created_documents == []

    # Locked ancestor rejected before node creation
    child = FakeNode("Child", uuid="child-id")
    locked_group = FakeNode("LockedGroup", "grouplayer", uuid="grp-id", children=[child], locked=True)
    ops, doc, _, _ = _setup_doc(layers=[locked_group], active_node=child)
    doc.createNode = lambda *args: pytest.fail("must reject locked ancestor before creating node")
    with pytest.raises(OpError) as err_lock:
        ops["annotate.render"]({
            "mode": "text", "name": "Locked", "above": "child-id",
            "spec": {"text": "Hi", "x": 10, "y": 10},
        })
    assert err_lock.value.code == protocol.OPERATION_FAILED
    assert doc.calls == [] and doc.stack.done == []

    # Over 64MP (U8) and over 256 MiB (F32) rejected pre-write before QImage / createNode
    for color, rect in [
        (SRGB, {"x": 0, "y": 0, "width": 8193, "height": 8192}),
        (("RGBA", "F32", "sRGB-elle-V2-g10.icc"), {"x": 0, "y": 0, "width": 5000, "height": 4000}),
    ]:
        ops, doc, app, _ = _setup_doc(color=color)
        doc.createNode = lambda *args: pytest.fail("must reject oversized annotation before creating node")
        with pytest.raises(OpError) as err_big:
            ops["annotate.render"]({
                "mode": "shape", "name": "Huge",
                "spec": {"kind": "rect", "rect": rect},
            })
        assert err_big.value.code == protocol.UNSUPPORTED_OPERATION
        assert doc.calls == [] and doc.stack.done == [] and app.created_documents == []

    # position="bottom" blocked preflight (dual views) fails before creating scratch doc or node
    ops, doc, app, _ = _setup_doc(color=("RGBA", "F32", "sRGB-elle-V2-g10.icc"))
    app.windows()[0]._views.append(FakeView(doc))
    doc.createNode = lambda *args: pytest.fail("must preflight bottom placement before creating node")
    with pytest.raises(OpError) as err_dual:
        ops["annotate.render"]({
            "mode": "text", "name": "BottomBlocked", "position": "bottom",
            "spec": {"text": "Hi", "x": 10, "y": 10},
        })
    assert err_dual.value.code == protocol.OPERATION_FAILED
    assert doc.calls == [] and doc.stack.done == [] and app.created_documents == []
