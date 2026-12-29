"""Focused regression tests for connected-region sample points in canvas +find-color."""
from pathlib import Path

import cv2
import numpy as np
import pytest

from krita_relay.imaging import colors, pixels


def _rgba_from_rgb8(rgb: np.ndarray, alpha: np.ndarray | None = None) -> np.ndarray:
    a = np.full(rgb.shape[:2] + (1,), 255, dtype=np.uint8) if alpha is None else alpha[..., None]
    return np.concatenate([rgb, a], axis=-1).astype(np.float32) / 255.0


def test_hollow_ring_sample_point_lands_on_ring_and_breaks_ties_row_major():
    rgb = np.zeros((5, 5, 3), dtype=np.uint8)
    # 5x5 ring with hollow 3x3 center: centroid is (2, 2), which is black background.
    ring = np.ones((5, 5), dtype=bool)
    ring[1:4, 1:4] = False
    rgb[ring] = (255, 0, 0)
    rgba = _rgba_from_rgb8(rgb)

    result = colors.find_color(rgba, (0, 0), color="#FF0000", tolerance=0, limit=5)

    assert result["regions_found"] == 1
    assert result["matched_pixels"] == 16
    match = result["matches"][0]
    assert match["rect"] == {"x": 0, "y": 0, "width": 5, "height": 5}
    # Closest ring pixels to (2, 2) are (2, 0), (0, 2), (4, 2), (2, 4); row-major picks (2, 0).
    assert match["sample_point"] == {"x": 2, "y": 0}
    assert colors.sample_color(rgba[0:1, 2:3], "U8")["color"] == "#FF0000"


def test_thin_l_shape_hits_closest_stroke_pixel():
    rgb = np.zeros((6, 6, 3), dtype=np.uint8)
    # L-shape along left column and bottom row; rounded centroid lies in the empty interior.
    rgb[:, 0] = (0, 200, 0)
    rgb[5, :] = (0, 200, 0)
    rgba = _rgba_from_rgb8(rgb)

    result = colors.find_color(rgba, (0, 0), color="#00C800", tolerance=0, limit=5)

    assert result["regions_found"] == 1
    pt = result["matches"][0]["sample_point"]
    assert rgb[pt["y"], pt["x"]].tolist() == [0, 200, 0]
    assert colors.sample_color(rgba[pt["y"]:pt["y"] + 1, pt["x"]:pt["x"] + 1], "U8")["color"] == "#00C800"


def test_half_tie_fast_path_picks_smaller_index():
    rgb = np.zeros((1, 4, 3), dtype=np.uint8)
    rgb[0, 1:3] = (10, 20, 30)  # centroid cx=1.5; banker's round(1.5) would wrongly pick 2.
    result = colors.find_color(_rgba_from_rgb8(rgb), (0, 0), color="#0A141E", tolerance=0, limit=5)
    assert result["matches"][0]["sample_point"] == {"x": 1, "y": 0}


@pytest.mark.parametrize("block_pixels", [128 * 1024, 3])
def test_four_corner_tie_breaking_matches_across_chunk_sizes(monkeypatch, block_pixels):
    monkeypatch.setattr(colors, "_BLOCK_PIXELS", block_pixels)
    labels = np.zeros((3, 3), dtype=np.int32)
    for y, x in ((0, 0), (0, 2), (2, 0), (2, 2)):
        labels[y, x] = 1
    assert colors._nearest_component_point(labels, 1, 0, 0, 3, 3, 1.0, 1.0) == (0, 0)


def test_negative_origin_shifts_rect_and_sample_point():
    rgb = np.zeros((4, 4, 3), dtype=np.uint8)
    rgb[1:3, 2:4] = (30, 60, 90)
    rgba = _rgba_from_rgb8(rgb)
    origin = (-12, -7)

    result = colors.find_color(rgba, origin, color="#1E3C5A", tolerance=0, limit=5)

    match = result["matches"][0]
    assert match["rect"] == {"x": -10, "y": -6, "width": 2, "height": 2}
    sx, sy = match["sample_point"]["x"], match["sample_point"]["y"]
    assert rgb[sy - origin[1], sx - origin[0]].tolist() == [30, 60, 90]


