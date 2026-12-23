import pytest

from krita_relay import kernel
from krita_relay.contract.wire import protocol
from krita_relay.contract.registry.catalog import lookup


class FilterPeer:
    def call(self, operation, params):
        assert operation == "filter.create_mask"
        self.params = params
        return {"document_id": params["document_id"], "undo_steps": 1}


@pytest.mark.parametrize("params,expected", [
    ({}, {"name": "Monochrome", "use_selection": True}),
    ({"name": "Whole layer", "ignore_selection": True}, {"name": "Whole layer", "use_selection": False}),
])
def test_monochrome_uses_existing_selection_by_default(params, expected):
    bridge = FilterPeer()
    values = lookup("adjust", "+monochrome").model.model_validate(params).model_dump()
    result = kernel.execute("adjust", "+monochrome", values, request_id="test", deadline_mono=protocol.monotonic() + 5,
                            config={}, options={"doc": "d", "layer": "photo"}, client=bridge)
    assert bridge.params == {"document_id": "d", "layer": "photo", **expected}
    assert result["undo_steps"] == 1
