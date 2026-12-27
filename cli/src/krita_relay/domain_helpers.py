"""Shared CLI domain helpers for node lookup, RGBA checks, coordinates, and pixels."""
from __future__ import annotations

import tempfile

from krita_relay.contract.wire import protocol
from .imaging import coords

GUARDED_COMMANDS = ("+recolor", "+replace-color")


def find_node(info: dict, layer: str | None) -> dict:
    if layer is None:
        layer = info["active_layer"]
    stack, named = list(info["layers"]), []
    while stack:
        node = stack.pop()
        if layer is not None and node["uuid"] == layer.strip("{}"):
            return node
        if node["name"] == layer:
            named.append(node)
        stack.extend(node["children"])
    if len(named) == 1:
        return named[0]
    if named:
        raise protocol.OpError(protocol.INVALID_PARAMS, "Layer name is ambiguous; pass a UUID from status --doc")
    raise protocol.OpError(protocol.NODE_NOT_FOUND, "Target layer not found; inspect status --doc")


def check_rgba_format(info: dict, *, op_name: str) -> dict:
    from .imaging import pixels

    model, depth = info.get("color_model"), info.get("color_depth")
    if model != "RGBA" or depth not in pixels.DTYPES:
        raise protocol.OpError(
            protocol.UNSUPPORTED_OPERATION,
            f"{op_name} requires an RGBA document (U8/U16/F16/F32), got {model}/{depth}",
        )
    return {
        "color_model": model,
        "color_depth": depth,
        "color_profile": info["color_profile"],
        "channel_order": "BGRA" if depth in pixels.INTEGER_MAX else "RGBA",
        "bytes_per_pixel": 4 * pixels.DTYPES[depth].itemsize,
    }


def resolve_placement(info: dict, params: dict, *, default_above_uuid: str | None = None) -> dict:
    for key in ("position", "above", "below"):
        if params.get(key) is not None:
            return {key: params[key] if key == "position" else find_node(info, params[key])["uuid"]}
    if default_above_uuid is not None:
        return {"above": default_above_uuid}
    return {}


def resolve_ref_rect_from_info(info: dict, params: dict):
    if params["coord_space"] == "doc":
        return None
    return coords.resolve_ref_rect(
        params.get("coord_region"), doc_size=(info["width"], info["height"]),
    )


def resolve_ref_rect(bridge, target: dict, params: dict):
    if params["coord_space"] == "doc":
        return None, target
    if params.get("coord_region") is not None:
        return coords.resolve_ref_rect(params["coord_region"]), target
    info = bridge.call("doc.info", target)
    return (
        coords.resolve_ref_rect(doc_size=(info["width"], info["height"])),
        {"document_id": info["document_id"]},
    )


def check_region_budget(width: int, height: int, bytes_per_pixel: int) -> None:
    from .imaging import pixels

    try:
        pixels.pixel_size(width, height, bytes_per_pixel)
    except ValueError as exc:
        raise protocol.OpError(protocol.INVALID_PARAMS, str(exc)) from None


def read_pixels(bridge, doc_id, source, region, src_path, deadline_mono):
    from .imaging import pixels

    protocol.remaining(deadline_mono)
    meta = bridge.call("node.read_pixels", {
        "document_id": doc_id, "out_path": str(src_path), "region": region, **source,
    })
    protocol.remaining(deadline_mono)
    try:
        return pixels.decode(src_path, meta), meta
    except (ValueError, MemoryError) as exc:
        raise protocol.OpError(protocol.OPERATION_FAILED, f"Could not decode layer pixels: {exc}") from None


def create_paint_layer(bridge, doc_id, name, rgba, origin, fmt, placement, dst_path, deadline_mono, *,
                       mask_source=False, source_guard=None, local_recolor=False, hide_mask=None):
    from .imaging import pixels

    if (local_recolor and (source_guard is None or mask_source)) or (hide_mask is not None and not local_recolor):
        raise protocol.OpError(protocol.INVALID_PARAMS, "Inconsistent recolor patch options")
    bounds = {"x": origin[0], "y": origin[1], "width": int(rgba.shape[1]), "height": int(rgba.shape[0])}
    if hide_mask is not None and len(hide_mask) != bounds["width"] * bounds["height"]:
        raise protocol.OpError(protocol.INVALID_PARAMS, "Wrong source mask size")
    out_meta = {**fmt, **bounds}
    protocol.remaining(deadline_mono)
    try:
        dst_path.write_bytes(pixels.encode(rgba, out_meta))
    except (ValueError, MemoryError) as exc:
        raise protocol.OpError(protocol.OPERATION_FAILED, f"Could not encode pixels: {exc}") from None
    protocol.remaining(deadline_mono)
    payload = {
        "document_id": doc_id,
        "type": "recolor_patch" if local_recolor else ("maskedcopy" if mask_source else "paintlayer"),
        "name": name,
        "pixels": {**out_meta, "path": str(dst_path)},
        **placement,
    }
    if source_guard is not None:
        payload["source_guard"] = source_guard
    if hide_mask is not None:
        # pixel_exchange owns this directory and removes all three files together.
        try:
            with tempfile.NamedTemporaryFile(dir=dst_path.parent, prefix="hide-", suffix=".bin", delete=False) as f:
                if f.write(hide_mask) != len(hide_mask):
                    raise OSError("Incomplete mask")
                payload["hide_mask"] = {**bounds, "path": f.name}
        except OSError:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Cannot prepare the source mask") from None
        protocol.remaining(deadline_mono)
    return bridge.call("node.create_patch" if source_guard is not None else "node.create", payload), bounds
