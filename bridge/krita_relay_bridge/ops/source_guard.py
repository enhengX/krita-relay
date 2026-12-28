"""Opt-in snapshots of the native projection and selection used by a patch."""
from __future__ import annotations

from hashlib import sha256

from ..node_wrappers import child_nodes, mask_selection
from .. import protocol
from ..dispatch import OpError
from .common import find_node, node_uuid


def _props(node):
    return {"uuid": node_uuid(node), "kind": node.type(), "locked": node.locked(),
            "visible": node.visible(), "opacity": node.opacity(), "blend": node.blendingMode(),
            "inherit_alpha": node.inheritAlpha()}


def _editable_paint_layer(props):
    return (props["kind"] == "paintlayer" and props["visible"] and not props["locked"]
            and props["opacity"] == 255 and props["blend"] == "normal" and not props["inherit_alpha"])


def _color(obj):
    return [obj.colorModel(), obj.colorDepth(), obj.colorProfile()]


def _context(doc_id, doc, node, region):
    layer, color = _props(node), _color(doc)
    parents = []
    parent = node.parentNode()
    while parent is not None:
        parents.append(_props(parent))
        parent = parent.parentNode()
    if (not _editable_paint_layer(layer)
            or not parents or parents[-1]["uuid"] != node_uuid(doc.rootNode())
            or any(p["locked"] or not p["visible"] for p in parents)
            or color[0] != "RGBA" or color[1] not in ("U8", "U16") or _color(node) != color):
        raise OpError(protocol.UNSUPPORTED_OPERATION,
                      "Choose a visible editable RGBA U8/U16 paint layer at full opacity "
                      "with Normal blending and Inherit Alpha off")
    return {"document_id": doc_id, "layer_uuid": layer["uuid"], "layer": layer,
            "parents": parents, "frame": doc.currentTime(), "canvas": [doc.width(), doc.height()],
            "color": color, "region": list(region)}


def selection_geometry(selection):
    """An inverted selection may include every pixel outside its recorded bounds."""
    bounds = [selection.x(), selection.y(), selection.width(), selection.height()]
    try:
        outside = bytes(selection.pixelData(bounds[0] - 1, bounds[1] - 1, 1, 1))
    except (TypeError, RuntimeError, OverflowError, ValueError):
        outside = b""
    return bounds, outside[0] if len(outside) == 1 else None


def capture_guard(doc_id, doc, node, region, data, selection_data, *, crop_geometry=None) -> dict:
    state = _context(doc_id, doc, node, region)
    area = region[2] * region[3]
    if len(data) != area * (4 if state["color"][1] == "U8" else 8):
        raise OpError(protocol.OPERATION_FAILED, "Incomplete source projection")
    state.update(projection=sha256(data).hexdigest(), selection=None)
    if selection_data is not None:
        sel = doc.selection()
        if sel is None:
            raise OpError(protocol.STALE_SOURCE, "Selection removed during the pixel read")
        if len(selection_data) != area:
            raise OpError(protocol.OPERATION_FAILED, "Incomplete selection read")
        bounds, outside = selection_geometry(sel)
        if outside is None:
            raise OpError(protocol.OPERATION_FAILED, "Incomplete selection exterior")
        if crop_geometry is not None:
            # An unreadable first exterior probe skips cropping and preserves the full requested area.
            initial_bounds, initial_outside = crop_geometry
            if bounds != initial_bounds or (initial_outside is not None and outside != initial_outside):
                raise OpError(protocol.STALE_SOURCE, "Selection changed during the pixel read")
        state["selection"] = {"bounds": bounds, "outside": outside,
                              "digest": sha256(selection_data).hexdigest()}
    return state


class _Changed(Exception):
    """A known input or result changed since the snapshot."""


def _result_node(doc, source, uuid, area, *, offset=0, masks=()):
    parent = source.parentNode()
    if parent is None:
        raise _Changed
    # At export, only newer verified batch patches may intervene.
    siblings = child_nodes(parent)
    source_id = node_uuid(source)
    index = next((i + 1 + offset for i, child in enumerate(siblings) if node_uuid(child) == source_id), None)
    if index is None or index >= len(siblings):
        raise _Changed
    node = siblings[index]
    if (node_uuid(node) != uuid or node.parentNode() != parent
            or tuple(node_uuid(child) for child in child_nodes(node)) != masks
            or not _editable_paint_layer(_props(node)) or _color(node) != _color(doc)):
        raise _Changed
    # libkis returns the exact visible bounds of a paint layer. A cropped
    # comparison alone misses new strokes beyond any of the four edges.
    x, y, w, h = area
    bounds = node.bounds()
    if masks and bounds.width() == bounds.height() == 0:
        # A later patch can hide the entire original. The caller still
        # checks its raw pixel digest, independent of its visible bounds.
        return node
    if (bounds.x() < x or bounds.y() < y
            or bounds.x() + bounds.width() > x + w or bounds.y() + bounds.height() > y + h):
        raise _Changed
    return node


