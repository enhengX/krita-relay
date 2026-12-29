"""One parameter model per mounted command. The bridge never imports this module."""
from __future__ import annotations

import math
from colorsys import rgb_to_hsv
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from .file_paths import require_absolute_path, validate_export_format, validate_kra_path

Anchor = Literal["top_left", "top", "top_right", "left", "center", "right",
                 "bottom_left", "bottom", "bottom_right"]
CoordSpace = Literal["doc", "norm1000"]
Backdrop = Literal["transparent", "checker", "black", "white"]
Position = Literal["top", "bottom"]
Dimension = Annotated[int, Field(ge=1, le=100000)]
Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$")]
RGB = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
ChannelTolerance = Annotated[int, Field(ge=0, le=255, description="Maximum difference per RGB channel on a 0–255 scale")]
ShapeKind = Literal["rect", "arrow"]
SkillTarget = Literal["agents", "claude"]
SkillScope = Literal["project", "global"]
TargetIdentifier = Annotated[str, Field(pattern=r"\S")]
MAX_TARGET_PIXELS = 64 * 1024 * 1024

DEFAULT_STROKE_COLOR = "#FF3B30"
DEFAULT_STROKE_WIDTH = 4.0
DEFAULT_CORNER_RADIUS = 0.0
DEFAULT_HEAD_SIZE = 16.0


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, defer_build=True)


class EmptyParams(Params):
    pass


class BatchStep(Params):
    domain: Literal["canvas", "geometry", "layer", "adjust", "annotate", "retouch", "file"]
    command: str = Field(description="Command shortcut including the leading +")
    params: dict = Field(default_factory=dict, description="Command parameters using schema field names")
    layer: TargetIdentifier | None = None


class BatchParams(Params):
    steps: list[BatchStep] = Field(min_length=1, description="Ordered JSON steps on one document. Only the first step may open a file")


class Region(Params):
    x: int
    y: int
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]


class FloatRegion(Params):
    x: float
    y: float
    width: Annotated[float, Field(gt=0)]
    height: Annotated[float, Field(gt=0)]


class Point(Params):
    x: float
    y: float


def _non_empty(value: str, field: str) -> None:
    if not value.strip():
        raise ValueError(f"{field} must not be empty")


def _check_doc_int(value: float, field: str) -> None:
    if not float(value).is_integer():
        raise ValueError(f"{field} must be an integer in doc coordinates")


def _check_doc_region(region: FloatRegion, prefix: str) -> None:
    _check_doc_int(region.x, f"{prefix}.x")
    _check_doc_int(region.y, f"{prefix}.y")
    _check_doc_int(region.width, f"{prefix}.width")
    _check_doc_int(region.height, f"{prefix}.height")


class CoordParams(Params):
    coord_space: CoordSpace = "doc"
    coord_region: Region | None = None

    @model_validator(mode="after")
    def _validate_coord_space(self):
        if self.coord_space == "doc" and self.coord_region is not None:
            raise ValueError("coord_region requires coord_space='norm1000'")
        return self


class PlacementParams(Params):
    position: Position | None = None
    above: str | None = None
    below: str | None = None

    @model_validator(mode="after")
    def _validate_placement(self):
        if self.above is not None:
            _non_empty(self.above, "above")
        if self.below is not None:
            _non_empty(self.below, "below")
        if sum(value is not None for value in (self.position, self.above, self.below)) > 1:
            raise ValueError("pass at most one of position, above, or below")
        return self


