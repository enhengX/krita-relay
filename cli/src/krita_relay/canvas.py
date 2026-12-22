"""Read native pixels from the visible canvas or one named layer."""
import cv2

from .contract.wire import protocol
from .domain_helpers import read_pixels, resolve_ref_rect
from .imaging import colors, coords, pixels
from .paths import pixel_exchange


def execute(command, params, *, bridge, target, layer, deadline_mono):
    ref_rect, target = resolve_ref_rect(bridge, target, params)
    region = _read_region(command, params, ref_rect)
    source = {"merged": True} if layer is None else {"layer": layer}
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
    return {"document_id": meta["document_id"], "layer": meta["uuid"] if layer is not None else None,
            "region": {key: meta[key] for key in ("x", "y", "width", "height")},
            "color_depth": depth, "color_profile": meta["color_profile"], **measurements}


def _read_region(command, params, ref_rect):
    if command == "+sample-color":
        x, y = coords.resolve_point(params["x"], params["y"], coord_space=params["coord_space"], ref_rect=ref_rect)
        return {"x": x, "y": y, "width": 1, "height": 1}
    if params["region"] is None:
        return None
    x, y, w, h = coords.resolve_rect(**params["region"], coord_space=params["coord_space"], ref_rect=ref_rect)
    return {"x": x, "y": y, "width": w, "height": h}
