"""Adjust straight RGBA pixels and render native BGRA recolors in bounded blocks."""
from colorsys import rgb_to_hsv
import os
from typing import Literal

import cv2
import numpy as np

_BLOCK_PIXELS = 64 * 1024
_PARALLEL_PIXELS = 1024 * 1024
_NO_HUE_MATCH = "no visible pixels match source_color within the specified hue tolerance and region"


def enhance(rgba: np.ndarray, *, mode: Literal["auto", "backlight"], strength: float = 1.0) -> np.ndarray:
    out = rgba.copy()
    visible = rgba[..., 3] > 0
    if mode == "backlight":
        np.power(rgba[..., :3], 1 / (1 + 0.18 * strength), out=out[..., :3], where=visible[..., None])
        return out

    hsv = cv2.cvtColor(rgba, cv2.COLOR_RGB2HSV)
    saturation, value = hsv[..., 1], hsv[..., 2]
    _, spread = cv2.meanStdDev(value, mask=visible.view(np.uint8))
    # A bounded S-curve boosts low-contrast images more and keeps both endpoints fixed.
    contrast = min(0.9, max(0.2, 1 - 2 * spread.item()))
    value += strength * contrast * value * (1 - value) * (value - 0.5)
    saturation += strength * 0.3 * saturation * (1 - saturation)
    np.copyto(out[..., :3], cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB), where=visible[..., None])
    return out


def recolor(
    rgba: np.ndarray, *, source_color: str, target_color: str,
    tolerance: float = 15.0, mask: np.ndarray | None = None,
) -> np.ndarray:
    source_hue, source_sat = _color(source_color)
    target_hue, target_sat = _color(target_color)
    hsv, weight = _match(rgba, source_hue, tolerance, mask, source_color)
    _shift_hsv(hsv, source_hue, target_hue, target_sat / source_sat)
    replacement = cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB)
    out = rgba.copy()
    out[..., :3] = rgba[..., :3] * (1 - weight) + replacement * weight
    return out


def _shift_hsv(hsv, source_hue, target_hue, saturation_ratio):
    # All three angles are in [0, 360). The result can cross at most
    # one boundary. Keep the original order of float32 operations.
    hue = cv2.extractChannel(hsv, 0)
    hue += target_hue
    hue -= source_hue
    np.subtract(hue, 360, out=hue, where=hue >= 360)
    np.add(hue, 360, out=hue, where=hue < 0)
    cv2.insertChannel(hue, hsv, 0)
    sat = cv2.extractChannel(hsv, 1)
    sat *= saturation_ratio
    np.minimum(sat, 1, out=sat)
    cv2.insertChannel(sat, hsv, 1)


