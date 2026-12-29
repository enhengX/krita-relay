"""Bounded private canvas snapshots and striped native-pixel diffing."""
from __future__ import annotations

from contextlib import suppress
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid

import numpy as np

from krita_relay import paths
from krita_relay.contract.wire import protocol
from . import pixels

SNAPSHOT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_STRIP_PIXELS = 256 * 1024
_HASH_CHUNK = 1024 * 1024
_MAX_SNAPSHOT_JSON_BYTES = 65536
_REQUIRED_KEYS = (
    "snapshot_id", "created_at", "expires_at", "document_id", "scope",
    "layer_uuid", "layer_name", "region", "canvas_size", "full_canvas",
    "color_model", "color_depth", "color_profile", "channel_order",
    "bytes_per_pixel", "byte_size", "sha256", "frame",
)


def _open_regular_readonly(path: Path, *, expected_size: int | None = None):
    expected_stat = None
    if sys.platform == "win32":
        from krita_relay.windows import check_private_path

        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file")
        check_private_path(path)
        expected_stat = info
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("not a regular file")
        if expected_stat is not None and not os.path.samestat(expected_stat, opened):
            raise ValueError("file changed")
        if expected_size is not None and opened.st_size != expected_size:
            raise ValueError("size mismatch")
        if sys.platform != "win32":
            if opened.st_uid != os.getuid() or (stat.S_IMODE(opened.st_mode) & 0o077) != 0:
                raise ValueError("snapshot file permissions are not private")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _open_private_exclusive(path: Path):
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
             | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    fd = os.open(path, flags, 0o600)
    try:
        if sys.platform != "win32":
            os.fchmod(fd, 0o600)
        return os.fdopen(fd, "wb")
    except BaseException:
        os.close(fd)
        raise


