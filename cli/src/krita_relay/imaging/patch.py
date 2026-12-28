"""Build sparse recolor layers from differences at the native write precision."""
from dataclasses import dataclass

import numpy as np

from .pixels import DTYPES, INTEGER_MAX, pixel_size


@dataclass(frozen=True)
class Patch:
    bgra: np.ndarray
    origin: tuple[int, int]
    changed_pixels: int
    hide_mask: bytes | None


def _span(occupied: np.ndarray) -> slice:
    """Bound a nonempty axis without allocating indices for every occupied row or column."""
    return slice(int(occupied.argmax()), len(occupied) - int(occupied[::-1].argmax()))


def _packed(bgra: np.ndarray) -> np.ndarray:
    """One integer per pixel. A cropped row may still have a larger stride."""
    return bgra.view("<u4" if bgra.itemsize == 1 else "<u8")[..., 0]


def build_patch(before: np.ndarray, after: np.ndarray, meta: dict) -> Patch | None:
    """Compare native BGRA buffers without mutating either input."""
    depth = meta["color_depth"]
    if (depth not in INTEGER_MAX or before.shape != after.shape or before.ndim != 3
            or before.shape[2] != 4 or before.dtype != DTYPES[depth] or after.dtype != before.dtype):
        raise ValueError("Recoloring requires matching native U8 or U16 BGRA layers")
    height, width = before.shape[:2]
    pixel_size(width, height, 4 * before.itemsize)
    alpha = after[..., 3]
    if not np.array_equal(before[..., 3], alpha):
        raise ValueError("Recoloring must preserve native alpha")
    changed = (_packed(before) != _packed(after)) & (alpha > 0)
    count = int(np.count_nonzero(changed))
    if not count:
        return None

    x, y = meta["x"], meta["y"]
    bgra = after
    if count < changed.size:
        ys, xs = _span(changed.any(axis=1)), _span(changed.any(axis=0))
        x, y = x + xs.start, y + ys.start
        bgra = after[ys, xs]
        if count < bgra.shape[0] * bgra.shape[1]:
            bgra = bgra.copy()
            _packed(bgra)[~changed[ys, xs]] = 0
    alpha = bgra[..., 3]
    hide = (alpha > 0) & (alpha < INTEGER_MAX[depth])
    mask = (hide.astype(np.uint8) * 255).tobytes() if hide.any() else None
    return Patch(bgra, (x, y), count, mask)