def _verify_result(doc, source, result):
    uuid, area, expected = result
    node = _result_node(doc, source, uuid, area)
    actual = node.pixelData(*area)
    if len(actual) != len(expected):
        raise OpError(protocol.OPERATION_FAILED, "Incomplete result pixels")
    # Compare whole words without making a Python copy of Krita's buffer.
    # Both BGRA depths are multiples of four bytes per pixel.
    word = "Q" if len(expected) % 8 == 0 else "I"
    if memoryview(actual).cast(word) != memoryview(expected).cast(word):
        raise _Changed


def _white_strip(mask, x, y, width, height):
    """Verify a white exterior without allocating a canvas-sized buffer."""
    if width <= 0 or height <= 0:
        return
    chunk = 1024 * 1024
    for left in range(x, x + width, chunk):
        w = min(chunk, x + width - left)
        rows = chunk // w
        for top in range(y, y + height, rows):
            h = min(rows, y + height - top)
            data = bytes(mask.pixelData(left, top, w, h))
            if len(data) != w * h or data.count(255) != len(data):
                raise OpError(protocol.OPERATION_FAILED, "Cannot verify the source mask exterior")


def mask_pixels(mask, area):
    """Read the patch and prove that the rest of its inverted mask is white."""
    x, y, w, h = area
    # Mask.bounds() can be clipped to the canvas. Its underlying selection
    # includes off-canvas edits and can also include unchanged white padding.
    sel = mask_selection(mask)
    left, top, width, height = sel.x(), sel.y(), sel.width(), sel.height()
    if width < 0 or height < 0 or width * height > 64 * 1024 * 1024:
        raise OpError(protocol.OPERATION_FAILED, "Cannot verify the source mask extent")
    right, bottom = left + width, top + height
    outside_x = min(x, left) - 1 if min(x, left) > -(2**31) else max(x + w, right)
    if outside_x >= 2**31 or bytes(mask.pixelData(outside_x, y, 1, 1)) != b"\xff":
        raise OpError(protocol.OPERATION_FAILED, "Cannot verify the source mask default")
    # Disjoint bands of selection bounds minus the patch, including gaps.
    start = min(max(y, top), bottom)
    end = min(max(y + h, top), bottom)
    _white_strip(mask, left, top, width, start - top)
    _white_strip(mask, left, end, width, bottom - end)
    _white_strip(mask, left, start, min(x, right) - left, end - start)
    _white_strip(mask, max(x + w, left), start, right - max(x + w, left), end - start)
    data = bytes(mask.pixelData(*area))
    if len(data) != w * h:
        raise OpError(protocol.OPERATION_FAILED, "Cannot verify the source mask")
    return data


def _live_mask(source, mask_id, area, *, newer=0):
    if mask_id is None:
        return b""
    children = child_nodes(source)
    if len(children) <= newer:
        raise _Changed
    mask = children[-1 - newer]
    if (node_uuid(mask) != mask_id or mask.type() != "transparencymask" or mask.parentNode() != source
            or not mask.visible() or mask.opacity() != 255):
        raise _Changed
    return mask_pixels(mask, area)


def _projection_digest(source, area):
    projection = source.projectionPixelData(*area)
    if len(projection) != area[2] * area[3] * (4 if source.colorDepth() == "U8" else 8):
        raise OpError(protocol.OPERATION_FAILED, "Incomplete source projection")
    return sha256(projection).hexdigest()


def _existing_masks(children, region):
    """Record older transparency masks independently of the newly hidden pixels."""
    states = []
    for index, child in enumerate(children):
        if child.type() != "transparencymask":
            continue
        weights = child.pixelData(*region)
        if len(weights) != region[2] * region[3]:
            raise OpError(protocol.OPERATION_FAILED, "Incomplete existing source mask")
        states.append((index, node_uuid(child), child.visible(), child.opacity(),
                       child.blendingMode(), sha256(weights).digest()))
        del weights
    return states


def source_pixels_digest(source, region):
    """Snapshot both the native paint device and existing transparency masks."""
    masks = _existing_masks(child_nodes(source), region)
    pixels = source.pixelData(*region)
    if len(pixels) != region[2] * region[3] * (4 if source.colorDepth() == "U8" else 8):
        raise OpError(protocol.OPERATION_FAILED, "Incomplete source pixels")
    return sha256(pixels).hexdigest(), masks


