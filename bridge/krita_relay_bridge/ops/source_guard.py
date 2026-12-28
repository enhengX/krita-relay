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


def _mask_state(index, child, region, *, include_pixels=True) -> dict:
    bounds = child.bounds()
    state = {
        "index": index,
        "uuid": node_uuid(child),
        "kind": child.type(),
        "visible": child.visible(),
        "opacity": child.opacity(),
        "blend": child.blendingMode(),
        "bounds": [bounds.x(), bounds.y(), bounds.width(), bounds.height()],
    }
    position = getattr(child, "position", None)
    if callable(position):
        pos = position()
        state["position"] = [pos.x(), pos.y()]
    kind = state["kind"]
    if kind == "transformmask":
        to_xml = getattr(child, "toXML", None)
        if callable(to_xml):
            xml = to_xml()
            if not isinstance(xml, str):
                raise OpError(protocol.OPERATION_FAILED, "Incomplete transform mask")
            state["xml"] = sha256(xml.encode("utf-8")).hexdigest()
        affine = getattr(child, "finalAffineTransform", None)
        if callable(affine):
            t = affine()
            state["affine"] = [t.m11(), t.m12(), t.m13(), t.m21(), t.m22(), t.m23(), t.m31(), t.m32(), t.m33()]
    elif kind == "filtermask":
        flt_getter = getattr(child, "filter", None)
        if callable(flt_getter):
            flt = flt_getter()
            cfg = flt.configuration().properties() if flt is not None else {}
            encoded = repr((flt.name() if flt is not None else None, sorted(cfg.items())))
            state["filter"] = sha256(encoded.encode("utf-8")).hexdigest()
        if include_pixels:
            weights = child.pixelData(*region)
            if len(weights) != region[2] * region[3]:
                raise OpError(protocol.OPERATION_FAILED, "Incomplete existing source mask")
            state["pixels"] = sha256(weights).hexdigest()
            del weights
    elif kind == "transparencymask" and include_pixels:
        weights = child.pixelData(*region)
        if len(weights) != region[2] * region[3]:
            raise OpError(protocol.OPERATION_FAILED, "Incomplete existing source mask")
        state["pixels"] = sha256(weights).hexdigest()
        del weights
    return state


def _context(doc_id, doc, node, region):
    layer, color = _props(node), _color(doc)
    parents = []
    parent_nodes = []
    parent = node.parentNode()
    while parent is not None:
        parents.append(_props(parent))
        parent_nodes.append(parent)
        parent = parent.parentNode()
    if (not _editable_paint_layer(layer)
            or not parents or parents[-1]["uuid"] != node_uuid(doc.rootNode())
            or any(p["locked"] or not p["visible"] for p in parents)
            or color[0] != "RGBA" or color[1] not in ("U8", "U16") or _color(node) != color):
        raise OpError(protocol.UNSUPPORTED_OPERATION,
                      "Choose a visible editable RGBA U8/U16 paint layer at full opacity "
                      "with Normal blending and Inherit Alpha off")
    for child in child_nodes(node):
        if child.type() in ("transformmask", "colorizemask") and child.visible():
            raise OpError(protocol.UNSUPPORTED_OPERATION,
                          "Disable or apply transform or colorize masks on the source layer before recoloring")
    parent_masks = [
        _mask_state(index, child, region, include_pixels=True)
        for group in parent_nodes[:-1]
        for index, child in enumerate(
            c for c in child_nodes(group) if c.type().endswith("mask") and c.type() != "selectionmask"
        )
    ]
    return {"document_id": doc_id, "layer_uuid": layer["uuid"], "layer": layer,
            "parents": parents, "parent_masks": parent_masks, "frame": doc.currentTime(),
            "canvas": [doc.width(), doc.height()], "color": color, "region": list(region)}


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
    state["source_masks"] = [
        _mask_state(index, child, region, include_pixels=False)
        for index, child in enumerate(child_nodes(node))
        if child.type() != "transparencymask"
    ]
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
    """Record every older source child node independently of the newly hidden pixels."""
    return [_mask_state(index, child, region, include_pixels=True) for index, child in enumerate(children)]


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


