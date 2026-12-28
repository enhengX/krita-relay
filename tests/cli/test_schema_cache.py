"""Repeated schema queries share only immutable model metadata."""
from collections import Counter
import json

import pytest

from krita_relay import app
from krita_relay.contract.registry import catalog
from krita_relay.contract.wire import protocol


pytestmark = pytest.mark.usefixtures("runtime_env")


def _query(capsys, *argv):
    assert app.main(["schema", *argv]) == 0
    return json.loads(capsys.readouterr().out)["result"]


def test_full_and_individual_schemas_generate_each_model_once(capsys, monkeypatch):
    from pydantic import BaseModel

    catalog._model_schema.cache_clear()
    calls = Counter()
    generate = BaseModel.model_json_schema.__func__

    def counted(cls, *args, **kwargs):
        calls[cls] += 1
        return generate(cls, *args, **kwargs)

    monkeypatch.setattr(BaseModel, "model_json_schema", classmethod(counted))
    _query(capsys)
    assert not calls
    view = _query(capsys, "canvas", "+view")
    assert calls == {catalog.lookup("canvas", "+view").model: 1}
    full = _query(capsys, "--full")
    assert view in full["commands"] and _query(capsys, "--full") == full
    assert calls == {entry.model: 1 for entry in catalog.mounted()}


def test_returned_schema_cannot_change_nested_properties_or_shared_models():
    shape = catalog.lookup("annotate", "+shape")
    first = shape.schema()
    first["params"]["$defs"]["ShapeItem"]["properties"]["kind"]["enum"].clear()
    first["argv"].clear()
    fresh = shape.schema()
    assert fresh["argv"] == ["annotate", "+shape"]
    assert fresh["params"]["$defs"]["ShapeItem"]["properties"]["kind"]["enum"] == ["rect", "arrow"]
    catalog.lookup("undo", "+undo").schema()["params"]["properties"].clear()
    assert "steps" in catalog.lookup("undo", "+redo").schema()["params"]["properties"]


def test_configured_view_default_never_becomes_a_model_default(capsys):
    path = protocol.config_dir() / "config.toml"
    path.write_text("[canvas]\nview_max_size = 768\n", encoding="utf8")
    first = _query(capsys, "canvas", "+view")
    assert first["params"]["properties"]["max_size"]["default"] == 768
    path.write_text("[canvas]\nview_max_size = 0\n", encoding="utf8")
    assert app.main(["schema", "--full"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "INVALID_PARAMS"
    path.write_text("[canvas]\nview_max_size = 512\n", encoding="utf8")
    view = _query(capsys, "canvas", "+view")
    assert view in _query(capsys, "--full")["commands"]
    assert view["params"]["properties"]["max_size"]["default"] == 512
    assert catalog.lookup("canvas", "+view").schema()["params"]["properties"]["max_size"]["default"] == 1024


def test_schema_generation_failure_is_not_cached(monkeypatch):
    command = catalog.lookup("file", "+export")
    catalog._model_schema.cache_clear()
    with monkeypatch.context() as patch:
        def fail():
            raise ValueError("schema unavailable")

        patch.setattr(command.model, "model_json_schema", staticmethod(fail))
        with pytest.raises(ValueError, match="schema unavailable"):
            command.schema()
    assert "fast_png" in command.schema()["params"]["properties"]
