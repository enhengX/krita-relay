"""Draw annotations and place magnified details on separate paint layers."""
from __future__ import annotations

from krita_relay.contract.registry.models import (
    DEFAULT_CORNER_RADIUS, DEFAULT_HEAD_SIZE, DEFAULT_STROKE_COLOR, DEFAULT_STROKE_WIDTH,
)
from krita_relay.contract.wire import protocol
from .domain_helpers import (
    check_region_budget, check_rgba_format, create_paint_layer, read_pixels,
    resolve_placement, resolve_ref_rect_from_info,
)
from .imaging import coords
from .paths import pixel_exchange


def execute(command, params, *, bridge, target, layer, deadline_mono):
    protocol.remaining(deadline_mono)
    info = bridge.call("doc.info", target)
    doc_id = info["document_id"]
    fmt = check_rgba_format(info, op_name=f"annotate {command}")

    ref_rect = resolve_ref_rect_from_info(info, params)
    placement = resolve_placement(info, params)

    if command == "+text":
        spec = _build_text_spec(params, coord_space=params["coord_space"], ref_rect=ref_rect)
        mode = "text"
        summary = "Rendered text annotation layer"
    elif command == "+shape":
        spec = _build_shape_spec(params, coord_space=params["coord_space"], ref_rect=ref_rect)
        mode = "shape"
        summary = "Rendered shape annotation layer"
    elif command in ("+spotlight", "+magnify"):
        box = _focus_box(info, params, ref_rect)
        if command == "+magnify":
            return _magnify(bridge, info, params, box, ref_rect, fmt, placement, deadline_mono)
        spec = _spotlight_spec(info, params, box)
        mode = "shape"
        summary = "Dimmed the canvas outside the highlighted rectangle"
    else:
        raise protocol.OpError(protocol.UNSUPPORTED_OPERATION, "Unsupported annotate command")

    protocol.remaining(deadline_mono)
    result = bridge.call("annotate.render", {
        "document_id": doc_id,
        "mode": mode,
        "name": params["name"],
        **placement,
        "spec": spec,
    })
    return {**result, "summary": summary}


def _focus_box(info, params, ref_rect):
    box = coords.resolve_rect(**params["rect"], coord_space=params["coord_space"], ref_rect=ref_rect)
    x, y, w, h = box
    if x < 0 or y < 0 or x + w > info["width"] or y + h > info["height"]:
        raise protocol.OpError(protocol.INVALID_PARAMS, "The source rectangle must fit inside the canvas")
    return box


def _rect(x, y, width, height):
    return {"x": x, "y": y, "width": width, "height": height}


def _spotlight_spec(info, params, box):
    x, y, w, h = box
    width, height = info["width"], info["height"]
    # Non-overlapping panels keep the overlay opacity uniform at all four corners.
    panels = (
        (0, 0, width, y), (0, y + h, width, height - y - h),
        (0, y, x, h), (x + w, y, width - x - w, h),
    )
    items = [
        {"kind": "rect", "rect": _rect(*panel), "stroke_width": 0, "fill_color": params["dim_color"]}
        for panel in panels if panel[2] and panel[3]
    ]
    if not items:
        raise protocol.OpError(protocol.INVALID_PARAMS, "Spotlight needs some canvas outside the rectangle")
    stroke = params["stroke_width"]
    if stroke:
        items.append({
            "kind": "rect", "rect": _rect(x - stroke / 2, y - stroke / 2, w + stroke, h + stroke),
            "stroke_width": stroke, "stroke_color": params["stroke_color"],
        })
    return {"items": items}