def _validate_shape_geometry(
    kind: ShapeKind,
    rect: FloatRegion | None,
    from_point: Point | None,
    to_point: Point | None,
    stroke_color: Color | None,
    stroke_width: float,
    fill_color: Color | None,
    corner_radius: float | None,
    head_size: float | None,
) -> None:
    if kind == "rect":
        if rect is None or from_point is not None or to_point is not None:
            raise ValueError("rect requires rect and forbids from_point and to_point")
        if head_size is not None:
            raise ValueError("head_size is only valid for arrow")
    else:
        if from_point is None or to_point is None or rect is not None:
            raise ValueError("arrow requires from_point and to_point and forbids rect")
        if math.hypot(to_point.x - from_point.x, to_point.y - from_point.y) < 1e-6:
            raise ValueError("arrow requires distinct from_point and to_point")
        if fill_color is not None:
            raise ValueError("arrow does not support fill_color")
        if corner_radius:
            raise ValueError("corner_radius > 0 is only valid for rect")
    has_stroke = stroke_color is not None and stroke_width > 0.0
    if not has_stroke and fill_color is None:
        raise ValueError("shape requires a visible stroke or fill_color")


def _check_shape_doc_coords(
    rect: FloatRegion | None,
    from_point: Point | None,
    to_point: Point | None,
    prefix: str = "",
) -> None:
    if rect is not None:
        _check_doc_region(rect, f"{prefix}rect")
    if from_point is not None:
        _check_doc_int(from_point.x, f"{prefix}from_point.x")
        _check_doc_int(from_point.y, f"{prefix}from_point.y")
    if to_point is not None:
        _check_doc_int(to_point.x, f"{prefix}to_point.x")
        _check_doc_int(to_point.y, f"{prefix}to_point.y")


class ViewRegion(FloatRegion):
    label: Annotated[str, Field(min_length=1, max_length=64)] | None = None

    @model_validator(mode="after")
    def validate_label(self):
        if self.label is not None:
            _non_empty(self.label, "label")
        return self


class SampleColorParams(CoordParams):
    x: float
    y: float

    @model_validator(mode="after")
    def validate_point(self):
        if self.coord_space == "doc":
            _check_doc_int(self.x, "x")
            _check_doc_int(self.y, "y")
        return self


class RegionParams(CoordParams):
    region: FloatRegion | None = None

    @model_validator(mode="after")
    def validate_region(self):
        if self.coord_space == "doc" and self.region is not None:
            _check_doc_region(self.region, "region")
        return self


class FindColorParams(RegionParams):
    color: RGB
    tolerance: ChannelTolerance = 0
    limit: int = Field(10, ge=1, le=100, description="Maximum number of connected regions, largest first")


class AnalyzeParams(RegionParams):
    limit: int = Field(5, ge=1, le=100, description="Maximum number of frequent RGB colors to return")


class SnapshotParams(RegionParams):
    pass


class DiffParams(CoordParams):
    before: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$", description="Snapshot ID returned by canvas +snapshot")]
    allow_rect: FloatRegion | None = Field(None, description="Allowed change rectangle; changes outside fail the check")
    preserve_alpha: bool = Field(False, description="Fail if any pixel alpha value changed")
    threshold: ChannelTolerance = Field(
        0, description="Ignore channel differences up to this 8-bit tolerance. With --preserve-alpha, apply it only to RGB."
    )
    diff_preview: bool = Field(False, description="Write a highlighted difference PNG to the private views cache")

    @model_validator(mode="after")
    def validate_allow_rect(self):
        if self.coord_space == "doc" and self.allow_rect is not None:
            _check_doc_region(self.allow_rect, "allow_rect")
        return self


class ViewParams(RegionParams):
    max_size: Annotated[int, Field(ge=64, le=8192)] = 1024
    regions: Annotated[
        list[ViewRegion],
        Field(min_length=2, max_length=6, description="2..6 regions rendered into one contact-sheet PNG (mutually exclusive with region)"),
    ] | None = None
    grid: bool = False
    show_selection: bool = False
    backdrop: Backdrop = "transparent"

    @model_validator(mode="after")
    def validate_panels(self):
        if self.region is not None and self.regions is not None:
            raise ValueError("pass either region or regions, not both")
        if self.coord_space == "doc" and self.regions is not None:
            for idx, item in enumerate(self.regions):
                _check_doc_region(item, f"regions[{idx}]")
        return self


