"""Check that the block renderer preserves the floating-point hue algorithm's exact native output."""
import numpy as np
import pytest

from krita_relay.imaging import adjust, pixels


@pytest.mark.parametrize("source,target", [(0, 359.9), (359.9, 0), (140.7, 140.7), (84.1, 202.4)])
def test_hue_wrap_matches_float32_remainder(source, target):
    hsv = np.zeros((1, 65537, 3), dtype=np.float32)
    hsv[..., 0] = np.linspace(0, 360, hsv.shape[1], endpoint=False, dtype=np.float32)
    hsv[0, :4, 0] = [0, np.nextafter(np.float32(360), np.float32(0)), 0.000001, 0.1]
    hsv[..., 1] = np.linspace(0, 1, hsv.shape[1], dtype=np.float32)
    original = (hsv[..., 0] + target - source) % 360
    saturation = np.minimum(hsv[..., 1] * 1.37, 1)
    adjust._shift_hsv(hsv, source, target, 1.37)
    np.testing.assert_array_equal(original, hsv[..., 0])
    np.testing.assert_array_equal(saturation, hsv[..., 1])


@pytest.mark.parametrize("depth", ["U8", "U16"])
@pytest.mark.parametrize("use_mask", [False, True])
def test_parallel_hue_preserves_serial_blocks_and_input(monkeypatch, depth, use_mask):
    rng = np.random.default_rng(109)
    maximum = int(pixels.INTEGER_MAX[depth])
    image = rng.integers(0, maximum + 1, (75, 263, 4), dtype=pixels.DTYPES[depth])[:, 1:-1]
    image[8:53] = (0, 0, 0, maximum)
    mask = rng.integers(0, 256, image.shape[:2], dtype=np.uint8) if use_mask else None
    before = image.copy()
    options = dict(source_color="#30ccff", target_color="#ffaa60", tolerance=92, mask=mask)
    monkeypatch.setattr(adjust, "_BLOCK_PIXELS", 1024)
    monkeypatch.setattr(adjust, "_PARALLEL_PIXELS", 1)
    monkeypatch.setattr(adjust.os, "cpu_count", lambda: 1)
    serial = adjust.recolor_native(image, **options)
    monkeypatch.setattr(adjust.os, "cpu_count", lambda: 8)
    parallel = adjust.recolor_native(image, **options)
    np.testing.assert_array_equal(parallel, serial)
    np.testing.assert_array_equal(image, before)


