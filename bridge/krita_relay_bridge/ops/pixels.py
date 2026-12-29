"""Read native layer pixels and add pixel patches as paint layers."""
from __future__ import annotations

from ..node_wrappers import child_nodes, view_nodes
from .. import protocol
from ..dispatch import OpError
from ..qt_compat import QByteArray
from .common import (find_node, insert_node, node_uuid, require_abs_path, require_cache_output_path,
                     resolve_placement, scratch_document, write_private_bytes, write_result)
from .outcomes import WriteEffect, attachment_before, recheck_history, recheck_layer, verify_attachment
from .recolor import composite_risks, read_recolor_file, validate_recolor_pixels
from .source_guard import (capture_guard, finish_recolor, mask_pixels, resolve_guard, selection_geometry,
                           source_pixels_digest)
from .undo import active_target_view, check_deadline, native_history, top_command

SRGB_PROFILE = "sRGB-elle-V2-srgbtrc.icc"
BYTES_PER_CHANNEL = {"U8": 1, "U16": 2, "F16": 2, "F32": 4}
MODEL_CHANNELS = {"RGBA": 4, "XYZA": 4, "LABA": 4, "YCbCrA": 4, "CMYKA": 5, "GRAYA": 2, "ALPHA": 1, "A": 1}
PIXEL_MASKS = ("transparencymask", "filtermask", "selectionmask")
CHANNEL_ORDER = {"U8": "BGRA", "U16": "BGRA", "F16": "RGBA", "F32": "RGBA"}
MAX_PIXELS = 64 * 1024 * 1024
MAX_PIXEL_BYTES = 256 * 1024 * 1024
READABLE_LAYER_TYPES = ("paintlayer", "grouplayer", "clonelayer", "filllayer")


def native_pixel_size(model, depth):
    try:
        return MODEL_CHANNELS[model] * BYTES_PER_CHANNEL[depth]
    except KeyError:
        raise OpError(protocol.UNSUPPORTED_OPERATION, f"Unsupported native {model}/{depth} pixels") from None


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


def _intersect(region, clip, empty_message):
    x, y, w, h = region
    cx, cy, cw, ch = clip
    left, top = max(x, cx), max(y, cy)
    right, bottom = min(x + w, cx + cw), min(y + h, cy + ch)
    if left >= right or top >= bottom:
        raise OpError(protocol.INVALID_PARAMS, empty_message)
    return left, top, right - left, bottom - top


def convert_pixels(app, doc, raw, w, h, depth, profile, target, name):
    target_cs = (target["color_model"], target["color_depth"], target["color_profile"])
    if target_cs == ("RGBA", depth, profile):
        return raw
    expected = w * h * target["bytes_per_pixel"]
    with scratch_document(app, w, h, f"{name}-convert", "RGBA", depth, profile, doc.xRes()) as scratch:
        root = scratch.rootNode()
        for child in list(child_nodes(root)):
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


def _initial_pixels(ctx, doc, pixels, convert, *, recolor=False):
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
    if recolor:
        digest = pixels.get("sha256")
        data = read_recolor_file(ctx, path, expected, label="pixels.path", digest=digest)
        return data, (x, y, w, h), digest
    try:
        with open(path, "rb") as f:
            data = f.read(expected + 1)
    except OSError as e:
        raise OpError(protocol.INVALID_PARAMS, f"cannot read pixel file {path}: {e}") from None
    if len(data) != expected:
        raise OpError(protocol.INVALID_PARAMS,
                      f"pixel file has {len(data)} bytes, expected {expected} for {w}x{h} {fmt['color_depth']}")
    if convert:
        data = convert_pixels(ctx.app(), doc, data, w, h, depth, SRGB_PROFILE, target, "import")
    return data, (x, y, w, h), None