def test_u16_precision_sample_point_matches_sample_color():
    meta = {"width": 5, "height": 5, "color_depth": "U16", "channel_order": "BGRA"}
    bgra = np.zeros((5, 5, 4), dtype=np.uint16)
    # Hollow ring matching #FF8000 after U16 -> RGB8 rounding.
    ring = np.ones((5, 5), dtype=bool)
    ring[1:4, 1:4] = False
    bgra[ring] = (1, 32768, 65535, 65535)
    rgba = pixels.decode(bgra.tobytes(), meta)

    result = colors.find_color(rgba, (10, 20), color="#FF8000", tolerance=0, limit=5)

    assert result["regions_found"] == 1
    pt = result["matches"][0]["sample_point"]
    sampled = colors.sample_color(rgba[pt["y"] - 20:pt["y"] - 19, pt["x"] - 10:pt["x"] - 9], "U16")
    assert sampled["color"] == "#FF8000"
    assert sampled["rgba"] == [65535, 32768, 1, 65535]


def test_ranking_limit_and_transparent_pixels():
    rgb = np.zeros((4, 6, 3), dtype=np.uint8)
    alpha = np.full((4, 6), 255, dtype=np.uint8)
    rgb[0, 0] = (200, 10, 10)          # 1 px visible
    rgb[2:4, 2:5] = (200, 10, 10)      # 6 px visible (largest)
    rgb[0:2, 4:6] = (200, 10, 10)      # hidden under alpha=0
    alpha[0:2, 4:6] = 0
    rgba = _rgba_from_rgb8(rgb, alpha)

    result = colors.find_color(rgba, (0, 0), color="#C80A0A", tolerance=0, limit=1)
    assert result["regions_found"] == 2
    assert result["matched_pixels"] == 7
    assert len(result["matches"]) == 1
    assert result["matches"][0]["pixels"] == 6
    assert result["matches"][0]["rect"] == {"x": 2, "y": 2, "width": 3, "height": 2}
    pt = result["matches"][0]["sample_point"]
    assert rgb[pt["y"], pt["x"]].tolist() == [200, 10, 10] and alpha[pt["y"], pt["x"]] == 255

    empty = colors.find_color(rgba, (0, 0), color="#0000FF", tolerance=0, limit=5)
    assert empty["regions_found"] == 0 and empty["matched_pixels"] == 0 and empty["matches"] == []


def test_market_fixture_sample_points_hit_exact_color():
    path = Path(__file__).resolve().parents[2] / "assets" / "market.png"
    image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    assert image is not None
    rgba = pixels.from_cv_image(image)
    rgb8 = np.rint(rgba[..., :3] * 255).astype(np.uint8)

    result = colors.find_color(rgba, (0, 0), color="#C82A16", tolerance=0, limit=10)

    assert result["regions_found"] == 5
    second = result["matches"][1]
    assert second["rect"] == {"x": 230, "y": 395, "width": 161, "height": 112}
    # Rounded centroid (312, 452) is #DA7564, not #C82A16.
    assert second["sample_point"] == {"x": 312, "y": 451}
    assert rgb8[452, 312].tolist() != [0xC8, 0x2A, 0x16]
    for match in result["matches"]:
        r = match["rect"]
        sx, sy = match["sample_point"]["x"], match["sample_point"]["y"]
        assert r["x"] <= sx < r["x"] + r["width"]
        assert r["y"] <= sy < r["y"] + r["height"]
        assert rgb8[sy, sx].tolist() == [0xC8, 0x2A, 0x16]
        assert rgba[sy, sx, 3] > 0
