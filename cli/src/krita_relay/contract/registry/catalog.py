"""Public CLI commands and their parameter schemas."""
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import Params


@cache
def _model_schema(model: type["Params"]) -> dict:
    """Shared read-only template. Copy before exposing or applying configuration."""
    return model.model_json_schema()


@dataclass(frozen=True)
class Command:
    domain: str
    command: str
    argv: tuple[str, ...]
    summary: str
    model_name: str
    side_effect: bool = False
    forbidden_options: tuple[str, ...] = ()

    @property
    def model(self) -> type["Params"]:
        # Parameterless catalog queries only need the command metadata.
        from . import models

        return getattr(models, self.model_name)

    def summary_schema(self):
        return {
            "domain": self.domain,
            "command": self.command,
            "argv": list(self.argv),
            "summary": self.summary,
            "risk": "write" if self.side_effect else "read",
            "forbidden_options": list(self.forbidden_options),
            "side_effect": self.side_effect,
        }

    def schema(self):
        from copy import deepcopy

        return {
            **self.summary_schema(),
            "params": deepcopy(_model_schema(self.model)),
        }


CATALOG = (
    Command("cli", "status", ("status",), "Inspect bridge and optional document state", "EmptyParams"),
    Command("cli", "batch", ("batch",), "Run validated steps on one document, stopping at the first error",
            "BatchParams", side_effect=True, forbidden_options=("layer",)),
    Command("cli", "doctor", ("doctor",), "Check the KritaRelay Bridge connection, versions and permissions",
            "EmptyParams", forbidden_options=("doc", "layer")),
    Command("cli", "setup", ("setup",), "Install KritaRelay Bridge and the krita-relay agent skill", "SkillInstallParams",
            side_effect=True, forbidden_options=("doc", "layer")),
    Command("bridge", "install", ("bridge", "install"), "Install only KritaRelay Bridge",
            "EmptyParams", side_effect=True, forbidden_options=("doc", "layer")),
    Command("skill", "install", ("skill", "install"), "Install only the krita-relay agent skill",
            "SkillInstallParams", side_effect=True, forbidden_options=("doc", "layer")),
    Command("schema", "list", ("schema",), "List mounted commands (pass --full for all parameter schemas)", "SchemaListParams"),
    Command("schema", "inspect", ("schema", "<domain>", "+<shortcut>"), "Inspect a command schema", "SchemaInspectParams"),
    Command("file", "+open", ("file", "+open"), "Open an image and attach a visible view", "FilePathParams",
            side_effect=True, forbidden_options=("doc", "layer")),
    Command("file", "+export", ("file", "+export"), "Export the selected document to PNG or JPEG", "FileExportParams",
            side_effect=True, forbidden_options=("layer",)),
    Command("file", "+save-copy", ("file", "+save-copy"),
            "Save an editable layered .kra copy without modifying the open document", "FileSaveCopyParams",
            side_effect=True, forbidden_options=("layer",)),
    Command("undo", "+undo", ("undo", "+undo"), "Undo native operations on the document", "UndoParams",
            side_effect=True, forbidden_options=("layer",)),
    Command("undo", "+redo", ("undo", "+redo"), "Redo native operations on the document", "UndoParams",
            side_effect=True, forbidden_options=("layer",)),
    Command("canvas", "+view", ("canvas", "+view"),
            "Render the canvas or isolated layer to a cached PNG with optional grid and overlays", "ViewParams"),
    Command("canvas", "+sample-color", ("canvas", "+sample-color"),
            "Read a pixel's native RGBA values and #RRGGBB from the canvas or one layer", "SampleColorParams"),
    Command("canvas", "+find-color", ("canvas", "+find-color"),
            "Locate connected regions of a color on the canvas or one layer", "FindColorParams"),
    Command("canvas", "+analyze", ("canvas", "+analyze"),
            "Measure brightness, contrast, visible coverage and frequent colors", "AnalyzeParams"),
    Command("canvas", "+snapshot", ("canvas", "+snapshot"),
            "Save a temporary native-pixel snapshot of the composite or one layer for comparison", "SnapshotParams"),
    Command("canvas", "+diff", ("canvas", "+diff"),
            "Compare the live canvas or layer against a snapshot and check bounds and alpha", "DiffParams"),
    Command("layer", "+fill", ("layer", "+fill"), "Create a solid-color fill layer (full canvas by default)",
            "LayerFillParams", side_effect=True, forbidden_options=("layer",)),
    Command("layer", "+import", ("layer", "+import"), "Import an image file as a new paint layer",
            "LayerImportParams", side_effect=True, forbidden_options=("layer",)),
    Command("layer", "+remove-background", ("layer", "+remove-background"),
            "Remove an edge-connected solid background on a new layer", "RemoveBackgroundParams", side_effect=True),
    Command("layer", "+line-art", ("layer", "+line-art"),
            "Extract dark ink from light paper as transparent black line art", "LineArtParams", side_effect=True),
    Command("adjust", "+monochrome", ("adjust", "+monochrome"),
            "Make the current selection or layer black and white with a filter mask", "AdjustMonochromeParams",
            side_effect=True),
    Command("adjust", "+enhance", ("adjust", "+enhance"),
            "Enhance a photo automatically or lift backlit midtones", "EnhanceParams", side_effect=True),
    Command("adjust", "+recolor", ("adjust", "+recolor"),
            "Shift hue while preserving shading and alpha, covering only changed pixels", "RecolorParams", side_effect=True),
    Command("adjust", "+replace-color", ("adjust", "+replace-color"),
            "Replace RGB matches while preserving alpha, covering only changed pixels", "ReplaceColorParams", side_effect=True),
    Command("adjust", "+keep-color", ("adjust", "+keep-color"),
            "Desaturate everything on the layer except a color or region", "KeepColorParams", side_effect=True),
    Command("geometry", "+crop", ("geometry", "+crop"), "Crop the whole document by rectangle or aspect ratio",
            "CropParams", side_effect=True, forbidden_options=("layer",)),
    Command("geometry", "+resize-canvas", ("geometry", "+resize-canvas"),
            "Resize the whole document canvas without resampling", "ResizeCanvasParams",
            side_effect=True, forbidden_options=("layer",)),
    Command("geometry", "+scale", ("geometry", "+scale"), "Resample the whole document",
            "ScaleParams", side_effect=True, forbidden_options=("layer",)),
    Command("geometry", "+orient", ("geometry", "+orient"), "Rotate or flip the whole document",
            "OrientParams", side_effect=True, forbidden_options=("layer",)),
    Command("retouch", "+pixelate", ("retouch", "+pixelate"),
            "Apply mosaic or Gaussian blur to a rectangle on a new patch layer", "RetouchPixelateParams",
            side_effect=True),
    Command("annotate", "+text", ("annotate", "+text"),
            "Render text with an optional outline and background", "AnnotateTextParams",
            side_effect=True, forbidden_options=("layer",)),
    Command("annotate", "+shape", ("annotate", "+shape"),
            "Draw rectangles and arrows individually or in a batch", "AnnotateShapeParams",
            side_effect=True, forbidden_options=("layer",)),
    Command("annotate", "+spotlight", ("annotate", "+spotlight"),
            "Dim the canvas outside a highlighted rectangle on one layer", "AnnotateSpotlightParams",
            side_effect=True, forbidden_options=("layer",)),
    Command("annotate", "+magnify", ("annotate", "+magnify"),
            "Add a magnified inset from the visible canvas on one layer", "AnnotateMagnifyParams",
            side_effect=True, forbidden_options=("layer",)),
)


def mounted():
    return CATALOG


def lookup(domain, command):
    return next((entry for entry in CATALOG
                 if (entry.domain, entry.command) == (domain, command)), None)
