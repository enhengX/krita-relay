"""Measure native RGB colors and replace matching pixels without changing alpha."""
import math

import cv2
import numpy as np

from .pixels import INTEGER_MAX

_BLOCK_PIXELS = 128 * 1024
_NO_MATCH = "no visible pixels match source_color within the specified RGB tolerance and region"


def sample_color(rgba, depth):
    pixel = rgba[0, 0]
    native = np.rint(pixel * INTEGER_MAX[depth]).astype(int)
    return {"color": "#" + _rgb8(pixel).tobytes().hex().upper(), "rgba": native.tolist()}


def _nearest_component_point(labels, label, x, y, w, h, cx, cy) -> tuple[int, int]:
    # math.ceil(c - 0.5) breaks exact .5 ties toward the smaller index (row-major order).
    px, py = math.ceil(cx - 0.5), math.ceil(cy - 0.5)
    if x <= px < x + w and y <= py < y + h and int(labels[py, px]) == label:
        return px, py
    rows = max(1, _BLOCK_PIXELS // w)
    best = None
    best_dist2 = math.inf
    for row in range(y, y + h, rows):
        end = min(y + h, row + rows)
        ys, xs = np.nonzero(labels[row:end, x:x + w] == label)
        if not ys.size:
            continue
        dx = (xs.astype(np.float64) + x) - cx
        dy = (ys.astype(np.float64) + row) - cy
        dist2 = dx * dx + dy * dy
        nearest = int(np.argmin(dist2))
        cand = float(dist2[nearest])
        if cand < best_dist2:
            best_dist2 = cand
            best = (x + int(xs[nearest]), row + int(ys[nearest]))
    if best is None:
        raise ValueError(f"connected component {label} not found inside its bounding box")
    return best


def find_color(rgba, origin, *, color, tolerance, limit):
    mask = _match(rgba, color, tolerance)
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
    # Label zero is the background. Rank all components before limiting the response.
    components = stats[1:]
    largest = np.argsort(-components[:, cv2.CC_STAT_AREA], kind="stable")[:limit]
    matches = []
    for index in largest.tolist():
        label = index + 1
        x, y, w, h, area = stats[label].tolist()
        sx, sy = _nearest_component_point(
            labels, label, x, y, w, h, float(centroids[label, 0]), float(centroids[label, 1])
        )
        matches.append({
            "rect": {"x": origin[0] + x, "y": origin[1] + y, "width": w, "height": h},
            "pixels": area,
            "sample_point": {"x": origin[0] + sx, "y": origin[1] + sy},
        })
    total = int(components[:, cv2.CC_STAT_AREA].sum())
    return {"matched_pixels": total, "coverage": total / mask.size,
            "regions_found": count - 1, "matches": matches}


def analyze(rgba, limit):
    visible = rgba[..., 3] > 0
    total = int(visible.sum())
    if not total:
        return {"visible_pixels": 0, "coverage": 0.0, "brightness": None, "contrast": None, "palette": []}

    gray = cv2.cvtColor(rgba, cv2.COLOR_RGBA2GRAY)
    mean, stddev = cv2.meanStdDev(gray, mask=visible.view(np.uint8))
    rgb = _rgb8(rgba)[visible]
    packed = rgb[:, 0].astype(np.uint32)
    for channel in (1, 2):
        packed <<= 8
        packed |= rgb[:, channel]
    colors, counts = np.unique(packed, return_counts=True)
    frequent = np.argsort(-counts, kind="stable")[:limit]
    palette = [{"color": f"#{colors[i]:06X}", "pixels": int(counts[i])} for i in frequent]
    return {"visible_pixels": total, "coverage": total / visible.size, "palette": palette,
            "brightness": round(mean.item() * 255, 3), "contrast": round(stddev.item() * 255, 3)}


def replace_native(bgra, *, source_color, target_color, tolerance, mask=None):
    """Match native BGRA pixels, optionally blending by original U8 selection weights."""
    if bgra.dtype not in (np.uint8, np.uint16) or bgra.ndim != 3 or bgra.shape[2] != 4:
        raise ValueError("expected a U8 or U16 BGRA image")
    if mask is not None and (mask.dtype != np.uint8 or mask.shape != bgra.shape[:2]):
        raise ValueError("expected an aligned U8 selection")
    # The original matcher rounds U16 samples to the nearest RGB8 code.
    # Each code c covers 257*c +/- 128, clipped at black and white.
    unit = 257 if bgra.itemsize == 2 else 1
    maximum, half = 255 * unit, unit // 2
    source = bytes.fromhex(source_color[1:])[::-1]
    low = tuple(max(0, (v - tolerance) * unit - half) for v in source) + (1,)
    high = tuple(min(maximum, (v + tolerance) * unit + half) for v in source) + (maximum,)
    target = bytes.fromhex(target_color[1:])[::-1]
    if mask is not None:
        return _replace_selected(bgra, mask, low, high, target, unit)
    matched = cv2.inRange(bgra, low, high).view(bool)
    if not matched.any():
        raise ValueError(_NO_MATCH)
    out = bgra.copy()
    for channel, value in enumerate(target):
        np.copyto(out[..., channel], value * unit, where=matched)
    return out


def _replace_selected(bgra, mask, low, high, target, unit):
    # Keep the original float32 blend and nearest-even rounding. Only the
    # selected block and one color channel need float storage at a time.
    height, width = mask.shape
    rows = max(1, _BLOCK_PIXELS // width)
    maximum = 255 * unit
    normalized = np.frombuffer(target, np.uint8).astype(np.float32) / 255
    out = bgra.copy()
    found = False
    for y in range(0, height, rows):
        for x in range(0, width, _BLOCK_PIXELS):
            area = np.s_[y:y + rows, x:x + _BLOCK_PIXELS]
            selection = mask[area]
            if not selection.any():
                continue
            src, dst = bgra[area], out[area]
            matched = cv2.inRange(src, low, high).view(bool)
            matched &= selection > 0
            if not matched.any():
                continue
            found = True
            if np.all(selection == 255):
                for channel, value in enumerate(target):
                    np.copyto(dst[..., channel], value * unit, where=matched)
                continue
            weight = np.divide(selection, 255, dtype=np.float32)
            for channel, value in enumerate(normalized):
                samples = np.divide(src[..., channel], maximum, dtype=np.float32)
                samples += (value - samples) * weight
                np.clip(samples, 0, 1, out=samples)
                np.multiply(samples, maximum, out=samples)
                np.rint(samples, out=samples)
                np.copyto(dst[..., channel], samples, where=matched, casting="unsafe")
    if not found:
        raise ValueError(_NO_MATCH)
    return out


def replace_color(rgba, *, source_color, target_color, tolerance, mask=None):
    matched = _match(rgba, source_color, tolerance).astype(bool)
    if mask is not None:
        matched &= mask > 0
    if not matched.any():
        raise ValueError(_NO_MATCH)
    target = np.array(list(bytes.fromhex(target_color[1:])), dtype=np.float32) / 255
    out = rgba.copy()
    rgb = out[..., :3]
    if mask is None:
        rgb[matched] = target
    else:
        rgb[matched] += (target - rgb[matched]) * mask[matched, None]
    return out


def _match(rgba, color, tolerance):
    channels = bytes.fromhex(color[1:])
    low = tuple(v - tolerance for v in channels)
    high = tuple(v + tolerance for v in channels)
    matches = cv2.inRange(_rgb8(rgba), low, high)
    matches[rgba[..., 3] == 0] = 0
    return matches


def _rgb8(rgba):
    return np.rint(rgba[..., :3] * 255).astype(np.uint8)
