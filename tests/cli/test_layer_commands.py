import struct
from pathlib import Path

import cv2
import numpy as np
import pytest

from krita_relay.contract.registry.catalog import lookup
from krita_relay.contract.wire import protocol
from krita_relay import layer


pytestmark = pytest.mark.usefixtures("runtime_env")


class Bridge:
    def __init__(self, *, color_model="RGBA", color_depth="U8", color_profile="sRGB-elle-V2-srgbtrc.icc"):
        self.calls = []
        self.pixels_written = None
        self.color_model = color_model
        self.color_depth = color_depth
        self.color_profile = color_profile

    def call(self, operation, params):
        self.calls.append((operation, dict(params)))
        if operation == "doc.info":
            return {
                "document_id": "fixed",
                "width": 200,
                "height": 100,
                "color_model": self.color_model,
                "color_depth": self.color_depth,
                "color_profile": self.color_profile,
                "active_layer": "source",
                "layers": [
                    {"uuid": "source", "name": "Source", "bounds": {"x": 10, "y": 20, "width": 40, "height": 20}, "children": []},
                    {"uuid": "target", "name": "Target", "bounds": {"x": 0, "y": 0, "width": 200, "height": 100}, "children": []},
                ],
            }
        if operation == "node.create" and "pixels" in params:
            self.pixels_written = Path(params["pixels"]["path"]).read_bytes()
        return {"document_id": "fixed", "undo_steps": 1, "undo_command": "Edit"}


def run(command, params, bridge, *, layer_opt=None):
    validated = lookup("layer", command).model.model_validate(params).model_dump()
    return layer.execute(command, validated, bridge=bridge, target={"document_id": None},
                         layer=layer_opt, deadline_mono=protocol.monotonic() + 30)


def test_fill_forwards_default_use_selection_false_and_position_bottom():
    bridge = Bridge()
    run("+fill", {"color": "#ffffff", "position": "bottom"}, bridge)
    assert bridge.calls[-1] == ("fill.create", {
        "document_id": "fixed", "color": "#ffffff", "name": "Fill",
        "use_selection": False, "position": "bottom",
    })


def test_import_encodes_native_pixels_scales_and_cleans_exchange(tmp_path):
    img_path = tmp_path / "图层 café 🖌.png"
    bgr = np.zeros((4, 6, 3), dtype=np.uint8)
    bgr[:, :] = (10, 20, 30)
    ok, data = cv2.imencode(".png", bgr)
    assert ok
    img_path.write_bytes(data.tobytes())

    bridge = Bridge()
    run("+import", {"path": str(img_path), "x": 500, "y": 500, "scale": 0.5,
                    "coord_space": "norm1000", "position": "bottom"}, bridge)
    op, wire = bridge.calls[-1]
    assert op == "node.create" and wire["type"] == "paintlayer" and wire["name"] == img_path.stem
    assert wire["position"] == "bottom"
    assert wire["pixels"]["x"] == 100 and wire["pixels"]["y"] == 50
    assert wire["pixels"]["width"] == 3 and wire["pixels"]["height"] == 2
    assert len(bridge.pixels_written) == 3 * 2 * 4
    assert not list((protocol.cache_dir() / "pixels").iterdir())


@pytest.mark.parametrize("filename,orientation,size,first,last", [
    ("portrait.JPG", 6, (16, 32), (0, 0, 255), (255, 0, 0)),
    ("mirrored", 2, (32, 16), (255, 0, 0), (0, 0, 255)),
])
def test_import_honors_jpeg_exif_orientation(tmp_path, filename, orientation, size, first, last):
    bgr = np.zeros((16, 32, 3), np.uint8)
    bgr[:, :16, 2] = 255
    bgr[:, 16:, 0] = 255
    ok, encoded = cv2.imencode(".jpg", bgr)
    assert ok
    # Insert an EXIF APP1 segment with a single TIFF Orientation tag (0x0112).
    exif = b"Exif\0\0" + struct.pack("<2sHIHHHIH2xI", b"II", 42, 8, 1, 0x0112, 3, 1, orientation, 0)
    jpeg = encoded.tobytes()
    path = tmp_path / filename
    path.write_bytes(jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + jpeg[2:])

    bridge = Bridge()
    run("+import", {"path": str(path)}, bridge)
    meta = bridge.calls[-1][1]["pixels"]
    assert (meta["width"], meta["height"]) == size
    bgra = np.frombuffer(bridge.pixels_written, np.uint8).reshape(-1, 4)
    np.testing.assert_allclose(bgra[[0, -1], :3], [first, last], atol=2)
    assert np.all(bgra[:, 3] == 255)


def test_import_resize_ignores_hidden_blue(tmp_path):
    path = tmp_path / "edge.png"
    image = np.array([[[0, 0, 255, 255], [255, 0, 0, 0]]], np.uint8)
    assert cv2.imwrite(str(path), image)
    bridge = Bridge()
    run("+import", {"path": str(path), "scale": 0.5}, bridge)
    assert list(bridge.pixels_written) == [0, 0, 255, 128]


@pytest.mark.parametrize("dtype,maximum", [(np.uint8, 255), (np.uint16, 65535)])
def test_import_preserves_source_for_icc_and_unpremultiplies_before_clipping(tmp_path, dtype, maximum):
    path = tmp_path / "edge.png"
    gray = round(maximum * 128 / 255)
    image = np.array([[[0, 0, 0, 0], [gray, gray, gray, maximum]]], dtype)
    assert cv2.imwrite(str(path), image)
    bridge = Bridge(color_profile="sRGB-elle-V2-g10.icc", color_depth="F32")
    run("+import", {"path": str(path)}, bridge)
    params = bridge.calls[-1][1]
    assert params["convert_from_srgb"] is True
    assert params["pixels"]["color_profile"] == "sRGB-elle-V2-srgbtrc.icc"
    assert params["pixels"]["color_depth"] == ("U8" if maximum == 255 else "U16")
    assert bridge.pixels_written == image.tobytes()
    run("+import", {"path": str(path), "scale": 4.0}, bridge)
    values = np.frombuffer(bridge.pixels_written, "<f4").reshape(-1, 4)
    assert np.all(values[values[:, 3] == 0, :3] == 0)
    assert np.allclose(values[values[:, 3] > 0, :3], gray / maximum, atol=1e-6)
    assert not list((protocol.cache_dir() / "pixels").iterdir())


def test_downsample_for_linear_float_keeps_faint_alpha(tmp_path):
    image = np.zeros((32, 32, 4), np.uint8)
    image[0, 0] = (0, 0, 255, 255)
    path = tmp_path / "pin.png"
    assert cv2.imwrite(str(path), image)
    bridge = Bridge(color_profile="sRGB-elle-V2-g10.icc", color_depth="F32")
    run("+import", {"path": str(path), "scale": 1 / 32}, bridge)
    assert bridge.calls[-1][1]["pixels"]["color_depth"] == "F32"
    assert np.frombuffer(bridge.pixels_written, "<f4").tolist() == [1, 0, 0, 1 / 1024]
