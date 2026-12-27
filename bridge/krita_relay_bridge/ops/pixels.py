"""Read native layer pixels and add pixel patches as paint layers."""
from __future__ import annotations

from .. import protocol
from ..dispatch import OpError
from ..qt_compat import QByteArray
from .common import (find_node, insert_node, node_uuid, require_abs_path, require_cache_output_path,
                     resolve_placement, scratch_document, write_private_bytes, write_result)
from .outcomes import WriteEffect, attachment_before, verify_attachment
from .source_guard import capture_guard, resolve_guard
from .undo import check_deadline

SRGB_PROFILE = "sRGB-elle-V2-srgbtrc.icc"
BYTES_PER_CHANNEL = {"U8": 1, "U16": 2, "F16": 2, "F32": 4}
CHANNEL_ORDER = {"U8": "BGRA", "U16": "BGRA", "F16": "RGBA", "F32": "RGBA"}
MAX_PIXELS = 64 * 1024 * 1024
MAX_PIXEL_BYTES = 256 * 1024 * 1024
READABLE_LAYER_TYPES = ("paintlayer", "grouplayer", "clonelayer", "filllayer")


def pixel_format(doc) -> dict:
    model, depth = doc.colorModel(), doc.colorDepth()
    if model != "RGBA" or depth not in BYTES_PER_CHANNEL:
        raise OpError(protocol.UNSUPPORTED_OPERATION,
                      f"pixel tools need an RGBA document (U8/U16/F16/F32), this one is "
                      f"{model}/{depth}; convert it with Image > Convert Image Color Space")
    return {"color_model": model, "color_depth": depth, "color_profile": doc.colorProfile(),
            "channel_order": CHANNEL_ORDER[depth],
            "bytes_per_pixel": 4 * BYTES_PER_CHANNEL[depth]}


def _readable_layer(doc, layer):
    node = find_node(doc, layer)
    root = doc.rootNode()
    if node == root or node_uuid(node) == node_uuid(root) or node.type() not in READABLE_LAYER_TYPES:
        raise OpError(protocol.UNSUPPORTED_OPERATION,
                      f"layer {node.name()!r} is a {node.type()}; pick a paint, group, clone, or fill layer")
    return node


def rect(value):
    if not isinstance(value, dict):
        raise OpError(protocol.INVALID_PARAMS, "pixel rectangle must be an object")
    x, y, width, height = (value.get(key) for key in ("x", "y", "width", "height"))
    if (any(isinstance(v, bool) or not isinstance(v, int) for v in (x, y, width, height))
            or width < 1 or height < 1):
        raise OpError(protocol.INVALID_PARAMS, "pixel rectangle needs integer coordinates and positive dimensions")
    return x, y, width, height


def pixel_size(width, height, bytes_per_pixel):
    area = width * height
    if area > MAX_PIXELS:
        raise OpError(protocol.UNSUPPORTED_OPERATION, f"{width}x{height} exceeds {MAX_PIXELS} pixels")
    size = area * bytes_per_pixel
    if size > MAX_PIXEL_BYTES:
        raise OpError(protocol.UNSUPPORTED_OPERATION, f"{width}x{height} native pixel buffer exceeds 256 MiB")
    return size


def convert_pixels(app, doc, raw, w, h, depth, profile, target, name):
    target_cs = (target["color_model"], target["color_depth"], target["color_profile"])
    if target_cs == ("RGBA", depth, profile):
        return raw
    expected = w * h * target["bytes_per_pixel"]
    with scratch_document(app, w, h, f"{name}-convert", "RGBA", depth, profile, doc.xRes()) as scratch:
        root = scratch.rootNode()
        for child in list(root.childNodes()):
            child.remove()
        layer = scratch.createNode(name, "paintlayer")
        if layer is None or not layer.setPixelData(QByteArray(raw), 0, 0, w, h):
            raise OpError(protocol.OPERATION_FAILED, "could not write pixels to scratch layer")
        if not root.addChildNode(layer, None):
            raise OpError(protocol.OPERATION_FAILED, "could not attach scratch layer")
        if not scratch.setColorSpace(*target_cs):
            raise OpError(protocol.OPERATION_FAILED, "Krita could not convert pixel color space")
        scratch.refreshProjection()
        scratch.waitForDone()
        converted = bytes(layer.pixelData(0, 0, w, h))
        if len(converted) != expected:
            raise OpError(protocol.OPERATION_FAILED,
                          f"Krita returned {len(converted)} converted bytes, expected {expected}")
        return converted


