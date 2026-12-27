"""Render an adjusted copy of a paint layer without editing its pixels."""
import numpy as np

from .contract.wire import protocol
from .domain_helpers import (GUARDED_COMMANDS, check_rgba_format, create_paint_layer, find_node, read_pixels,
                             resolve_ref_rect_from_info)
from .imaging import adjust, colors, coords, extract, pixels
from .imaging.patch import build_patch
from .paths import pixel_exchange


def _patch_protocol_error(message, *, code=protocol.PROTOCOL_MISMATCH, document_id=None):
    details = protocol.write_details(None, fallback="not_applied", phase="prepare_patch", document_id=document_id)
    details.update(op_id=None, business_sent=False)
    return protocol.OpError(code, message, details=details)


def _require_patch_support(bridge) -> None:
    features = bridge.handshake().get("features")
    if not isinstance(features, list) or "source_guard_v1" not in features or "local_recolor_v1" not in features:
        raise _patch_protocol_error("Update the KritaRelay Bridge and restart Krita before recoloring.")


def _source_guard(info, source, meta, use_selection):
    """Check the snapshot against its read, then against the inputs used to plan the edit."""
    guard = meta.get("source_guard")
    doc_id = info["document_id"]
    color_keys = ("color_model", "color_depth", "color_profile")
    if (not isinstance(guard, dict)
            or not isinstance(guard.get("document_id"), str) or guard["document_id"] != meta.get("document_id")
            or not isinstance(guard.get("layer_uuid"), str) or guard["layer_uuid"] != meta.get("uuid")
            or guard.get("region") != [meta.get(k) for k in ("x", "y", "width", "height")]
            or not all(type(v) is int for v in guard["region"])
            or guard.get("color") != [meta.get(k) for k in color_keys]
            or not isinstance(guard.get("canvas"), list) or len(guard["canvas"]) != 2
            or not isinstance(guard.get("projection"), str) or "selection" not in guard
            or (use_selection and not isinstance(guard["selection"], dict))
            or (not use_selection and guard["selection"] is not None)):
        raise _patch_protocol_error("Incomplete source snapshot. Update the Bridge.", document_id=doc_id)
    if (guard["document_id"] != doc_id or guard["layer_uuid"] != source["uuid"]
            or guard["canvas"] != [info["width"], info["height"]]
            or guard["color"] != [info[k] for k in color_keys]):
        raise _patch_protocol_error("Document or source changed before the pixel read.",
                                    code=protocol.STALE_SOURCE, document_id=doc_id)
    return guard


def apply_effect(command, params, bridge, target, layer, deadline_mono):
    guarded = command in GUARDED_COMMANDS
    if guarded:
        _require_patch_support(bridge)
    info = bridge.call("doc.info", target)
    doc_id = info["document_id"]
    fmt = check_rgba_format(info, op_name=command)
    source = _source_layer(info, layer)
    with pixel_exchange() as (src, dst):
        request = {"layer": source["uuid"]}
        if guarded:
            request["guard_source"] = True
        if params.get("use_selection"):
            request["selection_path"] = str(dst)
            if guarded:
                request["crop_to_selection"] = True
        region = _effect_rect(params, info) if guarded and params["rect"] else None
        rgba, meta = read_pixels(bridge, doc_id, request, region, src, deadline_mono)
        guard = _source_guard(info, source, meta, params.get("use_selection")) if guarded else None
        try:
            result = _render(command, params, rgba, info, meta, dst)
            patch = build_patch(rgba, result, meta) if guarded else None
        except ValueError as exc:
            raise protocol.OpError(protocol.INVALID_PARAMS, str(exc)) from None
        except MemoryError:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Not enough memory to process this layer") from None
        protocol.remaining(deadline_mono)
        origin = (meta["x"], meta["y"])
        if guarded:
            if patch is None:
                return {"document_id": doc_id, "source_layer": source["uuid"], "bounds": None,
                        "changed_pixels": 0, "undo_steps": 0, "summary": "Matched pixels already have the requested color"}
            result, origin = patch.rgba, patch.origin
        # Other effects can replace whole rectangles, including pixels made fully transparent.
        mask_source = not guarded and bool(np.any((result[..., 3] < 1) & (rgba[..., 3] > 0)))
        edit, bounds = create_paint_layer(
            bridge, doc_id, params["name"], result, origin, fmt,
            {"above": source["uuid"]}, dst, deadline_mono, mask_source=mask_source, source_guard=guard,
            local_recolor=guarded, hide_mask=patch.hide_mask if guarded else None,
        )
    summary = f"Created {params['name']} on a separate paint layer"
    if guarded:
        edit["changed_pixels"] = patch.changed_pixels
        if edit.get("composite_check_required"):
            summary += ". Check the full composite before exporting."
    return {**edit, "bounds": bounds, "source_layer": source["uuid"], "summary": summary}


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
