"""Validation of guarded, native-depth recolor patches."""
from __future__ import annotations

import os
import stat
from hashlib import sha256
from pathlib import Path

from ..node_wrappers import child_nodes
from .. import protocol
from ..dispatch import OpError
from .common import require_cache_output_path


def read_recolor_file(ctx, path, expected, *, label, digest, sibling=None):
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
    if not isinstance(digest, str) or len(digest) != 64 or sha256(data).hexdigest() != digest:
        raise OpError(protocol.INVALID_PARAMS, f"Recolor output does not match the supplied digest for {label}")
    return data


# Each lookup produces a full byte per pixel so that AND, OR and XOR can
# compare independent byte planes in bulk, without NumPy on Krita's UI thread.
_NONZERO = bytes([0] + [255] * 255)
_ZERO = bytes([255] + [0] * 255)
_OPAQUE = bytes([0] * 255 + [255])
_TRANSLUCENT = bytes([0] + [255] * 254 + [0])
_BLOCK_PIXELS = 16384


def _coverage(planes):
    """Return a nonzero indicator and the exact required hide mask per pixel."""
    if planes[0] == planes[-1]:
        # U8 and repeated-byte U16 alpha (including fully opaque blocks).
        return planes[0], planes[0].translate(_TRANSLUCENT)
    # U16 is visible when either byte is nonzero and opaque only when both are 255.
    low, high = (int.from_bytes(p, "little") for p in planes)
    count = len(planes[0])
    alpha = (low | high).to_bytes(count, "little")
    visible = int.from_bytes(alpha.translate(_NONZERO), "little")
    opaque = int.from_bytes((low & high).to_bytes(count, "little").translate(_OPAQUE), "little")
    return alpha, (visible ^ opaque).to_bytes(count, "little")


def _colors_changed(old, new, channel_bytes, holes):
    """Prove at least one changed color byte per visible pixel."""
    stride = channel_bytes * 4
    count = len(new) // stride
    # Holes are exempt. OR the byte differences, keeping each pixel independent.
    changed = holes
    for i in reversed(range(3 * channel_bytes)):
        a, b = old[i::stride], new[i::stride]
        if a == b:
            continue
        # A constant plane absent from the other input proves every pixel changed.
        if (a[0] not in b and a == a[:1] * count) or (b[0] not in a and b == b[:1] * count):
            return True
        changed |= int.from_bytes(a, "little") ^ int.from_bytes(b, "little")
        if 0 not in changed.to_bytes(count, "little"):
            return True
    return False


def _validate_block(old, new, channel_bytes, selection, hide):
    """Validate a contiguous run of BGRA pixels, including both bytes of U16."""
    stride = channel_bytes * 4
    start = 3 * channel_bytes
    planes = [new[i::stride] for i in range(start, stride)]
    alpha, required = _coverage(planes)
    if required != (hide if hide is not None else bytes(len(alpha))):
        raise OpError(protocol.INVALID_PARAMS, "hide_mask must cover exactly the translucent patch pixels")
    holes = 0
    if 0 in alpha:
        if alpha == bytes(len(alpha)):
            return False
        holes = int.from_bytes(alpha.translate(_ZERO), "little")
    # Verify all alpha bytes and selection weights before any color shortcut.
    conflict = 0
    for i, plane in enumerate(planes, start):
        before = old[i::stride]
        if before == plane:
            continue
        # Without a hide mask, coverage above proved every non-hole alpha
        # is fully opaque. An all-FF source plane therefore matches there.
        if hide is None and before == b"\xff" * len(plane):
            continue
        conflict |= int.from_bytes(before, "little") ^ int.from_bytes(plane, "little")
    if selection is not None and 0 in selection:
        conflict |= int.from_bytes(selection.translate(_ZERO), "little")
    if conflict & holes != conflict or not _colors_changed(old, new, channel_bytes, holes):
        raise OpError(protocol.INVALID_PARAMS, "Recolor patch conflicts with source or selection")
    return True


def _pack_rows(data, start, stride, width, rows):
    """Gather a bounded strip without copying the gaps between cropped rows."""
    return b"".join(data[i:i + width] for i in range(start, start + rows * stride, stride))


def validate_recolor_pixels(region, bounds, depth, patch, source, selection, hide):
    """Map patch rows onto the original read, bounding temporary storage even on wide images."""
    rx, ry, rw, _ = region
    x, y, w, h = bounds
    channel_bytes = 1 if depth == "U8" else 2
    stride = channel_bytes * 4
    changed = False
    # A full-width patch maps to one contiguous range in the source.
    rows, width = (1, w * h) if w == rw else (h, w)
    # Amortize byte-plane validation for thin columns. Also cap the number
    # of small Python slices held by join, even for single-pixel columns.
    group = min(1024, _BLOCK_PIXELS // width) if width < 512 and rows > 1 else 1
    for row in range(0, rows, group):
        start = (y - ry + row) * rw + x - rx
        if group > 1:
            n = min(rows - row, group)
            j, end = row * width, (row + n) * width
            changed |= _validate_block(
                _pack_rows(source, start * stride, rw * stride, width * stride, n),
                patch[j * stride:end * stride], channel_bytes,
                _pack_rows(selection, start, rw, width, n) if selection is not None else None,
                hide[j:end] if hide is not None else None,
            )
            continue
        for col in range(0, width, _BLOCK_PIXELS):
            count = min(_BLOCK_PIXELS, width - col)
            i, j = start + col, row * width + col
            changed |= _validate_block(
                bytes(source[i * stride:(i + count) * stride]), patch[j * stride:(j + count) * stride],
                channel_bytes, selection[i:i + count] if selection is not None else None,
                hide[j:j + count] if hide is not None else None,
            )
    if not changed:
        raise OpError(protocol.INVALID_PARAMS, "Recolor patch contains no changes")


def document_risks(doc):
    pending = list(child_nodes(doc.rootNode()))
    while pending:
        item = pending.pop()
        kind = item.type()
        if kind == "clonelayer":
            yield "clone"
        elif kind in ("filterlayer", "filtermask"):
            yield "filter"
        pending.extend(child_nodes(item))


def layer_risks(source, result):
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
            yield "style_unknown"
        elif style():
            yield "style"
        animated = getattr(layer, "animated", None)
        if callable(animated) and animated():
            yield "animated"
        for child in child_nodes(layer):
            kind = child.type()
            if kind == "transformmask":
                yield "transform"
            elif kind == "colorizemask":
                yield "colorize"


def composite_risks(doc, source, result=None):
    """Return risk categories only. Never send layer style data to the client."""
    risks = set()
    try:
        risks.update(document_risks(doc))
        risks.update(layer_risks(source, result))
    except (AttributeError, RuntimeError, TypeError, ValueError):
        risks.add("inspection_incomplete")
    return sorted(risks)
