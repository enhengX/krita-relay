import numpy as np
import pytest

from krita_relay.imaging import pixels

U8 = {"width": 2, "height": 1, "color_depth": "U8", "channel_order": "BGRA"}


def test_u8_bgra_decodes_to_rgba():
    rgba = pixels.decode(bytes((0, 0, 255, 255, 255, 0, 0, 128)), U8)
    assert rgba.dtype == np.float32 and rgba.shape == (1, 2, 4)
    assert rgba[0, 0].tolist() == [1.0, 0.0, 0.0, 1.0]
    assert rgba[0, 1].tolist() == pytest.approx([0.0, 0.0, 1.0, 128 / 255])


@pytest.mark.parametrize("depth,order,dtype", [
    ("U8", "BGRA", "<u1"), ("U16", "BGRA", "<u2"), ("F16", "RGBA", "<f2"), ("F32", "RGBA", "<f4"),
])
def test_roundtrip_is_exact(depth, order, dtype):
    meta = {"width": 3, "height": 2, "color_depth": depth, "channel_order": order}
    rng = np.random.default_rng(1)
    if dtype.startswith("<u"):
        raw = rng.integers(0, np.iinfo(dtype).max + 1, size=24).astype(dtype)
    else:
        raw = rng.uniform(-0.5, 2.0, size=24).astype(dtype)  # floats outside 0..1 must be preserved verbatim
    data = raw.tobytes()
    assert pixels.encode(pixels.decode(data, meta), meta) == data


def test_integer_encode_clips_out_of_range():
    rgba = np.array([[[1.5, -0.2, 0.5, 1.0]]], dtype=np.float32)
    meta = {"width": 1, "height": 1, "color_depth": "U8", "channel_order": "BGRA"}
    assert pixels.encode(rgba, meta) == bytes((128, 0, 255, 255))


def test_wrong_length_is_rejected():
    with pytest.raises(ValueError):
        pixels.decode(b"\x00" * 7, U8)


def test_encode_integer_depth_maps_non_finite_without_warning():
    import warnings
    rgba = np.array([[[np.nan, np.inf, -np.inf, 1.0]]], dtype=np.float32)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        data = pixels.encode(rgba, {"color_depth": "U8", "channel_order": "RGBA"})
    assert list(data) == [0, 255, 0, 255]


@pytest.mark.parametrize("depth,order,expected", [
    ("U8", "BGRA", 96_000_000), ("U16", "BGRA", 192_000_000), ("F16", "RGBA", 192_000_000),
])
def test_large_supported_roi_reaches_byte_length_check(depth, order, expected):
    meta = {"width": 6000, "height": 4000, "color_depth": depth, "channel_order": order}
    with pytest.raises(ValueError, match=f"expected {expected} bytes"):
        pixels.decode(b"", meta)


@pytest.mark.parametrize("meta,error", [
    ({**U8, "width": 8193, "height": 8192}, "67108864 pixels"),
    ({"width": 6000, "height": 4000, "color_depth": "F32", "channel_order": "RGBA"}, "256 MiB"),
    ({**U8, "color_depth": "U32"}, "pixel format"),
    ({**U8, "height": True}, "dimensions"),
])
def test_native_limits_are_checked_before_reading_or_converting(meta, error, tmp_path):
    with pytest.raises(ValueError, match=error):
        pixels.decode(tmp_path / "does-not-exist", meta)
    with pytest.raises(ValueError, match=error):
        pixels.encode(np.zeros((1, 2, 4), np.float32), meta)


def test_native_exchange_accepts_a_path_and_checks_its_size(tmp_path):
    path = tmp_path / "native.bgra"
    path.write_bytes(bytes((0, 0, 255, 255, 255, 0, 0, 128)))
    assert pixels.encode(pixels.decode(path, U8), U8) == path.read_bytes()
    path.write_bytes(b"\0" * 9)
    with pytest.raises(ValueError, match="expected 8 bytes"):
        pixels.decode(path, U8)


@pytest.mark.parametrize("shape", [(2, 1, 4), (1, 2, 3), (2, 4)])
def test_encode_checks_array_shape_against_native_metadata(shape):
    with pytest.raises(ValueError, match="shape"):
        pixels.encode(np.zeros(shape, np.float32), U8)


@pytest.mark.parametrize("source,expected", [
    (np.array([[0, 32768]], np.uint16), [[[0, 0, 0, 1], [32768 / 65535] * 3 + [1]]]),
    (np.array([[[64]]], np.uint8), [[[64 / 255, 64 / 255, 64 / 255, 1]]]),
    (np.array([[[0, 10, 255]]], np.uint8), [[[1, 10 / 255, 0, 1]]]),
    (np.array([[[65535, 32768, 0, 16]]], np.uint16), [[[0, 32768 / 65535, 1, 16 / 65535]]]),
    (np.array([[[1.5, 0.25, -1, np.nan], [0.6, 0, 1, 0.25]]], np.float32),
     [[[0, 0.25, 1, 0], [1, 0, 0.6, 0.25]]]),
    (np.array([[np.finfo(np.float64).max, -np.finfo(np.float64).max]]), [[[1, 1, 1, 1], [0, 0, 0, 1]]]),
])
def test_from_cv_image_converts_layout_and_range_without_premultiplying(source, expected, recwarn):
    rgba = pixels.from_cv_image(source)
    assert rgba.dtype == np.float32
    np.testing.assert_allclose(rgba, expected, atol=1e-7)
    assert not recwarn


@pytest.mark.parametrize("image", [np.zeros((2, 3, 2), np.uint8), np.zeros((2, 3), np.int16)])
def test_from_cv_image_rejects_unsupported_layout_and_sample_type(image):
    with pytest.raises(ValueError, match="OpenCV image"):
        pixels.from_cv_image(image)