def _initial_pixels(app, doc, pixels, convert):
    if not isinstance(pixels, dict):
        raise OpError(protocol.INVALID_PARAMS, "pixels must be an object")
    target = fmt = pixel_format(doc)
    if convert:
        depth = pixels.get("color_depth")
        if not isinstance(depth, str) or depth not in BYTES_PER_CHANNEL:
            raise OpError(protocol.INVALID_PARAMS, "unsupported sRGB source depth")
        fmt = {"color_model": "RGBA", "color_depth": depth, "color_profile": SRGB_PROFILE,
               "channel_order": CHANNEL_ORDER[depth], "bytes_per_pixel": 4 * BYTES_PER_CHANNEL[depth]}
    if any(pixels.get(key) != value for key, value in fmt.items()):
        raise OpError(protocol.INVALID_PARAMS, "initial pixels must match the document native format and profile")
    path = require_abs_path(pixels.get("path"), "path")
    x, y, w, h = rect(pixels)
    if convert:
        pixel_size(w, h, target["bytes_per_pixel"])
    expected = pixel_size(w, h, fmt["bytes_per_pixel"])
    try:
        with open(path, "rb") as f:
            data = f.read(expected + 1)
    except OSError as e:
        raise OpError(protocol.INVALID_PARAMS, f"cannot read pixel file {path}: {e}") from None
    if len(data) != expected:
        raise OpError(protocol.INVALID_PARAMS,
                      f"pixel file has {len(data)} bytes, expected {expected} for {w}x{h} {fmt['color_depth']}")
    if convert:
        data = convert_pixels(app, doc, data, w, h, depth, SRGB_PROFILE, target, "import")
    return data, x, y, w, h


def _source_mask(doc, source, bounds):
    if source is None or source.type() != "paintlayer" or source.locked():
        raise OpError(protocol.INVALID_PARAMS, "maskedcopy requires an unlocked paint layer as its source")
    from krita import Selection

    mask = doc.createTransparencyMask("Original")
    if mask is None:
        raise OpError(protocol.OPERATION_FAILED, "Krita could not create a source transparency mask")
    # Masking the source participates in undo, unlike toggling its visibility.
    uncovered = Selection()
    uncovered.select(*bounds, 255)
    uncovered.invert()
    mask.setSelection(uncovered)
    return mask


def _validate_patch(params) -> dict:
    guard = params.get("source_guard")
    if (not isinstance(guard, dict) or not isinstance(guard.get("document_id"), str)
            or not protocol.DOCUMENT_ID.fullmatch(guard["document_id"]) or guard["document_id"] != params.get("document_id")
            or not isinstance(guard.get("layer_uuid"), str) or not guard["layer_uuid"]
            or guard["layer_uuid"] != params.get("above")
            or params.get("type") not in ("paintlayer", "maskedcopy")
            or any(key in params for key in ("position", "below", "convert_from_srgb"))
            or not isinstance(guard.get("projection"), str) or "selection" not in guard
            or (guard["selection"] is not None and not isinstance(guard["selection"], dict))):
        raise OpError(protocol.INVALID_PARAMS, "Invalid source or patch placement")
    region = guard.get("region")
    if not isinstance(region, list) or len(region) != 4:
        raise OpError(protocol.INVALID_PARAMS, "Invalid source region")
    rx, ry, rw, rh = rect(dict(zip(("x", "y", "width", "height"), region)))
    if min(rx, ry) < -(2**31) or max(rx + rw - 1, ry + rh - 1) >= 2**31:
        raise OpError(protocol.INVALID_PARAMS, "Source coordinates out of range")
    color = guard.get("color")
    if not isinstance(color, list) or len(color) != 3 or color[0] != "RGBA" or color[1] not in ("U8", "U16"):
        raise OpError(protocol.INVALID_PARAMS, "Invalid source format")
    pixel_size(rw, rh, 4 if color[1] == "U8" else 8)
    x, y, w, h = rect(params.get("pixels"))
    if x < rx or y < ry or x + w > rx + rw or y + h > ry + rh:
        raise OpError(protocol.INVALID_PARAMS, "Patch must fit in the source region")
    return guard


