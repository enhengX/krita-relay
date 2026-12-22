import math

import pytest
from pydantic import ValidationError

from krita_relay.contract.registry import models as m


def test_monochrome_defaults():
    defaults = m.AdjustMonochromeParams()
    assert defaults.name == "Monochrome"
    assert defaults.ignore_selection is False


@pytest.mark.parametrize("values,anchor", [
    ({"x": 1, "y": 2, "width": 32, "height": 24}, None),
    ({"aspect_ratio": "16:9"}, "center"),
    ({"aspect_ratio": "16:9", "anchor": "top"}, "top"),
    ({"x": 10.5, "y": 20.5, "width": 500, "height": 500, "coord_space": "norm1000"}, None),
])
def test_crop_canonical_roundtrip(values, anchor):
    first = m.CropParams.model_validate(values).model_dump()
    assert m.CropParams.model_validate(first).model_dump() == first
    assert first["anchor"] == anchor
    assert set(first) == {"x", "y", "width", "height", "anchor", "aspect_ratio", "coord_space", "coord_region"}


@pytest.mark.parametrize("values", [
    {},
    {"x": 0, "y": 0, "width": 2},
    {"x": 0.5, "y": 0, "width": 2, "height": 2},
    {"x": 0, "y": 0, "width": 2, "height": 2, "anchor": "center"},
    {"aspect_ratio": "16:9", "x": 0},
    {"aspect_ratio": "16:9", "coord_space": "norm1000"},
    {"aspect_ratio": "nan:1"},
    {"aspect_ratio": "inf:1"},
    {"aspect_ratio": "1:0"},
    {"aspect_ratio": "1:2:3"},
    {"aspect_ratio": "1e308:1e-308"},
    {"aspect_ratio": "1e-308:1e308"},
])
def test_crop_invalid(values):
    with pytest.raises(ValidationError):
        m.CropParams.model_validate(values)


@pytest.mark.parametrize("model,values", [
    (m.AdjustMonochromeParams, {"name": "   "}),
    (m.AdjustMonochromeParams, {"ignore_selection": 1}),
    (m.ScaleParams, {}),
    (m.ScaleParams, {"width": 100000, "height": 100000}),
    (m.ResizeCanvasParams, {"width": 100000, "height": 100000}),
    (m.OrientParams, {}),
    (m.OrientParams, {"degrees": 0}),
    (m.OrientParams, {"degrees": math.nan}),
    (m.OrientParams, {"degrees": 5, "flip": "horizontal"}),
    (m.OrientParams, {"flip": "diagonal"}),
])
def test_invalid_adjust_and_geometry_params_at_model_boundary(model, values):
    with pytest.raises(ValidationError):
        model.model_validate(values)


def test_supported_geometry_boundary_values():
    assert m.OrientParams(degrees=-360).degrees == -360
    assert m.ScaleParams(width=100000).height is None
    assert m.CropParams.model_json_schema()["properties"]["anchor"]["default"] is None
