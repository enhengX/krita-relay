"""File checks shared by model validation and lightweight CLI requests."""
import os
from pathlib import Path


def require_absolute_path(value: str) -> None:
    if "\0" in value or not Path(value).is_absolute():
        raise ValueError("path must be absolute")


def validate_export_format(path: str, fast_png: bool) -> None:
    suffix = os.path.splitext(path)[1].lower()
    if suffix not in {".png", ".jpg", ".jpeg"}:
        raise ValueError("export path must end in .png, .jpg or .jpeg")
    if fast_png and suffix != ".png":
        raise ValueError("fast_png requires a .png export path")


def validate_kra_path(path: str) -> None:
    if os.path.splitext(path)[1].lower() != ".kra":
        raise ValueError("save-copy path must end in .kra")
