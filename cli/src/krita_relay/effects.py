"""Render an adjusted copy of a paint layer without editing its pixels."""
from hashlib import sha256

import numpy as np

from .contract.wire import protocol
from .domain_helpers import (RECOLOR_COMMANDS, check_rgba_format, create_paint_layer, find_node, read_pixels,
                             resolve_ref_rect_from_info)
from .imaging import adjust, colors, coords, extract, pixels
from .imaging.patch import build_patch
from .paths import pixel_exchange


def _patch_protocol_error(message, *, code=protocol.PROTOCOL_MISMATCH, document_id=None):
    details = protocol.write_details(None, fallback="not_applied", phase="prepare_patch", document_id=document_id)
    details.update(op_id=None, business_sent=False)
    return protocol.OpError(code, message, details=details)


def _require_patch_support(bridge, *, recolor, with_export_check=False) -> None:
    features = bridge.handshake().get("features")
    required = ("source_guard_v1", "local_recolor_v2") if recolor else ("source_guard_v1",)
    if not isinstance(features, list) or any(feature not in features for feature in required):
        raise _patch_protocol_error("Update the KritaRelay Bridge and restart Krita before editing this layer.")
    if with_export_check and "recolor_export_v1" not in features:
        raise _patch_protocol_error("Update the KritaRelay Bridge and restart Krita before recoloring and exporting.")


def _snapshot_node(node):
    return (isinstance(node, dict) and all(isinstance(node.get(k), str) for k in ("uuid", "kind", "blend"))
            and type(node.get("opacity")) is int
            and all(type(node.get(k)) is bool for k in ("locked", "visible", "inherit_alpha")))


def _int_list(value, length):
    return isinstance(value, list) and len(value) == length and all(type(v) is int for v in value)


def _rect_values(rect):
    return [rect[k] for k in ("x", "y", "width", "height")]


def _clip(bounds, region):
    x, y, w, h = bounds
    rx, ry, rw, rh = region
    left, top = max(x, rx), max(y, ry)
    return [left, top, min(x + w, rx + rw) - left, min(y + h, ry + rh) - top]


def _source_guard(info, source, meta, use_selection, region, native, *, crop_to_selection):
    """Check the snapshot against its read, then against the inputs used to plan the edit."""
    guard = meta.get("source_guard")
    doc_id = info["document_id"]
    color_keys = ("color_model", "color_depth", "color_profile")
    if (not isinstance(guard, dict)
            or not isinstance(guard.get("document_id"), str) or guard["document_id"] != meta.get("document_id")
            or not isinstance(guard.get("layer_uuid"), str) or guard["layer_uuid"] != meta.get("uuid")
            or not _int_list(guard.get("region"), 4)
            or guard["region"] != [meta.get(k) for k in ("x", "y", "width", "height")]
            or not _snapshot_node(guard.get("layer")) or guard["layer"]["uuid"] != guard["layer_uuid"]
            or not isinstance(guard.get("parents"), list) or not guard["parents"]
            or not all(_snapshot_node(p) for p in guard["parents"])
            or type(guard.get("frame")) is not int
            or guard.get("color") != [meta.get(k) for k in color_keys]
            or meta.get("channel_order") != "BGRA" or meta.get("bytes_per_pixel") != native.itemsize * 4
            or not _int_list(guard.get("canvas"), 2)
            or not isinstance(guard.get("projection"), str) or "selection" not in guard
            or (use_selection and not isinstance(guard["selection"], dict))
            or (not use_selection and guard["selection"] is not None)):
        raise _patch_protocol_error("Incomplete source snapshot. Update the Bridge.", document_id=doc_id)
    if (guard["document_id"] != doc_id or guard["layer_uuid"] != source["uuid"]
            or guard["canvas"] != [info["width"], info["height"]]
            or guard["color"] != [info[k] for k in color_keys]):
        raise _patch_protocol_error("Document or source changed before the pixel read.",
                                    code=protocol.STALE_SOURCE, document_id=doc_id)
    scope = _rect_values(source["bounds"])
    if region is not None:
        scope = _clip(scope, _rect_values(region))
    allowed = [scope]
    if use_selection:
        selection = guard["selection"]
        if (not _int_list(selection.get("bounds"), 4)
                or type(selection.get("outside")) is not int or not 0 <= selection["outside"] <= 255
                or not isinstance(selection.get("digest"), str)):
            raise _patch_protocol_error("Incomplete selection snapshot. Update the Bridge.", document_id=doc_id)
        if info["selection"] is None or selection["bounds"] != _rect_values(info["selection"]):
            raise _patch_protocol_error("Selection changed before the pixel read.",
                                        code=protocol.STALE_SOURCE, document_id=doc_id)
        if crop_to_selection and selection["outside"] == 0:
            # The Bridge may keep the full scope when its first exterior probe was inconclusive.
            allowed.append(_clip(scope, selection["bounds"]))
    if guard["region"] not in allowed or guard["projection"] != sha256(native).hexdigest():
        raise _patch_protocol_error("Source pixels do not match the requested snapshot.", document_id=doc_id)
    return guard


