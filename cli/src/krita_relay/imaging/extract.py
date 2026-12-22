"""Extract straight-alpha artwork from a flat background or light paper."""

import cv2
import numpy as np


def remove_background(rgba: np.ndarray, *, color: str, tolerance: int) -> np.ndarray:
    """Key edge-connected pixels within the per-channel 0–255 tolerance."""
    key = np.frombuffer(bytes.fromhex(color[1:]), dtype=np.uint8).astype(np.float32)
    distance = np.abs(rgba[..., 0] * 255 - key[0])
    for channel in (1, 2):
        np.maximum(distance, np.abs(rgba[..., channel] * 255 - key[channel]), out=distance)

    visible = rgba[..., 3] > 0
    distance[~visible] = 0
    # A common border lets one four-connected fill reach all four sides, including transparent margins.
    candidates = np.pad((distance <= tolerance).astype(np.uint8), 1, constant_values=1)
    cv2.floodFill(candidates, None, (0, 0), 2)
    removed = (candidates[1:-1, 1:-1] == 2) & visible
    if not removed.any():
        raise ValueError("No visible background matches the specified color at the image edges")
    if not (visible & ~removed).any():
        raise ValueError("No foreground remains after background removal")

    result = rgba.copy()
    result[removed] = 0
    _unmatte_edges(result, removed, distance, key / 255)
    return result


def _unmatte_edges(result, removed, distance, key):
    cross = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    near_background = cv2.dilate(removed.astype(np.uint8), cross)
    contrast = cv2.dilate(distance, cross)
    y, x = np.nonzero((near_background != 0) & (result[..., 3] == 1) & (distance < contrast))
    coverage = distance[y, x] / contrast[y, x]
    delta = result[y, x, :3] - key

    # A pale outline next to a darker color isn't necessarily a blend of that color and the background.
    blends = np.zeros(len(y), bool)
    h, w = distance.shape
    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        neighbor = result[(y + dy).clip(0, h - 1), (x + dx).clip(0, w - 1)]
        error = delta - (neighbor[:, :3] - key) * coverage[:, None]
        blends |= (neighbor[:, 3] > 0) & (np.abs(error).max(axis=1) <= 2 / 255)
    result[y[blends], x[blends], :3] = np.clip(key + delta[blends] / coverage[blends, None], 0, 1)
    result[y[blends], x[blends], 3] = coverage[blends]


def line_art(rgba: np.ndarray, *, paper: int, maximum: float = 255.0) -> np.ndarray:
    """Map darkness below the paper level to the opacity of black ink."""
    gray = cv2.cvtColor(rgba, cv2.COLOR_RGBA2GRAY)
    result = np.zeros_like(rgba)
    result[..., 3] = np.maximum(1 - gray / (paper / 255), 0) * rgba[..., 3]
    if np.rint(result[..., 3].max() * np.float32(maximum)) == 0:
        raise ValueError("No visible ink is darker than the paper level")
    return result
