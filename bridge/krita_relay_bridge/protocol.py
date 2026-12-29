"""Standard-library-only JSON Lines contract. Generated bridge copies must match."""
from __future__ import annotations

import getpass
import json
import math
import os
import re
import sys
import time
from pathlib import Path

PROTOCOL_VERSION = 1
DOCUMENT_ID = re.compile(r"doc-[0-9a-f]{32}-[0-9]+")
# Windows Python <3.13 used GetTickCount64 for monotonic(), while newer
# versions use QPC. Both endpoints must use the same clock for wire deadlines.
monotonic = time.perf_counter if sys.platform == "win32" else time.monotonic
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
WRITE_OPS = frozenset({
    "doc.crop", "doc.resize_canvas", "doc.scale", "doc.rotate", "doc.mirror",
    "filter.create_mask", "node.create", "node.create_patch", "undo.undo", "undo.redo", "fill.create",
    "doc.open", "doc.export", "doc.save_copy", "annotate.render",
})
WIRE_OPS = WRITE_OPS | {"hello", "status", "doc.info", "doc.render", "node.read_pixels", "undo.state"}
KRITA_NOT_CONNECTED = "KRITA_NOT_CONNECTED"
PROTOCOL_MISMATCH = "PROTOCOL_MISMATCH"
BUSY = "BUSY"
NO_DOCUMENT = "NO_DOCUMENT"
DOCUMENT_CLOSED = "DOCUMENT_CLOSED"
NODE_NOT_FOUND = "NODE_NOT_FOUND"
INVALID_PARAMS = "INVALID_PARAMS"
UNSUPPORTED_OPERATION = "UNSUPPORTED_OPERATION"
OPERATION_FAILED = "OPERATION_FAILED"
TIMEOUT = "TIMEOUT"
STALE_SOURCE = "STALE_SOURCE"
_DETAIL_REASONS = frozenset({"modal_open", "queue_full"})


class OpError(Exception):
    def __init__(self, code: str, message: str, *, details: dict | None = None):
        self.code, self.message, self.details = code, message, details
        super().__init__(f"{code}: {message}")


def write_details(raw, *, fallback="unknown", phase="execute", document_id=None) -> dict:
    """Filter remote write evidence and default to uncertainty on malformed data."""
    d = raw if isinstance(raw, dict) else {}
    outcome = d.get("outcome")
    ids = d.get("created_uuids", [])
    steps = d.get("confirmed_undo_steps", 0)
    pending = d.get("last_action_unknown", outcome == "unknown")
    unavailable = d.get("undo_steps_unknown", outcome == "unknown")
    if (outcome not in ("not_applied", "partial", "applied", "unknown")
            or not isinstance(ids, list) or len(ids) > 2
            or not all(isinstance(v, str) and re.fullmatch(
                r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", v) for v in ids)
            or type(steps) is not int or not 0 <= steps <= 50
            or type(pending) is not bool or type(unavailable) is not bool
            or (outcome == "not_applied" and (ids or steps or pending))
            or (outcome == "unknown" and not pending)):
        outcome, ids, steps = fallback, [], 0
        pending = unavailable = fallback == "unknown"
    label = d.get("phase")
    if isinstance(label, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,47}", label):
        phase = label
    doc = next((v for v in (d.get("document_id"), document_id)
                if isinstance(v, str) and DOCUMENT_ID.fullmatch(v)), None)
    details = dict(outcome=outcome, phase=phase, document_id=doc, created_uuids=list(ids),
                   confirmed_undo_steps=steps, last_action_unknown=pending,
                   undo_steps_unknown=unavailable)
    reason = d.get("reason")
    if isinstance(reason, str) and reason in _DETAIL_REASONS:
        details["reason"] = reason
    return details


def _expand_path(raw) -> Path:
    try:
        return Path(raw).expanduser().absolute()
    except RuntimeError as exc:
        raise OpError(INVALID_PARAMS, f"Invalid path {raw!r}: {exc}") from None


def config_dir() -> Path:
    default = (Path(os.environ.get("APPDATA", Path.home())) / "krita-relay"
               if sys.platform == "win32" else Path.home() / ".config" / "krita-relay")
    return _expand_path(os.environ.get("KRITA_RELAY_CONFIG_DIR", default))


def cache_dir() -> Path:
    default = (Path(os.environ.get("LOCALAPPDATA", Path.home())) / "krita-relay" / "cache"
               if sys.platform == "win32" else Path.home() / ".cache" / "krita-relay")
    return _expand_path(os.environ.get("KRITA_RELAY_CACHE_DIR", default))


def discovery_path() -> Path:
    return config_dir() / "bridge.json"


def socket_address() -> str:
    if sys.platform == "win32":
        return "krita-relay-" + getpass.getuser()
    return str(Path(os.environ["XDG_RUNTIME_DIR"]) / "krita-relay.sock"
               if os.environ.get("XDG_RUNTIME_DIR") else cache_dir() / "run" / "krita-relay.sock")


def validate_deadline(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise OpError(INVALID_PARAMS, "deadline_mono must be a finite monotonic timestamp in seconds")
    return float(value)


def remaining(deadline_mono: float) -> float:
    budget = deadline_mono - monotonic()
    if budget <= 0:
        raise OpError(TIMEOUT, "The request deadline expired; observe before repeating an edit")
    return budget


def request(req_id, op: str, params: dict, deadline_mono: float) -> dict:
    return {"id": req_id, "op": op, "params": params, "deadline_mono": deadline_mono}


def success(req_id, result: dict) -> dict:
    return {"id": req_id, "ok": True, "result": result}


def failure(req_id, code: str, message: str, *, details: dict | None = None) -> dict:
    error = {"code": code, "message": message}
    if details is not None:
        error["details"] = write_details(details)
    return {"id": req_id, "ok": False, "error": error}


def encode(message: dict) -> bytes:
    return (json.dumps(message, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def decode(line: bytes | str) -> dict:
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ValueError("a JSON object is required")
    return message