def _source_mask(doc, source, bounds, *, hide=None):
    if source is None or source.type() != "paintlayer" or source.locked():
        raise OpError(protocol.INVALID_PARAMS, "maskedcopy requires an unlocked paint layer as its source")
    from krita import Selection

    mask = doc.createTransparencyMask("Original")
    if mask is None:
        raise OpError(protocol.OPERATION_FAILED, "Krita could not create a source transparency mask")
    # Masking the source participates in undo, unlike toggling its visibility.
    uncovered = Selection()
    if hide is None:
        uncovered.select(*bounds, 255)
    else:
        uncovered.setPixelData(QByteArray(hide), *bounds)
    uncovered.invert()
    mask.setSelection(uncovered)
    if hide is not None:
        # Selection.setPixelData returns void in Krita 5. Check the prepared mask itself.
        visible = hide.translate(bytes(range(255, -1, -1)))
        if mask_pixels(mask, bounds) != visible:
            raise OpError(protocol.OPERATION_FAILED, "Krita could not prepare the exact source mask")
    return mask


def _restore_recolor_layer(ctx, doc_id, doc, mask, effect):
    """Undo Krita's automatic mask activation, leaving other user selections alone."""
    app = ctx.app()
    view = active_target_view(app, doc)
    if view is None or doc.activeNode() != mask or any(node != mask for node in view_nodes(view)):
        return
    # A stroke on a different layer leaves both the guarded pixels and
    # the layer tree intact, but puts a user command above our mask.
    before = native_history(app, doc) or top_command(app)
    doc.setActiveNode(effect.first_layer.node)
    # Layer activation can deliver queued edits. Settle it before checking
    # the source, selection, result pixels and mask for the last time.
    doc.waitForDone()
    ctx.process_events()
    recheck_layer(ctx, doc, effect)
    if active_target_view(app, doc) is None:
        raise OpError(
            protocol.OPERATION_FAILED,
            f"document {doc_id}: recolor applied but active document changed during activation; "
            "history could not be verified. Inspect the document.",
        )
    if (native_history(app, doc) or top_command(app)) != before:
        raise OpError(protocol.OPERATION_FAILED,
                      f"document {doc_id}: recolor applied but history changed during activation. Inspect the document.")
    if doc.activeNode() == mask:
        raise OpError(protocol.OPERATION_FAILED,
                      f"document {doc_id}: recolor applied but the source mask is still active; select the result layer")


