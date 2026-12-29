"""Whole-document geometry ops: crop, resize canvas, scale, rotate, and mirror."""
from __future__ import annotations

import math

from .. import protocol
from ..dispatch import OpError
from ..qt_compat import QByteArray
from .common import edit_without_selection, write_result
from .outcomes import WriteEffect, confirmed_command, read_history
from .selection import selection_default_pixel
from .source_guard import finish_geometry_checks, prepare_geometry_checks
from .undo import (active_target_view, check_deadline, document_in_front, flush_layer_updates,
                   native_history, sync_active_view)

LIMIT = 100_000  # upper bound on dimensions and offsets to reject bogus inputs
MAX_PIXELS = 64 * 1024 * 1024
MIRROR_ACTIONS = {"horizontal": "mirrorAllNodesX", "vertical": "mirrorAllNodesY"}


def _int(params, key, low, high=LIMIT) -> int:
    value = params.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise OpError(protocol.INVALID_PARAMS, f"{key} must be an integer from {low} to {high}")
    return value


def _rect(params) -> tuple[int, int, int, int]:
    return (_int(params, "x", -LIMIT), _int(params, "y", -LIMIT),
            _int(params, "width", 1), _int(params, "height", 1))


def _target_size(w, h):
    if w > LIMIT or h > LIMIT or w * h > MAX_PIXELS:
        raise OpError(protocol.INVALID_PARAMS,
                      f"target must fit {LIMIT} pixels per side and {MAX_PIXELS} pixels total")


def _mirrored_selection(doc, axis, selection, saved, default):
    from krita import Selection

    x, y, width, height = selection.x(), selection.y(), selection.width(), selection.height()
    if (width <= 0 or height <= 0) and default == 0:
        return saved
    result = Selection()
    if default == 255:
        result.invert()
    if width <= 0 or height <= 0:
        return result
    data = bytes(selection.pixelData(x, y, width, height))
    if len(data) != width * height:
        raise OpError(protocol.OPERATION_FAILED, "could not read the complete selection for mirroring")
    flipped = bytearray(len(data))
    if axis == "horizontal":
        x = doc.width() - (x + width)
        for start in range(0, len(data), width):
            flipped[start:start + width] = data[start:start + width][::-1]
    else:
        y = doc.height() - (y + height)
        for start in range(0, len(data), width):
            source = len(data) - start - width
            flipped[start:start + width] = data[source:source + width]
    result.setPixelData(QByteArray(flipped), x, y, width, height)
    return result


def _geometry_write(ctx, doc_id, doc, effect, expected_cmd, expected_size, apply_edit, deadline_mono,
                    checks=None, prepared=None):
    was_active = active_target_view(ctx.app(), doc) is not None
    before_history = read_history(ctx, doc)
    sync_active_view(ctx.app())
    check_deadline(deadline_mono, doc_id, 0)
    effect.begin("apply_geometry")
    apply_edit()
    if checks is not None:
        doc.refreshProjection()

    def verify():
        after = read_history(ctx, doc)
        if (confirmed_command(ctx, doc, before_history, after, expected_cmd)
                and (doc.width(), doc.height()) == expected_size):
            effect.steps = 1
            return after
        effect.history_unknown = True
        return None

    res = write_result(ctx, doc_id, doc, 1, verify=verify)
    # A missing history cursor is recoverable. Wrong dimensions must stop the
    # batch even when the caller did not request any recolor checks.
    if (res["width"], res["height"]) != expected_size:
        raise OpError(protocol.OPERATION_FAILED,
                      f"Expected {expected_size[0]}x{expected_size[1]} after {expected_cmd}, "
                      f"got {res['width']}x{res['height']}. Inspect the canvas before retrying.")
    effect.pending = False
    effect.applied = True
    if checks is not None and (effect.steps == 1 or (not was_active and active_target_view(ctx.app(), doc) is None)):
        updated = finish_geometry_checks(ctx, doc_id, doc, prepared, expected_size)
        if updated is not None:
            res["export_checks"] = updated
    return effect.success(res)


