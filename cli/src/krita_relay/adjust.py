"""Photo adjustments and native monochrome masks."""
from krita_relay.contract.wire import protocol


def execute(command, params, *, bridge, target, layer, deadline_mono):
    if command != "+monochrome":
        from .effects import apply_effect
        return apply_effect(command, params, bridge, target, layer, deadline_mono)
    protocol.remaining(deadline_mono)
    result = bridge.call("filter.create_mask", {
        **target,
        "layer": layer,
        "name": params["name"],
        "use_selection": not params["ignore_selection"],
    })
    return {**result, "summary": f"Added a {params['name']} filter mask"}