def verify_composite_checks(doc_id, doc, checks, deadline_mono=None):
    """Verify every tracked recolor patch and scan document-wide risks once."""
    from .pixels import pixel_format, pixel_size, rect
    from .recolor import document_risks, layer_risks

    if not isinstance(checks, list) or not checks:
        raise ValueError("Expected non-empty recolor checks")
    # Each patch is inserted directly above its source. Validate the
    # newest first so every intervening layer and mask is accounted for.
    verified = {}
    inserted = {}
    entries = []
    for check in reversed(checks):
        if deadline_mono is not None:
            protocol.remaining(deadline_mono)
        x, y, w, h = check["area"]
        area = rect(dict(x=x, y=y, width=w, height=h))
        if min(x, y) < -(2**31) or max(x + w - 1, y + h - 1) >= 2**31:
            raise ValueError
        pixel_size(w, h, pixel_format(doc)["bytes_per_pixel"])
        src, dst = check["source"], check["result"]
        newer = verified.setdefault(src, [])
        # A later operation can use this result as its source. Only its
        # already verified masks are allowed as children of the result.
        masks = tuple(c["mask"] for c in reversed(verified.get(dst, ())) if c["mask"] is not None)
        offset = inserted.get(src, 0)
        newer_masks = sum(other["mask"] is not None for other in newer)
        source, result = export_layers(doc_id, doc, check, area, newer, offset=offset, masks=masks)
        if any(layer_risks(source, result)):
            raise ValueError
        newer.append(check)
        entries.append((check, source, result, area, newer_masks))
        # Count the result and every patch inserted above it by its
        # dependents when looking up an earlier sibling on this source.
        inserted[src] = offset + 1 + inserted.get(dst, 0)
    # Reads above never pump events. Inspect document-wide clones and
    # filters once per attempt, including after a retry's event pump.
    if deadline_mono is not None:
        protocol.remaining(deadline_mono)
    if any(document_risks(doc)):
        raise ValueError
    if deadline_mono is not None:
        protocol.remaining(deadline_mono)
    entries.reverse()
    return entries


_DIGEST_CHUNK_PIXELS = 16384


def _visible_projection_digest(data, depth) -> str:
    """Hash projection pixels while zeroing RGB where alpha is zero (Krita may rewrite hidden RGB)."""
    bpp = 4 if depth == "U8" else 8
    view = memoryview(data).cast("B")
    step = _DIGEST_CHUNK_PIXELS * bpp
    zero = bytes(step)
    hasher = sha256()
    for off in range(0, len(view), step):
        chunk = view[off:off + step]
        if bpp == 4:
            alpha = chunk[3::4].tobytes()
            if b"\x00" not in alpha:
                hasher.update(chunk)
                continue
            if alpha.count(0) == len(alpha):
                hasher.update(zero[:len(chunk)])
                continue
            buf = bytearray(chunk)
            for i, a in enumerate(alpha):
                if a == 0:
                    j = i * 4
                    buf[j:j + 4] = b"\x00\x00\x00\x00"
            hasher.update(buf)
        else:
            lo = chunk[6::8].tobytes()
            hi = chunk[7::8].tobytes()
            if b"\x00" not in lo or b"\x00" not in hi:
                hasher.update(chunk)
                continue
            if lo.count(0) == len(lo) and hi.count(0) == len(hi):
                hasher.update(zero[:len(chunk)])
                continue
            buf = bytearray(chunk)
            for i in range(len(lo)):
                if not (lo[i] or hi[i]):
                    j = i * 8
                    buf[j:j + 8] = b"\x00\x00\x00\x00\x00\x00\x00\x00"
            hasher.update(buf)
    return hasher.hexdigest()


def _other_masks(source, region, tracked_masks):
    """Snapshot source children not tracked as batch recolor masks over region."""
    items = []
    for child in child_nodes(source):
        uid = node_uuid(child)
        if uid in tracked_masks:
            continue
        kind = child.type()
        pixel_digest = None
        if kind == "transparencymask":
            weights = bytes(child.pixelData(*region))
            if len(weights) != region[2] * region[3]:
                raise ValueError("Incomplete untracked mask")
            pixel_digest = sha256(weights).hexdigest()
        items.append((uid, kind, child.visible(), child.opacity(), child.blendingMode(), pixel_digest))
    return items


