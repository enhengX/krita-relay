"""Adjust straight, normalized float32 RGBA pixels."""
from colorsys import rgb_to_hsv
from typing import Literal

import cv2
import numpy as np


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
    hsv, weight = _match(rgba, source_hue, tolerance, mask)
    hsv[..., 0] = (hsv[..., 0] + target_hue - source_hue) % 360
    hsv[..., 1] = np.minimum(hsv[..., 1] * (target_sat / source_sat), 1)
    replacement = cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB)
    out = rgba.copy()
    out[..., :3] = rgba[..., :3] * (1 - weight) + replacement * weight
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
        _, weight = _match(rgba, source_hue, tolerance, mask)
    gray = cv2.cvtColor(rgba, cv2.COLOR_RGBA2GRAY)
    out = rgba.copy()
    rgb = gray[..., None] * (1 - weight) + rgba[..., :3] * weight
    np.copyto(out[..., :3], rgb, where=rgba[..., 3:] > 0)
    return out


def _color(color: str) -> tuple[float, float]:
    hue, saturation, _ = rgb_to_hsv(*bytes.fromhex(color[1:]))
    return hue * 360, saturation


def _match(
    rgba: np.ndarray, hue: float, tolerance: float, mask: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray]:
    hsv = cv2.cvtColor(rgba, cv2.COLOR_RGB2HSV)
    distance = np.abs(hsv[..., 0] - hue)
    distance = np.minimum(distance, 360 - distance)
    # Fade the outer third of the hue band and the near-neutral saturation range.
    weight = np.clip((1 - distance / tolerance) * 3, 0, 1)
    weight *= np.clip((hsv[..., 1] - 0.1) * 10, 0, 1)
    weight[rgba[..., 3] == 0] = 0
    if mask is not None:
        weight *= mask
    if not weight.any():
        raise ValueError("no visible pixels match source_color within the specified hue tolerance and region")
    return hsv, weight[..., None]
