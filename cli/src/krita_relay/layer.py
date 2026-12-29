"""Translate layer commands to Bridge operations with fixed targets."""
from __future__ import annotations

import math
from pathlib import Path

from krita_relay.contract.wire import protocol
from .domain_helpers import check_rgba_format, resolve_placement, resolve_ref_rect_from_info
from .imaging import coords
from .paths import pixel_exchange


def execute(command, params, *, bridge, target, layer, deadline_mono):
    if command in ("+remove-background", "+line-art"):
        from .effects import apply_effect
        return apply_effect(command, params, bridge, target, layer, deadline_mono)
    protocol.remaining(deadline_mono)
    info = bridge.call("doc.info", target)
    if command == "+import":
        return _import_layer(info, params, bridge, deadline_mono)

    placement = resolve_placement(info, params)
    protocol.remaining(deadline_mono)
    result = bridge.call("fill.create", {
        "document_id": info["document_id"],
        "color": params["color"],
        "name": params["name"],
        "use_selection": params["use_selection"],
        **placement,
    })
    return {**result, "summary": "Added a solid-color fill layer"}


def _prepare_import_pixels(path, scale, depth, convert):
    import cv2
    import numpy as np
    from .imaging import pixels

    # IMREAD_UNCHANGED preserves alpha but suppresses EXIF orientation. JPEG has no alpha.
    try:
        # Let Python open Unicode filenames, including paths outside the Windows code page.
        data = Path(path).read_bytes()
        jpeg = data.startswith(b"\xff\xd8\xff")
        flags = cv2.IMREAD_ANYCOLOR | cv2.IMREAD_ANYDEPTH if jpeg else cv2.IMREAD_UNCHANGED
        image = cv2.imdecode(np.frombuffer(data, np.uint8), flags) if data else None
        del data
    except (OSError, cv2.error):
        image = None
    if image is None:
        raise protocol.OpError(protocol.INVALID_PARAMS, f"Could not read image file: {path}")
    rgba = pixels.from_cv_image(image)

    height, width = rgba.shape[:2]
    scaled_w, scaled_h = width * scale, height * scale
    if not math.isfinite(scaled_w) or not math.isfinite(scaled_h):
        raise protocol.OpError(protocol.INVALID_PARAMS, "Scaled image exceeds pixel buffer limits")
    new_w, new_h = max(1, round(scaled_w)), max(1, round(scaled_h))
    wire_depth = depth
    if convert:
        source_depth = next((name for name, dtype in pixels.DTYPES.items() if dtype == image.dtype), "F32")
        wire_depth = source_depth
        # Resampling can introduce alpha values below the original quantization step.
        if scale != 1.0 and (depth not in pixels.INTEGER_MAX or depth == "U16" and source_depth == "U8"):
            wire_depth = depth
    bpp = 4 * max(pixels.DTYPES[depth].itemsize, pixels.DTYPES[wire_depth].itemsize)
    if new_w * new_h > pixels.MAX_TARGET_PIXELS or new_w * new_h * bpp > pixels.MAX_PIXEL_BYTES:
        raise protocol.OpError(protocol.INVALID_PARAMS, f"Imported image {new_w}x{new_h} exceeds pixel buffer limits")
    if scale != 1.0:
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
        rgba[..., :3] *= rgba[..., 3:4]
        rgba = cv2.resize(rgba, (new_w, new_h), interpolation=interp)
        # Cubic interpolation may overshoot 1.0. Unpremultiply before clipping.
        alpha = rgba[..., 3:4]
        rgb = rgba[..., :3]
        np.divide(rgb, alpha, out=rgb, where=alpha > 0)
        rgb[alpha[..., 0] <= 0] = 0
        np.clip(rgba, 0.0, 1.0, out=rgba)
    return rgba, wire_depth


def _import_layer(info, params, bridge, deadline_mono):
    import cv2
    from .imaging import pixels

    depth = check_rgba_format(info, op_name="import")["color_depth"]
    ref_rect = resolve_ref_rect_from_info(info, params)
    convert = info["color_profile"] != pixels.SRGB_PROFILE
    try:
        doc_x, doc_y = coords.resolve_point(
            params["x"], params["y"], coord_space=params["coord_space"], ref_rect=ref_rect)
        rgba, wire_depth = _prepare_import_pixels(params["path"], params["scale"], depth, convert)
    except ValueError as exc:
        raise protocol.OpError(protocol.INVALID_PARAMS, str(exc)) from None
    except MemoryError:
        raise protocol.OpError(protocol.OPERATION_FAILED, "Not enough memory to import the image") from None
    except cv2.error:
        raise protocol.OpError(protocol.OPERATION_FAILED, "OpenCV could not process the imported image") from None

    channel_order = "BGRA" if wire_depth in pixels.INTEGER_MAX else "RGBA"
    meta = {
        "x": doc_x, "y": doc_y, "width": int(rgba.shape[1]), "height": int(rgba.shape[0]),
        "color_model": "RGBA", "color_depth": wire_depth, "color_profile": pixels.SRGB_PROFILE,
        "channel_order": channel_order, "bytes_per_pixel": 4 * pixels.DTYPES[wire_depth].itemsize,
    }
    placement = resolve_placement(info, params)
    name = params["name"] or Path(params["path"]).stem or "Imported"
    with pixel_exchange() as (_, dst):
        protocol.remaining(deadline_mono)
        try:
            dst.write_bytes(pixels.encode(rgba, meta))
        except (ValueError, MemoryError) as exc:
            raise protocol.OpError(protocol.OPERATION_FAILED, f"Could not encode imported pixels: {exc}") from None
        protocol.remaining(deadline_mono)
        result = bridge.call("node.create", {
            "document_id": info["document_id"],
            "type": "paintlayer",
            "name": name,
            "pixels": {**meta, "path": str(dst)},
            **({"convert_from_srgb": True} if convert else {}),
            **placement,
        })
    return {**result, "summary": "Imported image as a new paint layer"}