def _inset_origin(info, params, box, ref_rect, width, height):
    max_x, max_y = info["width"] - width, info["height"] - height
    if max_x < 0 or max_y < 0:
        raise protocol.OpError(protocol.INVALID_PARAMS, "Inset too large for the canvas. Reduce --scale or --rect")
    if params["x"] is not None:
        left, top = coords.resolve_point(params["x"], params["y"], coord_space=params["coord_space"], ref_rect=ref_rect)
        if not (0 <= left <= max_x and 0 <= top <= max_y):
            raise protocol.OpError(protocol.INVALID_PARAMS, "Inset including the border must fit inside the canvas")
        return left, top

    x, y, w, h = box
    centered_x = min(max_x, max(0, x + (w - width) // 2))
    centered_y = min(max_y, max(0, y + (h - height) // 2))
    for gap in (16, 0):
        if x + w + gap <= max_x:
            return x + w + gap, centered_y
        if x >= width + gap:
            return x - width - gap, centered_y
        if y + h + gap <= max_y:
            return centered_x, y + h + gap
        if y >= height + gap:
            return centered_x, y - height - gap
    raise protocol.OpError(protocol.INVALID_PARAMS, "No room beside the source. Reduce --scale or specify --x and --y")


def _magnify(bridge, info, params, box, ref_rect, fmt, placement, deadline_mono):
    import cv2
    import numpy as np

    doc_id = info["document_id"]
    rect = _rect(*box)
    border = params["border_width"]
    w, h = round(box[2] * params["scale"]), round(box[3] * params["scale"])
    width, height = w + border * 2, h + border * 2
    origin = _inset_origin(info, params, box, ref_rect, width, height)
    check_region_budget(width, height, fmt["bytes_per_pixel"])
    with pixel_exchange() as (src_path, dst_path):
        rgba, _ = read_pixels(bridge, doc_id, {"merged": True}, rect, src_path, deadline_mono)
        try:
            patch = np.ones((height, width, 4), dtype=np.float32)
            cv2.resize(rgba, (w, h), dst=patch[border:border+h, border:border+w], interpolation=cv2.INTER_NEAREST_EXACT)
        except (cv2.error, MemoryError) as exc:
            raise protocol.OpError(protocol.OPERATION_FAILED, f"Could not magnify region: {exc}") from None
        result, bounds = create_paint_layer(
            bridge, doc_id, params["name"], patch, origin, fmt, placement, dst_path, deadline_mono,
        )
    return {**result, "source_rect": rect, "bounds": bounds, "summary": "Added a magnified detail from the visible canvas"}


def _build_text_spec(params: dict, *, coord_space: str, ref_rect) -> dict:
    try:
        doc_x, doc_y = coords.resolve_point(
            params["x"], params["y"], coord_space=coord_space, ref_rect=ref_rect,
        )
        max_width = (
            coords.resolve_delta(params["max_width"], 0, coord_space=coord_space, ref_rect=ref_rect)[0]
            if params["max_width"] is not None else None
        )
    except ValueError as exc:
        raise protocol.OpError(protocol.INVALID_PARAMS, str(exc)) from None

    spec = {
        "text": params["text"],
        "x": doc_x,
        "y": doc_y,
        "anchor": params["anchor"],
        "align": params["align"],
        "font_size": params["font_size"],
        "bold": params["bold"],
        "color": params["color"],
        "stroke_width": params["stroke_width"],
        "padding": params["padding"],
        "corner_radius": params["corner_radius"],
    }
    if max_width is not None:
        spec["max_width"] = max_width
    if params["font_family"] is not None:
        spec["font_family"] = params["font_family"]
    if params["stroke_color"] is not None:
        spec["stroke_color"] = params["stroke_color"]
    if params["background_color"] is not None:
        spec["background_color"] = params["background_color"]
    return spec


def _resolve_shape_item(item: dict, *, coord_space: str, ref_rect, resolve_defaults: bool) -> dict:
    kind = item["kind"]
    spec: dict = {"kind": kind}
    try:
        if kind == "rect":
            r = item["rect"]
            rx, ry, rw, rh = coords.resolve_rect(
                r["x"], r["y"], r["width"], r["height"],
                coord_space=coord_space, ref_rect=ref_rect,
            )
            spec["rect"] = {"x": rx, "y": ry, "width": rw, "height": rh}
        else:
            p0 = coords.resolve_point(
                item["from_point"]["x"], item["from_point"]["y"],
                coord_space=coord_space, ref_rect=ref_rect,
            )
            p1 = coords.resolve_point(
                item["to_point"]["x"], item["to_point"]["y"],
                coord_space=coord_space, ref_rect=ref_rect,
            )
            if p0 == p1:
                raise protocol.OpError(protocol.INVALID_PARAMS, "arrow requires distinct from_point and to_point")
            spec["from_point"] = {"x": p0[0], "y": p0[1]}
            spec["to_point"] = {"x": p1[0], "y": p1[1]}
    except ValueError as exc:
        raise protocol.OpError(protocol.INVALID_PARAMS, str(exc)) from None

    # An explicit null stroke in a batch means a fill-only rectangle.
    spec["stroke_color"] = DEFAULT_STROKE_COLOR if resolve_defaults and item["stroke_color"] is None else item["stroke_color"]
    spec["stroke_width"] = DEFAULT_STROKE_WIDTH if item["stroke_width"] is None else item["stroke_width"]
    spec["dash"] = item["dash"]
    if item["fill_color"] is not None:
        spec["fill_color"] = item["fill_color"]
    if kind == "rect":
        spec["corner_radius"] = DEFAULT_CORNER_RADIUS if item["corner_radius"] is None else item["corner_radius"]
    else:
        spec["head_size"] = item["head_size"] or DEFAULT_HEAD_SIZE
    return spec


def _build_shape_spec(params: dict, *, coord_space: str, ref_rect) -> dict:
    if params["items"] is not None:
        return {
            "items": [
                _resolve_shape_item(item, coord_space=coord_space, ref_rect=ref_rect, resolve_defaults=False)
                for item in params["items"]
            ],
        }
    return _resolve_shape_item(params, coord_space=coord_space, ref_rect=ref_rect, resolve_defaults=True)
