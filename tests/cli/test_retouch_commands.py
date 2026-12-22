import time
from pathlib import Path

import numpy as np
import pytest

from krita_relay.contract.registry.catalog import lookup
from krita_relay.contract.wire import protocol
from krita_relay import retouch
from krita_relay.validation import validate_command
from krita_relay.imaging import pixels


pytestmark = pytest.mark.usefixtures("runtime_env")


def _fmt(color_model="RGBA", color_depth="U8", color_profile="sRGB-elle-V2-srgbtrc.icc"):
    channel_order = "BGRA" if color_depth in pixels.INTEGER_MAX else "RGBA"
    bpp = 4 * pixels.DTYPES[color_depth].itemsize if color_depth in pixels.DTYPES else 4
    return {
        "color_model": color_model,
        "color_depth": color_depth,
        "color_profile": color_profile,
        "channel_order": channel_order,
        "bytes_per_pixel": bpp,
    }


class Bridge:
    def __init__(
        self,
        *,
        width=120,
        height=100,
        color_model="RGBA",
        color_depth="U8",
        color_profile="sRGB-elle-V2-srgbtrc.icc",
        layer_rgba=None,
        layer_origin=(0, 0),
        merged_rgba=None,
        active_layer="paint-1",
    ):
        self.width = width
        self.height = height
        self.color_model = color_model
        self.color_depth = color_depth
        self.color_profile = color_profile
        self.active_layer = active_layer
        if layer_rgba is None:
            layer_rgba = np.full((height, width, 4), (0.2, 0.5, 0.8, 1.0), dtype=np.float32)
        self.layer_rgba = layer_rgba
        self.layer_origin = layer_origin
        if merged_rgba is None:
            merged_rgba = np.full((height, width, 4), (0.1, 0.8, 0.3, 1.0), dtype=np.float32)
        self.merged_rgba = merged_rgba
        self.calls = []
        self.created_wire = None
        self.created_rgba = None

    def call(self, operation, params):
        self.calls.append((operation, dict(params)))
        fmt = _fmt(self.color_model, self.color_depth, self.color_profile)
        if operation == "doc.info":
            lx, ly = self.layer_origin
            lh, lw = self.layer_rgba.shape[:2]
            return {
                "document_id": "fixed",
                "width": self.width,
                "height": self.height,
                "color_model": self.color_model,
                "color_depth": self.color_depth,
                "color_profile": fmt["color_profile"],
                "active_layer": self.active_layer,
                "layers": [
                    {
                        "uuid": "paint-1",
                        "name": "PaintLayer",
                        "type": "paintlayer",
                        "bounds": {"x": lx, "y": ly, "width": lw, "height": lh},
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
        if operation == "node.read_pixels":
            merged = bool(params.get("merged", False))
            if merged:
                assert "layer" not in params or params["layer"] is None
                src = self.merged_rgba
                sx, sy = 0, 0
                uuid, name = "root-1", "merged"
            else:
                src = self.layer_rgba
                sx, sy = self.layer_origin
                uuid, name = params.get("layer") or self.active_layer, "PaintLayer"
            sh, sw = src.shape[:2]
            rx, ry, rw, rh = sx, sy, sw, sh
            if params.get("region") is not None:
                reg = params["region"]
                x0 = max(sx, reg["x"])
                y0 = max(sy, reg["y"])
                x1 = min(sx + sw, reg["x"] + reg["width"])
                y1 = min(sy + sh, reg["y"] + reg["height"])
                if x1 <= x0 or y1 <= y0:
                    raise protocol.OpError(protocol.INVALID_PARAMS, "region does not overlap bounds")
                rx, ry, rw, rh = x0, y0, x1 - x0, y1 - y0
            crop = src[ry - sy : ry - sy + rh, rx - sx : rx - sx + rw]
            meta = {
                "document_id": "fixed",
                "uuid": uuid,
                "name": name,
                "x": rx,
                "y": ry,
                "width": rw,
                "height": rh,
                **fmt,
            }
            Path(params["out_path"]).write_bytes(pixels.encode(crop, meta))
            return meta
        if operation == "node.create":
            self.created_wire = dict(params)
            if "pixels" in params:
                self.created_rgba = pixels.decode(Path(params["pixels"]["path"]), params["pixels"])
            return {
                "document_id": "fixed",
                "undo_steps": 1,
                "undo_command": "Add Layer",
                "width": self.width,
                "height": self.height,
                "uuid": "new-layer-1",
                "name": params["name"],
            }
        raise AssertionError(f"unexpected op: {operation}")


def run(command, params, bridge, *, layer_opt=None):
    validated = validate_command(lookup("retouch", command), params, {"layer": layer_opt})
    return retouch.execute(
        command,
        validated,
        bridge=bridge,
        target={"document_id": None},
        layer=layer_opt,
        deadline_mono=time.monotonic() + 30,
    )


def test_pixelate_rect_mosaic_blur_and_guards():
    rgba = np.full((100, 120, 4), (0.2, 0.4, 0.8, 1.0), dtype=np.float32)
    rgba[20:40, 20:40] = (2.5, 0.5, 0.1, 1.0)

    # Rect + mosaic on F32 preserves HDR
    b1 = Bridge(color_depth="F32", layer_rgba=rgba)
    run("+pixelate", {"rect": {"x": 20, "y": 20, "width": 20, "height": 20}, "style": "mosaic"}, b1)
    assert b1.created_rgba.max() > 1.0
    assert b1.created_wire["above"] == "paint-1"

    b2 = Bridge(layer_rgba=rgba)
    run("+pixelate", {
        "rect": {"x": 15, "y": 15, "width": 30, "height": 30},
        "style": "blur",
        "blur_radius": 4.0,
        "feather": 2.0,
    }, b2)
    assert np.any(b2.created_rgba[..., 3] > 0.0)

    b3 = Bridge(merged_rgba=rgba)
    run("+pixelate", {"rect": {"x": 20, "y": 20, "width": 16, "height": 16}, "sample_merged": True}, b3)
    assert any(op == "node.read_pixels" and p.get("merged") is True for op, p in b3.calls)
    assert "above" not in b3.created_wire

    # sample_merged=True + --layer rejected pre-write
    with pytest.raises(protocol.OpError) as exc:
        run("+pixelate", {"rect": {"x": 0, "y": 0, "width": 10, "height": 10}, "sample_merged": True},
            b3, layer_opt="Background")
    assert exc.value.code == protocol.INVALID_PARAMS
    assert not list((protocol.cache_dir() / "pixels").iterdir())


@pytest.mark.parametrize("style", ["mosaic", "blur"])
@pytest.mark.parametrize("feather", [0, 2])
def test_pixelate_rejects_uncovered_ink_in_the_core(style, feather):
    rgba = np.zeros((48, 48, 4), np.float32)
    rgba[:, 24, 3] = 1
    bridge = Bridge(width=48, height=48, layer_rgba=rgba)
    rect = {"x": 8, "y": 8, "width": 32, "height": 32}
    with pytest.raises(protocol.OpError) as exc:
        run("+pixelate", {"rect": rect, "style": style, "feather": feather}, bridge)
    assert exc.value.code == protocol.UNSUPPORTED_OPERATION
    assert "--sample-merged" in exc.value.message and "opaque" in exc.value.message
    assert bridge.created_wire is None


@pytest.mark.parametrize("style", ["mosaic", "blur"])
def test_pixelate_rejects_a_thin_layer_clipped_from_a_wider_target(style):
    line = np.full((32, 1, 4), (0, 0, 0, 1), np.float32)
    bridge = Bridge(width=32, height=32, layer_rgba=line, layer_origin=(8, 0))
    target = {"rect": {"x": 0, "y": 0, "width": 32, "height": 32}}
    with pytest.raises(protocol.OpError) as exc:
        run("+pixelate", {**target, "style": style}, bridge)
    assert exc.value.code == protocol.UNSUPPORTED_OPERATION
    assert "--sample-merged" in exc.value.message
    assert bridge.created_wire is None


@pytest.mark.parametrize("style", ["mosaic", "blur"])
def test_pixelate_checks_merged_alpha_including_semitransparent_edges(style):
    rgba = np.ones((32, 32, 4), np.float32)
    rgba[:, -1, 3] = 0.5
    bridge = Bridge(width=32, height=32, merged_rgba=rgba)
    rect = {"x": 0, "y": 0, "width": 32, "height": 32}
    with pytest.raises(protocol.OpError) as exc:
        run("+pixelate", {"rect": rect, "style": style, "sample_merged": True}, bridge)
    assert exc.value.code == protocol.UNSUPPORTED_OPERATION
    assert bridge.created_wire is None


@pytest.mark.parametrize("style", ["mosaic", "blur"])
@pytest.mark.parametrize("feather", [0, 2])
def test_pixelate_opaque_projection_covers_core_and_keeps_requested_soft_edges(style, feather):
    rgba = np.ones((48, 48, 4), np.float32)
    rgba[:, 24, :3] = 0
    bridge = Bridge(width=48, height=48, merged_rgba=rgba)
    rect = {"x": 8, "y": 8, "width": 32, "height": 32}
    result = run("+pixelate", {
        "rect": rect, "style": style, "feather": feather, "sample_merged": True,
    }, bridge)
    bounds = result["bounds"]
    y, x = 24 - bounds["y"], 24 - bounds["x"]
    assert bridge.created_rgba[y, x, 3] == 1
    if style == "mosaic":
        assert np.rint(bridge.created_rgba[y, x, :3] * 255).tolist() == [239, 239, 239]
    if feather:
        assert 0 < bridge.created_rgba[y, 8 - bounds["x"], 3] < 1
    else:
        assert bounds == rect


def test_pixelate_warns_when_the_whole_region_is_soft():
    bridge = Bridge()
    result = run("+pixelate", {"rect": {"x": 20, "y": 20, "width": 4, "height": 4}, "feather": 2}, bridge)
    assert 0 < bridge.created_rgba[..., 3].max() < 1
    assert "show through" in result["summary"]


@pytest.mark.parametrize("depth", ["U8", "F16"])
def test_mosaic_allows_alpha_that_rounds_to_opaque_at_target_depth(depth):
    rgba = np.ones((16, 16, 4), np.float32)
    rgba[0, 0, 3] = 0.984375
    bridge = Bridge(color_depth=depth, layer_rgba=rgba)
    run("+pixelate", {"rect": {"x": 0, "y": 0, "width": 16, "height": 16}}, bridge)
    assert np.all(bridge.created_rgba[..., 3] == 1)


@pytest.mark.parametrize("depth", ["U16", "F32"])
def test_mosaic_rejects_same_alpha_gap_at_higher_precision(depth):
    rgba = np.ones((16, 16, 4), np.float32)
    rgba[0, 0, 3] = 0.984375
    bridge = Bridge(color_depth=depth, layer_rgba=rgba)
    with pytest.raises(protocol.OpError) as exc:
        run("+pixelate", {"rect": {"x": 0, "y": 0, "width": 16, "height": 16}}, bridge)
    assert exc.value.code == protocol.UNSUPPORTED_OPERATION
    assert bridge.created_wire is None


@pytest.mark.parametrize("size", [17, 32])
@pytest.mark.parametrize("merged", [False, True])
def test_mosaic_corner_uses_real_neighbors(size, merged):
    rgba = np.ones((size, size, 4), np.float32)
    rgba[16, 16, :3] = 0
    bridge = Bridge(width=size, height=size, layer_rgba=rgba, merged_rgba=rgba)
    rect = {"x": 0, "y": 0, "width": 17, "height": 17}
    result = run("+pixelate", {"rect": rect, "block_size": 16, "sample_merged": merged}, bridge)
    assert result["bounds"] == rect
    assert result["sampled_merged"] is merged
    assert result["source_layer"] == (None if merged else "paint-1")
    assert np.rint(bridge.created_rgba[16, 16] * 255).tolist() == [254, 254, 254, 255]


@pytest.mark.parametrize("x, y", [(-1, -1), (-1, 16), (16, -1), (16, 16)])
def test_mosaic_single_pixel_target_can_borrow_inward_from_each_layer_edge(x, y):
    rgba = np.ones((18, 18, 4), np.float32)
    rgba[y + 1, x + 1, :3] = 0
    bridge = Bridge(layer_rgba=rgba, layer_origin=(-1, -1))
    rect = {"x": x, "y": y, "width": 1, "height": 1}
    result = run("+pixelate", {"rect": rect}, bridge)
    assert result["bounds"] == rect
    assert np.rint(bridge.created_rgba[0, 0] * 255).tolist() == [254, 254, 254, 255]


@pytest.mark.parametrize("merged", [False, True])
def test_mosaic_rejects_a_true_one_pixel_source(merged):
    bridge = Bridge(width=1, height=1, layer_origin=(-1, 3))
    rect = {"x": -1, "y": 0, "width": 2, "height": 4}
    with pytest.raises(protocol.OpError) as exc:
        run("+pixelate", {"rect": rect, "sample_merged": merged}, bridge)
    assert exc.value.code == protocol.INVALID_PARAMS
    assert bridge.created_wire is None


def test_mosaic_checks_neighbor_read_budget_before_reading(monkeypatch):
    monkeypatch.setattr(pixels, "MAX_PIXEL_BYTES", 1023)
    bridge = Bridge(width=17, height=17)
    rect = {"x": 16, "y": 16, "width": 1, "height": 1}
    with pytest.raises(protocol.OpError) as exc:
        run("+pixelate", {"rect": rect}, bridge)
    assert exc.value.code == protocol.INVALID_PARAMS
    assert [op for op, _ in bridge.calls] == ["doc.info"]


def test_pixelate_rejects_a_transparent_block_over_lower_layers():
    rgba = np.ones((16, 48, 4), np.float32)
    rgba[:, 16:32] = 0
    bridge = Bridge(width=48, height=16, layer_rgba=rgba)
    with pytest.raises(protocol.OpError, match="--sample-merged"):
        run("+pixelate", {"rect": {"x": 0, "y": 0, "width": 48, "height": 16}}, bridge)
    assert bridge.created_wire is None


def test_positive_bounds_respect_strides_and_half_open_end():
    data = np.zeros((5, 8, 4), np.float32)
    assert retouch._positive_bounds(data[..., 3]) is None
    data[1, 7, 3] = 1
    data[4, 2, 3] = 0.5
    assert retouch._positive_bounds(data[..., 3]) == (2, 1, 8, 5)
    data[2, 2, 3] = np.nan
    assert retouch._positive_bounds(data[..., 3]) == (2, 1, 8, 5)
    data[..., 3] = 1.0
    assert retouch._positive_bounds(data[..., 3]) == (0, 0, 8, 5)
