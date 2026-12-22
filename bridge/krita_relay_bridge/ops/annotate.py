"""Native PyQt5 annotation rendering op (annotate.render)."""
from __future__ import annotations

import math

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import (QBrush, QFont, QFontMetricsF, QPainter, QPainterPath,
                         QPainterPathStroker, QPen, QPolygonF)

from .. import protocol
from ..dispatch import OpError
from ..qt_compat import QByteArray, QColor, QImage
from .common import insert_node, parse_color, resolve_placement
from .pixels import SRGB_PROFILE, convert_pixels, pixel_format, pixel_size
from .undo import check_deadline

ANCHOR_FACTORS = {
    "top_left": (0.0, 0.0),
    "top": (0.5, 0.0),
    "top_right": (1.0, 0.0),
    "left": (0.0, 0.5),
    "center": (0.5, 0.5),
    "right": (1.0, 0.5),
    "bottom_left": (0.0, 1.0),
    "bottom": (0.5, 1.0),
    "bottom_right": (1.0, 1.0),
}
ALIGNS = ("left", "center", "right")
SHAPE_KINDS = ("rect", "arrow")
SHAPE_FIELDS = (
    "kind", "rect", "from_point", "to_point",
    "stroke_color", "stroke_width", "fill_color", "dash", "corner_radius", "head_size",
)
AA_MARGIN = 2