def test_thread_creation_failure_falls_back_to_serial(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    image = np.full((8, 32, 4), (0, 0, 255, 128), dtype=np.uint8)
    monkeypatch.setattr(adjust, "_BLOCK_PIXELS", 32)
    monkeypatch.setattr(adjust, "_PARALLEL_PIXELS", 1)
    monkeypatch.setattr(adjust.os, "cpu_count", lambda: 4)
    submit = ThreadPoolExecutor.submit

    def limit(pool, fn, y):
        if y > 0:
            raise RuntimeError("cannot start another thread")
        return submit(pool, fn, y)

    monkeypatch.setattr(ThreadPoolExecutor, "submit", limit)
    result = adjust.recolor_native(image, source_color="#ff0000", target_color="#00ff00")
    np.testing.assert_array_equal(result, np.full_like(image, (0, 255, 0, 128)))


@pytest.mark.parametrize("exc", [ValueError, RuntimeError])
def test_parallel_hue_does_not_lose_a_late_error(monkeypatch, exc):
    monkeypatch.setattr(adjust, "_BLOCK_PIXELS", 32)
    monkeypatch.setattr(adjust, "_PARALLEL_PIXELS", 1)
    monkeypatch.setattr(adjust.os, "cpu_count", lambda: 2)
    image = np.full((16, 32, 4), (0, 0, 255, 255), dtype=np.uint8)
    image[-1, :, 3] = 127
    weight = adjust._hue_weight

    errors = []

    def fail_last(hsv, alpha, *args):
        if alpha[0, 0] == 127:
            errors.append(exc)
            raise exc("late block")
        return weight(hsv, alpha, *args)

    monkeypatch.setattr(adjust, "_hue_weight", fail_last)
    with pytest.raises(exc, match="late block"):
        adjust.recolor_native(image, source_color="#ff0000", target_color="#00ff00")
    assert errors == [exc]


def _reference(bgra, mask=None, **params):
    depth = "U8" if bgra.itemsize == 1 else "U16"
    meta = dict(color_depth=depth, channel_order="BGRA", width=bgra.shape[1], height=bgra.shape[0])
    rgba = pixels.decode(bgra.tobytes(), meta)
    weights = None if mask is None else mask.astype(np.float32) / 255
    return pixels.encode(adjust.recolor(rgba, mask=weights, **params), meta)


@pytest.mark.parametrize("depth", ["U8", "U16"])
@pytest.mark.parametrize("source,target,tolerance", [
    ("#ff0010", "#71e440", 15.0), ("#ca9090", "#00fa8b", 180.0), ("#ff0000", "#ff0000", 1.0),
])
@pytest.mark.parametrize("selected", [False, True])
def test_recolor_native_hue_wrap_saturation_and_soft_weights(depth, source, target, tolerance, selected):
    rng = np.random.default_rng(1009)
    maximum = int(pixels.INTEGER_MAX[depth])
    # Odd, noncontiguous rows. The first two ramps straddle hue zero, the third crosses
    # the neutral saturation shoulder and the random rows exercise partial matches.
    bgra = rng.integers(0, maximum + 1, (19, 259, 4), dtype=pixels.DTYPES[depth])[:, 1:-1]
    ramp = np.linspace(0, maximum, bgra.shape[1], dtype=bgra.dtype)
    bgra[:3] = (0, 0, maximum, maximum)
    bgra[0, :, 0] = bgra[1, :, 1] = ramp
    bgra[2, :, 0] = bgra[2, :, 1] = ramp
    bgra[3:, :, 3] = rng.choice([0, 1, maximum // 2, maximum - 1, maximum], bgra[3:].shape[:2])
    mask = None
    if selected:
        mask = rng.choice(np.array([0, 1, 64, 127, 128, 254, 255], np.uint8), bgra.shape[:2])
        mask[0, 0] = 255
        mask.flags.writeable = False
    bgra.flags.writeable = False
    params = dict(source_color=source, target_color=target, tolerance=tolerance)
    expected = _reference(bgra, mask, **params)
    actual = adjust.recolor_native(bgra, mask=mask, **params)
    assert actual.dtype == bgra.dtype and actual.shape == bgra.shape
    assert actual.tobytes() == expected
    np.testing.assert_array_equal(actual[..., 3], bgra[..., 3])


@pytest.mark.parametrize("depth", ["U8", "U16"])
@pytest.mark.parametrize("selected", [False, True])
def test_recolor_native_full_weight_preserves_shading(depth, selected):
    maximum = int(pixels.INTEGER_MAX[depth])
    bgra = np.zeros((7, 129, 4), dtype=pixels.DTYPES[depth])
    bgra[..., 2] = np.linspace(maximum // 8, maximum, 129, dtype=bgra.dtype)
    bgra[..., 3] = maximum - 1
    mask = np.full(bgra.shape[:2], 255, dtype=np.uint8) if selected else None
    params = dict(source_color="#ff0000", target_color="#80ff80")
    expected = _reference(bgra, mask, **params)
    assert adjust.recolor_native(bgra, mask=mask, **params).tobytes() == expected


@pytest.mark.parametrize("depth", ["U8", "U16"])
@pytest.mark.parametrize("wide", [False, True])
def test_recolor_native_finds_late_match_and_bounds_hsv_blocks(monkeypatch, depth, wide):
    limit = adjust._BLOCK_PIXELS
    width = limit + 37 if wide else 4097
    height = limit // width + 1
    maximum = int(pixels.INTEGER_MAX[depth])
    bgra = np.empty((height, width, 4), dtype=pixels.DTYPES[depth])
    bgra[:] = (maximum, 0, 0, maximum)
    bgra[-1, -17:] = (0, 0, maximum, 1)
    mask = np.full((height, width), 255, np.uint8)
    mask[-1, -17:] = np.arange(17, dtype=np.uint8) * 15
    params = dict(source_color="#ff0000", target_color="#4242ff")
    expected = _reference(bgra, mask, **params)
    sizes = []
    convert = adjust.cv2.cvtColor

    def track(block, *args, **kwargs):
        sizes.append(block.shape[0] * block.shape[1])
        return convert(block, *args, **kwargs)

    monkeypatch.setattr(adjust.cv2, "cvtColor", track)
    actual = adjust.recolor_native(bgra, mask=mask, **params)
    assert actual.tobytes() == expected
    assert max(sizes) <= limit < height * width


@pytest.mark.parametrize("depth", ["U8", "U16"])
def test_recolor_native_rejects_only_invisible_or_unselected_matches(monkeypatch, depth):
    monkeypatch.setattr(adjust, "_BLOCK_PIXELS", 128)
    maximum = int(pixels.INTEGER_MAX[depth])
    bgra = np.zeros((7, 65, 4), dtype=pixels.DTYPES[depth])
    bgra[:] = (0, 0, maximum, 0)
    bgra[-1, -1, 3] = maximum
    mask = np.full(bgra.shape[:2], 255, np.uint8)
    mask[-1, -1] = 0
    params = dict(source_color="#ff0000", target_color="#00ff00")
    with pytest.raises(ValueError, match="no visible pixels") as reference:
        _reference(bgra, mask, **params)
    with pytest.raises(ValueError) as native:
        adjust.recolor_native(bgra, mask=mask, **params)
    assert str(native.value) == str(reference.value)


@pytest.mark.parametrize("shape,dtype", [((2, 1), np.uint8), ((1, 2), np.float32)])
def test_recolor_native_rejects_misaligned_or_normalized_selection(shape, dtype):
    bgra = np.array([[[0, 0, 255, 255], [0, 0, 255, 1]]], dtype=np.uint8)
    with pytest.raises(ValueError, match="selection"):
        adjust.recolor_native(bgra, source_color="#ff0000", target_color="#00ff00", mask=np.ones(shape, dtype))


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("tolerance", [1e-36, 0.009, 0.01, 35.0, 180.0])
@pytest.mark.parametrize("wide", [False, True])
def test_native_blocks_match_independent_red_to_green(dtype, tolerance, wide):
    """Use the original float32 equations, independent of the shared hue helpers."""
    import cv2

    rng = np.random.default_rng(1509)
    maximum = np.iinfo(dtype).max
    shape = (1, 131109) if wide else (321, 227)
    src = rng.integers(0, maximum + 1, (*shape[::-1], 4), dtype=dtype).transpose(1, 0, 2)
    src[:, ::31] = [0, 0, maximum, maximum // 2]
    src[:, 1::31, 3] = 0
    sel = rng.integers(0, 256, shape, dtype=np.uint8)
    sel[0, 0] = 255
    src.flags.writeable = sel.flags.writeable = False
    original = np.divide(src, float(maximum), dtype=np.float32)
    hsv = cv2.cvtColor(original, cv2.COLOR_BGR2HSV)
    distance = np.minimum(hsv[..., 0], 360 - hsv[..., 0])
    if tolerance < 0.01:
        distance[np.all(src[..., :3] == (0, 0, maximum), axis=-1)] = 0
    if tolerance < 1e-35:
        weights = (distance == 0).astype(np.float32)
    else:
        weights = np.clip((1 - distance / tolerance) * 3, 0, 1)
    weights *= np.clip((hsv[..., 1] - 0.1) * 10, 0, 1)
    weights[src[..., 3] == 0] = 0
    weights *= np.divide(sel, 255, dtype=np.float32)
    hsv[..., 0] = (hsv[..., 0] + 120) % 360
    shifted = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    w = weights[..., None]
    mixed = original[..., :3] * (1 - w) + shifted * w
    expected = src.copy()
    expected[..., :3] = np.rint(np.clip(mixed, 0, 1) * float(maximum))
    result = adjust.recolor_native(src, source_color="#ff0000", target_color="#00ff00",
                                   tolerance=tolerance, mask=sel)
    np.testing.assert_array_equal(result, expected)


def test_hue_work_buffers_bound_float_storage(monkeypatch):
    """Keep alpha native and avoid expanding an entire fourth channel to float."""
    image = np.full((41, 4096, 4), (0, 0, 65535, 32123), dtype=np.uint16)
    convert = adjust.cv2.cvtColor
    sizes = []

    def observe(block, *args, **kwargs):
        if block.dtype == np.float32:
            sizes.append(block.nbytes)
        return convert(block, *args, **kwargs)

    monkeypatch.setattr(adjust.cv2, "cvtColor", observe)
    adjust.recolor_native(image, source_color="#ff0000", target_color="#00ff00")
    assert sizes and max(sizes) <= 65536 * 3 * 4


def test_nonzero_hue_and_soft_mask_match_original_weights():
    rng = np.random.default_rng(8123)
    hsv = rng.random((7, 1237, 3), dtype=np.float32)
    hsv[..., 0] *= 360
    alpha = rng.choice([0, 1, 255], hsv.shape[:2]).astype(np.uint8)
    mask = rng.random(hsv.shape[:2], dtype=np.float32)
    distance = np.abs(hsv[..., 0] - 351.25)
    distance = np.minimum(distance, 360 - distance)
    expected = np.clip((1 - distance / 35.0) * 3, 0, 1)
    expected *= np.clip((hsv[..., 1] - 0.1) * 10, 0, 1)
    expected[alpha == 0] = 0
    expected *= mask
    hsv.flags.writeable = False
    weights = adjust._hue_weight(hsv, alpha, 351.25, 35.0, mask, None, "#ff0025")
    np.testing.assert_array_equal(weights, expected)
