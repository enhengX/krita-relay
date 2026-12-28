"""Document geometry and workflows with one shared deadline and fixed targets."""
from __future__ import annotations

from krita_relay.contract.wire import protocol
from .domain_helpers import document_summary, resolve_ref_rect
from .imaging import coords, geom


def execute(command, params, *, bridge, target, layer, deadline_mono):
    protocol.remaining(deadline_mono)
    if command == "+orient":
        return _orient(params, bridge, target)
    if command == "+crop":
        return _crop(params, bridge, target, deadline_mono)
    if command == "+resize-canvas":
        info = document_summary(bridge, target)
        rect = geom.canvas_rect(info["width"], info["height"], params["width"], params["height"], params["anchor"])
        protocol.remaining(deadline_mono)
        payload = {"document_id": info["document_id"], **dict(zip(("x", "y", "width", "height"), rect))}
        if params.get("_recolor_checks"):
            payload["recolor_checks"] = params["_recolor_checks"]
        result = bridge.call("doc.resize_canvas", payload)
    elif command == "+scale":
        w, h = params["width"], params["height"]
        if w is None or h is None:
            info = document_summary(bridge, target)
            target = {"document_id": info["document_id"]}
            w = w or max(1, round(info["width"] * h / info["height"]))
            h = h or max(1, round(info["height"] * w / info["width"]))
        protocol.remaining(deadline_mono)
        result = bridge.call("doc.scale", {**target, "width": w, "height": h, "strategy": params["strategy"]})
    else:
        raise protocol.OpError(protocol.UNSUPPORTED_OPERATION, "Unsupported geometry command")
    return {**result, "summary": f"Applied {command[1:]} to the whole document"}


def _crop(params, bridge, target, deadline_mono):
    if params["aspect_ratio"] is None:
        ref_rect, target = resolve_ref_rect(bridge, target, params)
        try:
            rx, ry, rw, rh = coords.resolve_rect(
                params["x"], params["y"], params["width"], params["height"],
                coord_space=params["coord_space"], ref_rect=ref_rect)
        except ValueError as exc:
            raise protocol.OpError(protocol.INVALID_PARAMS, str(exc)) from None
        rectangle = {"x": rx, "y": ry, "width": rw, "height": rh}
    else:
        info = document_summary(bridge, target)
        target = {"document_id": info["document_id"]}
        w, h = (float(part) for part in params["aspect_ratio"].split(":"))
        rect = geom.aspect_crop(info["width"], info["height"], w / h, params["anchor"])
        rectangle = dict(zip(("x", "y", "width", "height"), rect))
    protocol.remaining(deadline_mono)
    payload = {**target, **rectangle}
    if params.get("_recolor_checks"):
        payload["recolor_checks"] = params["_recolor_checks"]
    result = bridge.call("doc.crop", payload)
    return {**result, "summary": "Cropped the document in document pixel coordinates"}


def _orient(params, bridge, target):
    if params["degrees"] is not None:
        result = bridge.call("doc.rotate", {**target, "degrees": params["degrees"]})
        return {**result, "summary": "Rotated the whole document"}
    result = bridge.call("doc.mirror", {**target, "axis": params["flip"]})
    return {**result, "summary": "Flipped the whole document"}
