"""Render an adjusted copy of a paint layer without editing its pixels."""
import numpy as np

from .contract.wire import protocol
from .domain_helpers import (check_rgba_format, create_paint_layer, find_node, read_pixels,
                             resolve_ref_rect_from_info)
from .imaging import adjust, colors, coords, extract, pixels
from .paths import pixel_exchange


def apply_effect(command, params, bridge, target, layer, deadline_mono):
    info = bridge.call("doc.info", target)
    doc_id = info["document_id"]
    fmt = check_rgba_format(info, op_name=command)
    source = _source_layer(info, layer)
    with pixel_exchange() as (src, dst):
        request = {"layer": source["uuid"]}
        if params.get("use_selection"):
            request["selection_path"] = str(dst)
        region = _effect_rect(params, info) if command in ("+recolor", "+replace-color") and params["rect"] else None
        rgba, meta = read_pixels(bridge, doc_id, request, region, src, deadline_mono)
        try:
            result = _render(command, params, rgba, info, meta, dst)
        except ValueError as exc:
            raise protocol.OpError(protocol.INVALID_PARAMS, str(exc)) from None
        except MemoryError:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Not enough memory to process this layer") from None
        # A translucent copy on top of the source would double its opacity or reveal the old backdrop.
        mask_source = bool(np.any((result[..., 3] < 1) & (rgba[..., 3] > 0)))
        edit, bounds = create_paint_layer(
            bridge, doc_id, params["name"], result, (meta["x"], meta["y"]), fmt,
            {"above": source["uuid"]}, dst, deadline_mono, mask_source=mask_source,
        )
    return {**edit, "bounds": bounds, "source_layer": source["uuid"],
            "summary": f"Created {params['name']} on a separate paint layer"}


def _source_layer(info, layer):
    node = find_node(info, layer)
    if info["color_depth"] not in pixels.INTEGER_MAX:
        raise protocol.OpError(protocol.UNSUPPORTED_OPERATION, "Photo effects require U8 or U16 RGBA pixels")
    if (node["type"] != "paintlayer" or not node["visible"] or node["locked"]
            or node["blending_mode"] != "normal" or node["opacity"] != 255):
        raise protocol.OpError(protocol.UNSUPPORTED_OPERATION,
                               "Choose a visible, unlocked paint layer with normal blending and 100% layer opacity")
    return node


def _render(command, params, rgba, info, meta, selection_path):
    if command == "+enhance":
        return adjust.enhance(rgba, mode=params["mode"], strength=params["strength"])
    if command == "+remove-background":
        return extract.remove_background(rgba, color=params["color"], tolerance=params["tolerance"])
    if command == "+line-art":
        return extract.line_art(rgba, paper=params["paper"], maximum=pixels.INTEGER_MAX[meta["color_depth"]])

    mask = None
    if params["use_selection"]:
        mask = _selection_mask(meta, selection_path)
    elif command == "+keep-color" and params["rect"]:
        # Selective color also changes the pixels outside the rectangle.
        mask = _rectangle_mask(meta, _effect_rect(params, info))
    match = {"source_color": params["source_color"], "tolerance": params["tolerance"], "mask": mask}
    if command == "+replace-color":
        return colors.replace_color(rgba, target_color=params["target_color"], **match)
    if command == "+recolor":
        return adjust.recolor(rgba, target_color=params["target_color"], **match)
    return adjust.keep_color(rgba, **match)


def _selection_mask(meta, selection_path):
    width, height = meta["width"], meta["height"]
    if selection_path.stat().st_size != width * height:
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH,
                               "Selection data is missing. Reinstall the Bridge and restart Krita.")
    return np.fromfile(selection_path, np.uint8).reshape(height, width).astype(np.float32) / 255


def _effect_rect(params, info):
    x, y, w, h = coords.resolve_rect(**params["rect"], coord_space=params["coord_space"],
                                    ref_rect=resolve_ref_rect_from_info(info, params))
    return {"x": x, "y": y, "width": w, "height": h}


def _rectangle_mask(meta, rect):
    width, height = meta["width"], meta["height"]
    x, y = rect["x"] - meta["x"], rect["y"] - meta["y"]
    w, h = rect["width"], rect["height"]
    if x >= width or y >= height or x + w <= 0 or y + h <= 0:
        raise ValueError("rect does not overlap the layer")
    mask = np.zeros((height, width), np.float32)
    mask[max(0, y):y + h, max(0, x):x + w] = 1
    return mask
