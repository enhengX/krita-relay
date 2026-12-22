import pytest

from krita_relay.imaging import geom


@pytest.mark.parametrize("args,expected", [
    ((4000, 3000, 16 / 9, "center"), (0, 375, 4000, 2250)),
    ((4000, 3000, 16 / 9, "top"), (0, 0, 4000, 2250)),
    ((1000, 2000, 1.0, "bottom_right"), (0, 1000, 1000, 1000)),
    ((3000, 1000, 1.0, "center"), (1000, 0, 1000, 1000)),
])
def test_aspect_crop(args, expected):
    assert geom.aspect_crop(*args) == expected


@pytest.mark.parametrize("anchor,expected", [
    ("center", (-100, -50, 300, 200)), ("right", (-200, -50, 300, 200)),
    ("top_left", (0, 0, 300, 200)), ("bottom", (-100, -100, 300, 200)),
])
def test_canvas_rect_grows_around_anchor(anchor, expected):
    assert geom.canvas_rect(100, 100, 300, 200, anchor) == expected


def test_canvas_rect_can_also_shrink():
    assert geom.canvas_rect(300, 200, 100, 100, "center") == (100, 50, 100, 100)