def apply_effect(command, params, bridge, target, layer, deadline_mono):
    recolor = command in RECOLOR_COMMANDS
    _require_patch_support(bridge, recolor=recolor)
    info = bridge.call("doc.info", target)
    doc_id = info["document_id"]
    fmt = check_rgba_format(info, op_name=command)
    source = _source_layer(info, layer)
    with pixel_exchange() as (src, dst):
        request = {"layer": source["uuid"], "guard_source": True}
        use_selection = params.get("use_selection", False)
        if use_selection:
            request["selection_path"] = str(dst)
            if recolor:
                request["crop_to_selection"] = True
        region = _effect_rect(params, info) if recolor and params["rect"] else None
        image, meta = read_pixels(bridge, doc_id, request, region, src, deadline_mono, native=True)
        try:
            guard = _source_guard(info, source, meta, use_selection, region, image, crop_to_selection=recolor)
            if not recolor:
                image = pixels.to_rgba(image, meta)
            result = _render(command, params, image, info, meta, dst)
            patch = build_patch(image, result, meta) if recolor else None
        except ValueError as exc:
            raise protocol.OpError(protocol.INVALID_PARAMS, str(exc)) from None
        except MemoryError:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Not enough memory to process this layer") from None
        protocol.remaining(deadline_mono)
        origin = (meta["x"], meta["y"])
        if recolor:
            if patch is None:
                return {"document_id": doc_id, "source_layer": source["uuid"], "bounds": None,
                        "changed_pixels": 0, "undo_steps": 0, "summary": "Matched pixels already have the requested color"}
            result, origin = patch.bgra, patch.origin
        # Other effects can replace whole rectangles, including pixels made fully transparent.
        mask_source = not recolor and bool(np.any((result[..., 3] < 1) & (image[..., 3] > 0)))
        del image
        edit, bounds = create_paint_layer(
            bridge, doc_id, params["name"], result, origin, fmt,
            {"above": source["uuid"]}, dst, deadline_mono, mask_source=mask_source, source_guard=guard,
            local_recolor=recolor, hide_mask=patch.hide_mask if recolor else None,
            with_export_check=params.get("_with_export_check", False),
        )
    summary = f"Created {params['name']} on a separate paint layer"
    if recolor:
        edit["changed_pixels"] = patch.changed_pixels
        if edit.get("composite_check_required"):
            summary += ". Check the full composite before exporting."
    return {**edit, "bounds": bounds, "source_layer": source["uuid"], "summary": summary}


def _source_layer(info, layer):
    node = find_node(info, layer, strict_uuid=True)
    if info["color_depth"] not in pixels.INTEGER_MAX:
        raise protocol.OpError(protocol.UNSUPPORTED_OPERATION, "Photo effects require U8 or U16 RGBA pixels")
    if (node["type"] != "paintlayer" or not node["visible"] or node["locked"]
            or node["blending_mode"] != "normal" or node["opacity"] != 255):
        raise protocol.OpError(protocol.UNSUPPORTED_OPERATION,
                               "Choose a visible, unlocked paint layer with normal blending and 100% layer opacity")
    return node


def _render(command, params, image, info, meta, selection_path):
    """Guarded recolors take and return native BGRA. Other effects use float RGBA."""
    if command == "+enhance":
        return adjust.enhance(image, mode=params["mode"], strength=params["strength"])
    if command == "+remove-background":
        return extract.remove_background(image, color=params["color"], tolerance=params["tolerance"])
    if command == "+line-art":
        return extract.line_art(image, paper=params["paper"], maximum=pixels.INTEGER_MAX[meta["color_depth"]])

    mask = None
    if params["use_selection"]:
        mask = _selection_mask(meta, selection_path, native=command in RECOLOR_COMMANDS)
    elif command == "+keep-color" and params["rect"]:
        # Selective color also changes the pixels outside the rectangle.
        mask = _rectangle_mask(meta, _effect_rect(params, info))
    match = {"source_color": params["source_color"], "tolerance": params["tolerance"]}
    if command == "+recolor":
        return adjust.recolor_native(image, target_color=params["target_color"], mask=mask, **match)
    if command == "+replace-color":
        return colors.replace_native(image, target_color=params["target_color"], mask=mask, **match)
    return adjust.keep_color(image, mask=mask, **match)


def _selection_mask(meta, selection_path, *, native=False):
    width, height = meta["width"], meta["height"]
    with selection_path.open("rb") as f:
        data = f.read(width * height + 1)
    guard = meta.get("source_guard")
    if (len(data) != width * height
            or (guard is not None and guard["selection"]["digest"] != sha256(data).hexdigest())):
        raise _patch_protocol_error("Selection data does not match the source snapshot.",
                                    document_id=meta.get("document_id"))
    weights = np.frombuffer(data, np.uint8).reshape(height, width)
    return weights if native else np.divide(weights, 255, dtype=np.float32)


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
