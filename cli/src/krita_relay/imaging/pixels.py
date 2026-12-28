"""Convert between Krita native pixel bytes and float32 RGBA arrays (H x W x 4).

Integer RGBA (U8/U16) uses BGRA order normalized to [0, 1]; floating-point
formats (F16/F32) use RGBA order and preserve out-of-range HDR values as-is.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

SRGB_PROFILE = "sRGB-elle-V2-srgbtrc.icc"
MAX_TARGET_PIXELS = 64 * 1024 * 1024
MAX_PIXEL_BYTES = 256 * 1024 * 1024
DTYPES = {"U8": np.dtype("<u1"), "U16": np.dtype("<u2"), "F16": np.dtype("<f2"),
          "F32": np.dtype("<f4")}
INTEGER_MAX = {"U8": 255.0, "U16": 65535.0}
RGBA = (0, 1, 2, 3)
BGRA = (2, 1, 0, 3)


def pixel_size(width, height, bytes_per_pixel):
    if any(type(value) is not int or value <= 0 for value in (width, height)):
        raise ValueError("pixel dimensions must be positive integers")
    area = width * height
    if area > MAX_TARGET_PIXELS:
        raise ValueError(f"{width}x{height} exceeds {MAX_TARGET_PIXELS} pixels")
    size = area * bytes_per_pixel
    if size > MAX_PIXEL_BYTES:
        raise ValueError(f"{width}x{height} pixel buffer exceeds 256 MiB")
    return size


def _native_format(meta, *, encoding=False):
    depth, order = meta.get("color_depth"), meta.get("channel_order")
    if not isinstance(depth, str) or depth not in DTYPES:
        raise ValueError("unsupported native pixel format or channel order")
    native_order = "BGRA" if depth in INTEGER_MAX else "RGBA"
    if order != native_order and not (encoding and order == "RGBA"):
        raise ValueError("unsupported native pixel format or channel order")
    return depth, order, DTYPES[depth]


def decode(data: bytes | Path, meta: dict) -> np.ndarray:
    """Decode the native bytes to floating-point RGBA."""
    return to_rgba(native_array(data, meta), meta)


def native_array(data: bytes | Path, meta: dict) -> np.ndarray:
    """Bound the exchange read and keep the same buffer for hashing and decoding."""
    depth, _, dtype = _native_format(meta)
    width, height = meta.get("width"), meta.get("height")
    expected = pixel_size(width, height, 4 * dtype.itemsize)
    if isinstance(data, Path):
        size = data.stat().st_size
        if size != expected:
            raise ValueError(f"expected {expected} bytes for {width}x{height} {depth}, got {size}")
        with data.open("rb") as source:
            data = source.read(expected + 1)
    if len(data) != expected:
        raise ValueError(f"expected {expected} bytes for {width}x{height} {depth}, got {len(data)}")
    return np.frombuffer(data, dtype).reshape(height, width, 4)


def to_rgba(native: np.ndarray, meta: dict) -> np.ndarray:
    depth = meta["color_depth"]
    if depth not in INTEGER_MAX:
        return native.astype(np.float32)
    rgba = np.empty(native.shape, dtype=np.float32)
    for channel, source in enumerate(BGRA):
        np.divide(native[..., source], INTEGER_MAX[depth], dtype=np.float32, out=rgba[..., channel])
    return rgba


def quantize_bgra(rgba: np.ndarray, depth: str) -> np.ndarray:
    """Convert normalized float RGBA to Krita's integer BGRA exactly once."""
    if depth not in INTEGER_MAX or rgba.dtype.kind != "f" or rgba.ndim != 3 or rgba.shape[2] != 4:
        raise ValueError("expected floating-point RGBA for a U8 or U16 output")
    pixel_size(rgba.shape[1], rgba.shape[0], 4 * DTYPES[depth].itemsize)
    return _quantize_unit(rgba, DTYPES[depth], INTEGER_MAX[depth], BGRA)


def native_buffer(bgra: np.ndarray, meta: dict) -> memoryview:
    """Expose a bounded, contiguous patch without a second encoding or bytes copy."""
    depth, _, dtype = _native_format(meta)
    width, height = meta["width"], meta["height"]
    pixel_size(width, height, 4 * dtype.itemsize)
    if depth not in INTEGER_MAX or bgra.dtype != dtype or bgra.shape != (height, width, 4):
        raise ValueError("expected matching native BGRA dimensions and depth")
    return memoryview(np.ascontiguousarray(bgra)).cast("B")


def encode(rgba: np.ndarray, meta: dict) -> bytes:
    if rgba.dtype.kind != "f":
        raise ValueError("expected floating-point RGBA array")
    depth, order, dtype = _native_format(meta, encoding=True)
    shape = rgba.shape
    width = meta.get("width", shape[1] if len(shape) == 3 else None)
    height = meta.get("height", shape[0] if len(shape) == 3 else None)
    pixel_size(width, height, 4 * dtype.itemsize)
    if shape != (height, width, 4):
        raise ValueError("RGBA array shape does not match native pixel dimensions")
    if depth in INTEGER_MAX:
        sources = BGRA if order == "BGRA" else RGBA
        return _quantize_unit(rgba, dtype, INTEGER_MAX[depth], sources).tobytes()
    return np.ascontiguousarray(rgba, dtype=dtype).tobytes()


def from_cv_image(image: np.ndarray) -> np.ndarray:
    """Convert OpenCV Gray/BGR/BGRA to straight float32 RGBA in [0, 1]."""
    if image.ndim == 2:
        image = image[..., None]
    if (image.ndim != 3 or image.shape[2] not in (1, 3, 4)
            or (image.dtype.kind != "f" and image.dtype not in (np.uint8, np.uint16))):
        raise ValueError("unsupported OpenCV image layout or sample type")
    height, width, channels = image.shape
    pixel_size(width, height, channels * image.dtype.itemsize)
    rgba = np.empty((height, width, 4), dtype=np.float32)
    sources = (0, 0, 0) if channels == 1 else BGRA[:channels]
    if image.dtype.kind == "f":
        for channel, source in enumerate(sources):
            np.fmin(np.fmax(image[..., source], 0.0), 1.0, out=rgba[..., channel])
    else:
        maximum = np.iinfo(image.dtype).max
        for channel, source in enumerate(sources):
            np.divide(image[..., source], maximum, dtype=np.float32, out=rgba[..., channel])
    if channels != 4:
        rgba[..., 3] = 1.0
    return rgba


def _quantize_unit(samples, dtype, maximum, sources):
    result = np.empty(samples.shape, dtype=dtype)
    work = np.empty(samples.shape[:2], dtype=np.result_type(samples.dtype, np.float32))
    for channel, source in enumerate(sources):
        np.fmax(samples[..., source], 0.0, out=work)
        np.fmin(work, 1.0, out=work)
        np.multiply(work, maximum, out=work)
        np.rint(work, out=work)
        result[..., channel] = work
    return result
