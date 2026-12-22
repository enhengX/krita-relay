"""Premultiplied RGBA filtering for mosaic and local blur."""
from __future__ import annotations

import math

import cv2
import numpy as np


def pixelate_region(
    rgba: np.ndarray,
    mask_u8: np.ndarray,
    *,
    style: str,
    block_size: int,
    blur_radius: float,
    feather: float,
    origin: tuple[int, int] = (0, 0),
) -> tuple[np.ndarray, np.ndarray]:
    """Return the paint patch and the mask weights used to verify coverage."""
    pm = np.empty_like(rgba, dtype=np.float32)
    alpha_in = np.fmin(np.fmax(rgba[..., 3], 0.0), 1.0)
    pm[..., :3] = rgba[..., :3] * alpha_in[..., None]
    pm[..., 3] = alpha_in

    if style == "mosaic":
        filtered = _mosaic_blocks(pm, block_size, origin)
    else:
        pad = max(1, math.ceil(3.0 * blur_radius))
        ksize = 2 * pad + 1
        filtered = cv2.GaussianBlur(pm, (ksize, ksize), blur_radius, borderType=cv2.BORDER_REPLICATE)
        filtered[..., 3][_opaque_core(alpha_in == 1.0, ksize)] = 1.0

    filtered_alpha = np.fmin(np.fmax(filtered[..., 3], 0.0), 1.0)
    valid = filtered_alpha > 1e-6
    straight_rgb = np.zeros((*rgba.shape[:2], 3), dtype=np.float32)
    np.divide(filtered[..., :3], filtered_alpha[..., None], out=straight_rgb, where=valid[..., None])

    weight = _feather_weight(mask_u8, feather)
    if feather:
        weight[_opaque_core(mask_u8 == 255, 2 * math.ceil(3.0 * feather) + 1)] = 1.0
        np.minimum(weight, 1.0, out=weight)
    out_alpha = np.where(valid, filtered_alpha * weight, np.float32(0.0))
    patch = _masked_rgba(straight_rgb, out_alpha)
    return patch, weight


def _feather_weight(mask_u8: np.ndarray, feather: float) -> np.ndarray:
    weight = mask_u8.astype(np.float32) / np.float32(255.0)
    if feather <= 0.0:
        return weight
    pad = math.ceil(3.0 * feather)
    ksize = 2 * pad + 1
    return cv2.GaussianBlur(weight, (ksize, ksize), feather, borderType=cv2.BORDER_REPLICATE)


def _opaque_core(opaque: np.ndarray, ksize: int) -> np.ndarray:
    # GaussianBlur can round a uniform 1.0 down in float32. Check the exact kernel footprint.
    return cv2.erode(opaque.astype(np.uint8), np.ones((ksize, ksize), np.uint8)) != 0


def _masked_rgba(rgb: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    out = np.zeros((*alpha.shape, 4), dtype=np.float32)
    active = alpha > 0.0
    out[..., :3][active] = rgb[active]
    out[..., 3][active] = alpha[active]
    return out


def _mosaic_blocks(pm: np.ndarray, block_size: int, origin: tuple[int, int]) -> np.ndarray:
    h, w, _ = pm.shape
    out = np.empty_like(pm, dtype=np.float32)
    for dst_y, src_y, rows in _mosaic_spans(h, origin[1], block_size):
        for dst_x, src_x, cols in _mosaic_spans(w, origin[0], block_size):
            samples = pm[src_y, src_x]
            dest = out[dst_y, dst_x]
            grid = samples.reshape(rows, samples.shape[0] // rows, cols, samples.shape[1] // cols, 4)
            blocks = dest.reshape(rows, dest.shape[0] // rows, cols, dest.shape[1] // cols, 4)
            blocks[:] = grid.mean(axis=(1, 3), dtype=np.float64, keepdims=True)
    return out


def _mosaic_spans(length: int, origin: int, block_size: int):
    """Yield output span, sample span and block count for each edge and the full grid."""
    first = min((-origin) % block_size, length)
    if first:
        yield slice(0, first), slice(0, block_size if first == 1 else first), 1
    count, last = divmod(length - first, block_size)
    if count:
        middle = slice(first, length - last)
        yield middle, middle, count
    if last:
        yield slice(-last, None), slice(-block_size if last == 1 else -last, None), 1