def prepare_geometry_checks(doc_id, doc, checks, kind, rect_xywh):
    """Validate patches before crop/resize_canvas and compute expected post-op digests."""
    try:
        entries = verify_composite_checks(doc_id, doc, checks)
        tracked_masks = {c["mask"] for c in checks if c["mask"] is not None}
        rx, ry, rw, rh = rect_xywh
        prepared = []
        for check, source, result, area, newer_masks in entries:
            ax, ay, aw, ah = area
            if kind == "resize_canvas":
                sub = area
                new_area = [ax - rx, ay - ry, aw, ah]
                ctx_state = dict(check["context"], canvas=[rw, rh], region=new_area)
            else:
                left, top = max(ax, rx), max(ay, ry)
                right, bottom = min(ax + aw, rx + rw), min(ay + ah, ry + rh)
                if left >= right or top >= bottom:
                    prepared.append(dict(check=check, empty=True))
                    continue
                sub = (left, top, right - left, bottom - top)
                new_area = [left - rx, top - ry, right - left, bottom - top]
            depth = source.colorDepth()
            bpp = 4 if depth == "U8" else 8
            expected_bytes = sub[2] * sub[3] * bpp
            raw_src = source.pixelData(*sub)
            raw_proj = source.projectionPixelData(*sub)
            if len(raw_src) != expected_bytes or len(raw_proj) != expected_bytes:
                raise ValueError("Incomplete pre-geometry source pixels")
            raw_source = sha256(raw_src).hexdigest()
            vis_proj = _visible_projection_digest(raw_proj, depth)
            other_masks = _other_masks(source, sub, tracked_masks)
            if sub == area:
                pixels_digest, mask_digest = check["pixels"], check["mask_pixels"]
                if kind == "crop":
                    ctx_state = dict(check["context"], canvas=[rw, rh], region=new_area)
            else:
                raw_res = result.pixelData(*sub)
                if len(raw_res) != expected_bytes:
                    raise ValueError("Incomplete pre-crop pixels")
                pixels_digest = sha256(raw_res).hexdigest()
                if check["mask"] is None:
                    mask_digest = sha256(b"").hexdigest()
                else:
                    # verify_composite_checks already proved the mask is white outside area.
                    # Read sub directly before crop; finish_geometry_checks checks the cropped exterior.
                    mask_node = child_nodes(source)[-1 - newer_masks]
                    raw_mask = bytes(mask_node.pixelData(*sub))
                    if len(raw_mask) != sub[2] * sub[3]:
                        raise ValueError("Incomplete pre-crop mask")
                    mask_digest = sha256(raw_mask).hexdigest()
                ctx_state = _context(doc_id, doc, source, sub)
                ctx_state.update(canvas=[rw, rh], region=new_area)
            prepared.append(dict(check=check, empty=False, new_area=new_area, context=ctx_state,
                                 depth=depth, raw_source=raw_source, vis_proj=vis_proj,
                                 other_masks=other_masks, pixels=pixels_digest, mask_pixels=mask_digest))
        return prepared
    except (OpError, AttributeError, KeyError, TypeError, RuntimeError, ValueError, OverflowError) as exc:
        code = protocol.TIMEOUT if isinstance(exc, OpError) and exc.code == protocol.TIMEOUT else protocol.OPERATION_FAILED
        raise OpError(code, "Geometry step stopped because recolor verification failed. Inspect the composite.",
                      details=protocol.write_details(None, fallback="not_applied", phase="check_composite",
                                                     document_id=doc_id)) from None


def finish_geometry_checks(ctx, doc_id, doc, prepared, expected_size, before_history, expected_cmd):
    """Re-verify every tracked patch after crop/resize_canvas; return None on any doubt."""
    from .recolor import document_risks, layer_risks
    from .undo import native_history

    try:
        if (doc.width(), doc.height()) != expected_size:
            return None
        if before_history is not None:
            after_history = native_history(ctx.app(), doc)
            if after_history is None or after_history[2] != after_history[0] or after_history[0] != before_history[0] + 1:
                return None
            translate = getattr(ctx.app(), "krita_i18nc", None)
            localized = translate("(qtundo-format)", expected_cmd) if translate else expected_cmd
            if after_history[1] and after_history[1] != localized:
                return None
        tracked_masks = {item["check"]["mask"] for item in prepared if item["check"]["mask"] is not None}
        updated = []
        empties = []
        for item in prepared:
            if item["empty"]:
                empties.append(item["check"])
                continue
            check = item["check"]
            source = find_node(doc, check["source"])
            if node_uuid(source) != check["source"] or source.colorDepth() != item["depth"]:
                return None
            new_area = item["new_area"]
            expected_bytes = new_area[2] * new_area[3] * (4 if item["depth"] == "U8" else 8)
            live_src = source.pixelData(*new_area)
            if len(live_src) != expected_bytes or sha256(live_src).hexdigest() != item["raw_source"]:
                return None
            if _other_masks(source, new_area, tracked_masks) != item["other_masks"]:
                return None
            live_proj = source.projectionPixelData(*new_area)
            if len(live_proj) != expected_bytes or _visible_projection_digest(live_proj, item["depth"]) != item["vis_proj"]:
                return None
            updated.append(dict(check, area=new_area, context=item["context"],
                                projection=sha256(live_proj).hexdigest(), pixels=item["pixels"],
                                mask_pixels=item["mask_pixels"]))
        for check in empties:
            source = find_node(doc, check["source"])
            result = find_node(doc, check["result"])
            if node_uuid(source) != check["source"] or node_uuid(result) != check["result"]:
                return None
            bounds = result.bounds()
            if bounds.width() != 0 or bounds.height() != 0:
                return None
            if any(layer_risks(source, result)):
                return None
        if updated:
            verify_composite_checks(doc_id, doc, updated)
        elif any(document_risks(doc)):
            return None
        return updated
    except Exception:
        return None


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
