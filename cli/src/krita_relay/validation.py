"""Validate command parameters and global options before dispatch."""
from pydantic import ValidationError

from krita_relay.contract.registry.catalog import lookup
from krita_relay.contract.wire import protocol


def format_validation_error(error) -> str:
    return "; ".join(
        ".".join(str(part) for part in item["loc"]) + ": " + item["msg"]
        for item in error.errors(include_url=False)
    )


def validate_command(entry, params, options, *, view_max_size=None):
    for name in entry.forbidden_options:
        if options.get(name) is not None or (name == "doc" and options.get("doc_info")):
            raise protocol.OpError(protocol.INVALID_PARAMS, f"--{name} is not allowed for this command")
    if (entry.domain, entry.command) == ("canvas", "+view") and view_max_size is not None:
        params.setdefault("max_size", view_max_size)
    normalized = entry.model.model_validate(params).model_dump()
    if entry.domain == "retouch" and options.get("layer") is not None and normalized["sample_merged"]:
        raise protocol.OpError(protocol.INVALID_PARAMS, "--sample-merged cannot be combined with --layer")
    if (entry.domain, entry.command) == ("cli", "batch"):
        _validate_steps(normalized["steps"], options, view_max_size)
    return normalized


def _validate_steps(steps, options, view_max_size):
    for index, step in enumerate(steps, 1):
        entry = lookup(step["domain"], step["command"])
        if entry is None:
            raise protocol.OpError(protocol.INVALID_PARAMS, f"Batch step {index}: unknown command in {step['domain']}")
        if entry.domain == "file" and entry.command == "+open" and index != 1:
            raise protocol.OpError(protocol.INVALID_PARAMS, "Only the first batch step may open a document")
        try:
            step["params"] = validate_command(entry, step["params"], {**options, "layer": step["layer"]},
                                              view_max_size=view_max_size)
        except ValidationError as exc:
            raise protocol.OpError(protocol.INVALID_PARAMS, f"Batch step {index}: {format_validation_error(exc)}") from None
        except protocol.OpError as exc:
            raise protocol.OpError(exc.code, f"Batch step {index}: {exc.message}") from None
