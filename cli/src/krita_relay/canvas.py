"""Read native pixels from the visible canvas or one named layer."""
import struct
import uuid

from .contract.wire import protocol
from .domain_helpers import document_summary, read_pixels, require_document_id, resolve_ref_rect
from .imaging import coords
from .paths import cache_dir, gc_views, pixel_exchange, prepare_paths, private_file


def execute(command, params, *, bridge, target, layer, deadline_mono, config=None):
    if command == "+snapshot":
        return _snapshot(params, bridge=bridge, target=target, layer=layer, deadline_mono=deadline_mono)
    if command == "+diff":
        return _diff(params, bridge=bridge, target=target, layer=layer, deadline_mono=deadline_mono, config=config)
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


def _canvas_size_for(bridge, meta, *, full_composite_read: bool) -> dict:
    cw, ch = meta.get("canvas_width"), meta.get("canvas_height")
    if type(cw) is int and type(ch) is int and cw > 0 and ch > 0:
        return {"width": cw, "height": ch}
    if full_composite_read:
        mw, mh = meta.get("width"), meta.get("height")
        if type(mw) is int and type(mh) is int and mw > 0 and mh > 0:
            return {"width": mw, "height": mh}
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge returned invalid canvas dimensions")
    info = document_summary(bridge, {"document_id": meta["document_id"]})
    return {"width": info["width"], "height": info["height"]}


def _snapshot(params, *, bridge, target, layer, deadline_mono):
    from .imaging import diff

    ref_rect, target = resolve_ref_rect(bridge, target, params)
    region = _read_region("+snapshot", params, ref_rect)
    source = {"merged": True} if layer is None else {"layer": layer}
    scope = "composite" if layer is None else "layer"
    with pixel_exchange() as (src, _):
        protocol.remaining(deadline_mono)
        meta = bridge.call("node.read_pixels", {
            "document_id": target["document_id"], "out_path": str(src), "region": region, **source,
        })
        protocol.remaining(deadline_mono)
        require_document_id(meta.get("document_id"), expected=target.get("document_id"))
        canvas_size = _canvas_size_for(bridge, meta, full_composite_read=(scope == "composite" and region is None))
        return diff.save_snapshot(src, meta, scope=scope, canvas_size=canvas_size)


def _diff(params, *, bridge, target, layer, deadline_mono, config=None):
    from .imaging import diff

    snap_meta, snap_bin = diff.load_snapshot(params["before"])
    scope = snap_meta["scope"]
    if scope == "composite" and layer is not None:
        raise protocol.OpError(protocol.INVALID_PARAMS,
                               "Snapshot captured the visible composite; omit --layer to compare it")
    if scope == "layer" and layer is None:
        raise protocol.OpError(protocol.INVALID_PARAMS,
                               "Snapshot captured a single layer; pass --layer to compare it")
    requested_doc = target.get("document_id")
    if protocol.DOCUMENT_ID.fullmatch(requested_doc or "") and requested_doc != snap_meta["document_id"]:
        raise protocol.OpError(protocol.OPERATION_FAILED, "Snapshot belongs to a different document")

    resolved_allow_rect = None
    if params["allow_rect"] is not None:
        ref_rect = (
            None if params["coord_space"] == "doc"
            else coords.resolve_ref_rect(
                params.get("coord_region"),
                doc_size=(snap_meta["canvas_size"]["width"], snap_meta["canvas_size"]["height"]),
            )
        )
        try:
            ax, ay, aw, ah = coords.resolve_rect(
                **params["allow_rect"], coord_space=params["coord_space"], ref_rect=ref_rect,
            )
        except ValueError as exc:
            raise protocol.OpError(protocol.INVALID_PARAMS, str(exc)) from None
        resolved_allow_rect = {"x": ax, "y": ay, "width": aw, "height": ah}

    source = {"merged": True} if scope == "composite" else {"layer": layer, "exact_region": True}
    with pixel_exchange() as (after_path, _):
        protocol.remaining(deadline_mono)
        meta = bridge.call("node.read_pixels", {
            "document_id": target["document_id"], "out_path": str(after_path), "region": snap_meta["region"], **source,
        })
        protocol.remaining(deadline_mono)
        if meta.get("document_id") != snap_meta["document_id"]:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Document changed since snapshot")
        if scope == "layer" and meta.get("uuid") != snap_meta["layer_uuid"]:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Target layer changed since snapshot")
        live_canvas = _canvas_size_for(bridge, meta, full_composite_read=False)
        if live_canvas != snap_meta["canvas_size"]:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Canvas size changed since snapshot")
        live_region = {k: meta.get(k) for k in ("x", "y", "width", "height")}
        if live_region != snap_meta["region"]:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Checked region changed since snapshot")
        live_format = (
            meta.get("color_model"), meta.get("color_depth"), meta.get("color_profile"),
            meta.get("channel_order"), meta.get("bytes_per_pixel"),
        )
        snap_format = (
            snap_meta["color_model"], snap_meta["color_depth"], snap_meta["color_profile"],
            snap_meta["channel_order"], snap_meta["bytes_per_pixel"],
        )
        if live_format != snap_format:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Color format or profile changed since snapshot")
        if meta.get("frame") != snap_meta["frame"]:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Animation frame changed since snapshot")

        view_config = config if config is not None else {"canvas": {"view_max_size": 1024, "view_ttl_seconds": 3600, "view_max_files": 100}}
        preview_max = view_config["canvas"]["view_max_size"] if params["diff_preview"] else None
        try:
            metrics, preview_bgr = diff.diff_files(
                snap_bin, after_path, snap_meta,
                allow_rect=resolved_allow_rect,
                preserve_alpha=params["preserve_alpha"],
                threshold=params["threshold"],
                preview_max_size=preview_max,
            )
        except MemoryError:
            raise protocol.OpError(protocol.OPERATION_FAILED, "Out of memory while comparing pixels") from None

    result = {
        "document_id": snap_meta["document_id"],
        "before": snap_meta["snapshot_id"],
        "scope": scope,
        "layer": snap_meta["layer_uuid"],
        "checked_region": snap_meta["region"],
        "canvas_size": snap_meta["canvas_size"],
        "full_canvas": snap_meta["full_canvas"],
        "allow_rect": resolved_allow_rect,
        "preserve_alpha": params["preserve_alpha"],
        "threshold": params["threshold"],
        "color_depth": snap_meta["color_depth"],
        "color_profile": snap_meta["color_profile"],
        "frame": snap_meta["frame"],
        **metrics,
    }
    if preview_bgr is not None:
        import cv2

        prepare_paths()
        gc_views(view_config, reserve=1)
        name = uuid.uuid4().hex
        views_dir = cache_dir() / "views"
        pending = views_dir / f".pending-diff-{name}.png"
        complete = views_dir / f"diff-{name}.png"
        try:
            ok, encoded = cv2.imencode(".png", preview_bgr)
            if not ok:
                raise protocol.OpError(protocol.OPERATION_FAILED, "Could not encode diff preview PNG")
            pending.write_bytes(encoded.tobytes())
            private_file(pending)
            pending.replace(complete)
        except (MemoryError, cv2.error):
            raise protocol.OpError(protocol.OPERATION_FAILED, "Could not encode diff preview PNG") from None
        finally:
            pending.unlink(missing_ok=True)
        result["diff_image_path"] = str(complete)
    return result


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