def recolor_native(
    bgra: np.ndarray, *, source_color: str, target_color: str,
    tolerance: float = 15.0, mask: np.ndarray | None = None,
) -> np.ndarray:
    """Keep BGRA order and native alpha. Selection weights are original U8 samples."""
    if bgra.dtype not in (np.uint8, np.uint16) or bgra.ndim != 3 or bgra.shape[2] != 4:
        raise ValueError("expected a U8 or U16 BGRA image")
    if mask is not None and (mask.dtype != np.uint8 or mask.shape != bgra.shape[:2]):
        raise ValueError("expected an aligned U8 selection")
    source_hue, source_sat = _color(source_color)
    target_hue, target_sat = _color(target_color)
    maximum = float(np.iinfo(bgra.dtype).max)
    height, width = bgra.shape[:2]
    rows = max(1, _BLOCK_PIXELS // width)
    out = np.empty(bgra.shape, dtype=bgra.dtype)

    def render_rows(y):
        found = False
        for x in range(0, width, _BLOCK_PIXELS):
            area = np.s_[y:y + rows, x:x + _BLOCK_PIXELS]
            src, dst = bgra[area], out[area]
            # Mix contiguous BGR planes and copy native alpha only at the end.
            colors = cv2.cvtColor(src, cv2.COLOR_BGRA2BGR)
            normalized = np.divide(colors, maximum, dtype=np.float32)
            hsv = cv2.cvtColor(normalized, cv2.COLOR_BGR2HSV)
            selection = None if mask is None else np.divide(mask[area], 255, dtype=np.float32)
            weight = _hue_weight(
                hsv, src[..., 3], source_hue, tolerance, selection, normalized[..., 2::-1], source_color,
            )
            if not weight.any():
                dst[:] = src
                continue
            found = True
            _shift_hsv(hsv, source_hue, target_hue, target_sat / source_sat)
            bgr = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
            if not np.all(weight == 1):
                # The converted HSV block is dead. Reuse it for weights so both
                # products stay contiguous and round separately before addition.
                mix = cv2.merge((weight,) * 3, dst=hsv)
                bgr *= mix
                np.subtract(1, mix, out=mix)
                normalized *= mix
                bgr += normalized
            np.clip(bgr, 0, 1, out=bgr)
            np.multiply(bgr, maximum, out=bgr)
            np.rint(bgr, out=bgr)
            colors[:] = bgr
            cv2.merge((colors, src[..., 3]), dst=dst)
        return found

    # NumPy and OpenCV release the GIL. Each task owns disjoint output
    # rows, with at most four blocks of scratch storage alive at once.
    starts = range(0, height, rows)
    workers = min(4, os.cpu_count() or 1, len(starts))
    if workers > 1 and width * height >= _PARALLEL_PIXELS:
        from concurrent.futures import ThreadPoolExecutor

        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = pool.map(render_rows, starts)
        except RuntimeError:
            # A host may refuse another thread. The pool has joined any
            # started workers, so it is safe to overwrite all rows serially.
            results = map(render_rows, starts)
    else:
        results = map(render_rows, starts)
    # Consume every result outside the scheduling fallback. A later block
    # can still raise, even after the first match.
    found = sum(results)
    if not found:
        raise ValueError(_NO_HUE_MATCH)
    return out


def keep_color(
    rgba: np.ndarray, *, source_color: str | None = None, tolerance: float = 15.0, mask: np.ndarray | None = None,
) -> np.ndarray:
    if source_color is None:
        if not np.any((mask > 0) & (rgba[..., 3] > 0)):
            raise ValueError("no visible pixels in the specified region")
        weight = mask[..., None]
    else:
        source_hue, _ = _color(source_color)
        _, weight = _match(rgba, source_hue, tolerance, mask, source_color)
    gray = cv2.cvtColor(rgba, cv2.COLOR_RGBA2GRAY)
    out = rgba.copy()
    rgb = gray[..., None] * (1 - weight) + rgba[..., :3] * weight
    np.copyto(out[..., :3], rgb, where=rgba[..., 3:] > 0)
    return out


def _color(color: str) -> tuple[float, float]:
    hue, saturation, _ = rgb_to_hsv(*bytes.fromhex(color[1:]))
    return hue * 360, saturation


def _match(
    rgba: np.ndarray, hue: float, tolerance: float, mask: np.ndarray | None, source_color: str,
) -> tuple[np.ndarray, np.ndarray]:
    hsv = cv2.cvtColor(rgba, cv2.COLOR_RGB2HSV)
    weight = _hue_weight(hsv, rgba[..., 3], hue, tolerance, mask, rgba[..., :3], source_color)
    if not weight.any():
        raise ValueError(_NO_HUE_MATCH)
    return hsv, weight[..., None]


def _hue_weight(hsv, alpha, hue, tolerance, mask, rgb, source_color):
    if not 0 < tolerance <= 180 or np.float32(tolerance) == 0:
        raise ValueError("hue tolerance must be positive in float32 and at most 180 degrees")
    distance = cv2.extractChannel(hsv, 0)
    distance -= hue
    np.abs(distance, out=distance)
    np.minimum(distance, 360 - distance, out=distance)
    # At one RGB8 chroma step a float32 epsilon in the HSV denominator
    # can shift hue by ~60 * 255 * eps = 0.00183 degrees. At 0.01 degrees
    # this fits inside the full-weight inner two thirds of the band.
    if tolerance < 0.01:
        # U8 c and U16 c*257 normalize to the same float32. Keep adjacent
        # codes distinct and apply saturation, alpha and selection below.
        source_rgb = np.frombuffer(bytes.fromhex(source_color[1:]), np.uint8)
        reference = np.divide(source_rgb, 255, dtype=np.float32)
        exact = rgb[..., 0] == reference[0]
        exact &= rgb[..., 1] == reference[1]
        exact &= rgb[..., 2] == reference[2]
        distance[exact] = 0
    # Fade the outer third of the hue band and the near-neutral saturation range.
    if tolerance < 1e-35:
        # Only exact U8/U16 hue matches survive this narrow a band. Dividing
        # other distances by a tiny tolerance can overflow before clipping.
        weight = (distance == 0).astype(np.float32)
    else:
        weight = distance
        weight /= tolerance
        np.subtract(1, weight, out=weight)
        weight *= 3
        np.clip(weight, 0, 1, out=weight)
    sat = cv2.extractChannel(hsv, 1)
    sat -= 0.1
    sat *= 10
    np.clip(sat, 0, 1, out=sat)
    weight *= sat
    weight[alpha == 0] = 0
    if mask is not None:
        weight *= mask
    return weight