def _validate_patch(params) -> dict:
    guard = params.get("source_guard")
    if (not isinstance(guard, dict) or not isinstance(guard.get("document_id"), str)
            or not protocol.DOCUMENT_ID.fullmatch(guard["document_id"]) or guard["document_id"] != params.get("document_id")
            or not isinstance(guard.get("layer_uuid"), str) or not guard["layer_uuid"]
            or guard["layer_uuid"] != params.get("above")
            or params.get("type") not in ("paintlayer", "maskedcopy", "recolor_patch")
            or not isinstance(params.get("with_export_check", False), bool)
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
    if "hide_mask" in params and rect(params["hide_mask"]) != (x, y, w, h):
        raise OpError(protocol.INVALID_PARAMS, "hide_mask must align with pixels")
    return guard


def ops(ctx) -> dict:
    def read_pixels(params):
        sample = params.get("inline_sample", False)
        if not isinstance(sample, bool):
            raise OpError(protocol.INVALID_PARAMS, "inline_sample must be a boolean")
        if sample:
            if (any(k in params for k in ("out_path", "guard_source", "selection_path", "crop_to_selection"))
                    or rect(params.get("region"))[2:] != (1, 1)):
                raise OpError(protocol.INVALID_PARAMS, "An inline sample requires one unguarded pixel and no files")
        else:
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
        exact = params.get("exact_region", False)
        if not isinstance(exact, bool):
            raise OpError(protocol.INVALID_PARAMS, "exact_region must be a boolean")
        if exact and (sample or merged or params.get("guard_source", False)
                      or "selection_path" in params or params.get("region") is None):
            raise OpError(protocol.INVALID_PARAMS,
                          "exact_region requires an explicit unguarded region on a single layer")
        if exact:
            x, y, w, h = rect(params["region"])
            if min(x, y) < -(2**31) or max(x + w - 1, y + h - 1) >= 2**31:
                raise OpError(protocol.INVALID_PARAMS, "region coordinates out of range")
        else:
            x, y, w, h = bounds.x(), bounds.y(), bounds.width(), bounds.height()
            if w <= 0 or h <= 0:
                raise OpError(protocol.INVALID_PARAMS, f"layer {name!r} is empty")
            if params.get("region") is not None:
                scope = "canvas" if merged else "layer"
                x, y, w, h = _intersect((x, y, w, h), rect(params["region"]),
                                        f"region does not overlap the {scope} bounds")
        guarded = params.get("guard_source", False)
        if not isinstance(guarded, bool) or (guarded and (merged or params.get("layer") != uuid)):
            raise OpError(protocol.INVALID_PARAMS, "guard_source requires an explicit layer UUID")
        crop = params.get("crop_to_selection", False)
        if not isinstance(crop, bool) or (crop and (not guarded or "selection_path" not in params)):
            raise OpError(protocol.INVALID_PARAMS, "crop_to_selection requires a guarded layer and selection_path")
        selection = selection_data = crop_geometry = None
        if "selection_path" in params:
            path = require_cache_output_path(ctx, params["selection_path"], "pixels", label="selection_path")
            selection = doc.selection()
            if selection is None:
                raise OpError(protocol.INVALID_PARAMS, "Select an area in Krita before using --use-selection")
            if crop:
                crop_geometry = selection_geometry(selection)
                selection_bounds, outside = crop_geometry
                if outside == 0:
                    x, y, w, h = _intersect((x, y, w, h), selection_bounds,
                                            "no visible pixels in the specified selection and layer")
        expected = pixel_size(w, h, fmt["bytes_per_pixel"])
        if selection is not None:
            selection_data = bytes(selection.pixelData(x, y, w, h))
            if len(selection_data) != w * h:
                raise OpError(protocol.OPERATION_FAILED, "Krita returned an incomplete selection")
            write_private_bytes(path, selection_data)
            if not guarded:
                selection_data = None
        # QByteArray exposes its storage directly to both the file writer
        # and the digest. Keep it alive instead of copying an entire layer.
        data = memoryview(node.projectionPixelData(x, y, w, h))
        if len(data) != expected:
            raise OpError(protocol.OPERATION_FAILED,
                          f"Krita returned {len(data)} bytes for a {w}x{h} "
                          f"{fmt['color_depth']} layer")
        meta = {"document_id": doc_id, "uuid": uuid, "name": name,
                "x": x, "y": y, "width": w, "height": h,
                "canvas_width": doc.width(), "canvas_height": doc.height(),
                "frame": doc.currentTime(), **fmt}
        if sample:
            if fmt["color_depth"] not in ("U8", "U16"):
                raise OpError(protocol.UNSUPPORTED_OPERATION, "Color inspection requires U8 or U16 RGBA pixels")
            return dict(meta, sample_hex=data.hex())
        write_private_bytes(out_path, data)
        if guarded:
            meta["source_guard"] = capture_guard(doc_id, doc, node, (x, y, w, h), data, selection_data,
                                                 crop_geometry=crop_geometry)
        return meta

    def create(params, *, deadline_mono=None, guard=None):
        with WriteEffect(None) as effect:
            node_type, name = params.get("type"), params.get("name")
            local = node_type == "recolor_patch"
            if local:
                if guard is None or "convert_from_srgb" in params:
                    raise OpError(protocol.INVALID_PARAMS, "recolor_patch requires guarded native pixels")
            elif node_type not in ("paintlayer", "maskedcopy") or "hide_mask" in params:
                raise OpError(protocol.INVALID_PARAMS, "Invalid pixel layer type or unexpected hide_mask")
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
            data, bounds, verified_digest = _initial_pixels(ctx, doc, params.get("pixels"), convert, recolor=local)
            # Pin the exact digest checked against the immutable file bytes
            # before any attachment can pump events and change request state.
            export_digest = verified_digest if params.get("with_export_check", False) else None
            source = placement[1] if params.get("above") else None
            x, y, w, h = bounds
            hide = None
            if "hide_mask" in params:
                hide = read_recolor_file(ctx, params["hide_mask"].get("path"), w * h,
                                         label="hide_mask.path", digest=params["hide_mask"].get("sha256"),
                                         sibling=params["pixels"]["path"])
                if 255 not in hide:
                    raise OpError(protocol.INVALID_PARAMS, "Expected a nonempty hide_mask")
            mask = (_source_mask(doc, source, bounds, hide=hide)
                    if hide is not None or node_type == "maskedcopy" else None)
            risks = composite_risks(doc, source) if local else []

            def make_node(parent):
                node = doc.createNode(name, "paintlayer")
                if node is not None and not node.setPixelData(QByteArray(data), x, y, w, h):
                    raise OpError(protocol.OPERATION_FAILED, "Krita refused the pixel data")
                return node

            def after_add(node):
                doc.setActiveNode(node)
                doc.refreshProjection()
                doc.waitForDone()

            def verify_recolor(source_data, selection_data):
                validate_recolor_pixels(guard["region"], bounds, guard["color"][1],
                                        data, source_data, selection_data, hide)

            def check_source():
                resolve_guard(ctx, guard, check_patch=verify_recolor if local else None)

            effect.needs_mask = mask is not None
            result = insert_node(ctx, doc_id, doc, placement, make_node, deadline_mono=deadline_mono,
                                 after_add=after_add, effect=effect,
                                 before_add=check_source if guard is not None else None)
            before_mask = None
            if mask is not None:
                if guard is not None:
                    doc, source = resolve_guard(ctx, guard, result=(result["uuid"], bounds, data))
                if local:
                    before_mask = source_pixels_digest(source, guard["region"])
                snapshot = attachment_before(ctx, doc, source, mask, None, "transparencymask")
                recheck_history(ctx, doc, effect, phase="recheck_source_mask", state=snapshot.history)
                if local and effect.history_conflict:
                    effect.phase = "recheck_source_mask"
                    raise OpError(
                        protocol.OPERATION_FAILED,
                        f"document {doc_id}: unexpected history change before attaching source mask. Inspect the document.",
                    )
                check_deadline(deadline_mono, doc_id, effect.steps)
                effect.begin("attach_source_mask")
                accepted = source.addChildNode(mask, None)
                if accepted:
                    doc.refreshProjection()
                step = write_result(ctx, doc_id, doc, 1,
                                    verify=lambda: verify_attachment(ctx, doc, effect, snapshot, accepted))
                result.update(undo_steps=2, undo_command=step["undo_command"], source_mask=snapshot.node_id)
            if local:
                effect.phase = "recheck_attachments"
                try:
                    if mask is not None:
                        _restore_recolor_layer(ctx, doc_id, doc, mask, effect)
                    check = finish_recolor(ctx, guard, result, bounds, data, hide, before_mask=before_mask,
                                           export_digest=export_digest)
                    if effect.history_conflict:
                        raise OpError(
                            protocol.OPERATION_FAILED,
                            f"document {doc_id}: recolor applied but unexpected history change occurred. Inspect the document.",
                        )
                    if check is not None:
                        result["export_check"] = check
                except Exception:
                    ctx.documents.history.for_document(doc_id).mark_unknown()
                    effect.history_unknown = True
                    raise
                # Attaching a layer pumps UI events. Styles or filters may have changed.
                risks = sorted(set(risks).union(composite_risks(doc, source, effect.first_layer.node)))
                result.update(composite_risks=risks, composite_check_required=bool(risks))
            return effect.success(result)

    def create_patch(params, *, deadline_mono=None):
        with WriteEffect(None):
            guard = _validate_patch(params)
        return create(params, deadline_mono=deadline_mono, guard=guard)

    return {"node.read_pixels": read_pixels, "node.create": create, "node.create_patch": create_patch}