def _finite(value, field: str, *, min_val=None, max_val=None, gt=None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise OpError(protocol.INVALID_PARAMS, f"{field} must be a finite number")
    num = float(value)
    if gt is not None and num <= gt:
        raise OpError(protocol.INVALID_PARAMS, f"{field} must be greater than {gt}")
    if min_val is not None and num < min_val:
        raise OpError(protocol.INVALID_PARAMS, f"{field} must be >= {min_val}")
    if max_val is not None and num > max_val:
        raise OpError(protocol.INVALID_PARAMS, f"{field} must be <= {max_val}")
    return num


def _point(value, field: str) -> tuple[float, float]:
    if not isinstance(value, dict):
        raise OpError(protocol.INVALID_PARAMS, f"{field} must be an object with x and y")
    return _finite(value.get("x"), f"{field}.x"), _finite(value.get("y"), f"{field}.y")


def _rect(value, field: str) -> tuple[float, float, float, float]:
    if not isinstance(value, dict):
        raise OpError(protocol.INVALID_PARAMS, f"{field} must be an object with x, y, width, height")
    return (
        _finite(value.get("x"), f"{field}.x"),
        _finite(value.get("y"), f"{field}.y"),
        _finite(value.get("width"), f"{field}.width", gt=0.0),
        _finite(value.get("height"), f"{field}.height", gt=0.0),
    )


def _wrap_text(metrics: QFontMetricsF, source: str, limit: float) -> list[str]:
    lines: list[str] = []
    paragraphs = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for para in paragraphs:
        if not para:
            lines.append("")
            continue
        before = len(lines)
        current = ""
        for ch in para:
            candidate = current + ch
            if current and metrics.horizontalAdvance(candidate) > limit:
                if ch == " ":
                    lines.append(current.rstrip())
                    current = ""
                else:
                    space_pos = current.rfind(" ")
                    if space_pos > 0:
                        lines.append(current[:space_pos].rstrip())
                        current = current[space_pos + 1:].lstrip() + ch
                    else:
                        lines.append(current.rstrip())
                        current = ch
            else:
                current = candidate
        if current or len(lines) == before:
            lines.append(current)
    return lines


def _parse_text_spec(spec: dict) -> dict:
    text = spec.get("text")
    if not isinstance(text, str) or not text.strip():
        raise OpError(protocol.INVALID_PARAMS, "spec.text must be a non-empty string")
    x = _finite(spec.get("x"), "spec.x")
    y = _finite(spec.get("y"), "spec.y")
    anchor = spec.get("anchor", "top_left")
    if anchor not in ANCHOR_FACTORS:
        raise OpError(protocol.INVALID_PARAMS, f"spec.anchor must be one of {', '.join(ANCHOR_FACTORS)}")
    align = spec.get("align", "left")
    if align not in ALIGNS:
        raise OpError(protocol.INVALID_PARAMS, f"spec.align must be one of {', '.join(ALIGNS)}")
    raw_max_width = spec.get("max_width")
    max_width = _finite(raw_max_width, "spec.max_width", gt=0.0) if raw_max_width is not None else None
    font_family = spec.get("font_family")
    if font_family is not None and (not isinstance(font_family, str) or not font_family.strip()):
        raise OpError(protocol.INVALID_PARAMS, "spec.font_family must be a non-empty string")
    font_size = _finite(spec.get("font_size", 32.0), "spec.font_size", min_val=6.0, max_val=500.0)
    bold = spec.get("bold", False)
    if not isinstance(bold, bool):
        raise OpError(protocol.INVALID_PARAMS, "spec.bold must be a boolean")
    fill_qcolor = parse_color(spec.get("color", "#FFFFFF"), "spec.color")
    raw_stroke_color = spec.get("stroke_color")
    stroke_qcolor = parse_color(raw_stroke_color, "spec.stroke_color") if raw_stroke_color is not None else None
    stroke_width = _finite(spec.get("stroke_width", 0.0), "spec.stroke_width", min_val=0.0, max_val=64.0)
    if (stroke_qcolor is not None) != (stroke_width > 0.0):
        raise OpError(protocol.INVALID_PARAMS, "stroke_color and positive stroke_width must be provided together")
    raw_bg = spec.get("background_color")
    bg_qcolor = parse_color(raw_bg, "spec.background_color") if raw_bg is not None else None
    padding = _finite(spec.get("padding", 10.0), "spec.padding", min_val=0.0, max_val=200.0)
    corner_radius = _finite(spec.get("corner_radius", 6.0), "spec.corner_radius", min_val=0.0, max_val=200.0)
    return {
        "text": text, "x": x, "y": y, "anchor": anchor, "align": align, "max_width": max_width,
        "font_family": font_family, "font_size": font_size, "bold": bold, "fill_qcolor": fill_qcolor,
        "stroke_qcolor": stroke_qcolor, "stroke_width": stroke_width, "bg_qcolor": bg_qcolor,
        "padding": padding, "corner_radius": corner_radius,
    }


def _prepare_text(spec: dict):
    cfg = _parse_text_spec(spec)
    font = QFont(cfg["font_family"]) if cfg["font_family"] is not None else QFont()
    font.setPixelSize(max(1, round(cfg["font_size"])))
    if cfg["bold"]:
        font.setBold(True)
    metrics = QFontMetricsF(font)
    lines = (_wrap_text(metrics, cfg["text"], cfg["max_width"]) if cfg["max_width"] is not None
             else cfg["text"].replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    line_widths = [metrics.horizontalAdvance(line) for line in lines]
    text_w = max(line_widths, default=0.0)
    line_spacing = metrics.lineSpacing()
    ascent = metrics.ascent()

    fill_path = QPainterPath()
    align = cfg["align"]
    for idx, (line, lw) in enumerate(zip(lines, line_widths)):
        line_x = 0.0 if align == "left" else ((text_w - lw) / 2.0 if align == "center" else text_w - lw)
        fill_path.addText(line_x, ascent + idx * line_spacing, font, line)
    fill_path.setFillRule(Qt.WindingFill)

    stroke_path = None
    if cfg["stroke_qcolor"] is not None and cfg["stroke_width"] > 0.0:
        stroker = QPainterPathStroker()
        stroker.setWidth(cfg["stroke_width"] * 2.0)
        stroker.setJoinStyle(Qt.RoundJoin)
        stroker.setCapStyle(Qt.RoundCap)
        stroke_path = stroker.createStroke(fill_path)
        stroke_path.setFillRule(Qt.WindingFill)
        ink_rect = fill_path.boundingRect().united(stroke_path.boundingRect())
    else:
        ink_rect = fill_path.boundingRect()

    bg_qcolor = cfg["bg_qcolor"]
    if bg_qcolor is None and (ink_rect.isEmpty() or ink_rect.width() <= 0.0 or ink_rect.height() <= 0.0):
        raise OpError(protocol.OPERATION_FAILED, "rendered text produced empty bounds")

    bubble_rect = None
    if bg_qcolor is not None:
        block_h = (len(lines) - 1) * line_spacing + metrics.height()
        text_box = QRectF(0.0, 0.0, max(text_w, 1.0), max(block_h, 1.0))
        if not ink_rect.isEmpty():
            text_box = text_box.united(ink_rect)
        pad = cfg["padding"]
        bubble_rect = text_box.adjusted(-pad, -pad, pad, pad)
        outer_rect = bubble_rect
    else:
        outer_rect = ink_rect

    hx, vy = ANCHOR_FACTORS[cfg["anchor"]]
    doc_left = cfg["x"] - hx * outer_rect.width()
    doc_top = cfg["y"] - vy * outer_rect.height()
    bx = math.floor(doc_left) - AA_MARGIN
    by = math.floor(doc_top) - AA_MARGIN
    right = math.ceil(doc_left + outer_rect.width()) + AA_MARGIN
    bottom = math.ceil(doc_top + outer_rect.height()) + AA_MARGIN
    w, h = max(1, right - bx), max(1, bottom - by)
    tx = (doc_left - bx) - outer_rect.left()
    ty = (doc_top - by) - outer_rect.top()

    def draw(painter: QPainter) -> None:
        painter.translate(tx, ty)
        if bubble_rect is not None:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(bg_qcolor))
            radius = min(cfg["corner_radius"], bubble_rect.width() / 2.0, bubble_rect.height() / 2.0)
            if radius > 0.0:
                painter.drawRoundedRect(bubble_rect, radius, radius)
            else:
                painter.drawRect(bubble_rect)
        if stroke_path is not None:
            painter.fillPath(stroke_path, QBrush(cfg["stroke_qcolor"]))
        painter.fillPath(fill_path, QBrush(cfg["fill_qcolor"]))

    return bx, by, w, h, draw


def _arrow_points(from_pt: tuple[float, float], to_pt: tuple[float, float], head_size: float):
    x1, y1 = from_pt
    x2, y2 = to_pt
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy)
    ux, uy = dx / length, dy / length
    px, py = -uy, ux
    head_len = min(head_size, length)
    half_w = head_len * 0.45
    base_x, base_y = x2 - ux * head_len, y2 - uy * head_len
    left_wing = (base_x + px * half_w, base_y + py * half_w)
    right_wing = (base_x - px * half_w, base_y - py * half_w)
    return length, head_len, (base_x, base_y), left_wing, right_wing