class LayerFillParams(PlacementParams):
    color: Color
    name: Annotated[str, Field(min_length=1)] = "Fill"
    use_selection: bool = Field(False, description="Fill only the current global selection. Requires a nonempty selection")

    @model_validator(mode="after")
    def validate_values(self):
        _non_empty(self.name, "name")
        return self


class LayerImportParams(CoordParams, PlacementParams):
    path: str
    name: str | None = None
    x: float = 0
    y: float = 0
    scale: Annotated[float, Field(gt=0)] = 1.0

    @model_validator(mode="after")
    def validate_import(self):
        require_absolute_path(self.path)
        if self.name is not None:
            _non_empty(self.name, "name")
        if self.coord_space == "doc":
            _check_doc_int(self.x, "x")
            _check_doc_int(self.y, "y")
        return self


class AdjustMonochromeParams(Params):
    name: Annotated[str, Field(min_length=1, description="Name of the new filter mask")] = "Monochrome"
    ignore_selection: bool = Field(False, description="Apply to the entire layer even when a selection exists")

    @model_validator(mode="after")
    def validate_name(self):
        _non_empty(self.name, "name")
        return self


class EffectParams(Params):
    name: str

    @model_validator(mode="after")
    def validate_name(self):
        _non_empty(self.name, "name")
        return self


class EnhanceParams(EffectParams):
    name: str = "Enhance"
    mode: Literal["auto", "backlight"] = Field("auto", description="Auto contrast and color, or backlight for midtones")
    strength: Annotated[float, Field(gt=0, le=1)] = 1.0


def _require_chromatic(color: str) -> str:
    _, saturation, _ = rgb_to_hsv(*bytes.fromhex(color[1:]))
    if saturation <= 0.1:
        raise ValueError("HSV saturation must be above 10% for hue matching")
    return color


ChromaticRGB = Annotated[RGB, AfterValidator(_require_chromatic)]


class ColorAreaParams(EffectParams, CoordParams):
    rect: FloatRegion | None = None
    use_selection: bool = Field(False, description="Restrict matching to the existing global selection")

    @model_validator(mode="after")
    def validate_area(self):
        if self.rect is not None:
            if self.use_selection:
                raise ValueError("choose rect or use_selection, not both")
            if self.coord_space == "doc":
                _check_doc_region(self.rect, "rect")
        return self


class ReplaceColorParams(ColorAreaParams):
    name: str = Field("Replace color", description="Patch layer name, used only when changed_pixels is positive")
    source_color: RGB
    target_color: RGB
    tolerance: ChannelTolerance = 0


class ColorRangeParams(ColorAreaParams):
    source_color: ChromaticRGB | None = Field(None, description="Match a #RRGGBB hue with HSV saturation above 10%")
    tolerance: Annotated[float, Field(gt=0, le=180, description="Hue tolerance in degrees")] = 15.0

    @model_validator(mode="after")
    def validate_match(self):
        if self.rect is None and self.source_color is None and not self.use_selection:
            raise ValueError("specify source_color, rect or use_selection")
        # Half the smallest positive float32 (2**-149) rounds to zero.
        if self.tolerance <= 2**-150:
            raise ValueError("tolerance is too small for float32 hue matching")
        return self


class RecolorParams(ColorRangeParams):
    name: str = Field("Recolor", description="Patch layer name, used only when changed_pixels is positive")
    source_color: ChromaticRGB = Field(description="Match a #RRGGBB hue with HSV saturation above 10%")
    target_color: ChromaticRGB = Field(description="Target #RRGGBB hue with HSV saturation above 10%, preserving shading")


class KeepColorParams(ColorRangeParams):
    name: str = "Keep color"


class RemoveBackgroundParams(EffectParams):
    name: str = "Cutout"
    color: RGB = Field("#FFFFFF", description="Solid background color as #RRGGBB")
    tolerance: Annotated[int, Field(ge=0, le=255, description="Maximum difference per RGB channel")] = 12


class LineArtParams(EffectParams):
    name: str = "Line art"
    paper: Annotated[int, Field(ge=1, le=255, description="Brightness at which paper becomes transparent")] = 245


