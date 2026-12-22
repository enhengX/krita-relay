"""Measure native RGB colors and replace matching pixels without changing alpha."""
import cv2
import numpy as np

from .pixels import INTEGER_MAX


def sample_color(rgba, depth):
    pixel = rgba[0, 0]
    native = np.rint(pixel * INTEGER_MAX[depth]).astype(int)
    return {"color": "#" + _rgb8(pixel).tobytes().hex().upper(), "rgba": native.tolist()}


def find_color(rgba, origin, *, color, tolerance, limit):
    mask = _match(rgba, color, tolerance)
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    # Label zero is the background. Rank all components before limiting the response.
    components = stats[1:]
    largest = np.argsort(-components[:, cv2.CC_STAT_AREA], kind="stable")[:limit]
    matches = []
    for x, y, w, h, area in components[largest].tolist():
        matches.append({"rect": {"x": origin[0] + x, "y": origin[1] + y, "width": w, "height": h},
                        "pixels": area})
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


def replace_color(rgba, *, source_color, target_color, tolerance, mask=None):
    matched = _match(rgba, source_color, tolerance).astype(bool)
    if mask is not None:
        matched &= mask > 0
    if not matched.any():
        raise ValueError("no visible pixels match source_color within the specified RGB tolerance and region")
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