def _parse_shape_item(raw_item: dict) -> dict:
    kind = raw_item.get("kind")
    if kind not in SHAPE_KINDS:
        raise OpError(protocol.INVALID_PARAMS, f"shape kind must be one of {', '.join(SHAPE_KINDS)}")

    rect_val = raw_item.get("rect")
    from_val = raw_item.get("from_point")
    to_val = raw_item.get("to_point")

    parsed: dict = {"kind": kind}
    if kind == "rect":
        if rect_val is None or from_val is not None or to_val is not None:
            raise OpError(protocol.INVALID_PARAMS, "rect requires rect and forbids from_point and to_point")
        parsed["rect"] = _rect(rect_val, "rect")
    else:
        if from_val is None or to_val is None or rect_val is not None:
            raise OpError(protocol.INVALID_PARAMS, "arrow requires from_point and to_point and forbids rect")
        p0 = _point(from_val, "from_point")
        p1 = _point(to_val, "to_point")
        if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) < 1e-6:
            raise OpError(protocol.INVALID_PARAMS, "arrow requires distinct from_point and to_point")
        parsed["from_point"], parsed["to_point"] = p0, p1

    raw_fill = raw_item.get("fill_color")
    if kind == "arrow" and raw_fill is not None:
        raise OpError(protocol.INVALID_PARAMS, f"{kind} does not support fill_color")
    parsed["fill_color"] = parse_color(raw_fill, "fill_color") if raw_fill is not None else None

    raw_stroke = raw_item["stroke_color"] if "stroke_color" in raw_item else "#FF3B30"
    parsed["stroke_color"] = parse_color(raw_stroke, "stroke_color") if raw_stroke is not None else None
    raw_width = raw_item.get("stroke_width")
    parsed["stroke_width"] = (4.0 if raw_width is None
                              else _finite(raw_width, "stroke_width", min_val=0.0, max_val=100.0))

    dash = raw_item.get("dash", False)
    if not isinstance(dash, bool):
        raise OpError(protocol.INVALID_PARAMS, "dash must be a boolean")
    parsed["dash"] = dash

    raw_radius = raw_item.get("corner_radius")
    corner_radius = (0.0 if raw_radius is None
                     else _finite(raw_radius, "corner_radius", min_val=0.0, max_val=500.0))
    if corner_radius > 0.0 and kind != "rect":
        raise OpError(protocol.INVALID_PARAMS, "corner_radius > 0 is only valid for rect")
    parsed["corner_radius"] = corner_radius

    raw_head = raw_item.get("head_size")
    if raw_head is not None:
        if kind != "arrow":
            raise OpError(protocol.INVALID_PARAMS, "head_size is only valid for arrow")
        parsed["head_size"] = _finite(raw_head, "head_size", min_val=2.0, max_val=200.0)
    else:
        parsed["head_size"] = 16.0

    has_stroke = parsed["stroke_color"] is not None and parsed["stroke_width"] > 0.0
    if not has_stroke and parsed["fill_color"] is None:
        raise OpError(protocol.INVALID_PARAMS, "shape requires a visible stroke or fill_color")
    parsed["has_stroke"] = has_stroke
    return parsed


