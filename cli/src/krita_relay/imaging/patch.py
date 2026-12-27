"""Build sparse recolor layers from differences at the native write precision."""
from dataclasses import dataclass

import numpy as np

from .pixels import DTYPES, INTEGER_MAX, encode, pixel_size

_BLOCK_PIXELS = 256 * 1024


@dataclass(frozen=True)
class Patch:
    rgba: np.ndarray
    origin: tuple[int, int]
    changed_pixels: int
    hide_mask: bytes | None


def _span(occupied: np.ndarray) -> slice:
    """Bound a nonempty axis without allocating indices for every occupied row or column."""
    return slice(int(occupied.argmax()), len(occupied) - int(occupied[::-1].argmax()))


def build_patch(before: np.ndarray, after: np.ndarray, meta: dict) -> Patch | None:
    depth = meta["color_depth"]
    if depth not in INTEGER_MAX or before.shape != after.shape:
        raise ValueError("Recoloring requires matching U8 or U16 layers")
    height, width = before.shape[:2]
    pixel_size(width, height, 4 * DTYPES[depth].itemsize)
    fmt = {"color_depth": depth, "channel_order": "BGRA"}

    def native(block):
        return np.frombuffer(encode(block, fmt), DTYPES[depth]).reshape(block.shape)

    # Bound both native buffers even for a single extremely wide row.
    changed = np.empty((height, width), bool)
    hide = np.empty((height, width), np.uint8)
    rows = max(1, _BLOCK_PIXELS // width)
    for y in range(0, height, rows):
        for x in range(0, width, _BLOCK_PIXELS):
            block = np.s_[y:y + rows, x:x + _BLOCK_PIXELS]
            source, result = native(before[block]), native(after[block])
            alpha = result[..., 3]
            if not np.array_equal(source[..., 3], alpha):
                raise ValueError("Recoloring must preserve native alpha")
            changed[block] = (alpha > 0) & np.any(source != result, axis=2)
            hide[block] = changed[block] & (alpha < INTEGER_MAX[depth])

    count = int(np.count_nonzero(changed))
    if not count:
        return None
    ys, xs = _span(changed.any(axis=1)), _span(changed.any(axis=0))
    rgba = after[ys, xs].copy()
    rgba[~changed[ys, xs]] = 0
    mask = hide[ys, xs]
    hide_mask = None
    if mask.any():
        mask *= 255
        hide_mask = mask.tobytes()
    return Patch(rgba, (meta["x"] + xs.start, meta["y"] + ys.start), count, hide_mask)
