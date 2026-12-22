"""Validate command parameters and global options before dispatch."""
from krita_relay.contract.wire import protocol


def format_validation_error(error) -> str:
    return "; ".join(
        ".".join(str(part) for part in item["loc"]) + ": " + item["msg"]
        for item in error.errors(include_url=False)
    )


def validate_command(entry, params, options):
    for name in entry.forbidden_options:
        if options.get(name) is not None or (name == "doc" and options.get("doc_info")):
            raise protocol.OpError(protocol.INVALID_PARAMS, f"--{name} is not allowed for this command")
    normalized = entry.model.model_validate(params).model_dump()
    if entry.domain == "retouch" and options.get("layer") is not None and normalized["sample_merged"]:
        raise protocol.OpError(protocol.INVALID_PARAMS, "--sample-merged cannot be combined with --layer")
    return normalized