def _item_bounds(item: dict) -> tuple[float, float, float, float]:
    pad = item["stroke_width"] / 2.0 if item["has_stroke"] else 0.0
    kind = item["kind"]
    if kind == "rect":
        rx, ry, rw, rh = item["rect"]
        return rx - pad, ry - pad, rx + rw + pad, ry + rh + pad
    _, _, _, left_wing, right_wing = _arrow_points(
        item["from_point"], item["to_point"], item["head_size"])
    pts = (item["from_point"], item["to_point"], left_wing, right_wing)
    xs = [pt[0] for pt in pts]
    ys = [pt[1] for pt in pts]
    return min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad


def _draw_arrow(painter: QPainter, item: dict) -> None:
    p0, p1 = item["from_point"], item["to_point"]
    length, head_len, base_pt, left_wing, right_wing = _arrow_points(p0, p1, item["head_size"])
    head_poly = QPolygonF([QPointF(*p1), QPointF(*left_wing), QPointF(*right_wing)])
    if item["dash"]:
        if length > head_len:
            shaft_pen = QPen(item["stroke_color"], item["stroke_width"],
                             Qt.DashLine, Qt.FlatCap, Qt.RoundJoin)
            painter.setPen(shaft_pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawLine(QPointF(*p0), QPointF(*base_pt))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(item["stroke_color"]))
        painter.drawPolygon(head_poly)
        return

    head_path = QPainterPath()
    head_path.addPolygon(head_poly)
    head_path.closeSubpath()
    if length > head_len:
        shaft = QPainterPath()
        shaft.moveTo(*p0)
        shaft.lineTo(*base_pt)
        stroker = QPainterPathStroker()
        stroker.setWidth(item["stroke_width"])
        stroker.setCapStyle(Qt.FlatCap)
        stroker.setJoinStyle(Qt.RoundJoin)
        arrow_path = stroker.createStroke(shaft).united(head_path)
        tail_cap = QPainterPath()
        r = item["stroke_width"] / 2.0
        tail_cap.addEllipse(QPointF(*p0), r, r)
        arrow_path = arrow_path.united(tail_cap)
    else:
        arrow_path = head_path
    arrow_path.setFillRule(Qt.WindingFill)
    painter.fillPath(arrow_path, QBrush(item["stroke_color"]))


def _draw_shape_item(painter: QPainter, item: dict) -> None:
    if item["kind"] == "arrow":
        _draw_arrow(painter, item)
        return

    fill = QBrush(item["fill_color"]) if item["fill_color"] is not None else Qt.NoBrush
    if item["has_stroke"]:
        cap = Qt.SquareCap if item["corner_radius"] == 0.0 else Qt.RoundCap
        join = Qt.MiterJoin if item["corner_radius"] == 0.0 else Qt.RoundJoin
        pen = QPen(item["stroke_color"], item["stroke_width"],
                   Qt.DashLine if item["dash"] else Qt.SolidLine, cap, join)
    else:
        pen = Qt.NoPen

    painter.setPen(pen)
    qrect = QRectF(*item["rect"])
    painter.setBrush(fill)
    if item["corner_radius"] > 0.0:
        r = min(item["corner_radius"], qrect.width() / 2.0, qrect.height() / 2.0)
        painter.drawRoundedRect(qrect, r, r)
    else:
        painter.drawRect(qrect)