class CropParams(CoordParams):
    x: Annotated[float, Field(ge=0, le=100000)] | None = None
    y: Annotated[float, Field(ge=0, le=100000)] | None = None
    width: Annotated[float, Field(gt=0, le=100000)] | None = None
    height: Annotated[float, Field(gt=0, le=100000)] | None = None
    aspect_ratio: str | None = None
    anchor: Anchor | None = Field(None, description="Only for aspect ratio crop, defaults to center in that mode")

    @model_validator(mode="after")
    def crop_shape(self):
        rectangle = (self.x, self.y, self.width, self.height)
        if self.aspect_ratio is None:
            if None in rectangle or self.anchor is not None:
                raise ValueError("rectangle crop requires x, y, width, height and no anchor")
            if self.coord_space == "doc":
                _check_doc_int(self.x, "x")
                _check_doc_int(self.y, "y")
                _check_doc_int(self.width, "width")
                _check_doc_int(self.height, "height")
        else:
            if any(value is not None for value in rectangle):
                raise ValueError("aspect_ratio and rectangle parameters are mutually exclusive")
            if self.coord_space != "doc" or self.coord_region is not None:
                raise ValueError("aspect_ratio crop does not support norm1000 or coord_region")
            try:
                w, h = (float(part) for part in self.aspect_ratio.split(":"))
                valid = (math.isfinite(w) and math.isfinite(h) and w > 0 and h > 0
                         and math.isfinite(w / h) and w / h > 0)
            except (ValueError, ZeroDivisionError):
                valid = False
            if not valid:
                raise ValueError('aspect_ratio must have two positive finite sides, such as "16:9"')
            if self.anchor is None:
                self.anchor = "center"
        return self


class ResizeCanvasParams(Params):
    width: Dimension
    height: Dimension
    anchor: Anchor = "center"

    @model_validator(mode="after")
    def target_area(self):
        if self.width * self.height > MAX_TARGET_PIXELS:
            raise ValueError(f"target exceeds {MAX_TARGET_PIXELS} pixels")
        return self


class ScaleParams(Params):
    width: Dimension | None = None
    height: Dimension | None = None
    strategy: str = "Bicubic"

    @model_validator(mode="after")
    def dimensions(self):
        if self.width is None and self.height is None:
            raise ValueError("pass width, height, or both")
        if self.width is not None and self.height is not None and self.width * self.height > MAX_TARGET_PIXELS:
            raise ValueError(f"target exceeds {MAX_TARGET_PIXELS} pixels")
        return self


class OrientParams(Params):
    degrees: Annotated[float, Field(ge=-360, le=360)] | None = None
    flip: Literal["horizontal", "vertical"] | None = None

    @model_validator(mode="after")
    def validate_orient(self):
        if (self.degrees is None) == (self.flip is None):
            raise ValueError("pass exactly one of degrees or flip")
        if self.degrees == 0:
            raise ValueError("degrees must not be zero")
        return self


class RetouchPixelateParams(CoordParams, PlacementParams):
    rect: FloatRegion
    style: Literal["mosaic", "blur"] = "mosaic"
    block_size: Annotated[int, Field(ge=2, le=256)] | None = None
    blur_radius: Annotated[float, Field(ge=1, le=200)] | None = None
    feather: Annotated[float, Field(ge=0, le=200)] = 0.0
    sample_merged: bool = False
    name: str = "Pixelate"

    @model_validator(mode="after")
    def validate_pixelate(self):
        _non_empty(self.name, "name")
        if self.style == "mosaic" and self.blur_radius is not None:
            raise ValueError("blur_radius is only valid when style is 'blur'")
        if self.style == "blur" and self.block_size is not None:
            raise ValueError("block_size is only valid when style is 'mosaic'")
        if self.coord_space == "doc":
            _check_doc_region(self.rect, "rect")
        return self