def ops(ctx) -> dict:
    def read_pixels(params):
        out_path = require_cache_output_path(ctx, params.get("out_path"), "pixels")
        merged = params.get("merged", False)
        if not isinstance(merged, bool):
            raise OpError(protocol.INVALID_PARAMS, "merged must be a boolean")
        if merged and params.get("layer") is not None:
            raise OpError(protocol.INVALID_PARAMS, "merged cannot be combined with layer")
        doc_id, doc = ctx.documents.resolve(params.get("document_id"))
        fmt = pixel_format(doc)
        if merged:
            node = doc.rootNode()
            uuid, name, bounds = node_uuid(node), "merged", doc.bounds()
        else:
            node = _readable_layer(doc, params.get("layer"))
            if ((node.colorModel(), node.colorDepth(), node.colorProfile())
                    != (doc.colorModel(), doc.colorDepth(), doc.colorProfile())):
                raise OpError(protocol.UNSUPPORTED_OPERATION,
                              f"layer {node.name()!r} has its own color space; convert it to the "
                              "document's color space first")
            uuid, name, bounds = node_uuid(node), node.name(), node.bounds()
        x, y, w, h = bounds.x(), bounds.y(), bounds.width(), bounds.height()
        if w <= 0 or h <= 0:
            raise OpError(protocol.INVALID_PARAMS, f"layer {name!r} is empty")
        if params.get("region") is not None:
            rx, ry, rw, rh = rect(params["region"])
            right, bottom = min(x + w, rx + rw), min(y + h, ry + rh)
            x, y = max(x, rx), max(y, ry)
            w, h = right - x, bottom - y
            if w <= 0 or h <= 0:
                scope = "canvas" if merged else "layer"
                raise OpError(protocol.INVALID_PARAMS, f"region does not overlap the {scope} bounds")
        expected = pixel_size(w, h, fmt["bytes_per_pixel"])
        guarded = params.get("guard_source", False)
        if not isinstance(guarded, bool) or (guarded and (merged or params.get("layer") != uuid)):
            raise OpError(protocol.INVALID_PARAMS, "guard_source requires an explicit layer UUID")
        selection_data = None
        if "selection_path" in params:
            path = require_cache_output_path(ctx, params["selection_path"], "pixels", label="selection_path")
            selection = doc.selection()
            if selection is None:
                raise OpError(protocol.INVALID_PARAMS, "Select an area in Krita before using --use-selection")
            selection_data = bytes(selection.pixelData(x, y, w, h))
            write_private_bytes(path, selection_data)
            if not guarded:
                selection_data = None
        data = bytes(node.projectionPixelData(x, y, w, h))
        if len(data) != expected:
            raise OpError(protocol.OPERATION_FAILED,
                          f"Krita returned {len(data)} bytes for a {w}x{h} "
                          f"{fmt['color_depth']} layer")
        write_private_bytes(out_path, data)
        meta = {"document_id": doc_id, "uuid": uuid, "name": name,
                "x": x, "y": y, "width": w, "height": h, **fmt}
        if guarded:
            meta["source_guard"] = capture_guard(doc_id, doc, node, (x, y, w, h), data, selection_data)
        return meta

    def create(params, *, deadline_mono=None, guard=None):
        with WriteEffect(None) as effect:
            node_type, name = params.get("type"), params.get("name")
            if node_type not in ("paintlayer", "maskedcopy"):
                raise OpError(protocol.INVALID_PARAMS, "type must be paintlayer or maskedcopy")
            if not isinstance(name, str) or not name.strip():
                raise OpError(protocol.INVALID_PARAMS, "name must be a non-empty string")
            if guard is None:
                doc_id, doc = ctx.documents.resolve(params.get("document_id"))
                effect.document_id = doc_id
            else:
                doc_id = effect.document_id = guard["document_id"]
                doc, _ = resolve_guard(ctx, guard, pixels=False)
            convert = params.get("convert_from_srgb", False)
            if not isinstance(convert, bool):
                raise OpError(protocol.INVALID_PARAMS, "convert_from_srgb must be a boolean")
            placement = resolve_placement(doc, params)
            data, x, y, w, h = _initial_pixels(ctx.app(), doc, params.get("pixels"), convert)
            source = placement[1] if params.get("above") else None
            mask = _source_mask(doc, source, (x, y, w, h)) if node_type == "maskedcopy" else None

            def make_node(parent):
                node = doc.createNode(name, "paintlayer")
                if node is not None and not node.setPixelData(QByteArray(data), x, y, w, h):
                    raise OpError(protocol.OPERATION_FAILED, "Krita refused the pixel data")
                return node

            def after_add(node):
                doc.setActiveNode(node)
                doc.refreshProjection()
                doc.waitForDone()

            effect.needs_mask = mask is not None
            check_patch = None

            def check_source():
                resolve_guard(ctx, guard, check_patch=check_patch)

            result = insert_node(ctx, doc_id, doc, placement, make_node, deadline_mono=deadline_mono,
                                 after_add=after_add, effect=effect,
                                 before_add=check_source if guard is not None else None)
            if mask is not None:
                if guard is not None:
                    doc, source = resolve_guard(ctx, guard, result=(result["uuid"], (x, y, w, h), data))
                snapshot = attachment_before(ctx, doc, source, mask, None, "transparencymask")
                check_deadline(deadline_mono, doc_id, effect.steps)
                effect.begin("attach_source_mask")
                accepted = source.addChildNode(mask, None)
                if accepted:
                    doc.refreshProjection()
                step = write_result(ctx, doc_id, doc, 1,
                                    verify=lambda: verify_attachment(ctx, doc, effect, snapshot, accepted))
                result.update(undo_steps=2, undo_command=step["undo_command"], source_mask=snapshot.node_id)
            return effect.success(result)

    def create_patch(params, *, deadline_mono=None):
        with WriteEffect(None):
            guard = _validate_patch(params)
        return create(params, deadline_mono=deadline_mono, guard=guard)

    return {"node.read_pixels": read_pixels, "node.create": create, "node.create_patch": create_patch}