def _prepare_shapes(spec: dict):
    items_raw = spec.get("items")
    if items_raw is not None:
        if any(spec.get(key) is not None for key in SHAPE_FIELDS if key != "dash") or spec.get("dash", False) is not False:
            raise OpError(protocol.INVALID_PARAMS, "shape items mode cannot combine with top-level shape fields")
        if not isinstance(items_raw, list) or not items_raw:
            raise OpError(protocol.INVALID_PARAMS, "spec.items must be a non-empty list")
        if not all(isinstance(entry, dict) for entry in items_raw):
            raise OpError(protocol.INVALID_PARAMS, "each entry in spec.items must be an object")
        items = [_parse_shape_item(entry) for entry in items_raw]
    else:
        if spec.get("kind") is None:
            raise OpError(protocol.INVALID_PARAMS, "shape spec requires kind or items")
        items = [_parse_shape_item(spec)]

    bounds = [_item_bounds(item) for item in items]
    min_x = min(b[0] for b in bounds)
    min_y = min(b[1] for b in bounds)
    max_x = max(b[2] for b in bounds)
    max_y = max(b[3] for b in bounds)

    bx = math.floor(min_x) - AA_MARGIN
    by = math.floor(min_y) - AA_MARGIN
    right = math.ceil(max_x) + AA_MARGIN
    bottom = math.ceil(max_y) + AA_MARGIN
    w, h = max(1, right - bx), max(1, bottom - by)

    def draw(painter: QPainter) -> None:
        painter.translate(-bx, -by)
        for item in items:
            _draw_shape_item(painter, item)

    return bx, by, w, h, draw


def _render_rgba_bytes(w: int, h: int, draw) -> bytes:
    image = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise OpError(protocol.OPERATION_FAILED, f"could not allocate {w}x{h} annotation buffer")
    image.fill(QColor(0, 0, 0, 0))
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        draw(painter)
    finally:
        painter.end()

    straight = image.convertToFormat(QImage.Format_ARGB32)
    if straight.isNull():
        raise OpError(protocol.OPERATION_FAILED, "could not convert annotation buffer to straight ARGB32")
    stride = straight.bytesPerLine()
    bits = straight.constBits()
    bits.setsize(straight.sizeInBytes())
    raw_view = memoryview(bits)
    if stride == w * 4:
        return bytes(raw_view)
    return b"".join(bytes(raw_view[row * stride:row * stride + w * 4]) for row in range(h))


def ops(ctx) -> dict:
    def render_annotation(params, *, deadline_mono=None):
        mode = params.get("mode")
        if mode not in ("text", "shape"):
            raise OpError(protocol.INVALID_PARAMS, "mode must be 'text' or 'shape'")
        name = params.get("name")
        if not isinstance(name, str) or not name.strip():
            raise OpError(protocol.INVALID_PARAMS, "name must be a non-empty string")
        spec = params.get("spec")
        if not isinstance(spec, dict):
            raise OpError(protocol.INVALID_PARAMS, "spec must be an object")

        doc_id, doc = ctx.documents.resolve(params.get("document_id"))
        fmt = pixel_format(doc)
        placement = resolve_placement(doc, params)
        bx, by, w, h, draw = _prepare_text(spec) if mode == "text" else _prepare_shapes(spec)
        pixel_size(w, h, fmt["bytes_per_pixel"])
        check_deadline(deadline_mono, doc_id, 0)

        raw = _render_rgba_bytes(w, h, draw)
        app = ctx.app()

        def make_node(_parent):
            native = convert_pixels(app, doc, raw, w, h, "U8", SRGB_PROFILE, fmt, "annotate")
            node = doc.createNode(name, "paintlayer")
            if node is None:
                raise OpError(protocol.OPERATION_FAILED, "Krita could not create the annotation layer")
            if not node.setPixelData(QByteArray(native), bx, by, w, h):
                raise OpError(protocol.OPERATION_FAILED, "Krita refused the annotation pixel data")
            return node

        def after_add(node):
            doc.setActiveNode(node)
            doc.refreshProjection()
            doc.waitForDone()

        return insert_node(
            ctx, doc_id, doc, placement, make_node,
            deadline_mono=deadline_mono,
            restore_active=False,
            after_add=after_add,
            bounds={"x": bx, "y": by, "width": w, "height": h},
        )

    return {"annotate.render": render_annotation}
