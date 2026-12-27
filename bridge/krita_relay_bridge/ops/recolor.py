"""Validation of guarded, native-depth recolor patches."""
from __future__ import annotations

import os
import stat
from pathlib import Path

from .. import protocol
from ..dispatch import OpError
from .common import require_cache_output_path


def read_recolor_file(ctx, path, expected, *, label, sibling=None):
    """Read one bounded, private exchange file, without exposing its path in errors."""
    try:
        path = Path(require_cache_output_path(ctx, path, "pixels", label=label, suffix=".bin"))
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected or info.st_nlink != 1:
            raise OpError(protocol.INVALID_PARAMS, f"Invalid file for {label}")
        if sibling is not None:
            other = Path(sibling)
            if path.parent.resolve() != other.parent.resolve() or path.samefile(other):
                raise OpError(protocol.INVALID_PARAMS, "The hide_mask must be a separate file beside the patch")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise OpError(protocol.INVALID_PARAMS, f"File changed while opening {label}")
            data = stream.read(expected + 1)
    except (OSError, RuntimeError, ValueError):
        raise OpError(protocol.INVALID_PARAMS, f"Cannot read {label}") from None
    if len(data) != expected:
        raise OpError(protocol.INVALID_PARAMS, f"Wrong file size for {label}")
    return data


# Each lookup produces a full byte per pixel so that AND, OR and XOR can
# compare independent byte planes in bulk, without NumPy on Krita's UI thread.
_NONZERO = bytes([0] + [255] * 255)
_OPAQUE = bytes([0] * 255 + [255])
_BLOCK_PIXELS = 16384


def _validate_block(old, new, channel_bytes, selection, hide):
    """Validate a contiguous run of BGRA pixels, including both bytes of U16."""
    stride = channel_bytes * 4
    count = len(new) // stride
    visible = alpha_difference = 0
    opaque = None
    for i in range(3 * channel_bytes, stride):
        alpha = new[i::stride]
        visible |= int.from_bytes(alpha.translate(_NONZERO), "little")
        full = int.from_bytes(alpha.translate(_OPAQUE), "little")
        opaque = full if opaque is None else opaque & full
        alpha_difference |= int.from_bytes(alpha, "little") ^ int.from_bytes(old[i::stride], "little")

    # Zero-alpha holes leave the source alone. Only translucent edits need a mask.
    if (visible ^ opaque) != (int.from_bytes(hide, "little") if hide is not None else 0):
        raise OpError(protocol.INVALID_PARAMS, "hide_mask must cover exactly the translucent patch pixels")
    if not visible:
        return False
    difference = 0
    for i in range(3 * channel_bytes):
        difference |= int.from_bytes(new[i::stride], "little") ^ int.from_bytes(old[i::stride], "little")
    changed = int.from_bytes(difference.to_bytes(count, "little").translate(_NONZERO), "little")
    if selection is not None:
        changed &= int.from_bytes(selection.translate(_NONZERO), "little")
    if visible & alpha_difference or visible & changed != visible:
        raise OpError(protocol.INVALID_PARAMS, "Recolor patch conflicts with source or selection")
    return True


def validate_recolor_pixels(region, bounds, depth, patch, source, selection, hide):
    """Map patch rows onto the original read, bounding temporary storage even on wide images."""
    rx, ry, rw, _ = region
    x, y, w, h = bounds
    channel_bytes = 1 if depth == "U8" else 2
    stride = channel_bytes * 4
    changed = False
    # A full-width patch maps to one contiguous range in the source.
    rows, width = (1, w * h) if w == rw else (h, w)
    for row in range(rows):
        start = (y - ry + row) * rw + x - rx
        for col in range(0, width, _BLOCK_PIXELS):
            count = min(_BLOCK_PIXELS, width - col)
            i, j = start + col, row * width + col
            changed |= _validate_block(
                source[i * stride:(i + count) * stride], patch[j * stride:(j + count) * stride],
                channel_bytes, selection[i:i + count] if selection is not None else None,
                hide[j:j + count] if hide is not None else None,
            )
    if not changed:
        raise OpError(protocol.INVALID_PARAMS, "Recolor patch contains no changes")


def composite_risks(doc, source, result=None):
    """Return risk categories only. Never send layer style data to the client."""
    risks = set()
    try:
        pending = list(doc.rootNode().childNodes())
        while pending:
            item = pending.pop()
            kind = item.type()
            if kind == "clonelayer":
                risks.add("clone")
            elif kind in ("filterlayer", "filtermask"):
                risks.add("filter")
            pending.extend(item.childNodes())
        layers = [result] if result is not None else []
        while source is not None:
            parent = source.parentNode()
            if parent is None:
                break
            layers.append(source)
            source = parent
        for layer in layers:
            style = getattr(layer, "layerStyleToAsl", None)
            if not callable(style):
                risks.add("style_unknown")
            elif style():
                risks.add("style")
    except (AttributeError, RuntimeError, TypeError, ValueError):
        risks.add("inspection_incomplete")
    return sorted(risks)
