"""Read bridge startup settings without CLI dependencies."""
from __future__ import annotations

import re

from .protocol import config_dir

_LEGACY_UNSUPPORTED = (
    "This Krita Python has no tomllib. Configure bridge_queue_limit "
    "as a positive decimal integer under an exact [request] "
    "table. This fallback accepts only simple unquoted tables and scalar "
    "settings; use a Krita build with Python 3.11+ for full TOML syntax"
)


def _read_config_text() -> str | None:
    path = config_dir() / "config.toml"
    if not path.exists():
        return None
    return path.read_text("utf-8")


def bridge_queue_limit() -> int:
    source = _read_config_text()
    if source is None:
        return 8
    try:
        import tomllib
    except ImportError:
        value = _legacy_queue_limit(source)
    else:
        request = tomllib.loads(source).get("request", {})
        if not isinstance(request, dict):
            raise ValueError("request must be a TOML table")
        value = request.get("bridge_queue_limit", 8)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("request.bridge_queue_limit must be a positive integer")
    return value


def _legacy_queue_limit(source: str):
    # Krita can embed Python <3.11, which has no tomllib. Only simple unquoted
    # tables and scalar values are consumed here; full TOML remains the CLI's contract.
    section, value = "", None
    unsupported = _LEGACY_UNSUPPORTED
    for line in source.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if re.fullmatch(r"\[[A-Za-z_][A-Za-z0-9_-]*\]", line):
            section = line
            continue
        assignment = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*([+\-0-9A-Za-z_.]+)", line)
        if assignment is None:
            raise ValueError(unsupported)
        key, raw = assignment.groups()
        if key != "bridge_queue_limit":
            continue
        if section != "[request]":
            raise ValueError(unsupported)
        if value is not None:
            raise ValueError("request.bridge_queue_limit is defined more than once")
        value = _parse_legacy_int(raw, unsupported)
    return value if value is not None else 8


def _parse_legacy_int(raw: str, unsupported: str) -> int:
    if not re.fullmatch(r"[+]?(?:0|[1-9](?:_?[0-9])*)", raw):
        raise ValueError(f"request.bridge_queue_limit must be a positive decimal integer; {unsupported}")
    return int(raw.replace("_", ""))
