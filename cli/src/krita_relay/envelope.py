from __future__ import annotations

import re
from krita_relay.contract.wire.protocol import INVALID_PARAMS, OpError


class DetailedOpError(OpError):
    def __init__(self, code: str, message: str, *, details: dict | None = None):
        super().__init__(code, message)
        self.details = details


def jq_path(expression: str | None):
    if expression is None:
        return None
    if expression == ".":
        return []
    if not re.fullmatch(r"\.[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", expression):
        raise OpError(INVALID_PARAMS, "--jq accepts only dot-separated field paths")
    return expression[1:].split(".")


def success(domain, command, request_id, result, projection=None):
    for key in projection or []:
        result = result.get(key) if isinstance(result, dict) else None
    return {"ok": True, "domain": domain, "command": command, "request_id": request_id,
            "result": result}


def failure(domain, command, request_id, error):
    payload = {"code": error.code, "message": error.message}
    details = getattr(error, "details", None)
    if details is not None:
        payload["details"] = details
    return {"ok": False, "domain": domain, "command": command, "request_id": request_id,
            "error": payload}
