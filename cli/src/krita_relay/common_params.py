"""Recognize a narrow subset of valid requests without importing the model library.

Return None for anything outside it. Only the regular models diagnose invalid
input. Tests compare the option metadata and normalized requests to those models.
"""
import math

from .contract.registry.file_paths import require_absolute_path, validate_export_format


FIELDS = {
    "EmptyParams": (),
    "UndoParams": (("--steps", "integer", "steps (default: 1)"),),
    "BatchParams": (("--steps", "array", "Ordered JSON steps on one document. Only the first step may open a file"),),
    "SampleColorParams": (
        ("--coord-space", "string", "coord space (default: doc)"),
        ("--coord-region", None, "coord region"),
        ("--x", "number", "x"),
        ("--y", "number", "y"),
    ),
    "FileExportParams": (
        ("--path", "string", "Absolute path ending in .png, .jpg or .jpeg"),
        ("--overwrite", "boolean", "Allow replacing an existing export destination (default: False)"),
        ("--fast-png", "boolean", "Use lossless PNG compression level 1 for faster export. "
         "Files may be larger. (default: False)"),
    ),
}
VALUE_OPTIONS = frozenset(flag for fields in FIELDS.values() for flag, kind, _ in fields if kind != "boolean")


def _target(value):
    if value is None:
        return True
    if not isinstance(value, str) or not value.strip():
        return False
    # The model's pattern rejects unpaired surrogates. Let it diagnose them.
    if not value.isascii():
        value.encode("utf-8")
    return True


def _sample(params):
    if not isinstance(params, dict) or params.keys() - {"x", "y", "coord_space"}:
        return None
    x, y = params.get("x"), params.get("y")
    if params.get("coord_space", "doc") != "doc":
        return None
    # Restrict the conversion to exact document coordinates. JSON booleans are not numbers.
    if any(type(v) not in (int, float) or not -2**53 < v < 2**53 or not float(v).is_integer() for v in (x, y)):
        return None
    return dict(coord_space="doc", coord_region=None, x=float(x), y=float(y))


def _sample_batch(steps):
    if not isinstance(steps, list) or not steps:
        return None
    normalized = []
    for step in steps:
        if (not isinstance(step, dict) or step.keys() - {"domain", "command", "layer", "params"}
                or (step.get("domain"), step.get("command")) != ("canvas", "+sample-color")
                or not _target(step.get("layer"))):
            return None
        params = _sample(step.get("params"))
        if params is None:
            return None
        normalized.append(dict(domain="canvas", command="+sample-color", params=params, layer=step.get("layer")))
    return {"steps": normalized}


def _normalize(model, params):
    if model == "EmptyParams":
        return {}
    if model == "SampleColorParams":
        return _sample(params)
    if model == "BatchParams":
        return _sample_batch(params.get("steps"))
    if model == "UndoParams":
        steps = params.get("steps", 1)
        return {"steps": steps} if 1 <= steps <= 50 else None
    if model == "FileExportParams":
        path = params.get("path", "")
        require_absolute_path(path)
        validate_export_format(path, params.get("fast_png", False))
        export = {"path": path, "overwrite": params.get("overwrite", False)}
        if params.get("fast_png"):
            export["fast_png"] = True
        return export
    return None


def prepare(entry, values, params):
    """Only called for parsed CLI arguments, never for raw batch step parameters."""
    doc, layer, jq = values.get("doc"), values.get("layer"), values.get("jq")
    if not _target(doc) or not _target(layer) or (jq is not None and not jq.isascii()):
        return None
    if values.get("doc_info") and doc is None and entry.command != "status":
        return None
    if any(values.get(key) is not None for key in entry.forbidden_options):
        return None
    timeout = None
    if "timeout" in values:
        timeout = float(values["timeout"])
        if not math.isfinite(timeout) or timeout <= 0:
            return None
    normalized = _normalize(entry.model_name, params)
    if normalized is None:
        return None
    options = dict(doc=doc, layer=layer, doc_info=values.get("doc_info", False),
                   dry_run=values.get("dry_run", False), jq=jq, timeout=timeout)
    return options, normalized
