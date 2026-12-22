import json
import time

import pytest

from krita_relay.contract.registry.catalog import lookup
from krita_relay.contract.wire import protocol
from krita_relay import annotate, app


class Bridge:
    def __init__(self, *, color_model="RGBA", color_depth="U8", width=800, height=600):
        self.color_model = color_model
        self.color_depth = color_depth
        self.width = width
        self.height = height
        self.calls = []

    def call(self, operation, params):
        self.calls.append((operation, dict(params)))
        if operation == "doc.info":
            return {
                "document_id": "fixed",
                "width": self.width,
                "height": self.height,
                "color_model": self.color_model,
                "color_depth": self.color_depth,
                "color_profile": "sRGB-elle-V2-srgbtrc.icc",
                "active_layer": "layer-1",
                "layers": [
                    {
                        "uuid": "layer-1",
                        "name": "Subject",
                        "type": "paintlayer",
                        "bounds": {"x": 0, "y": 0, "width": self.width, "height": self.height},
                        "children": [],
                    },
                    {
                        "uuid": "bg-1",
                        "name": "Background",
                        "type": "paintlayer",
                        "bounds": {"x": 0, "y": 0, "width": self.width, "height": self.height},
                        "children": [],
                    },
                ],
            }
        if operation == "annotate.render":
            return {
                "document_id": "fixed",
                "uuid": "anno-1",
                "name": params["name"],
                "bounds": {"x": 10, "y": 20, "width": 100, "height": 40},
                "undo_steps": 1,
                "undo_command": "Add Layer",
            }
        raise AssertionError(f"unexpected op: {operation}")


def run(command, params, bridge, *, layer_opt=None):
    validated = lookup("annotate", command).model.model_validate(params).model_dump()
    return annotate.execute(
        command,
        validated,
        bridge=bridge,
        target={"document_id": None},
        layer=layer_opt,
        deadline_mono=time.monotonic() + 30,
    )


def test_text_doc_and_norm1000_resolution_keeps_pixel_scales_unscaled():
    bridge = Bridge(width=1000, height=500)
    result = run("+text", {
        "text": "主标题 Label",
        "x": 500,
        "y": 200,
        "anchor": "center",
        "align": "center",
        "max_width": 250.0,
        "font_family": "PingFang SC",
        "font_size": 42.0,
        "bold": True,
        "color": "#FFFFFF",
        "stroke_color": "#000000",
        "stroke_width": 3.0,
        "background_color": "#000000AA",
        "padding": 12,
        "corner_radius": 8,
        "coord_space": "norm1000",
        "coord_region": {"x": 100, "y": 50, "width": 400, "height": 200},
    }, bridge)
    assert result["uuid"] == "anno-1"
    op, wire = bridge.calls[-1]
    assert op == "annotate.render"
    assert wire["mode"] == "text"
    assert wire["name"] == "Text"
    assert "position" not in wire and "above" not in wire and "below" not in wire
    spec = wire["spec"]
    assert spec["x"] == 300 and spec["y"] == 90
    assert spec["max_width"] == pytest.approx(100.0)
    assert spec["font_size"] == 42.0
    assert spec["stroke_width"] == 3.0
    assert spec["padding"] == 12
    assert spec["corner_radius"] == 8
    assert spec["font_family"] == "PingFang SC"
    assert spec["background_color"] == "#000000AA"


def test_text_placement_and_hdr_and_non_rgba_guard():
    hdr_bridge = Bridge(color_depth="F32")
    run("+text", {"text": "HDR", "x": 10, "y": 20, "above": "Subject"}, hdr_bridge)
    _, wire = hdr_bridge.calls[-1]
    assert wire["above"] == "layer-1"

    bad_bridge = Bridge(color_model="CMYK", color_depth="U8")
    with pytest.raises(protocol.OpError) as exc:
        run("+text", {"text": "Bad", "x": 10, "y": 20}, bad_bridge)
    assert exc.value.code == protocol.UNSUPPORTED_OPERATION
    assert [op for op, _ in bad_bridge.calls] == ["doc.info"]


