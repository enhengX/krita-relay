"""doc.render: render the composite (or a region of it) to PNG for canvas +view.

Bounded rects preserve document coordinates and transparent edges; oversized rects use a bounded thumbnail.
"""
from __future__ import annotations

import math

from PyQt5.QtCore import QBuffer, QIODevice, QRect, QRectF, Qt
from PyQt5.QtGui import QBrush, QPainter, QPen

from ..node_wrappers import child_nodes
from .. import protocol
from ..dispatch import OpError
from ..qt_compat import QColor, QImage, KEEP_ASPECT_RATIO, QSize, SMOOTH_TRANSFORMATION
from .common import find_node, node_uuid, require_cache_output_path, scratch_document, write_private_bytes
from .pixels import BYTES_PER_CHANNEL, MAX_PIXEL_BYTES, MAX_PIXELS, SRGB_PROFILE
from .selection import nonempty_selection


MAX_RENDER_PIXELS = 4096 * 4096  # per-render QImage cap (~64 MiB as ARGB32)
STRIP_ROWS = 256
PIXEL_MASKS = ("transparencymask", "filtermask", "selectionmask")
MODEL_CHANNELS = {"RGBA": 4, "XYZA": 4, "LABA": 4, "YCbCrA": 4, "CMYKA": 5, "GRAYA": 2, "ALPHA": 1}
BACKDROPS = ("transparent", "checker", "black", "white")
RED_OVERLAY = [((level * 96 // 255) << 24) | 0x00FF0000 for level in range(256)]


# Krita's KisImage::convertToQImage(QSize) renders the full-resolution QImage first if either axis scales below 1/256
MIN_THUMBNAIL_SCALE_INV = 256


def fit_within(width: int, height: int, max_size: int) -> tuple[int, int]:
    longest = max(width, height)
    if longest <= max_size:
        return width, height
    scale = max_size / longest
    return max(1, round(width * scale)), max(1, round(height * scale))


def _clamp_region(region, doc_w: int, doc_h: int) -> tuple[int, int, int, int]:
    if not isinstance(region, dict) or any(
            isinstance(region.get(k), bool) or not isinstance(region.get(k), int)
            for k in ("x", "y", "width", "height")):
        raise OpError(protocol.INVALID_PARAMS, "region needs integer x, y, width, height")
    x, y, w, h = (region[k] for k in ("x", "y", "width", "height"))
    if w <= 0 or h <= 0:
        raise OpError(protocol.INVALID_PARAMS, "region width and height must be positive")
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(doc_w, x + w), min(doc_h, y + h)
    if x1 <= x0 or y1 <= y0:
        raise OpError(protocol.INVALID_PARAMS,
                      f"region {region} does not overlap the {doc_w}x{doc_h} canvas")
    return x0, y0, x1 - x0, y1 - y0


def _check_preview_scale(width: int, height: int, thumb_width: int, thumb_height: int):
    if width > MIN_THUMBNAIL_SCALE_INV * thumb_width or height > MIN_THUMBNAIL_SCALE_INV * thumb_height:
        raise OpError(protocol.INVALID_PARAMS,
                      f"rendering the {width}x{height} canvas at {thumb_width}x{thumb_height} would make "
                      "Krita render it at full resolution first; raise max_size or view a "
                      "smaller region")


def _thumbnail(doc, thumb_width: int, thumb_height: int):
    width, height = doc.width(), doc.height()
    requested = QSize(thumb_width, thumb_height)
    expected = QSize(width, height).scaled(requested, KEEP_ASPECT_RATIO).expandedTo(QSize(1, 1))
    _check_preview_scale(width, height, expected.width(), expected.height())
    if thumb_width * thumb_height > MAX_RENDER_PIXELS:
        raise OpError(protocol.INVALID_PARAMS, "canvas thumbnail would exceed the render limit; view a smaller region")
    bounds = doc.rootNode().bounds()
    if (bounds.x() > 0 or bounds.y() > 0 or bounds.x() + bounds.width() < width
            or bounds.y() + bounds.height() < height):
        raise OpError(protocol.INVALID_PARAMS, "Krita may crop transparent canvas bounds; view a smaller region")
    image = doc.thumbnail(thumb_width, thumb_height)
    if image.size() != expected:
        raise OpError(protocol.INVALID_PARAMS, "Krita did not return the expected canvas bounds; view a smaller region")
    return image


def _thumbnail_region(doc, x, y, w, target):
    scale = target[0] / w
    thumb_w, thumb_h = max(1, round(doc.width() * scale)), max(1, round(doc.height() * scale))
    thumb = _thumbnail(doc, thumb_w, thumb_h)
    # Actual thumbnail may be 1px smaller than requested (QSize::scaled truncation); clamp crop to actual size
    crop_w, crop_h = min(target[0], thumb.width()), min(target[1], thumb.height())
    left = min(round(x * thumb.width() / doc.width()), thumb.width() - crop_w)
    top = min(round(y * thumb.height() / doc.height()), thumb.height() - crop_h)
    return thumb.copy(left, top, crop_w, crop_h)


def _read_image(data, width, height, channels, image_format):
    if len(data) != width * height * channels:
        raise OpError(protocol.OPERATION_FAILED, f"Krita returned an incomplete {width}x{height} preview buffer")
    return QImage(data, width, height, width * channels, image_format).copy()


def _native_pixel_size(model, depth):
    try:
        return MODEL_CHANNELS[model] * BYTES_PER_CHANNEL[depth]
    except KeyError:
        raise OpError(protocol.UNSUPPORTED_OPERATION, f"preview does not support native {model}/{depth} pixels") from None


def _layer_projection(app, node, color, pixel_bytes, x, y, width, height):
    if color is None:
        return _read_image(bytes(node.pixelData(x, y, width, height)), width, height, 1, QImage.Format_Grayscale8)
    data = node.projectionPixelData(x, y, width, height)
    if color == ("RGBA", "U8", SRGB_PROFILE):
        return _read_image(bytes(data), width, height, pixel_bytes, QImage.Format_ARGB32)
    if len(data) != width * height * pixel_bytes:
        raise OpError(protocol.OPERATION_FAILED, "Krita returned incomplete native layer pixels")
    model, depth, profile = color
    with scratch_document(app, width, height, "layer-preview", model, depth, profile, 72.0) as scratch:
        root = scratch.rootNode()
        for background in child_nodes(root):
            background.remove()
        layer = scratch.createNode("isolated projection", "paintlayer")
        if layer is None or not layer.setPixelData(data, 0, 0, width, height) or not root.addChildNode(layer, None):
            raise OpError(protocol.OPERATION_FAILED, "could not color-manage the isolated layer projection")
        scratch.refreshProjection()
        scratch.waitForDone()
        return scratch.projection(0, 0, width, height)


def _overlay(selection, x, y, width, height):
    image = _read_image(bytes(selection.pixelData(x, y, width, height)),
                        width, height, 1, QImage.Format_Indexed8)
    image.setColorTable(RED_OVERLAY)
    return image


def _background(target, backdrop):
    image = QImage(*target, QImage.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise OpError(protocol.OPERATION_FAILED, "could not allocate the preview")
    image.fill(QColor(backdrop) if backdrop in ("black", "white") else QColor(0, 0, 0, 0))
    if backdrop == "checker":
        tile = QImage(24, 24, QImage.Format_RGB32)
        tile.fill(QColor("#e4e4e4"))
        with QPainter(tile) as painter:
            painter.fillRect(12, 0, 12, 12, QColor("#bdbdbd"))
            painter.fillRect(0, 12, 12, 12, QColor("#bdbdbd"))
        with QPainter(image) as painter:
            painter.fillRect(image.rect(), QBrush(tile))
    return image


def _strip_projection(project, bounds, target, pixel_bytes):
    x, y, width, height = bounds
    target_width, target_height = target
    strip_bytes = min(MAX_PIXEL_BYTES, MAX_RENDER_PIXELS * 4)
    source_rows = min(STRIP_ROWS, strip_bytes // (width * max(4, pixel_bytes)))
    if source_rows == 0:
        raise OpError(protocol.INVALID_PARAMS, "one source row exceeds the preview buffer limit; view a smaller region")
    halo = int(source_rows >= 3)
    rows = source_rows - 2 * halo
    image = QImage(target_width, height, QImage.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise OpError(protocol.OPERATION_FAILED, "could not allocate the intermediate preview")
    destination = image.bits()
    destination.setsize(image.sizeInBytes())
    destination_plane = memoryview(destination)
    stride = image.bytesPerLine()
    row_bytes = target_width * 4
    for start in range(0, height, rows):
        end = min(height, start + rows)
        top, bottom = max(0, start - halo), min(height, end + halo)
        source = project(x, y + top, width, bottom - top)
        if source.size() != QSize(width, bottom - top):
            raise OpError(protocol.OPERATION_FAILED, "Krita returned an empty projection strip")
        source = source.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        if width != target_width:
            source = source.scaled(target_width, bottom - top, Qt.IgnoreAspectRatio, SMOOTH_TRANSFORMATION)
        if source.isNull():
            raise OpError(protocol.OPERATION_FAILED, "could not allocate the scaled preview strip")
        pixels = source.constBits()
        pixels.setsize(source.sizeInBytes())
        source_plane = memoryview(pixels)
        source_stride = source.bytesPerLine()
        for row in range(end - start):
            src_offset, dst_offset = (start - top + row) * source_stride, (start + row) * stride
            destination_plane[dst_offset:dst_offset + row_bytes] = source_plane[src_offset:src_offset + row_bytes]
    if height == target_height:
        return image
    scaled = image.scaled(target_width, target_height, Qt.IgnoreAspectRatio, SMOOTH_TRANSFORMATION)
    if scaled.isNull():
        raise OpError(protocol.OPERATION_FAILED, "could not allocate the scaled preview")
    return scaled


def _paint_strips(project, bounds, target, selection, backdrop, pixel_bytes=4):
    image = _strip_projection(project, bounds, target, pixel_bytes)
    if backdrop != "transparent":
        image = _decorate(image, None, bounds, backdrop)
    if selection is not None:
        overlay = _strip_projection(lambda *roi: _overlay(selection, *roi), bounds, target, 1)
        with QPainter(image) as painter:
            painter.drawImage(0, 0, overlay)
    return image


def _decorate(image, selection, bounds, backdrop):
    if backdrop == "transparent" and selection is None:
        return image
    output = _background((image.width(), image.height()), backdrop)
    with QPainter(output) as painter:
        painter.drawImage(0, 0, image)
        if selection is not None:
            overlay = _overlay(selection, *bounds).convertToFormat(QImage.Format_ARGB32_Premultiplied)
            if overlay.size() != output.size():
                overlay = overlay.scaled(output.size(), Qt.IgnoreAspectRatio, SMOOTH_TRANSFORMATION)
            painter.drawImage(0, 0, overlay)
    return output


def _grid(image, x, y, scale_x, scale_y):
    image = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    x_pills: list[tuple[QRectF, int, str]] = []
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        for horizontal, origin, scale, length in ((True, x, scale_x, image.width()),
                                                   (False, y, scale_y, image.height())):
            unit = 10 ** max(0, math.floor(math.log10(90 / scale)))
            spacing = next((multiplier * unit for multiplier in (1, 2, 5, 10) if multiplier * unit * scale >= 90),
                           10 * unit)
            end = math.ceil(origin + length / scale)
            ticks = range((origin + spacing - 1) // spacing * spacing, end, spacing)
            for value in ticks or (origin,):
                edge = round((value - origin) * scale)
                painter.setPen(QPen(QColor(255, 255, 255, 90)))
                if horizontal:
                    painter.drawLine(edge, 0, edge, image.height())
                else:
                    painter.drawLine(0, edge, image.width(), edge)
                label = str(value)
                metrics = painter.fontMetrics()
                label_width, label_height = metrics.horizontalAdvance(label) + 10, metrics.height() + 2
                left = min(max(2, edge - label_width // 2), image.width() - label_width) if horizontal else 2
                top = 2 if horizontal else min(max(2, edge - label_height // 2), image.height() - label_height)
                if left < 0 or top < 0 or label_height + top > image.height() or label_width + left > image.width():
                    continue
                box = QRectF(left, top, label_width, label_height)
                if horizontal:
                    if any(r.adjusted(-2, -2, 2, 2).intersects(box) for r, _, _ in x_pills):
                        continue
                    x_pills.append((box, edge, label))
                else:
                    collisions = [(r, x_edge, x_label) for r, x_edge, x_label in x_pills
                                  if r.adjusted(-2, -2, 2, 2).intersects(box)]
                    if collisions:
                        if edge == 0 and any(x_edge == 0 and x_label == label for _, x_edge, x_label in collisions):
                            continue
                        top = math.ceil(max(r.bottom() for r, _, _ in collisions)) + 2
                        if top + label_height > image.height():
                            continue
                        box = QRectF(left, top, label_width, label_height)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(20, 20, 20, 175))
                painter.drawRoundedRect(box, label_height / 2, label_height / 2)
                painter.setPen(QColor("white"))
                painter.drawText(box, Qt.AlignCenter, label)
    return image


def _render_tile(ctx, doc, node, selection, bounds, max_size, grid, backdrop, *, is_full):
    x, y, w, h = bounds
    target = fit_within(w, h, max_size)
    if w * h > MAX_PIXELS:
        if node is not None or selection is not None:
            raise OpError(protocol.INVALID_PARAMS, "layer and selection previews over 64 Mi pixels need a smaller region")
        image = _thumbnail(doc, *target) if is_full else _thumbnail_region(doc, x, y, w, target)
        image = _decorate(image, None, bounds, backdrop)
    else:
        if is_full:
            _check_preview_scale(w, h, *target)
        if node is None:
            pixel_bytes = _native_pixel_size(doc.colorModel(), doc.colorDepth())
            project = doc.projection
        else:
            color = None if node.type() in PIXEL_MASKS else (node.colorModel(), node.colorDepth(), node.colorProfile())
            pixel_bytes = 1 if color is None else _native_pixel_size(*color[:2])
            app = ctx.app()

            def project(*roi):
                return _layer_projection(app, node, color, pixel_bytes, *roi)
        if w * h > MAX_RENDER_PIXELS or w * h * pixel_bytes > MAX_PIXEL_BYTES:
            image = _paint_strips(project, bounds, target, selection, backdrop, pixel_bytes)
        else:
            image = project(*bounds)
            if image.size() != QSize(*target):
                image = image.scaled(*target, Qt.IgnoreAspectRatio, SMOOTH_TRANSFORMATION)
            image = _decorate(image, selection, bounds, backdrop)
    scale_x, scale_y = image.width() / w, image.height() / h
    if grid and not image.isNull():
        image = _grid(image, x, y, scale_x, scale_y)
    return image, scale_x, scale_y


def _compose_sheet(tiles):
    cols = 2 if len(tiles) <= 4 else 3
    rows = math.ceil(len(tiles) / cols)
    pad, gap, header = 12, 12, 24
    col_widths = [0] * cols
    row_heights = [0] * rows
    for idx, (_, image, _, _, _) in enumerate(tiles):
        r, c = divmod(idx, cols)
        col_widths[c] = max(col_widths[c], image.width())
        row_heights[r] = max(row_heights[r], header + image.height())
    total_w = pad * 2 + sum(col_widths) + gap * (cols - 1)
    total_h = pad * 2 + sum(row_heights) + gap * (rows - 1)
    sheet = QImage(total_w, total_h, QImage.Format_ARGB32_Premultiplied)
    if sheet.isNull():
        raise OpError(protocol.OPERATION_FAILED, "could not allocate the contact sheet preview")
    sheet.fill(QColor("#f3f4f6"))
    panels = []
    with QPainter(sheet) as painter:
        font = painter.font()
        font.setBold(True)
        painter.setFont(font)
        y_cursor = pad
        for r in range(rows):
            x_cursor = pad
            for c in range(cols):
                idx = r * cols + c
                if idx >= len(tiles):
                    break
                label, image, (rx, ry, rw, rh), scale_x, scale_y = tiles[idx]
                painter.setPen(QColor("#111827"))
                painter.drawText(QRectF(x_cursor, y_cursor, col_widths[c], header - 4),
                                 Qt.AlignLeft | Qt.AlignVCenter, label)
                tx, ty = x_cursor, y_cursor + header
                painter.setCompositionMode(QPainter.CompositionMode_Source)
                painter.drawImage(tx, ty, image)
                painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
                painter.setPen(QPen(QColor("#cbd5e1"), 1))
                painter.setBrush(Qt.NoBrush)
                painter.drawRect(QRect(tx - 1, ty - 1, image.width() + 1, image.height() + 1))
                panels.append({
                    "label": label,
                    "region": {"x": rx, "y": ry, "width": rw, "height": rh},
                    "image_rect": {"x": tx, "y": ty, "width": image.width(), "height": image.height()},
                    "scale": scale_x,
                    "scale_x": scale_x,
                    "scale_y": scale_y,
                })
                x_cursor += col_widths[c] + gap
            y_cursor += row_heights[r] + gap
    return sheet, panels


def ops(ctx) -> dict:
    def doc_render(params):
        out_path = require_cache_output_path(ctx, params.get("out_path"), "views", suffix=".png")
        max_size = params.get("max_size", 1024)
        if isinstance(max_size, bool) or not isinstance(max_size, int) or max_size < 1:
            raise OpError(protocol.INVALID_PARAMS, "max_size must be a positive integer")
        grid, show_selection = params.get("grid", False), params.get("show_selection", False)
        backdrop = params.get("backdrop", "transparent")
        if not isinstance(grid, bool) or not isinstance(show_selection, bool) or backdrop not in BACKDROPS:
            raise OpError(protocol.INVALID_PARAMS, "grid and show_selection must be booleans and backdrop must be transparent, checker, black or white")
        region = params.get("region")
        regions = params.get("regions")
        if region is not None and regions is not None:
            raise OpError(protocol.INVALID_PARAMS, "pass either region or regions, not both")
        doc_id, doc = ctx.documents.resolve(params.get("document_id"))
        layer = params.get("layer")
        node = find_node(doc, layer) if layer is not None else None
        if node is not None and node.type() == "transformmask":
            raise OpError(protocol.UNSUPPORTED_OPERATION, "transform masks do not have a pixel preview")
        selection = nonempty_selection(doc) if show_selection else None
        if regions is not None:
            if not isinstance(regions, list) or not 2 <= len(regions) <= 6:
                raise OpError(protocol.INVALID_PARAMS, "regions must contain between 2 and 6 items")
            cols = 2 if len(regions) <= 4 else 3
            rows = math.ceil(len(regions) / cols)
            pad, gap, header = 12, 12, 24
            specs = []
            for idx, item in enumerate(regions):
                bounds = _clamp_region(item, doc.width(), doc.height())
                raw_label = item.get("label")
                if raw_label is not None and (not isinstance(raw_label, str) or not raw_label.strip() or len(raw_label) > 64):
                    raise OpError(protocol.INVALID_PARAMS, "panel label must be a non-empty string up to 64 characters")
                specs.append((raw_label if raw_label is not None else f"#{idx + 1}", bounds))
            tile_cap = min((4096 - 2 * pad - gap * (cols - 1)) // cols,
                           (4096 - 2 * pad - gap * (rows - 1)) // rows - header)
            tile_max = min(max_size, max(64, tile_cap))
            tiles = []
            for label, bounds in specs:
                is_full = bounds == (0, 0, doc.width(), doc.height())
                tile, scale_x, scale_y = _render_tile(
                    ctx, doc, node, selection, bounds, tile_max, grid, backdrop, is_full=is_full)
                if tile.isNull():
                    raise OpError(protocol.OPERATION_FAILED, f"could not render region {label!r}")
                tiles.append((label, tile, bounds, scale_x, scale_y))
            image, panels = _compose_sheet(tiles)
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            saved = not image.isNull() and image.save(buf, "PNG")
            buf.close()
            if not saved:
                raise OpError(protocol.OPERATION_FAILED, f"could not render document {doc_id} to {out_path}")
            write_private_bytes(out_path, bytes(buf.data()))
            return {"document_id": doc_id, "path": out_path,
                    "image_width": image.width(), "image_height": image.height(),
                    "has_grid": grid, "selection_shown": selection is not None,
                    "backdrop": backdrop, "layer": node_uuid(node) if node is not None else None,
                    "panels": panels}
        bounds = (0, 0, doc.width(), doc.height()) if region is None else _clamp_region(region, doc.width(), doc.height())
        x, y, w, h = bounds
        image, scale_x, scale_y = _render_tile(
            ctx, doc, node, selection, bounds, max_size, grid, backdrop, is_full=(region is None))
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        saved = not image.isNull() and image.save(buf, "PNG")
        buf.close()
        if not saved:
            raise OpError(protocol.OPERATION_FAILED,
                          f"could not render document {doc_id} to {out_path}")
        write_private_bytes(out_path, bytes(buf.data()))
        return {"document_id": doc_id, "path": out_path,
                "region": {"x": x, "y": y, "width": w, "height": h},
                "image_width": image.width(), "image_height": image.height(),
                "scale": scale_x, "scale_x": scale_x, "scale_y": scale_y,
                "has_grid": grid, "selection_shown": selection is not None,
                "backdrop": backdrop, "layer": node_uuid(node) if node is not None else None}

    return {"doc.render": doc_render}