class AnnotateSpotlightParams(CoordParams, PlacementParams):
    rect: FloatRegion = Field(description="Rectangle to keep at its original brightness")
    dim_color: Color = Field("#00000099", description="Overlay outside the rectangle in #RRGGBB or #RRGGBBAA")
    stroke_color: Color = "#FFD54F"
    stroke_width: Annotated[float, Field(ge=0, le=100, description="Outside stroke in pixels, 0 to disable")] = 3.0
    name: str = "Spotlight"

    @model_validator(mode="after")
    def validate_spotlight(self):
        _non_empty(self.name, "name")
        if self.coord_space == "doc":
            _check_doc_region(self.rect, "rect")
        return self


class AnnotateMagnifyParams(CoordParams, PlacementParams):
    rect: FloatRegion = Field(description="Source rectangle in the visible composite")
    scale: Annotated[float, Field(gt=1, le=100000, description="Magnification factor")] = 2.0
    x: float | None = Field(None, description="Left edge of the inset including its border, paired with y")
    y: float | None = Field(None, description="Top edge of the inset including its border, paired with x")
    border_width: Annotated[int, Field(ge=0, le=100, description="White border in pixels, 0 to disable")] = 3
    name: str = "Magnified detail"

    @model_validator(mode="after")
    def validate_magnify(self):
        _non_empty(self.name, "name")
        if (self.x is None) != (self.y is None):
            raise ValueError("pass x and y together or omit both for automatic placement")
        if self.coord_space == "doc":
            _check_doc_region(self.rect, "rect")
            if self.x is not None:
                _check_doc_int(self.x, "x")
                _check_doc_int(self.y, "y")
        return self


class AnnotateTextParams(CoordParams, PlacementParams):
    text: str
    x: float
    y: float
    anchor: Anchor = "top_left"
    align: Literal["left", "center", "right"] = "left"
    max_width: Annotated[float, Field(gt=0)] | None = None
    font_family: str | None = None
    font_size: Annotated[float, Field(ge=6, le=500)] = 32.0
    bold: bool = False
    color: Color = "#FFFFFF"
    stroke_color: Color | None = None
    stroke_width: Annotated[float, Field(ge=0, le=64)] = 0.0
    background_color: Color | None = None
    padding: Annotated[int, Field(ge=0, le=200)] = 10
    corner_radius: Annotated[int, Field(ge=0, le=200)] = 6
    name: str = "Text"

    @model_validator(mode="after")
    def validate_text(self):
        _non_empty(self.text, "text")
        _non_empty(self.name, "name")
        if self.font_family is not None:
            _non_empty(self.font_family, "font_family")
        if (self.stroke_color is not None) != (self.stroke_width > 0.0):
            raise ValueError("stroke_color and positive stroke_width must be provided together")
        if self.coord_space == "doc":
            _check_doc_int(self.x, "x")
            _check_doc_int(self.y, "y")
        return self


class ShapeItem(Params):
    kind: ShapeKind
    rect: FloatRegion | None = None
    from_point: Point | None = None
    to_point: Point | None = None
    stroke_color: Color | None = DEFAULT_STROKE_COLOR
    stroke_width: Annotated[float, Field(ge=0, le=100)] = DEFAULT_STROKE_WIDTH
    fill_color: Color | None = None
    dash: bool = False
    corner_radius: Annotated[float, Field(ge=0, le=500)] = DEFAULT_CORNER_RADIUS
    head_size: Annotated[float, Field(ge=2, le=200)] | None = Field(
        None, description="Only for arrow, defaults to 16.0 in that mode",
    )

    @model_validator(mode="after")
    def validate_item(self):
        _validate_shape_geometry(
            self.kind,
            self.rect,
            self.from_point,
            self.to_point,
            self.stroke_color,
            self.stroke_width,
            self.fill_color,
            self.corner_radius,
            self.head_size,
        )
        if self.kind == "arrow" and self.head_size is None:
            self.head_size = DEFAULT_HEAD_SIZE
        return self