def ops(ctx) -> dict:
    def crop(params, *, deadline_mono=None):
        with WriteEffect(None) as effect:
            x, y, w, h = _rect(params)
            doc_id, doc = ctx.documents.resolve(params.get("document_id"))
            effect.document_id = doc_id
            if x < 0 or y < 0 or x + w > doc.width() or y + h > doc.height():
                raise OpError(protocol.INVALID_PARAMS,
                              f"crop rectangle {x},{y} {w}x{h} must lie inside the "
                              f"{doc.width()}x{doc.height()} canvas")
            checks = params.get("recolor_checks")
            prepared = prepare_geometry_checks(doc_id, doc, checks, "crop", (x, y, w, h)) if checks is not None else None
            if (x, y, w, h) == (0, 0, doc.width(), doc.height()):
                res = write_result(ctx, doc_id, doc, 0, edited=False)
                if checks is not None:
                    res["export_checks"] = checks
                return res
            return _geometry_write(ctx, doc_id, doc, effect, "Crop Image", (w, h),
                                   lambda: doc.crop(x, y, w, h), deadline_mono, checks, prepared)

    def resize_canvas(params, *, deadline_mono=None):
        with WriteEffect(None) as effect:
            x, y, w, h = _rect(params)
            _target_size(w, h)
            doc_id, doc = ctx.documents.resolve(params.get("document_id"))
            effect.document_id = doc_id
            checks = params.get("recolor_checks")
            prepared = (prepare_geometry_checks(doc_id, doc, checks, "resize_canvas", (x, y, w, h))
                        if checks is not None else None)
            if (x, y, w, h) == (0, 0, doc.width(), doc.height()):
                # KisImage::resizeImageImpl returns early without pushing undo when the rect is unchanged
                res = write_result(ctx, doc_id, doc, 0, edited=False, note=f"canvas already {w}x{h}; nothing changed")
                if checks is not None:
                    res["export_checks"] = checks
                return res
            return _geometry_write(ctx, doc_id, doc, effect, "Resize Image", (w, h),
                                   lambda: doc.resizeImage(x, y, w, h), deadline_mono, checks, prepared)

    def scale(params, *, deadline_mono=None):
        w, h = _int(params, "width", 1), _int(params, "height", 1)
        _target_size(w, h)
        strategy = params.get("strategy", "Bicubic")
        strategies = ctx.app().filterStrategies()
        if strategy not in strategies:
            raise OpError(protocol.INVALID_PARAMS,
                          f"strategy must be one of {', '.join(strategies)}")
        doc_id, doc = ctx.documents.resolve(params.get("document_id"))
        if (w, h) == (doc.width(), doc.height()):
            return write_result(ctx, doc_id, doc, 0, edited=False, note=f"image already {w}x{h}; nothing changed")
        xres, yres = doc.xRes(), doc.yRes()
        with WriteEffect(doc_id) as effect:
            return _geometry_write(ctx, doc_id, doc, effect, "Scale Image", (w, h),
                                   lambda: doc.scaleImage(w, h, math.floor(xres + 0.5), math.floor(yres + 0.5),
                                                          strategy), deadline_mono)

    def rotate(params, *, deadline_mono=None):
        degrees = params.get("degrees")
        if (isinstance(degrees, bool) or not isinstance(degrees, (int, float))
                or not math.isfinite(degrees) or not 0 < abs(degrees) <= 360):
            raise OpError(protocol.INVALID_PARAMS,
                          "degrees must be a non-zero number from -360 to 360")
        doc_id, doc = ctx.documents.resolve(params.get("document_id"))
        angle = math.radians(degrees)
        c, s = abs(math.cos(angle)), abs(math.sin(angle))
        # Rotated pixel edges can fall on either side of an integer boundary.
        w = math.ceil(doc.width() * c + doc.height() * s - 1e-9) + 2
        h = math.ceil(doc.width() * s + doc.height() * c - 1e-9) + 2
        _target_size(w, h)
        sync_active_view(ctx.app())
        with WriteEffect(doc_id):
            check_deadline(deadline_mono, doc_id, 0)
        doc.rotateImage(angle)
        return write_result(ctx, doc_id, doc, 1)

    def mirror(params, *, deadline_mono=None):
        axis = params.get("axis")
        action = MIRROR_ACTIONS.get(axis) if isinstance(axis, str) else None
        if action is None:
            raise OpError(protocol.INVALID_PARAMS, 'axis must be "horizontal" or "vertical"')
        doc_id, doc = ctx.documents.resolve(params.get("document_id"))
        app = ctx.app()
        selection = doc.selection()
        if selection is not None:
            default = selection_default_pixel(selection)
            if default not in (0, 255) or selection.width() * selection.height() > MAX_PIXELS:
                raise OpError(protocol.INVALID_PARAMS, "mirror needs a selection with default 0 or 255 and at most 64 Mi pixels")
        with document_in_front(app, doc, ctx.process_events, sync_current=True):
            view = active_target_view(app, doc)

            def require_action():
                native_action = app.action(action)
                if view is None or native_action is None or not native_action.isEnabled():
                    raise OpError(protocol.OPERATION_FAILED, f"document {doc_id}: Krita action {action} is unavailable")
                return native_action

            # Even clearing and restoring a selection destroys native redo.
            with WriteEffect(doc_id):
                require_action()

            def mirror_target():
                ctx.process_events()
                if active_target_view(app, doc) != view:
                    raise OpError(protocol.OPERATION_FAILED,
                                  f"document {doc_id}: the target view changed before mirror; observe the fixed target")
                before = native_history(app, doc)
                native_action = require_action()
                if selection is None:
                    with WriteEffect(doc_id):
                        check_deadline(deadline_mono, doc_id, 0)
                else:
                    check_deadline(deadline_mono, doc_id, 1)
                try:
                    native_action.trigger()
                except Exception as error:
                    doc.waitForDone()
                    ctx.process_events()
                    if before is not None and native_history(app, doc) == before:
                        raise OpError(protocol.OPERATION_FAILED, f"Krita failed to mirror the document: {error}") from error
                    raise

            try:
                if selection is not None:
                    saved = selection.duplicate()
                    flipped = _mirrored_selection(doc, axis, selection, saved, default)
                    with WriteEffect(doc_id):
                        check_deadline(deadline_mono, doc_id, 0)
                    return edit_without_selection(ctx, doc_id, doc, saved, flipped, mirror_target)
                try:
                    mirror_target()
                    return write_result(ctx, doc_id, doc, 1)
                except OpError:
                    raise
                except Exception as error:
                    raise unknown_mirror(doc_id, error) from error
            finally:
                flush_layer_updates(app, doc, view)

    def unknown_mirror(doc_id, error):
        ctx.documents.history.for_document(doc_id).mark_unknown()
        return OpError(protocol.OPERATION_FAILED,
                       f"document {doc_id}: {error}; mirror outcome unknown, observe the fixed target before retrying")

    return {"doc.crop": crop, "doc.resize_canvas": resize_canvas, "doc.scale": scale,
            "doc.rotate": rotate, "doc.mirror": mirror}
