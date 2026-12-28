"""Read native pixels from the visible canvas or one named layer."""
import struct

from .contract.wire import protocol
from .domain_helpers import read_pixels, resolve_ref_rect
from .imaging import coords
from .paths import pixel_exchange


def execute(command, params, *, bridge, target, layer, deadline_mono):
    ref_rect, target = resolve_ref_rect(bridge, target, params)
    region = _read_region(command, params, ref_rect)
    source = {"merged": True} if layer is None else {"layer": layer}
    features = bridge.handshake().get("features") if command == "+sample-color" else None
    if isinstance(features, list) and "inline_sample_v1" in features:
        protocol.remaining(deadline_mono)
        meta = bridge.call("node.read_pixels", {**target, **source, "region": region, "inline_sample": True})
        protocol.remaining(deadline_mono)
        measurements = _sample(meta, region)
        expected = target["document_id"]
        if (not protocol.DOCUMENT_ID.fullmatch(meta["document_id"]) or not meta["uuid"]
                or (protocol.DOCUMENT_ID.fullmatch(expected or "") and meta["document_id"] != expected)
                or (layer is not None and meta["uuid"] != layer.strip("{}") and meta.get("name") != layer)
                or (layer is None and meta.get("name") != "merged")):
            raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Sample does not match the requested document or layer")
    else:
        meta, measurements = _inspect(command, params, bridge, target, source, region, deadline_mono)
    return {"document_id": meta["document_id"], "layer": meta["uuid"] if layer is not None else None,
            "region": {key: meta[key] for key in ("x", "y", "width", "height")},
            "color_depth": meta["color_depth"], "color_profile": meta["color_profile"], **measurements}


def _sample(meta, region):
    """Decode one bounded native BGRA value without loading the array libraries."""
    depth, value = meta.get("color_depth"), meta.get("sample_hex")
    length = 4 if depth == "U8" else 8
    if (depth not in ("U8", "U16") or meta.get("color_model") != "RGBA" or meta.get("channel_order") != "BGRA"
            or type(meta.get("bytes_per_pixel")) is not int or meta["bytes_per_pixel"] != length
            or not isinstance(value, str) or len(value) != length * 2
            or any(type(meta.get(k)) is not int or meta[k] != v for k, v in region.items())
            or any(not isinstance(meta.get(k), str) for k in ("uuid", "document_id", "color_profile"))):
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge returned an invalid single-pixel sample")
    try:
        b, g, r, a = struct.unpack("<4B" if length == 4 else "<4H", bytes.fromhex(value))
    except (ValueError, struct.error):
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge returned invalid sample bytes") from None
    # U16 maps to RGB8 with a step of 257. No integer code lies exactly at a tie.
    rgb = bytes((r, g, b)) if length == 4 else bytes((v + 128) // 257 for v in (r, g, b))
    return {"color": "#" + rgb.hex().upper(), "rgba": [r, g, b, a]}


def _inspect(command, params, bridge, target, source, region, deadline_mono):
    import cv2
    from .imaging import colors, pixels

    with pixel_exchange() as (src, _):
        rgba, meta = read_pixels(bridge, target["document_id"], source, region, src, deadline_mono)
    depth = meta["color_depth"]
    if depth not in pixels.INTEGER_MAX:
        raise protocol.OpError(protocol.UNSUPPORTED_OPERATION, "Color inspection requires U8 or U16 RGBA pixels")

    origin = meta["x"], meta["y"]
    try:
        if command == "+sample-color":
            measurements = colors.sample_color(rgba, depth)
        elif command == "+find-color":
            measurements = colors.find_color(rgba, origin, color=params["color"],
                                             tolerance=params["tolerance"], limit=params["limit"])
        else:
            measurements = colors.analyze(rgba, params["limit"])
    except (MemoryError, cv2.error) as exc:
        raise protocol.OpError(protocol.OPERATION_FAILED, f"Could not inspect pixels: {exc}") from None
    return meta, measurements


def _read_region(command, params, ref_rect):
    if command == "+sample-color":
        x, y = coords.resolve_point(params["x"], params["y"], coord_space=params["coord_space"], ref_rect=ref_rect)
        return {"x": x, "y": y, "width": 1, "height": 1}
    if params["region"] is None:
        return None
    x, y, w, h = coords.resolve_rect(**params["region"], coord_space=params["coord_space"], ref_rect=ref_rect)
    return {"x": x, "y": y, "width": w, "height": h}
