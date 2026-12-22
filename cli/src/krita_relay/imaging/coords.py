"""Resolve validated command coordinates to document pixels."""
from collections.abc import Mapping
from fractions import Fraction
from math import floor
from typing import Literal

CoordSpace = Literal["doc", "norm1000"]
RefRect = tuple[int, int, int, int]


def resolve_ref_rect(coord_region: Mapping[str, int] | None = None, *,
                     doc_size: tuple[int, int] | None = None) -> RefRect:
    if coord_region is not None:
        return coord_region["x"], coord_region["y"], coord_region["width"], coord_region["height"]
    if doc_size is None:
        raise ValueError("document size is required without coord_region")
    return 0, 0, *doc_size


def resolve_point(x: float, y: float, *, coord_space: CoordSpace = "doc",
                  ref_rect: RefRect | None = None) -> tuple[int, int]:
    if coord_space == "doc":
        return int(x), int(y)
    left, top, width, height = _reference(ref_rect)
    return (left + min(width - 1, max(0, floor(_scale(x, width)))),
            top + min(height - 1, max(0, floor(_scale(y, height)))))


def resolve_rect(x: float, y: float, width: float, height: float, *, coord_space: CoordSpace = "doc",
                 ref_rect: RefRect | None = None) -> RefRect:
    if coord_space == "doc":
        return int(x), int(y), int(width), int(height)
    left, top, ref_width, ref_height = _reference(ref_rect)
    x_offset = _scale(x, ref_width)
    y_offset = _scale(y, ref_height)
    x_start, y_start = round(x_offset), round(y_offset)
    x_end = round(x_offset + _scale(width, ref_width))
    y_end = round(y_offset + _scale(height, ref_height))
    return left + x_start, top + y_start, max(1, x_end - x_start), max(1, y_end - y_start)


def resolve_delta(dx: float, dy: float, *, coord_space: CoordSpace = "doc",
                  ref_rect: RefRect | None = None) -> tuple[float, float]:
    if coord_space == "doc":
        return dx, dy
    _, _, width, height = _reference(ref_rect)
    return float(_scale(dx, width)), float(_scale(dy, height))


def _reference(ref_rect: RefRect | None) -> RefRect:
    if ref_rect is None:
        raise ValueError("norm1000 coordinates require a reference rectangle")
    return ref_rect


def _scale(value: float, extent: int) -> Fraction:
    return Fraction(str(value)) * extent / 1000


def document_point(png_x, png_y, region, png_width, png_height):
    return (region["x"] + png_x * region["width"] / png_width,
            region["y"] + png_y * region["height"] / png_height)
