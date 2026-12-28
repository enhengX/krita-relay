"""Selection weights must be blended once at float32 precision in bounded blocks."""
from hashlib import sha256

import numpy as np
import pytest

from krita_relay import effects
from krita_relay.imaging import colors, pixels


def _reference(bgra, depth, selection, params):
    rgba = pixels.to_rgba(bgra, {"color_depth": depth})
    mask = np.divide(selection, 255, dtype=np.float32)
    result = colors.replace_color(rgba, mask=mask, **params)
    return pixels.quantize_bgra(result, depth)


@pytest.mark.parametrize("depth", ["U8", "U16"])
@pytest.mark.parametrize("tolerance", [0, 1, 63, 255])
@pytest.mark.parametrize("mask_kind", ["soft", "hard"])
def test_selected_replace_matches_float_reference_across_color_and_weight_codes(depth, tolerance, mask_kind):
    # Reversed, cropped rows with all U16 codes, including the edges of RGB8 bins.
    maximum = int(pixels.INTEGER_MAX[depth])
    codes = np.arange(256 * 256, dtype=pixels.DTYPES[depth]).reshape(256, 256)
    image = np.empty((256, 258, 4), dtype=codes.dtype)[::-1, 1:-1]
    image[..., 0], image[..., 1] = codes, 0
    image[..., 2], image[..., 3] = maximum, maximum
    image[::5, :, 3] = codes[::5]
    image[::3, :, 0] = maximum // 255 * 123
    image[::13, :, 3] = 0
    image.setflags(write=False)
    weights = (np.arange(256, dtype=np.uint8) if mask_kind == "soft" else np.full(256, 255, np.uint8))
    mask = np.broadcast_to(weights[::-1], image.shape[:2])
    cfg = dict(source_color="#FF007B", target_color="#C4AE00", tolerance=tolerance)
    expected = _reference(image, depth, mask, cfg)
    actual = colors.replace_native(image, mask=mask, **cfg)
    np.testing.assert_array_equal(actual, expected)
    assert not np.shares_memory(image, actual)


@pytest.mark.parametrize("depth", ["U8", "U16"])
@pytest.mark.parametrize("wide", [True, False])
def test_selected_replace_uses_bounded_blocks_even_on_wide_rows(tmp_path, monkeypatch, depth, wide):
    limit = 64
    monkeypatch.setattr(colors, "_BLOCK_PIXELS", limit)
    h, w = (4, 129) if wide else (33, 7)
    maximum = int(pixels.INTEGER_MAX[depth])
    image = np.full((h, w, 4), (0, 0, maximum, maximum - 1), dtype=pixels.DTYPES[depth])
    mask = np.zeros((h, w), np.uint8)
    mask[-1, -1] = 128
    mask[1:3, 1] = 255
    cfg = dict(source_color="#FF0000", target_color="#02BA66", tolerance=0)
    expected = _reference(image, depth, mask, cfg)
    path = tmp_path / "sel.bin"
    path.write_bytes(mask.tobytes())
    meta = dict(width=w, height=h, color_depth=depth, source_guard={"selection": {"digest": sha256(mask).hexdigest()}})
    ranges = []
    match = colors.cv2.inRange

    def bounded(block, *args):
        ranges.append(block.shape[0] * block.shape[1])
        return match(block, *args)

    monkeypatch.setattr(colors.cv2, "inRange", bounded)
    monkeypatch.setattr(pixels, "to_rgba", lambda *args: pytest.fail("full float conversion"))
    result = effects._render("+replace-color", dict(cfg, use_selection=True), image, {}, meta, path)
    assert ranges and max(ranges) <= limit < mask.size
    np.testing.assert_array_equal(result, expected)


@pytest.mark.parametrize("reason", ["invisible", "mask", "unmatched"])
def test_selected_replace_no_visible_match_preserves_error(reason):
    image = np.full((16, 17, 4), (0, 0, 255, 255), dtype=np.uint8)
    mask = np.full((16, 17), 128, np.uint8)
    if reason == "invisible":
        image[..., 3] = 0
    elif reason == "mask":
        mask[:] = 0
    else:
        image[..., 2] = 0
    cfg = dict(source_color="#FF0000", target_color="#00FF00", tolerance=0)
    with pytest.raises(ValueError) as expected:
        _reference(image, "U8", mask, cfg)
    with pytest.raises(ValueError) as actual:
        colors.replace_native(image, mask=mask, **cfg)
    assert str(actual.value) == str(expected.value)


@pytest.mark.parametrize("mask", [np.ones((3, 2), np.uint8), np.ones((2, 3), np.float32)])
def test_selected_replace_rejects_invalid_selection(mask):
    image = np.ones((2, 3, 4), dtype=np.uint8)
    with pytest.raises(ValueError, match="selection"):
        colors.replace_native(image, mask=mask, source_color="#FF0000", target_color="#00FF00", tolerance=0)