def test_shape_single_defaults_norm1000_and_batch_items():
    bridge = Bridge(width=1000, height=500)

    # Single rect with default styles
    run("+shape", {
        "kind": "rect",
        "rect": {"x": 100, "y": 200, "width": 300, "height": 100},
        "coord_space": "norm1000",
    }, bridge)
    _, wire_rect = bridge.calls[-1]
    assert wire_rect["mode"] == "shape"
    assert "position" not in wire_rect and "above" not in wire_rect and "below" not in wire_rect
    spec_rect = wire_rect["spec"]
    assert spec_rect["kind"] == "rect"
    assert spec_rect["rect"] == {"x": 100, "y": 100, "width": 300, "height": 50}
    assert spec_rect["stroke_color"] == "#FF3B30"
    assert spec_rect["stroke_width"] == 4.0
    assert spec_rect["corner_radius"] == 0.0
    assert "head_size" not in spec_rect

    # Single arrow keeps head_size and stroke_width unscaled in px
    run("+shape", {
        "kind": "arrow",
        "from_point": {"x": 0, "y": 0},
        "to_point": {"x": 500, "y": 500},
        "head_size": 24.0,
        "stroke_width": 6.0,
        "coord_space": "norm1000",
        "coord_region": {"x": 200, "y": 100, "width": 200, "height": 100},
        "position": "top",
    }, bridge)
    _, wire_arrow = bridge.calls[-1]
    assert wire_arrow["position"] == "top"
    spec_arrow = wire_arrow["spec"]
    assert spec_arrow["from_point"] == {"x": 200, "y": 100}
    assert spec_arrow["to_point"] == {"x": 300, "y": 150}
    assert spec_arrow["head_size"] == 24.0
    assert spec_arrow["stroke_width"] == 6.0
    assert "corner_radius" not in spec_arrow

    # Batch items mode
    run("+shape", {
        "name": "Callouts",
        "below": "Subject",
        "items": [
            {"kind": "rect", "rect": {"x": 10, "y": 20, "width": 50, "height": 30}},
            {"kind": "arrow", "from_point": {"x": 100, "y": 100}, "to_point": {"x": 60, "y": 50}},
            {
                "kind": "rect",
                "rect": {"x": 30, "y": 30, "width": 20, "height": 15},
                "stroke_color": None,
                "fill_color": "#00FF0080",
            },
        ],
    }, bridge)
    _, wire_batch = bridge.calls[-1]
    assert wire_batch["below"] == "layer-1"
    items = wire_batch["spec"]["items"]
    assert len(items) == 3
    assert items[0]["stroke_color"] == "#FF3B30" and "head_size" not in items[0]
    assert items[1]["head_size"] == 16.0 and "fill_color" not in items[1]
    assert items[2]["stroke_color"] is None and items[2]["fill_color"] == "#00FF0080"

    # Degenerate arrow after norm1000 quantization rejected pre-write
    with pytest.raises(protocol.OpError) as exc:
        run("+shape", {
            "kind": "arrow",
            "from_point": {"x": 0.0, "y": 0.0},
            "to_point": {"x": 0.1, "y": 0.1},
            "coord_space": "norm1000",
            "coord_region": {"x": 0, "y": 0, "width": 10, "height": 10},
        }, bridge)
    assert exc.value.code == protocol.INVALID_PARAMS


def test_spotlight_at_canvas_edge_uses_nonempty_panels_in_document_pixels():
    bridge = Bridge(width=500, height=300)
    run("+spotlight", {
        "rect": {"x": 0, "y": 0, "width": 500, "height": 500},
        "coord_space": "norm1000",
        "coord_region": {"x": 0, "y": 0, "width": 400, "height": 200},
        "above": "Subject", "stroke_width": 0, "dim_color": "#00000080",
    }, bridge)
    op, wire = bridge.calls[-1]
    assert op == "annotate.render" and wire["above"] == "layer-1"
    items = wire["spec"]["items"]
    assert [item["rect"] for item in items] == [
        {"x": 0, "y": 100, "width": 500, "height": 200},
        {"x": 200, "y": 0, "width": 300, "height": 100},
    ]
    assert all(item["fill_color"] == "#00000080" for item in items)


@pytest.mark.parametrize("command,extra", [
    ("+spotlight", ["--layer", "Subject"]),
    ("+magnify", ["--layer", "Subject"]),
    ("+magnify", ["--x", "5"]),
    ("+magnify", ["--scale", "1"]),
    ("+magnify", ["--border-width", "-1"]),
])
def test_focus_options_are_checked_before_dispatch(command, extra, runtime_env, capsys):
    rect = '{"x":0,"y":0,"width":5,"height":3}'
    assert app.main(["annotate", command, "--rect", rect, "--dry-run", *extra]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == protocol.INVALID_PARAMS


@pytest.mark.parametrize("command,rect,extra", [
    ("+spotlight", (0, 0, 800, 600), {}),
    ("+spotlight", (-1, 0, 10, 10), {}),
    ("+magnify", (790, 0, 20, 20), {}),
    ("+magnify", (0, 0, 5, 5), {"x": 785, "y": 0}),
    ("+magnify", (200, 200, 300, 200), {}),
    ("+magnify", (0, 0, 500, 300), {}),
])
def test_invalid_focus_layout_fails_before_sampling_or_writing(command, rect, extra):
    bridge = Bridge()
    with pytest.raises(protocol.OpError) as exc:
        run(command, {"rect": dict(zip(("x", "y", "width", "height"), rect)), **extra}, bridge)
    assert exc.value.code == protocol.INVALID_PARAMS
    assert [op for op, _ in bridge.calls] == ["doc.info"]
