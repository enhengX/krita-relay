import numpy as np
import pytest

from krita_relay.imaging import pixels
from krita_relay.imaging.extract import line_art, remove_background


def test_background_removal_reaches_separated_edges_but_protects_enclosed_white():
    rgba = np.ones((7, 9, 4), np.float32)
    rgba[:, 4] = (0, 0, 0, 1)
    rgba[2:5, 1:4] = (0, 0, 0, 1)
    rgba[3, 2] = 1
    original = rgba.copy()

    cutout = remove_background(rgba, color="#FFFFFF", tolerance=0)

    assert cutout.dtype == np.float32 and cutout.shape == rgba.shape
    np.testing.assert_array_equal(rgba, original)
    np.testing.assert_array_equal(cutout[:, 4], original[:, 4])
    np.testing.assert_array_equal(cutout[2:5, 1:4], original[2:5, 1:4])
    assert np.count_nonzero(cutout[..., 3]) == 16


def test_colored_background_inclusive_tolerance_and_transparent_margin():
    rgba = np.zeros((7, 7, 4), np.float32)
    rgba[1:-1, 1:-1] = (12 / 255, 1, 0, 1)
    rgba[2:5, 2:5] = (13 / 255, 1, 0, 0.5)
    cutout = remove_background(rgba, color="#00ff00", tolerance=12)
    np.testing.assert_array_equal(cutout[2:5, 2:5], rgba[2:5, 2:5])
    assert np.count_nonzero(cutout[..., 3]) == 9
    assert np.all(cutout[..., 3] <= rgba[..., 3])


@pytest.mark.parametrize("color,background,ink", [
    ("#FFFFFF", (1, 1, 1), (0.2, 0.4, 0.8)),
    ("#00FF00", (0, 1, 0), (1, 0, 0)),
])
def test_antialiased_edge_loses_background_tint_but_preserves_original_composite(color, background, ink):
    rgba = np.ones((1, 4, 4), np.float32)
    rgba[0, 0, :3] = background
    rgba[0, 2:, :3] = ink
    rgba[0, 1, :3] = np.mean([background, ink], axis=0)
    cutout = remove_background(rgba, color=color, tolerance=0)

    np.testing.assert_allclose(cutout[0, 1], [*ink, 0.5], atol=1e-6)
    np.testing.assert_array_equal(cutout[0, 2:], rgba[0, 2:])
    alpha = cutout[..., 3:4]
    np.testing.assert_allclose(cutout[..., :3] * alpha + background * (1 - alpha), rgba[..., :3], atol=1e-6)


def test_background_removal_requires_visible_matching_border_and_foreground():
    rgba = np.ones((3, 3, 4), np.float32)
    with pytest.raises(ValueError, match="foreground"):
        remove_background(rgba, color="#FFFFFF", tolerance=255)
    rgba[1, 1, :3] = 0
    with pytest.raises(ValueError, match="edges"):
        remove_background(rgba, color="#000000", tolerance=0)
    rgba[..., 3] = 0
    with pytest.raises(ValueError, match="edges"):
        remove_background(rgba, color="#FFFFFF", tolerance=0)


def test_colored_outline_is_not_an_antialiased_blend_of_unrelated_colors():
    rgba = np.array([[[1, 1, 1, 1], [0.95, 0.7, 0.7, 1], [0, 0, 1, 1]]], np.float32)
    cutout = remove_background(rgba, color="#FFFFFF", tolerance=12)
    np.testing.assert_array_equal(cutout[0, 1:], rgba[0, 1:])


def test_line_art_preserves_soft_ink_and_existing_transparency():
    rgba = np.ones((2, 5, 4), np.float32)
    rgba[..., :3] = np.array([0, 50, 100, 200, 255], np.float32)[:, None] / 255
    rgba[1, :, 3] = 0.5
    original = rgba.copy()
    ink = line_art(rgba, paper=200)
    np.testing.assert_array_equal(rgba, original)
    assert ink.dtype == np.float32 and ink.shape == rgba.shape
    assert not ink[..., :3].any()
    np.testing.assert_allclose(ink[0, :, 3], [1, 0.75, 0.5, 0, 0], atol=1e-6)
    np.testing.assert_allclose(ink[1, :, 3], [0.5, 0.375, 0.25, 0, 0], atol=1e-6)


def test_line_art_rejects_blank_paper_with_hidden_dark_pixels():
    rgba = np.ones((4, 6, 4), np.float32)
    rgba[0] = 0
    with pytest.raises(ValueError, match="ink"):
        line_art(rgba, paper=245)


def test_line_art_requires_ink_that_survives_native_alpha_quantization():
    rgba = np.array([[[245, 245, 244, 255]]], np.float32) / 255
    with pytest.raises(ValueError, match="ink"):
        line_art(rgba, paper=245)

    ink = line_art(rgba, paper=245, maximum=pixels.INTEGER_MAX["U16"])
    encoded = pixels.encode(ink, {"color_depth": "U16", "channel_order": "BGRA"})
    assert np.frombuffer(encoded, dtype="<u2")[3] > 0
