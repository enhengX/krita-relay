import pytest
from pydantic import ValidationError

from krita_relay.contract.registry.models import AnnotateTextParams, RetouchPixelateParams
from krita_relay.imaging import coords


REF_RECT = (200, -10, 100, 50)
NORMALIZED = {"coord_space": "norm1000", "ref_rect": REF_RECT}
DECIMAL_NORMALIZED = {"coord_space": "norm1000", "ref_rect": (200, -10, 6250, 1024)}
SQUARE_NORMALIZED = {"coord_space": "norm1000", "ref_rect": (200, -10, 100, 100)}


def test_reference_uses_explicit_region_or_entire_document():
    assert coords.resolve_ref_rect(doc_size=(640, 480)) == (0, 0, 640, 480)
    assert coords.resolve_ref_rect({"x": 200, "y": -10, "width": 100, "height": 50}) == REF_RECT


@pytest.mark.parametrize("point,expected", [
    ((0, 0), (200, -10)),
    ((1000, 1000), (299, 39)),
    ((249.9, 499.9), (224, 14)),
    ((-20, 1100), (200, 39)),
])
def test_normalized_pixel_points_floor_and_clamp_to_half_open_reference(point, expected):
    assert coords.resolve_point(*point, **NORMALIZED) == expected


@pytest.mark.parametrize("point,expected", [
    ((128.47999999999996, 31.249999999999996), (1002, 21)),
    ((128.48, 31.25), (1003, 22)),
    ((128.48000000000002, 31.250000000000004), (1003, 22)),
])
def test_normalized_pixel_points_floor_at_exact_decimal_boundaries(point, expected):
    assert coords.resolve_point(*point, **DECIMAL_NORMALIZED) == expected


def test_large_normalized_points_saturate_at_reference_edges():
    assert coords.resolve_point(1e308, -1e308, **SQUARE_NORMALIZED) == (299, -10)


def test_point_on_last_canvas_pixel_with_implicit_reference():
    reference = coords.resolve_ref_rect(doc_size=(1, 48))
    assert coords.resolve_point(1000, 1000, coord_space="norm1000", ref_rect=reference) == (0, 47)


@pytest.mark.parametrize("rectangle,expected", [
    ((0, 0, 1000, 1000), (200, -10, 100, 50)),
    ((4, 8, 13, 26), (200, -10, 2, 2)),
    ((100, 200, .5, .5), (210, 0, 1, 1)),
    ((-100, -80, 1200, 1160), (190, -14, 120, 58)),
])
def test_normalized_rectangles_round_continuous_endpoints_separately(rectangle, expected):
    assert coords.resolve_rect(*rectangle, **NORMALIZED) == expected


@pytest.mark.parametrize("origin,width,expected", [
    (128.07999999999998, 10, (1000, -10, 63, 10)),
    (128.08, 10, (1000, -10, 63, 10)),
    (128.08000000000004, 10, (1001, -10, 62, 10)),
    (-128.08000000000004, 10, (-601, -10, 63, 10)),
    (-128.08, 10, (-600, -10, 62, 10)),
    (-128.07999999999998, 10, (-600, -10, 62, 10)),
    (.08, 127.99999999999999, (200, -10, 800, 10)),
    (.08, 128, (200, -10, 800, 10)),
    (.08, 128.00000000000003, (200, -10, 801, 10)),
    (-138.24, 10, (-664, -10, 62, 10)),
])
def test_normalized_rectangles_round_decimal_start_and_end_ties_to_even(origin, width, expected):
    assert coords.resolve_rect(origin, 0, width, 10, **DECIMAL_NORMALIZED) == expected


@pytest.mark.parametrize("origin,width,expected", [
    (1e308, 1e308, (200 + 10**307, -10, 10**307, 1)),
    (-1e308, 20, (200 - 10**307, -10, 2, 1)),
], ids=["large-endpoint-sum", "narrow-interval-at-large-offset"])
def test_large_normalized_rectangles_preserve_representable_endpoints(origin, width, expected):
    assert coords.resolve_rect(origin, 0, width, 10, **SQUARE_NORMALIZED) == expected


def test_document_point_and_rect_preserve_signed_integral_coordinates():
    point = coords.resolve_point(-8.0, 550.0)
    rectangle = coords.resolve_rect(-6.0, 2, 13.0, 4.0)
    assert point == (-8, 550) and rectangle == (-6, 2, 13, 4)
    assert all(type(value) is int for value in (*point, *rectangle))


@pytest.mark.parametrize("model,params", [
    (AnnotateTextParams, {"x": 0, "y": 2.5, "text": "test"}),
    (RetouchPixelateParams, {"rect": {"x": 0, "y": 0, "width": .5, "height": 1}}),
    (RetouchPixelateParams, {"rect": {"x": 0, "y": 0, "width": 1, "height": 0}}),
    (RetouchPixelateParams, {"rect": {"x": 0, "y": 0, "width": 1, "height": -1}, "coord_space": "norm1000"}),
])
def test_discrete_document_coordinates_and_positive_rectangle_dimensions(model, params):
    with pytest.raises(ValidationError):
        model.model_validate(params)


def test_relative_delta_scales_each_axis_without_adding_reference_origin():
    assert coords.resolve_delta(-12.5, 25, **NORMALIZED) == (-1.25, 1.25)
    assert coords.resolve_delta(4.25, -2.5) == (4.25, -2.5)


def test_large_normalized_deltas_keep_finite_scaled_values():
    assert coords.resolve_delta(1e308, -1e308, **SQUARE_NORMALIZED) == (1e307, -1e307)
