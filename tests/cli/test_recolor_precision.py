"""Native pixel invariants shared by color rendering and sparse patch generation."""

import numpy as np
import pytest

from krita_relay.imaging import adjust, colors, pixels


@pytest.mark.parametrize("depth", ["U8", "U16"])
def test_native_roundtrip_all_codes(depth):
    dtype = pixels.DTYPES[depth]
    maximum = np.iinfo(dtype).max
    codes = np.arange(maximum + 1, dtype=np.int32)
    bgra = np.column_stack((codes, maximum - codes, np.roll(codes, 1), np.roll(codes, 2))).astype(dtype)
    meta = dict(color_depth=depth, channel_order="BGRA", width=256, height=len(codes) // 256)
    encoded = bgra.tobytes()
    rgba = pixels.decode(encoded, meta)
    expected = bgra[:, [2, 1, 0, 3]].astype(np.float32) / maximum
    np.testing.assert_array_equal(rgba.reshape(-1, 4), expected)
    assert pixels.encode(rgba, meta) == encoded


@pytest.mark.parametrize("depth,unit", [("U8", 1), ("U16", 257)])
@pytest.mark.parametrize("render,tolerance", [(colors.replace_color, 0), (adjust.recolor, 15)])
def test_soft_selection_native_colors(depth, unit, render, tolerance):
    meta = dict(color_depth=depth, channel_order="BGRA", width=4, height=1)
    maximum = unit * 255
    alpha = maximum - 1
    dtype = pixels.DTYPES[depth]
    original = np.array([[0, 0, maximum, alpha]] * 3 + [[0, 0, maximum, 0]], dtype=dtype).tobytes()
    rgba = pixels.decode(original, meta)
    mask = np.array([[255, 0, 128, 255]], dtype=np.float32) / 255
    rgba.flags.writeable = mask.flags.writeable = False
    painted = render(rgba, source_color="#ff0000", target_color="#00ff00", tolerance=tolerance, mask=mask)
    expected = np.array([
        [0, maximum, 0, alpha],
        [0, 0, maximum, alpha],
        [0, 128 * unit, 127 * unit, alpha],
        [0, 0, maximum, 0],
    ], dtype=dtype)
    np.testing.assert_array_equal(np.frombuffer(pixels.encode(painted, meta), dtype).reshape(-1, 4), expected)
    assert pixels.encode(rgba, meta) == original


def test_replace_color_changes_one_u16_unit():
    meta = dict(color_depth="U16", channel_order="BGRA", width=1, height=1)
    original = np.array([1, 0, 0, 65534], dtype="<u2").tobytes()
    rgba = pixels.decode(original, meta)
    painted = colors.replace_color(rgba, source_color="#000000", target_color="#000000", tolerance=0)
    # RGB8 matching sees black, but writing exact black still changes one native blue unit.
    assert pixels.encode(painted, meta) == np.array([0, 0, 0, 65534], dtype="<u2").tobytes()


@pytest.mark.parametrize("depth,unit", [("U8", 1), ("U16", 257)])
@pytest.mark.parametrize("tolerance", [0, 1, 15, 128, 255])
def test_replace_native_matches_float_path_for_all_channel_codes(depth, unit, tolerance):
    # Sweep each channel independently, including both sides of every tolerance edge.
    maximum = 255 * unit
    bgra = np.empty((3, maximum + 1, 4), dtype=pixels.DTYPES[depth])
    bgra[:] = (unit, 127 * unit, 254 * unit, maximum)
    for channel in range(3):
        bgra[channel, :, channel] = np.arange(maximum + 1, dtype=bgra.dtype)
        bgra[channel, :, 3] = (1, maximum - 1, maximum)[channel]
    bgra.flags.writeable = False
    original = bgra.tobytes()
    meta = dict(color_depth=depth, channel_order="BGRA", width=bgra.shape[1], height=3)
    args = dict(source_color="#FE7F01", target_color="#1b5Dac", tolerance=tolerance)
    expected = colors.replace_color(pixels.decode(original, meta), **args)
    actual = colors.replace_native(bgra, **args)
    assert actual.shape == bgra.shape and actual.dtype == bgra.dtype
    assert actual.tobytes() == pixels.encode(expected, meta)
    assert bgra.tobytes() == original


@pytest.mark.parametrize("depth,unit", [("U8", 1), ("U16", 257)])
def test_replace_native_preserves_hidden_rgb_and_only_rounds_matched_colors(depth, unit):
    bgra = np.zeros((2, 6, 4), pixels.DTYPES[depth])[:, 1:-1]
    bgra[:] = [[1, 0, 0, 0], [0, 0, 0, 1], [1, 0, 0, 255 * unit - 1], [255 * unit, 0, 0, 255 * unit]]
    original = bgra.copy()
    bgra.flags.writeable = False
    args = dict(source_color="#000000", target_color="#000000", tolerance=0)
    expected = original.copy()
    if depth == "U16":
        # The low blue unit rounds to black. Hidden RGB stays untouched even though it matches.
        expected[:, 2, 0] = 0
    np.testing.assert_array_equal(colors.replace_native(bgra, **args), expected)
    np.testing.assert_array_equal(bgra, original)


@pytest.mark.parametrize("depth", ["U8", "U16"])
def test_replace_native_has_same_no_visible_match_error(depth):
    maximum = int(pixels.INTEGER_MAX[depth])
    bgra = np.array([[[0, 0, maximum, 0], [maximum, 0, 0, maximum]]], dtype=pixels.DTYPES[depth])
    meta = dict(color_depth=depth, channel_order="BGRA", width=2, height=1)
    args = dict(source_color="#ff0000", target_color="#00ff00", tolerance=0)
    with pytest.raises(ValueError, match="no visible pixels") as original:
        colors.replace_color(pixels.decode(bgra.tobytes(), meta), **args)
    with pytest.raises(ValueError) as native:
        colors.replace_native(bgra, **args)
    assert str(native.value) == str(original.value)