def finish_recolor(ctx, guard, result, area, data, hide, *, before_mask, export_digest):
    """After the last event pump, verify the actual layer and optional mask."""
    # A new mask changes the projection. Compare the underlying paint device
    # instead, including pixels that the new mask now completely hides.
    doc, source = resolve_guard(ctx, guard, before_mask=before_mask, result=(result["uuid"], area, data),
                                phase="recheck_attachments")
    mask_id = result.get("source_mask")
    try:
        mask = _live_mask(source, mask_id, area)
        if hide is not None and mask != hide.translate(bytes(range(255, -1, -1))):
            raise _Changed
    except _Changed:
        raise OpError(protocol.STALE_SOURCE, "Source mask changed during the edit") from None
    if export_digest is None:
        return None
    # Private, bounded export evidence. No exchange file or layer object survives the request.
    # The live result matched data byte-for-byte above. The mask was inverted
    # during attachment, so its digest must still come from the live mask.
    projection = (guard["projection"] if hide is None and list(area) == guard["region"]
                  else _projection_digest(source, area))
    return dict(source=node_uuid(source), result=result["uuid"], mask=mask_id, area=list(area),
                context=_context(guard["document_id"], doc, source, area), projection=projection,
                pixels=export_digest, mask_pixels=sha256(mask).hexdigest())


def export_layers(doc_id, doc, check, area, newer, *, offset, masks):
    """Check content again just before export, even after a retry's event pump."""
    try:
        x, y, w, h = area
        for other in newer:
            ox, oy, ow, oh = other["area"]
            if x < ox + ow and ox < x + w and y < oy + oh and oy < y + h:
                raise _Changed
        source = find_node(doc, check["source"])
        if (node_uuid(source) != check["source"]
                or _context(doc_id, doc, source, area) != check["context"]
                or _projection_digest(source, area) != check["projection"]):
            raise _Changed
        result = _result_node(doc, source, check["result"], area, offset=offset, masks=masks)
        newer_masks = sum(other["mask"] is not None for other in newer)
        if (sha256(result.pixelData(*area)).hexdigest() != check["pixels"]
                or sha256(_live_mask(source, check["mask"], area, newer=newer_masks)).hexdigest() != check["mask_pixels"]):
            raise _Changed
    except _Changed:
        raise OpError(protocol.STALE_SOURCE, "Recolor changed before export") from None
    return source, result


def _recheck_error(guard, phase, code=protocol.STALE_SOURCE):
    message = {protocol.STALE_SOURCE: "Source or result changed. Inspect the layer tree.",
               protocol.TIMEOUT: "The source check timed out."}.get(code, "Could not verify the source or result.")
    details = protocol.write_details(None, fallback="not_applied", phase=phase, document_id=guard["document_id"])
    return OpError(code, message, details=details)


def resolve_guard(ctx, guard, *, pixels=True, result=None, check_patch=None, phase=None, before_mask=None):
    """Resolve a size-checked snapshot, optionally verifying native input and output pixels."""
    if phase is None:
        phase = "recheck_source_mask" if result is not None else "recheck_source"
    try:
        doc_id, doc = ctx.documents.resolve(guard["document_id"])
        if doc_id != guard["document_id"]:
            raise _Changed
        node = find_node(doc, guard["layer_uuid"])
        # find_node also supports unique names for legacy operations.
        if node_uuid(node) != guard["layer_uuid"]:
            raise _Changed
        region = guard["region"]
        context = _context(doc_id, doc, node, region)
        if any(guard.get(k) != v for k, v in context.items()):
            raise _Changed
        if pixels:
            selection_data = None
            if guard["selection"] is not None:
                sel = doc.selection()
                if sel is None:
                    raise _Changed
                selection_data = bytes(sel.pixelData(*region))
            if before_mask is None:
                data = node.projectionPixelData(*region)
                expected = guard
            else:
                # _live_mask checks the newly appended child separately.
                digest, masks = before_mask
                if _existing_masks(child_nodes(node)[:-1], region) != masks:
                    raise _Changed
                data = node.pixelData(*region)
                expected = dict(guard, projection=digest)
            if capture_guard(doc_id, doc, node, region, data, selection_data) != expected:
                raise _Changed
            if check_patch is None:
                # Release the full projection and selection before reading back
                # the result layer. A 4096² U16 selection can retain 144 MiB.
                del data, selection_data
        if result is not None:
            _verify_result(doc, node, result)
    except _Changed:
        raise _recheck_error(guard, phase) from None
    except OpError as exc:
        if exc.code in (protocol.DOCUMENT_CLOSED, protocol.NODE_NOT_FOUND, protocol.UNSUPPORTED_OPERATION,
                        protocol.INVALID_PARAMS):
            raise _recheck_error(guard, phase) from None
        raise _recheck_error(guard, phase, exc.code) from None
    except (ValueError, RuntimeError, TypeError, OverflowError):
        raise _recheck_error(guard, phase, protocol.OPERATION_FAILED) from None
    if pixels and check_patch is not None:
        # Keep the verified Qt buffer alive for the synchronous block validator.
        # Materializing the whole projection here costs 64 MiB at 4096² U8.
        check_patch(memoryview(data).cast("B").toreadonly(), selection_data)
    return doc, node
