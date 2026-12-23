"""Standard-library-only JSON Lines contract. Generated bridge copies must match."""
from __future__ import annotations

import getpass
import json
import math
import os
import sys
import time
from pathlib import Path

PROTOCOL_VERSION = 1
# Windows Python <3.13 used GetTickCount64 for monotonic(), while newer
# versions use QPC. Both endpoints must use the same clock for wire deadlines.
monotonic = time.perf_counter if sys.platform == "win32" else time.monotonic
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
WRITE_OPS = frozenset({
    "doc.crop", "doc.resize_canvas", "doc.scale", "doc.rotate", "doc.mirror",
    "filter.create_mask", "node.create", "undo.undo", "undo.redo", "fill.create",
    "doc.open", "doc.export", "annotate.render",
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


class OpError(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(f"{code}: {message}")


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


def failure(req_id, code: str, message: str) -> dict:
    return {"id": req_id, "ok": False, "error": {"code": code, "message": message}}


def encode(message: dict) -> bytes:
    return (json.dumps(message, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def decode(line: bytes | str) -> dict:
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ValueError("a JSON object is required")
    return message