def _hash_file(path: Path, expected_size: int) -> str:
    try:
        with _open_regular_readonly(path, expected_size=expected_size) as stream:
            hasher = hashlib.sha256()
            total = 0
            while total <= expected_size:
                chunk = stream.read(min(_HASH_CHUNK, expected_size + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                hasher.update(chunk)
        if total != expected_size:
            raise ValueError("snapshot source size changed while hashing")
        return hasher.hexdigest()
    except (OSError, ValueError):
        raise protocol.OpError(protocol.OPERATION_FAILED, "Could not read snapshot pixels") from None


def _check_private_regular(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("not a regular file")
    if sys.platform == "win32":
        from krita_relay.windows import check_private_path

        check_private_path(path)
    else:
        if info.st_uid != os.getuid() or (stat.S_IMODE(info.st_mode) & 0o077) != 0:
            raise ValueError("snapshot file permissions are not private")
    return info


def _valid_rect(value) -> bool:
    return (isinstance(value, dict)
            and all(type(value.get(k)) is int for k in ("x", "y", "width", "height"))
            and value["width"] > 0 and value["height"] > 0)


def _valid_size(value) -> bool:
    return (isinstance(value, dict)
            and all(type(value.get(k)) is int and value[k] > 0 for k in ("width", "height")))


def _stage_binary(src_path: Path, pending_bin: Path, expected_size: int) -> None:
    try:
        os.replace(src_path, pending_bin)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    with (_open_regular_readonly(src_path, expected_size=expected_size) as src,
          _open_private_exclusive(pending_bin) as dst):
        while True:
            chunk = src.read(_HASH_CHUNK)
            if not chunk:
                break
            dst.write(chunk)
    src_path.unlink(missing_ok=True)


def save_snapshot(src_path: Path, meta: dict, *, scope: str, canvas_size: dict, now: float | None = None) -> dict:
    if scope not in ("composite", "layer"):
        raise protocol.OpError(protocol.INVALID_PARAMS, f"Unsupported snapshot scope: {scope}")
    if not isinstance(meta, dict):
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge returned invalid pixel metadata")
    doc_id = meta.get("document_id")
    if not isinstance(doc_id, str) or protocol.DOCUMENT_ID.fullmatch(doc_id) is None:
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge returned an invalid document ID")
    x, y = meta.get("x"), meta.get("y")
    if type(x) is not int or type(y) is not int:
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge returned invalid region coordinates")
    layer_name, color_profile = meta.get("name"), meta.get("color_profile")
    if not isinstance(layer_name, str) or not isinstance(color_profile, str):
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge returned invalid layer or profile metadata")
    layer_uuid = meta.get("uuid")
    if scope == "layer" and (not isinstance(layer_uuid, str) or not layer_uuid):
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge returned an invalid layer UUID")
    if (meta.get("color_model") != "RGBA" or meta.get("color_depth") not in ("U8", "U16")
            or meta.get("channel_order") != "BGRA"):
        raise protocol.OpError(protocol.UNSUPPORTED_OPERATION, "Snapshots require U8 or U16 RGBA BGRA pixels")
    depth = meta["color_depth"]
    bpp = 4 if depth == "U8" else 8
    if type(meta.get("bytes_per_pixel")) is not int or meta["bytes_per_pixel"] != bpp:
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge returned inconsistent bytes_per_pixel")
    width, height = meta.get("width"), meta.get("height")
    try:
        expected = pixels.pixel_size(width, height, bpp)
    except ValueError as exc:
        raise protocol.OpError(protocol.INVALID_PARAMS, str(exc)) from None
    if expected > paths.SNAPSHOT_MAX_BYTES:
        raise protocol.OpError(protocol.INVALID_PARAMS, "Snapshot exceeds the 256 MiB snapshot cache limit")
    if not _valid_size(canvas_size):
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Invalid canvas dimensions for snapshot")
    frame = meta.get("frame")
    if frame is not None and type(frame) is not int:
        raise protocol.OpError(protocol.PROTOCOL_MISMATCH, "Bridge returned invalid frame index")

    digest = _hash_file(src_path, expected)
    ts = time.time() if now is None else now
    paths.prepare_paths()
    paths.gc_snapshots(now=ts, reserve_count=1, reserve_bytes=expected)

    snapshot_id = uuid.uuid4().hex
    snap_dir = paths.cache_dir() / "snapshots"
    pending_bin = snap_dir / f".pending-snap-{snapshot_id}.bin"
    dst_bin = snap_dir / f"snap-{snapshot_id}.bin"
    pending_json = snap_dir / f".pending-snap-{snapshot_id}.json"
    dst_json = snap_dir / f"snap-{snapshot_id}.json"

    region = {"x": x, "y": y, "width": width, "height": height}
    full_canvas = (scope == "composite" and region == {
        "x": 0, "y": 0, "width": canvas_size["width"], "height": canvas_size["height"],
    })
    record = {
        "snapshot_id": snapshot_id,
        "created_at": ts,
        "expires_at": ts + paths.SNAPSHOT_TTL_SECONDS,
        "document_id": doc_id,
        "scope": scope,
        "layer_uuid": None if scope == "composite" else layer_uuid,
        "layer_name": layer_name,
        "region": region,
        "canvas_size": {"width": canvas_size["width"], "height": canvas_size["height"]},
        "full_canvas": full_canvas,
        "color_model": meta["color_model"],
        "color_depth": depth,
        "color_profile": color_profile,
        "channel_order": meta["channel_order"],
        "bytes_per_pixel": bpp,
        "byte_size": expected,
        "sha256": digest,
        "frame": frame,
    }
    try:
        _stage_binary(src_path, pending_bin, expected)
        paths.private_file(pending_bin)
        with _open_private_exclusive(pending_json) as dst:
            dst.write(json.dumps(record, separators=(",", ":"), allow_nan=False).encode("utf-8"))
        paths.private_file(pending_json)
        os.replace(pending_bin, dst_bin)
        os.replace(pending_json, dst_json)
    except BaseException as exc:
        for path in (pending_bin, pending_json, dst_json, dst_bin):
            with suppress(OSError):
                path.unlink(missing_ok=True)
        if isinstance(exc, (OSError, ValueError)):
            raise protocol.OpError(protocol.OPERATION_FAILED, "Could not store snapshot") from None
        raise

    return {
        "snapshot_id": snapshot_id,
        "document_id": record["document_id"],
        "scope": scope,
        "layer": record["layer_uuid"],
        "region": region,
        "canvas_size": record["canvas_size"],
        "full_canvas": full_canvas,
        "color_depth": depth,
        "color_profile": record["color_profile"],
        "frame": frame,
        "byte_size": expected,
        "expires_in_seconds": paths.SNAPSHOT_TTL_SECONDS,
    }


def load_snapshot(snapshot_id: str, *, now: float | None = None) -> tuple[dict, Path]:
    if not isinstance(snapshot_id, str) or SNAPSHOT_ID_RE.fullmatch(snapshot_id) is None:
        raise protocol.OpError(protocol.INVALID_PARAMS, "before must be a 32-character lowercase hex snapshot ID")
    ts = time.time() if now is None else now
    paths.gc_snapshots(now=ts)
    snap_dir = paths.cache_dir() / "snapshots"
    json_path = snap_dir / f"snap-{snapshot_id}.json"
    bin_path = snap_dir / f"snap-{snapshot_id}.bin"
    try:
        with _open_regular_readonly(json_path) as stream:
            raw_json = stream.read(_MAX_SNAPSHOT_JSON_BYTES + 1)
        if len(raw_json) > _MAX_SNAPSHOT_JSON_BYTES:
            raise ValueError("snapshot metadata too large")
        bin_info = _check_private_regular(bin_path)
        record = json.loads(raw_json.decode("utf-8"))
        if not isinstance(record, dict) or any(k not in record for k in _REQUIRED_KEYS):
            raise ValueError("missing metadata keys")
        if record["snapshot_id"] != snapshot_id:
            raise ValueError("mismatched snapshot_id")
        doc_id = record["document_id"]
        if not isinstance(doc_id, str) or protocol.DOCUMENT_ID.fullmatch(doc_id) is None:
            raise ValueError("invalid document_id")
        if not isinstance(record["color_profile"], str) or not isinstance(record["layer_name"], str):
            raise ValueError("invalid profile or layer name")
        created_at, expires_at = record["created_at"], record["expires_at"]
        if (isinstance(created_at, bool) or not isinstance(created_at, (int, float)) or not math.isfinite(created_at)
                or isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)) or not math.isfinite(expires_at)
                or ts >= expires_at or ts - created_at > paths.SNAPSHOT_TTL_SECONDS):
            raise ValueError("expired")
        scope = record["scope"]
        if scope not in ("composite", "layer"):
            raise ValueError("invalid scope")
        if scope == "composite" and record["layer_uuid"] is not None:
            raise ValueError("invalid composite layer_uuid")
        if scope == "layer" and (not isinstance(record["layer_uuid"], str) or not record["layer_uuid"]):
            raise ValueError("invalid layer_uuid")
        region, canvas_size = record["region"], record["canvas_size"]
        if not _valid_rect(region) or not _valid_size(canvas_size):
            raise ValueError("invalid geometry")
        expected_full = (scope == "composite" and region == {
            "x": 0, "y": 0, "width": canvas_size["width"], "height": canvas_size["height"],
        })
        if type(record["full_canvas"]) is not bool or record["full_canvas"] != expected_full:
            raise ValueError("invalid full_canvas")
        depth = record["color_depth"]
        bpp = 4 if depth == "U8" else 8
        if (record["color_model"] != "RGBA" or depth not in ("U8", "U16")
                or record["channel_order"] != "BGRA"
                or type(record["bytes_per_pixel"]) is not int or record["bytes_per_pixel"] != bpp):
            raise ValueError("invalid format")
        expected = pixels.pixel_size(region["width"], region["height"], bpp)
        if (expected > paths.SNAPSHOT_MAX_BYTES or type(record["byte_size"]) is not int
                or record["byte_size"] != expected or bin_info.st_size != expected):
            raise ValueError("size mismatch")
        if not isinstance(record["sha256"], str) or len(record["sha256"]) != 64:
            raise ValueError("invalid sha256")
        frame = record["frame"]
        if frame is not None and type(frame) is not int:
            raise ValueError("invalid frame")
    except (OSError, ValueError, KeyError, TypeError):
        raise protocol.OpError(
            protocol.OPERATION_FAILED,
            "Snapshot is missing, expired, or unreadable; capture a new snapshot",
        ) from None
    return record, bin_path


def _channel_diff(a: np.ndarray, b: np.ndarray, native_threshold: int) -> np.ndarray:
    if native_threshold == 0:
        return a != b
    return np.abs(a.astype(np.int32) - b.astype(np.int32)) > native_threshold


def diff_files(
    before_path: Path,
    after_path: Path,
    snap_meta: dict,
    *,
    allow_rect: dict | None = None,
    preserve_alpha: bool = False,
    threshold: int = 0,
    preview_max_size: int | None = None,
) -> tuple[dict, np.ndarray | None]:
    region = snap_meta["region"]
    ox, oy, width, height = region["x"], region["y"], region["width"], region["height"]
    depth = snap_meta["color_depth"]
    bpp = snap_meta["bytes_per_pixel"]
    dtype = pixels.DTYPES[depth]
    native_threshold = threshold * (257 if depth == "U16" else 1)
    strip_rows = max(1, _STRIP_PIXELS // width)
    row_bytes = width * bpp

    preview_base = None
    preview_prio = None
    src_y_map = src_x_map = tx_map = ty_full = None
    pw = ph = 0
    if preview_max_size is not None:
        scale = min(1.0, preview_max_size / max(width, height))
        pw = max(1, int(round(width * scale)))
        ph = max(1, int(round(height * scale)))
        preview_base = np.zeros((ph, pw), dtype=np.uint8)
        preview_prio = np.zeros((ph, pw), dtype=np.uint8)
        src_y_map = np.minimum(height - 1, (np.arange(ph, dtype=np.int64) * height) // ph)
        src_x_map = np.minimum(width - 1, (np.arange(pw, dtype=np.int64) * width) // pw)
        tx_map = (np.arange(width, dtype=np.int64) * pw) // width
        ty_full = (np.arange(height, dtype=np.int64) * ph) // height

    changed_pixels = 0
    alpha_changed_pixels = 0
    outside_in_checked = 0
    min_x, min_y = width, height
    max_x = max_y = -1
    hasher = hashlib.sha256()

    try:
        expected_bytes = snap_meta["byte_size"]
        with (_open_regular_readonly(before_path, expected_size=expected_bytes) as fb,
              _open_regular_readonly(after_path, expected_size=expected_bytes) as fa):
            for row_start in range(0, height, strip_rows):
                rows = min(strip_rows, height - row_start)
                chunk_bytes = rows * row_bytes
                raw_b = fb.read(chunk_bytes)
                raw_a = fa.read(chunk_bytes)
                if len(raw_b) != chunk_bytes or len(raw_a) != chunk_bytes:
                    raise ValueError("truncated pixel buffer")
                hasher.update(raw_b)

                before = np.frombuffer(raw_b, dtype).reshape(rows, width, 4)
                after = np.frombuffer(raw_a, dtype).reshape(rows, width, 4)
                a0, a1 = before[..., 3], after[..., 3]
                both_clear = (a0 == 0) & (a1 == 0)
                alpha_changed = _channel_diff(a0, a1, 0 if preserve_alpha else native_threshold)
                rgb_changed = np.zeros((rows, width), dtype=bool)
                for ch in (0, 1, 2):
                    rgb_changed |= _channel_diff(before[..., ch], after[..., ch], native_threshold)
                rgb_changed &= ~both_clear
                changed = alpha_changed | rgb_changed

                strip_changed = int(changed.sum())
                changed_pixels += strip_changed
                alpha_changed_pixels += int(alpha_changed.sum())

                oy0 = oy1 = ox0 = ox1 = 0
                if allow_rect is not None:
                    left = max(ox, allow_rect["x"])
                    right = min(ox + width, allow_rect["x"] + allow_rect["width"])
                    top = max(oy + row_start, allow_rect["y"])
                    bottom = min(oy + row_start + rows, allow_rect["y"] + allow_rect["height"])
                    if left < right and top < bottom:
                        ox0, ox1 = left - ox, right - ox
                        oy0, oy1 = top - (oy + row_start), bottom - (oy + row_start)
                        inside = int(changed[oy0:oy1, ox0:ox1].sum())
                    else:
                        inside = 0
                    outside_in_checked += strip_changed - inside

                if strip_changed:
                    row_hits = np.flatnonzero(changed.any(axis=1))
                    min_y = min(min_y, row_start + int(row_hits[0]))
                    max_y = max(max_y, row_start + int(row_hits[-1]))
                    col_hits = np.flatnonzero(changed.any(axis=0))
                    min_x = min(min_x, int(col_hits[0]))
                    max_x = max(max_x, int(col_hits[-1]))

                if preview_base is not None:
                    target_rows = np.flatnonzero((src_y_map >= row_start) & (src_y_map < row_start + rows))
                    if target_rows.size:
                        sampled = after[src_y_map[target_rows] - row_start][:, src_x_map]
                        if depth == "U16":
                            b_ch = (sampled[..., 0] >> 8).astype(np.float32)
                            g_ch = (sampled[..., 1] >> 8).astype(np.float32)
                            r_ch = (sampled[..., 2] >> 8).astype(np.float32)
                        else:
                            b_ch = sampled[..., 0].astype(np.float32)
                            g_ch = sampled[..., 1].astype(np.float32)
                            r_ch = sampled[..., 2].astype(np.float32)
                        gray = (0.114 * b_ch + 0.587 * g_ch + 0.299 * r_ch) * 0.35
                        gray = np.clip(gray, 0, 255).astype(np.uint8)
                        gray[sampled[..., 3] == 0] = 24
                        preview_base[target_rows] = gray

                    if strip_changed:
                        prio = changed.astype(np.uint8)
                        if preserve_alpha:
                            prio[alpha_changed] = 2
                        if allow_rect is not None:
                            outside_mask = changed.copy()
                            if oy0 < oy1 and ox0 < ox1:
                                outside_mask[oy0:oy1, ox0:ox1] = False
                            prio[outside_mask] = 3
                        if pw == width and ph == height:
                            preview_prio[row_start:row_start + rows] = prio
                        else:
                            py_idx, px_idx = np.nonzero(prio)
                            ty_strip = ty_full[row_start:row_start + rows]
                            np.maximum.at(preview_prio, (ty_strip[py_idx], tx_map[px_idx]), prio[py_idx, px_idx])

            if fb.read(1) or fa.read(1):
                raise ValueError("trailing bytes in pixel buffer")
            if hasher.hexdigest() != snap_meta["sha256"]:
                raise ValueError("snapshot checksum mismatch")
    except (OSError, ValueError):
        raise protocol.OpError(
            protocol.OPERATION_FAILED,
            "Snapshot data is corrupted or truncated; capture a new snapshot",
        ) from None

    changed_bbox = (
        None if changed_pixels == 0
        else {"x": ox + min_x, "y": oy + min_y, "width": max_x - min_x + 1, "height": max_y - min_y + 1}
    )
    full_canvas = bool(snap_meta["full_canvas"])
    violations = []
    if allow_rect is not None and outside_in_checked > 0:
        violations.append("outside_changed")
    if preserve_alpha and alpha_changed_pixels > 0:
        violations.append("alpha_changed")
    outside_pixels = (
        None if allow_rect is None
        else (outside_in_checked if (full_canvas or outside_in_checked > 0) else None)
    )
    constrained = (allow_rect is not None) or preserve_alpha
    if violations:
        verdict = "fail"
    elif not full_canvas and constrained:
        verdict = "partial"
    elif changed_pixels == 0:
        verdict = "unchanged"
    else:
        verdict = "pass"

    metrics: dict = {
        "changed_pixels": changed_pixels,
        "changed_bbox": changed_bbox,
        "outside_pixels": outside_pixels,
        "alpha_changed_pixels": alpha_changed_pixels,
        "verdict": verdict,
        "violations": violations,
    }
    if verdict == "fail":
        metrics["hint"] = "Inspect the canvas and history before exporting; no automatic undo was performed."
    elif verdict == "partial":
        metrics["hint"] = (
            "Snapshot covers only part of the canvas or a single layer; "
            "capture a full-canvas composite snapshot to verify no changes outside the region."
        )

    preview_bgr = None
    if preview_base is not None:
        preview_bgr = np.repeat(preview_base[..., None], 3, axis=2)
        preview_bgr[preview_prio == 1] = (255, 200, 40)
        preview_bgr[preview_prio == 2] = (255, 60, 220)
        preview_bgr[preview_prio == 3] = (40, 40, 255)
    return metrics, preview_bgr
