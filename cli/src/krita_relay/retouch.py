"""Apply a localized mosaic or blur on a separate paint layer."""
from __future__ import annotations

import math

import numpy as np

from krita_relay.contract.wire import protocol
from .domain_helpers import (
    check_region_budget, check_rgba_format, create_paint_layer, find_node, read_pixels,
    resolve_placement, resolve_ref_rect_from_info,
)
from .imaging import coords, pixels, retouch
from .paths import pixel_exchange


def execute(command, params, *, bridge, target, layer, deadline_mono):
    protocol.remaining(deadline_mono)
    info = bridge.call("doc.info", target)
    doc_id = info["document_id"]
    fmt = check_rgba_format(info, op_name="retouch +pixelate")
    merged = params["sample_merged"]
    source, source_bounds = _pixel_source(info, layer, merged)
    placement = resolve_placement(info, params, default_above_uuid=source.get("layer"))
    mask_box = coords.resolve_rect(
        **params["rect"], coord_space=params["coord_space"], ref_rect=resolve_ref_rect_from_info(info, params),
    )

    style = params["style"]
    block_size = params["block_size"] or 16
    blur_radius = params["blur_radius"] or 12.0
    pad = math.ceil(3.0 * params["feather"])
    if style == "blur":
        pad += math.ceil(3.0 * blur_radius)
    region = _padded_region(mask_box, pad, align=block_size if style == "mosaic" else 1, source_bounds=source_bounds)
    check_region_budget(region["width"], region["height"], fmt["bytes_per_pixel"])

    with pixel_exchange() as (src_path, dst_path):
        rgba, meta = read_pixels(bridge, doc_id, source, region, src_path, deadline_mono)
        mask_u8 = _rectangle_mask(mask_box, meta, style, merged)
        protocol.remaining(deadline_mono)
        try:
            patch, weight = retouch.pixelate_region(
                rgba, mask_u8,
                origin=(meta["x"], meta["y"]),
                style=style,
                block_size=block_size,
                blur_radius=blur_radius,
                feather=params["feather"],
            )
        except (ValueError, MemoryError) as exc:
            raise protocol.OpError(protocol.OPERATION_FAILED, f"Could not pixelate region: {exc}") from None

        core = weight >= 1.0
        # A transparent hole in a single layer can expose content underneath it.
        required = core & (rgba[..., 3] > 0) if merged else core
        _check_pixelate_coverage(patch, required, fmt["color_depth"])
        summary = f"Created non-destructive {style} pixelate patch layer"
        if not core.any():
            summary += ". The entire mask is soft, so underlying pixels can show through."

        visible = _positive_bounds(patch[..., 3])
        if visible is None:
            raise protocol.OpError(protocol.INVALID_PARAMS, "Pixelate region contains no visible pixels")
        x0, y0, x1, y1 = visible
        result, bounds = create_paint_layer(
            bridge, doc_id, params["name"], patch[y0:y1, x0:x1], (meta["x"] + x0, meta["y"] + y0),
            fmt, placement, dst_path, deadline_mono,
        )
    return {
        **result,
        "bounds": bounds,
        "source_layer": None if merged else meta["uuid"],
        "sampled_merged": merged,
        "summary": summary,
    }


def _pixel_source(info, layer, merged):
    if merged:
        return {"merged": True}, {"x": 0, "y": 0, "width": info["width"], "height": info["height"]}
    node = find_node(info, layer)
    if node["type"].endswith("mask"):
        raise protocol.OpError(
            protocol.UNSUPPORTED_OPERATION,
            f"Layer {node['name']!r} is a {node['type']}. Pick a readable layer or pass --sample-merged",
        )
    return {"layer": node["uuid"]}, node["bounds"]


def _rectangle_mask(box, meta, style, merged):
    x, y, w, h = box
    width, height = meta["width"], meta["height"]
    x -= meta["x"]
    y -= meta["y"]
    left, top = max(x, 0), max(y, 0)
    right, bottom = min(width, x + w), min(height, y + h)
    if left >= right or top >= bottom:
        raise protocol.OpError(protocol.INVALID_PARAMS, "Pixelate region does not overlap the source bounds")
    if style == "mosaic" and width * height == 1:
        raise protocol.OpError(protocol.INVALID_PARAMS, "Mosaic needs more than one source pixel to sample")
    if not merged and ((width == 1 and w > 1) or (height == 1 and h > 1)):
        raise protocol.OpError(
            protocol.UNSUPPORTED_OPERATION,
            "The layer covers only one row or column of the target. Use --sample-merged with an opaque background.",
        )
    mask = np.zeros((height, width), dtype=np.uint8)
    mask[top:bottom, left:right] = 255
    return mask


def _padded_region(
    box: tuple[int, int, int, int], pad: int, *, align: int, source_bounds: dict,
) -> dict:
    bx, by, bw, bh = box
    x0 = bx - pad
    y0 = by - pad
    x1 = bx + bw + pad
    y1 = by + bh + pad
    if align > 1:
        x0 -= x0 % align
        y0 -= y0 % align
        x1 += (-x1) % align
        y1 += (-y1) % align
        x0, x1 = _mosaic_read_span(x0, x1, source_bounds["x"], source_bounds["width"], align)
        y0, y1 = _mosaic_read_span(y0, y1, source_bounds["y"], source_bounds["height"], align)
    return {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}


def _mosaic_read_span(start, end, origin, length, block_size):
    left = max(start, origin)
    right = min(end, origin + length)
    if right - left == 1:
        # The only requested block was clipped to one pixel. Borrow from the adjacent block.
        return max(origin, right - block_size), min(origin + length, left + block_size)
    return left, right


def _check_pixelate_coverage(patch, required, depth):
    # Quantization is monotonic, so only the least opaque required pixel matters.
    minimum = patch[..., 3].min(where=required, initial=1.0)
    if depth in pixels.INTEGER_MAX:
        maximum = np.float32(pixels.INTEGER_MAX[depth])
        opaque = np.rint(minimum * maximum) == maximum
    else:
        opaque = pixels.DTYPES[depth].type(minimum) == 1.0
    if not opaque:
        raise protocol.OpError(
            protocol.UNSUPPORTED_OPERATION,
            "Pixelate patch could expose underlying pixels. Use --sample-merged with an opaque background.",
        )


def _positive_bounds(values: np.ndarray) -> tuple[int, int, int, int] | None:
    rows = np.flatnonzero(np.fmax.reduce(values, axis=1, initial=0) > 0)
    if not rows.size:
        return None
    cols = np.flatnonzero(np.fmax.reduce(values, axis=0, initial=0) > 0)
    return int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1