class AnnotateShapeParams(CoordParams, PlacementParams):
    kind: ShapeKind | None = None
    rect: FloatRegion | None = None
    from_point: Point | None = None
    to_point: Point | None = None
    stroke_color: Color | None = None
    stroke_width: Annotated[float, Field(ge=0, le=100)] | None = None
    fill_color: Color | None = None
    dash: bool = False
    corner_radius: Annotated[float, Field(ge=0, le=500)] | None = None
    head_size: Annotated[float, Field(ge=2, le=200)] | None = None
    items: Annotated[list[ShapeItem], Field(min_length=1)] | None = None
    name: str = "Shape"

    @model_validator(mode="after")
    def validate_shape(self):
        _non_empty(self.name, "name")
        if (self.kind is not None) == (self.items is not None):
            raise ValueError("pass either kind or items, not both or neither")
        if self.items is not None:
            if (any(v is not None for v in (
                self.rect, self.from_point, self.to_point,
                self.stroke_color, self.stroke_width, self.fill_color,
                self.corner_radius, self.head_size,
            )) or self.dash is not False):
                raise ValueError("items mode forbids top-level single-shape fields")
            if self.coord_space == "doc":
                for idx, item in enumerate(self.items):
                    _check_shape_doc_coords(
                        item.rect, item.from_point, item.to_point, f"items[{idx}].",
                    )
            return self
        _validate_shape_geometry(
            self.kind,
            self.rect,
            self.from_point,
            self.to_point,
            DEFAULT_STROKE_COLOR if self.stroke_color is None else self.stroke_color,
            DEFAULT_STROKE_WIDTH if self.stroke_width is None else self.stroke_width,
            self.fill_color,
            self.corner_radius,
            self.head_size,
        )
        if self.coord_space == "doc":
            _check_shape_doc_coords(self.rect, self.from_point, self.to_point)
        return self


class UndoParams(Params):
    steps: Annotated[int, Field(ge=1, le=50)] = 1


class SchemaListParams(Params):
    full: bool = Field(False, description="Include full JSON Schema params for every mounted command")


class SchemaInspectParams(Params):
    domain: str
    command: str


class FilePathParams(Params):
    path: str

    @model_validator(mode="after")
    def absolute_path(self):
        require_absolute_path(self.path)
        return self


class FileExportParams(FilePathParams):
    path: str = Field(description="Absolute path ending in .png, .jpg or .jpeg")
    overwrite: bool = Field(default=False, description="Allow replacing an existing export destination")
    fast_png: bool = Field(default=False, description="Use lossless PNG compression level 1 for faster export. "
                           "Files may be larger.")

    @model_validator(mode="after")
    def export_format(self):
        validate_export_format(self.path, self.fast_png)
        return self


class FileSaveCopyParams(FilePathParams):
    path: str = Field(description="Absolute destination path ending in .kra (must not exist)")

    @model_validator(mode="after")
    def kra_format(self):
        validate_kra_path(self.path)
        return self


class GlobalOptions(Params):
    doc: TargetIdentifier | None = None
    layer: TargetIdentifier | None = None
    doc_info: bool = False
    dry_run: bool = False
    jq: str | None = None
    timeout: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 60


class SkillInstallParams(Params):
    target: SkillTarget | None = Field(
        default=None,
        description="Use agents (.agents/skills) or claude (.claude/skills). Defaults to agents",
    )
    scope: SkillScope | None = Field(
        default=None,
        description="Use project for the current project or global for the home directory. Defaults to project",
    )
    dest: str | None = Field(
        default=None,
        description="Parent directory for krita-relay/. Use instead of --target and --scope",
    )
    force: bool = Field(
        default=False,
        description="Replace an existing skill symlink or customized skill directory",
    )

    @model_validator(mode="after")
    def _validate_target(self):
        if self.dest is not None:
            _non_empty(self.dest, "dest")
            if self.target is not None or self.scope is not None:
                raise ValueError("dest cannot be combined with target or scope")
        else:
            if self.target is None:
                self.target = "agents"
            if self.scope is None:
                self.scope = "project"
        return self
