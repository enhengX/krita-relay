"""Opt-in snapshots of the native projection and selection used by a patch."""
from __future__ import annotations

from hashlib import sha256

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


def capture_guard(doc_id, doc, node, region, data, selection_data) -> dict:
    state = _context(doc_id, doc, node, region)
    area = region[2] * region[3]
    if len(data) != area * (4 if state["color"][1] == "U8" else 8):
        raise OpError(protocol.OPERATION_FAILED, "Incomplete source projection")
    state.update(projection=sha256(data).hexdigest(), selection=None)
    if selection_data is not None:
        sel = doc.selection()
        if sel is None or len(selection_data) != area:
            raise OpError(protocol.OPERATION_FAILED, "Incomplete selection read")
        # Inverted selections can include pixels outside their recorded bounds.
        bounds = [sel.x(), sel.y(), sel.width(), sel.height()]
        try:
            outside = bytes(sel.pixelData(bounds[0] - 1, bounds[1] - 1, 1, 1))
        except (TypeError, RuntimeError, OverflowError, ValueError):
            outside = b""
        if len(outside) != 1:
            raise OpError(protocol.OPERATION_FAILED, "Incomplete selection exterior")
        state["selection"] = {"bounds": bounds, "outside": outside[0],
                              "digest": sha256(selection_data).hexdigest()}
    return state


class _Changed(Exception):
    """A known input or result changed since the snapshot."""


def _verify_result(doc, source, result):
    uuid, area, expected = result
    parent = source.parentNode()
    if parent is None:
        raise _Changed
    # Only the newly inserted sibling immediately above the source is valid.
    siblings = parent.childNodes()
    source_id = node_uuid(source)
    index = next((i + 1 for i, child in enumerate(siblings) if node_uuid(child) == source_id), None)
    if index is None or index >= len(siblings):
        raise _Changed
    node = siblings[index]
    if (node_uuid(node) != uuid or node.parentNode() != parent or node.childNodes()
            or not _editable_paint_layer(_props(node)) or _color(node) != _color(doc)):
        raise _Changed
    actual = bytes(node.pixelData(*area))
    if len(actual) != len(expected):
        raise OpError(protocol.OPERATION_FAILED, "Incomplete result pixels")
    if actual != expected:
        raise _Changed


def _recheck_error(guard, phase, code=protocol.STALE_SOURCE):
    message = {protocol.STALE_SOURCE: "Source or result changed. Inspect the layer tree.",
               protocol.TIMEOUT: "The source check timed out."}.get(code, "Could not verify the source or result.")
    details = protocol.write_details(None, fallback="not_applied", phase=phase, document_id=guard["document_id"])
    return OpError(code, message, details=details)


def resolve_guard(ctx, guard, *, pixels=True, result=None, check_patch=None):
    """Resolve a size-checked snapshot, optionally verifying native input and output pixels."""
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
            data = bytes(node.projectionPixelData(*region))
            if capture_guard(doc_id, doc, node, region, data, selection_data) != guard:
                raise _Changed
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
        check_patch(data, selection_data)
    return doc, node
