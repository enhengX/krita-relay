"""Shared CLI domain helpers for node lookup, RGBA checks, coordinates, and pixels."""
from __future__ import annotations

import re

from krita_relay.contract.wire import protocol

RECOLOR_COMMANDS = ("+recolor", "+replace-color")
GUARDED_COMMANDS = RECOLOR_COMMANDS + ("+enhance", "+keep-color", "+remove-background", "+line-art")
_LAYER_UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)


def find_node(info: dict, layer: str | None, *, strict_uuid=False) -> dict:
    active = layer is None
    if active:
        layer = info["active_layer"]
    wanted = layer.strip("{}") if layer else None
    # A guarded edit must not turn a stale UUID into an unrelated layer name.
    id_only = strict_uuid and (active or _LAYER_UUID.fullmatch(wanted or "") is not None)
    stack, named = list(info["layers"]), []
    while stack:
        node = stack.pop()
        if wanted and (node["uuid"] == wanted or (id_only and node["uuid"].lower() == wanted.lower())):
            return node
        if not id_only and node["name"] == layer:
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
    from .imaging import coords

    return coords.resolve_ref_rect(
        params.get("coord_region"), doc_size=(info["width"], info["height"]),
    )


def require_document_id(actual, *, expected=None) -> str:
    if (not isinstance(actual, str) or not protocol.DOCUMENT_ID.fullmatch(actual)
            or (protocol.DOCUMENT_ID.fullmatch(expected or "") and expected != actual)):
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge did not resolve the requested document")
    return actual


def document_summary(bridge, target, *, id_only=False):
    # Older Bridge versions ignore the hint and return a superset.
    info = bridge.call("doc.info", {**target, "summary_only": True})
    actual = info.get("document_id") if isinstance(info, dict) else None
    require_document_id(actual, expected=target.get("document_id"))
    if not id_only and any(type(info.get(k)) is not int or info[k] <= 0 for k in ("width", "height")):
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge returned invalid document dimensions")
    return info


def resolve_ref_rect(bridge, target: dict, params: dict):
    if params["coord_space"] == "doc":
        return None, target
    from .imaging import coords

    if params.get("coord_region") is not None:
        return coords.resolve_ref_rect(params["coord_region"]), target
    info = document_summary(bridge, target)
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


def read_pixels(bridge, doc_id, source, region, src_path, deadline_mono, *, native=False):
    from .imaging import pixels

    protocol.remaining(deadline_mono)
    meta = bridge.call("node.read_pixels", {
        "document_id": doc_id, "out_path": str(src_path), "region": region, **source,
    })
    protocol.remaining(deadline_mono)
    try:
        read = pixels.native_array if native else pixels.decode
        return read(src_path, meta), meta
    except (ValueError, MemoryError) as exc:
        raise protocol.OpError(protocol.OPERATION_FAILED, f"Could not decode layer pixels: {exc}") from None


def create_paint_layer(bridge, doc_id, name, rgba, origin, fmt, placement, dst_path, deadline_mono, *,
                       mask_source=False, source_guard=None, local_recolor=False, hide_mask=None, with_export_check=False):
    from hashlib import sha256

    from .imaging import pixels

    if (local_recolor and (source_guard is None or mask_source)) or (hide_mask is not None and not local_recolor):
        raise protocol.OpError(protocol.INVALID_PARAMS, "Inconsistent recolor patch options")
    bounds = {"x": origin[0], "y": origin[1], "width": int(rgba.shape[1]), "height": int(rgba.shape[0])}
    if hide_mask is not None and len(hide_mask) != bounds["width"] * bounds["height"]:
        raise protocol.OpError(protocol.INVALID_PARAMS, "Wrong source mask size")
    out_meta = {**fmt, **bounds}
    protocol.remaining(deadline_mono)
    try:
        data = pixels.native_buffer(rgba, out_meta) if local_recolor else pixels.encode(rgba, out_meta)
        if local_recolor:
            # Bind the computed buffer, never a re-read of the exchange file.
            out_meta["sha256"] = sha256(data).hexdigest()
        if dst_path.write_bytes(data) != len(data):
            raise OSError("Incomplete paint layer")
        del data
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
    if with_export_check:
        payload["with_export_check"] = True
    if hide_mask is not None:
        import tempfile

        # pixel_exchange owns this directory and removes all three files together.
        try:
            with tempfile.NamedTemporaryFile(dir=dst_path.parent, prefix="hide-", suffix=".bin", delete=False) as f:
                if f.write(hide_mask) != len(hide_mask):
                    raise OSError("Incomplete mask")
                payload["hide_mask"] = {**bounds, "path": f.name, "sha256": sha256(hide_mask).hexdigest()}
        except OSError:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Cannot prepare the source mask") from None
        protocol.remaining(deadline_mono)
    return bridge.call("node.create_patch" if source_guard is not None else "node.create", payload), bounds
