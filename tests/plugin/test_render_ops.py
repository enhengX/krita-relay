import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QPainter

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.documents import DocumentRegistry
from krita_relay_bridge.ops import OpContext, build_ops
from krita_relay_bridge.ops.render import MAX_PIXEL_BYTES, MAX_PIXELS, fit_within
from krita_relay_bridge.ops import render
from krita_relay_bridge.qt_compat import QImage

from krita_relay_bridge.version import PLUGIN_VERSION

from .fakes import FakeApp, FakeDocument, FakeNode, FakeSelection


def render_op(doc, *, confine_cache_paths=False):
    app = FakeApp([doc], active=doc)
    ops = build_ops(OpContext(app=lambda: app, documents=DocumentRegistry(lambda: app),
                              plugin_version=PLUGIN_VERSION,
                              confine_cache_paths=confine_cache_paths))
    return ops["doc.render"]


@pytest.mark.parametrize("size,expected", [
    ((4000, 3000, 1024), (1024, 768)),
    ((500, 300, 1024), (500, 300)),
    ((1, 5000, 100), (1, 100)),
])
def test_fit_within(size, expected):
    assert fit_within(*size) == expected


def test_medium_full_render_uses_bounded_projection_strips(tmp_path):
    doc = FakeDocument(width=8000, height=6000)
    out = tmp_path / "v.png"
    result = render_op(doc)({"out_path": str(out)})
    assert len(doc.render_calls) > 1 and {call[0] for call in doc.render_calls} == {"projection"}
    assert max(call[3] * call[4] for call in doc.render_calls) <= 4096**2
    assert (result["image_width"], result["image_height"]) == (1024, 768)
    assert result["region"] == {"x": 0, "y": 0, "width": 8000, "height": 6000}
    assert result["scale"] == pytest.approx(0.128)
    assert QImage(str(out)).width() == 1024


def test_full_render_keeps_transparent_padding_and_document_coordinates(tmp_path):
    class PaddedDocument(FakeDocument):
        def thumbnail(self, width, height):
            return super().thumbnail(4, 3)

        def projection(self, x, y, width, height):
            image = QImage(width, height, QImage.Format_ARGB32)
            image.fill(0)
            for row in range(2, 5):
                for column in range(3, 7):
                    image.setPixel(column - x, row - y, 0xFF336699)
            return image

    doc = PaddedDocument(width=12, height=9)
    out = tmp_path / "padded.png"
    result = render_op(doc)({"out_path": str(out)})
    image = QImage(str(out))
    assert (image.width(), image.height()) == (12, 9)
    assert result["region"] == {"x": 0, "y": 0, "width": 12, "height": 9}
    assert result["scale"] == 1
    assert image.pixel(3, 2) == image.pixel(6, 4) == 0xFF336699
    assert image.pixel(2, 2) == image.pixel(6, 5) == image.pixel(11, 8) == 0


@pytest.mark.parametrize("region", [None, {"x": 10000, "y": 0, "width": 10000, "height": 10000}])
def test_oversized_view_refuses_a_cropped_thumbnail(tmp_path, region):
    class CroppedThumbnail(FakeDocument):
        def thumbnail(self, width, height):
            return super().thumbnail(width // 2, height)

    out = tmp_path / "cropped.png"
    op = render_op(CroppedThumbnail(width=20000, height=10000))
    with pytest.raises(OpError) as error:
        op({"out_path": str(out), "region": region})
    assert error.value.code == protocol.INVALID_PARAMS
    assert not out.exists()


def test_region_is_clamped_to_canvas(tmp_path):
    doc = FakeDocument(width=4000, height=3000)
    result = render_op(doc)({"out_path": str(tmp_path / "r.png"),
                             "region": {"x": 3900, "y": 2900, "width": 500, "height": 500}})
    assert doc.render_calls == [("projection", 3900, 2900, 100, 100)]
    assert result["region"] == {"x": 3900, "y": 2900, "width": 100, "height": 100}
    assert result["scale"] == 1.0


def test_large_region_is_downscaled(tmp_path):
    doc = FakeDocument(width=4000, height=3000)
    result = render_op(doc)({"out_path": str(tmp_path / "r.png"), "max_size": 500,
                             "region": {"x": 0, "y": 0, "width": 2000, "height": 1000}})
    assert (result["image_width"], result["image_height"]) == (500, 250)


def test_region_outside_canvas_is_invalid(tmp_path):
    with pytest.raises(OpError) as e:
        render_op(FakeDocument())({"out_path": str(tmp_path / "r.png"),
                                   "region": {"x": 100, "y": 100, "width": 5, "height": 5}})
    assert e.value.code == protocol.INVALID_PARAMS


@pytest.mark.parametrize("params", [{}, {"out_path": "/tmp/x.jpg"}, {"out_path": 3}])
def test_out_path_must_be_png(params):
    with pytest.raises(OpError) as e:
        render_op(FakeDocument())(params)
    assert e.value.code == protocol.INVALID_PARAMS


@pytest.mark.parametrize("max_size", [0, -1, 1.5, True, "1024"])
def test_max_size_must_be_positive_integer(tmp_path, max_size):
    with pytest.raises(OpError) as e:
        render_op(FakeDocument())({"out_path": str(tmp_path / "v.png"), "max_size": max_size})
    assert e.value.code == protocol.INVALID_PARAMS


def test_render_never_waits_for_done(tmp_path):
    doc = FakeDocument()
    render_op(doc)({"out_path": str(tmp_path / "a.png")})
    assert doc.wait_calls == 0


def test_huge_region_is_cut_from_a_thumbnail_not_projected(tmp_path):
    doc = FakeDocument(width=20000, height=20000)
    result = render_op(doc)({"out_path": str(tmp_path / "r.png"),
                             "region": {"x": 0, "y": 0, "width": 20000, "height": 20000}})
    assert doc.render_calls == [("thumbnail", 1024, 1024)]
    assert (result["image_width"], result["image_height"]) == (1024, 1024)
    assert result["scale"] == pytest.approx(0.0512)


def test_huge_region_crop_matches_its_offset(tmp_path):
    class Striped(FakeDocument):
        def thumbnail(self, w, h):  # row 0 pixel color encodes column index
            image = super().thumbnail(w, h)
            for col in range(w):
                image.setPixel(col, 0, 0xFF000000 | col)
            return image

    doc = Striped(width=20000, height=10000)
    out = tmp_path / "r.png"
    result = render_op(doc)({"out_path": str(out),
                             "region": {"x": 10000, "y": 0, "width": 10000, "height": 10000}})
    assert doc.render_calls == [("thumbnail", 2048, 1024)]
    assert (result["image_width"], result["image_height"]) == (1024, 1024)
    assert result["region"] == {"x": 10000, "y": 0, "width": 10000, "height": 10000}
    assert QImage(str(out)).pixel(0, 0) & 0xFFFFFF == 1024  # crop starts at thumbnail column 1024


def test_region_too_large_even_for_a_thumbnail_is_rejected(tmp_path):
    doc = FakeDocument(width=100000, height=100000)
    with pytest.raises(OpError) as e:
        render_op(doc)({"out_path": str(tmp_path / "r.png"), "max_size": 8192,
                        "region": {"x": 0, "y": 0, "width": 10000, "height": 10000}})
    assert e.value.code == protocol.INVALID_PARAMS
    assert doc.render_calls == []


def test_full_image_below_one_256th_scale_is_rejected(tmp_path):
    doc = FakeDocument(width=20000, height=20000)
    with pytest.raises(OpError) as e:
        render_op(doc)({"out_path": str(tmp_path / "r.png"), "max_size": 64})
    assert e.value.code == protocol.INVALID_PARAMS
    assert doc.render_calls == []


def test_region_thumbnail_below_one_256th_scale_is_rejected(tmp_path):
    doc = FakeDocument(width=20000, height=20000)
    with pytest.raises(OpError) as e:
        render_op(doc)({"out_path": str(tmp_path / "r.png"), "max_size": 64,
                        "region": {"x": 0, "y": 0, "width": 20000, "height": 20000}})
    assert e.value.code == protocol.INVALID_PARAMS
    assert doc.render_calls == []


@pytest.mark.parametrize("width,height", [(300000, 10), (10, 300000)])
def test_long_thin_canvas_checks_both_thumbnail_axes_and_small_region_still_works(
        tmp_path, width, height):
    doc = FakeDocument(width=width, height=height)
    # A shortest-edge check against max_size would allow this image.
    assert 1024 >= min(width, height) / 256
    op = render_op(doc)
    with pytest.raises(OpError) as error:
        op({"out_path": str(tmp_path / "whole.png"), "max_size": 1024})
    assert error.value.code == protocol.INVALID_PARAMS
    assert doc.render_calls == []
    result = op({"out_path": str(tmp_path / "small.png"),
                 "region": {"x": 0, "y": 0, "width": 5, "height": 5}})
    assert (result["image_width"], result["image_height"]) == (5, 5)
    assert doc.render_calls == [("projection", 0, 0, 5, 5)]


@pytest.mark.parametrize("region", [
    {"x": 0.5, "y": 0, "width": 1, "height": 1},
    {"x": True, "y": 0, "width": 1, "height": 1},
    {"x": 0, "y": 0, "width": 0, "height": 1},
])
def test_region_rejects_noninteger_or_empty_values(tmp_path, region):
    with pytest.raises(OpError) as error:
        render_op(FakeDocument())({"out_path": str(tmp_path / "bad.png"), "region": region})
    assert error.value.code == protocol.INVALID_PARAMS


def test_huge_region_uses_actual_thumbnail_dimensions_when_krita_rounds_down(tmp_path):
    class RoundedThumbnail(FakeDocument):
        def thumbnail(self, width, height):
            return super().thumbnail(width - 1, height)

    doc = RoundedThumbnail(width=20000, height=10001)
    result = render_op(doc)({"out_path": str(tmp_path / "rounded.png"),
                             "region": {"x": 10000, "y": 0, "width": 10000, "height": 10000}})
    assert result["image_width"] == 1024
    assert result["image_height"] == 1024
    assert result["scale"] == pytest.approx(1024 / 10000)


def test_projection_strips_share_interpolation_phase_and_cover_last_row(tmp_path):
    source = QImage(6000, 4000, QImage.Format_ARGB32)
    source.fill(0)
    painter = QPainter(source)
    for row in range(4000):
        painter.fillRect(19, row, 5981, 1, QColor(row % 199, 50, 42, 211))
    painter.end()
    expected = source.convertToFormat(QImage.Format_ARGB32_Premultiplied).scaled(
        1024, 683, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    doc = FakeDocument(width=6000, height=4000)
    windows = []

    def project(x, y, width, height):
        windows.append((y, y + height))
        return source.copy(x, y, width, height)

    doc.projection = project
    out = tmp_path / "strips.png"
    result = render_op(doc)({"out_path": str(out)})
    image = QImage(str(out))
    assert (result["image_width"], result["image_height"]) == (1024, 683)
    assert len(windows) > 1 and windows[0][0] == 0 and windows[-1][1] == 4000
    assert all(left[1] >= right[0] + 2 for left, right in zip(windows, windows[1:]))
    for row in range(683):
        assert image.pixelColor(0, row).alpha() == 0
        pixel, reference = image.pixelColor(512, row), expected.pixelColor(512, row)
        assert pixel.alpha() == 211
        assert abs(pixel.red() - reference.red()) <= 2, row


@pytest.mark.parametrize("mode", ["composite", "isolated", "selection"])
def test_strip_downscale_matches_whole_qt_area_filter_on_high_frequency_alpha(tmp_path, mode):
    width, height = 6000, 4000
    source = QImage(width, height, QImage.Format_ARGB32)
    source.fill(0)
    with QPainter(source) as painter:
        for row in range(0, height, 2):
            painter.fillRect(0, row, 1903, 1, QColor(255, 0, 0))
            painter.fillRect(1903, row, 2719, 1, QColor(0, 255, 0, 127))
            painter.fillRect(4622, row, 1378, 1, QColor(0, 0, 255))
        if mode == "selection":
            painter.setCompositionMode(QPainter.CompositionMode_Source)
            painter.fillRect(0, 0, width, height, QColor(0, 0, 0, 0))
            for row in range(0, height, 2):
                painter.fillRect(0, row, width, 1, QColor(255, 0, 0, 96))

    layer = FakeNode("Layer", uuid="photo")

    def native_pixels(x, y, w, h):
        tile = source.copy(x, y, w, h)
        return tile.constBits().asstring(tile.sizeInBytes())

    layer.projectionPixelData = native_pixels
    def striped_selection(x, y, w, h):
        if (w, h) == (1, 1):
            return b"\0"
        first = bytes([0 if y % 2 else 255]) * w
        second = bytes([255 if y % 2 else 0]) * w
        return ((first + second) * ((h + 1) // 2))[:w * h]

    selection = FakeSelection(0, 0, width, height)
    selection.pixelData = striped_selection
    doc = FakeDocument(width=width, height=height, layers=[layer], selection=selection)
    doc.projection = source.copy if mode != "selection" else lambda x, y, w, h: transparent_image(w, h)
    output = tmp_path / "high-frequency.png"
    render_op(doc)({"out_path": str(output), "layer": "photo" if mode == "isolated" else None,
                    "show_selection": mode == "selection"})
    actual = QImage(str(output)).convertToFormat(QImage.Format_ARGB32_Premultiplied)
    expected = source.convertToFormat(QImage.Format_ARGB32_Premultiplied).scaled(
        1024, 683, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    assert actual.size() == expected.size()
    for column in (2, 324, 325, 326, 500, 788, 789, 1023):
        for row in range(683):
            actual_pixel, expected_pixel = actual.pixel(column, row), expected.pixel(column, row)
            assert max(abs(((actual_pixel >> shift) & 255) - ((expected_pixel >> shift) & 255))
                       for shift in (0, 8, 16, 24)) <= 2, (mode, column, row)


def transparent_image(width, height):
    image = QImage(width, height, QImage.Format_ARGB32)
    image.fill(0)
    return image


@pytest.mark.parametrize("size,target", [((601, 40000), (15, 1024)), ((40000, 601), (1024, 15))],
                         ids=["tall-odd", "wide-odd"])
@pytest.mark.parametrize("mode", ["composite", "isolated", "selection"])
def test_long_strips_match_whole_qt_resize_at_every_pixel(tmp_path, size, target, mode):
    width, height = size
    source = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    source.fill(0xFF1D61B5 if mode != "selection" else 0x60600000)
    doc = FakeDocument(width=width, height=height)
    doc.projection = source.copy
    params = {}
    if mode == "isolated":
        layer = FakeNode("Photo", uuid="photo")
        assert doc.rootNode().addChildNode(layer, None)

        def read(x, y, strip_width, rows):
            tile = source.copy(x, y, strip_width, rows)
            return tile.constBits().asstring(tile.sizeInBytes())

        layer.projectionPixelData = read
        params["layer"] = "photo"
    elif mode == "selection":
        selection = FakeSelection(0, 0, 1, 1, default_pixel=255)
        selection.pixelData = lambda x, y, w, h: b"\xff" * (w * h)
        doc._selection = selection
        doc.projection = lambda x, y, w, h: transparent_image(w, h)
        params["show_selection"] = True
    out = tmp_path / "long.png"
    result = render_op(doc)({"out_path": str(out), **params})
    expected = source.scaled(*target, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    actual = QImage(result["path"]).convertToFormat(QImage.Format_ARGB32_Premultiplied)
    assert actual.size() == expected.size()
    reference = expected.constBits().asstring(expected.sizeInBytes())
    obtained = actual.constBits().asstring(actual.sizeInBytes())
    assert max(abs(left - right) for left, right in zip(reference, obtained, strict=True)) <= 1


def test_wide_f32_layer_uses_native_byte_budget_before_projecting(tmp_path):
    color = ("RGBA", "F32", "linear.icc")
    layer = FakeNode("F32", uuid="photo", color=color)
    doc = FakeDocument(width=100000, height=600, layers=[layer], color=color)
    requests = []

    def project(x, y, width, height):
        requests.append((x, y, width, height))
        assert width * height <= MAX_PIXELS and width * height * 16 <= MAX_PIXEL_BYTES
        raise OpError(protocol.OPERATION_FAILED, "stop after measuring first native read")

    layer.projectionPixelData = project
    with pytest.raises(OpError, match="stop after measuring"):
        render_op(doc)({"layer": "photo", "out_path": str(tmp_path / "large.png")})
    assert requests


def test_every_wide_f32_strip_fits_budget_including_halo_and_tail(tmp_path, monkeypatch):
    color = ("RGBA", "F32", "linear.icc")
    layer = FakeNode("F32", uuid="photo", color=color)
    doc = FakeDocument(width=100000, height=600, layers=[layer], color=color)
    windows = []

    def project(app, node, config, pixel_bytes, x, y, width, height):
        assert node is layer and config == color and pixel_bytes == 16
        pixels = width * height
        assert pixels <= MAX_PIXELS and pixels * pixel_bytes <= MAX_PIXEL_BYTES
        assert pixels * pixel_bytes <= render.MAX_RENDER_PIXELS * 4
        windows.append((x, y, width, height))
        return transparent_image(width, height)

    monkeypatch.setattr(render, "_layer_projection", project)
    result = render_op(doc)({"layer": "photo", "out_path": str(tmp_path / "wide.png")})
    assert windows[0][:3] == (0, 0, 100000) and windows[-1][1] + windows[-1][3] == 600
    assert all(previous[1] + previous[3] == current[1] + 2 for previous, current in zip(windows, windows[1:]))
    assert (result["image_width"], result["image_height"]) == (1024, 6)


@pytest.mark.parametrize("size,should_render", [((6000, 4000), True), ((8193, 8192), False)])
def test_isolated_layer_uses_strips_and_never_substitutes_composite(tmp_path, size, should_render):
    node = FakeNode("Photo", uuid="photo")
    node.setOpacity(101)
    doc = FakeDocument(width=size[0], height=size[1], layers=[node])
    projected = []

    def isolated(x, y, width, height):
        projected.append((x, y, width, height))
        return b"\x32\x64\xc8\x80" * (width * height)

    node.projectionPixelData = isolated
    out = tmp_path / "layer.png"
    op = render_op(doc)
    if not should_render:
        with pytest.raises(OpError) as error:
            op({"out_path": str(out), "layer": "photo"})
        assert error.value.code == protocol.INVALID_PARAMS
        assert not projected and not out.exists()
    else:
        result = op({"out_path": str(out), "layer": "photo"})
        assert result["layer"] == "photo" and len(projected) > 1
        assert QImage(str(out)).pixelColor(512, 682).getRgb() == (199, 100, 50, 128)
    assert not doc.render_calls


@pytest.mark.parametrize("node_type", ["transparencymask", "filtermask", "selectionmask"])
def test_mask_preview_keeps_odd_width_byte_stride(tmp_path, node_type):
    mask = FakeNode("Mask", node_type, uuid="mask", pixels=b"\x00\x40\x80\xa0\xbf\xff")
    doc = FakeDocument(width=3, height=2, layers=[mask])
    out = tmp_path / "mask.png"
    render_op(doc)({"out_path": str(out), "layer": "mask"})
    png = QImage(str(out))
    assert [png.pixelColor(col, row).red() for row in range(2) for col in range(3)] == [
        0, 64, 128, 160, 191, 255]
    assert not doc.render_calls


def test_transform_mask_rejected_before_any_pixel_read(tmp_path):
    mask = FakeNode("Transform", "transformmask")
    mask.pixelData = lambda *args: pytest.fail("transform masks have no readable device")
    doc = FakeDocument(layers=[mask])
    with pytest.raises(OpError) as error:
        render_op(doc)({"out_path": str(tmp_path / "mask.png"), "layer": "Transform"})
    assert error.value.code == protocol.UNSUPPORTED_OPERATION and not doc.render_calls


def test_render_selection_default_255_applies_outside_its_hole(tmp_path):
    selection = FakeSelection(2, 1, 2, 2, default_pixel=255)
    selection.mask = bytes(4)
    doc = FakeDocument(width=8, height=6, selection=selection)
    result = render_op(doc)({"out_path": str(tmp_path / "overlay.png"), "show_selection": True,
                             "region": {"x": 1, "y": 1, "width": 5, "height": 4}})
    image = QImage(result["path"])
    assert result["selection_shown"] is True
    assert image.pixelColor(1, 0).getRgb() == (51, 102, 153, 255)
    assert image.pixelColor(0, 0).red() > 51 and image.pixelColor(4, 3).red() > 51
    assert (1, 1, 5, 4) in selection.pixel_reads


def test_render_isolated_and_composite_preview_respect_native_alpha(tmp_path):
    node = FakeNode("Photo", uuid="photo", pixels=b"\x32\x64\xc8\x80" * 2)
    node.setOpacity(101)
    doc = FakeDocument(width=2, height=1, layers=[node])
    native_composite = QImage(2, 1, QImage.Format_ARGB32)
    native_composite.fill(QColor(200, 100, 50, 51))
    doc.projection = lambda *args: native_composite
    op = render_op(doc)
    for extra, alpha in [({}, 51), ({"layer": "photo"}, 128)]:
        result = op({"out_path": str(tmp_path / "alpha.png"), **extra})
        assert QImage(result["path"]).pixelColor(0, 0).alpha() == alpha
        assert result.get("layer") == extra.get("layer")


@pytest.mark.parametrize("backdrop", ["transparent", "black", "white", "checker"])
def test_render_backdrop_and_grid_stay_inside_the_output(tmp_path, backdrop, qapp):
    doc = FakeDocument(width=200, height=121)
    blank = QImage(200, 121, QImage.Format_ARGB32)
    blank.fill(0)
    doc.projection = lambda *args: blank
    op = render_op(doc)
    result = op({"out_path": str(tmp_path / "plain.png"), "backdrop": backdrop})
    overlay = op({"out_path": str(tmp_path / "grid.png"), "backdrop": backdrop, "grid": True})
    plain, grid = QImage(result["path"]), QImage(overlay["path"])
    assert plain.size() == grid.size() == blank.size()
    assert result["backdrop"] == backdrop and overlay["has_grid"] is True
    assert overlay["scale_x"] == overlay["scale_y"] == 1
    assert plain.pixelColor(199, 120).alpha() == (0 if backdrop == "transparent" else 255)
    if backdrop in ("black", "white"):
        assert plain.pixelColor(199, 120).name() == {"black": "#000000", "white": "#ffffff"}[backdrop]
    if backdrop == "checker":
        assert len({plain.pixel(x, 0) for x in range(plain.width())}) == 2
    assert plain != grid


def test_grid_renders_at_high_zoom_and_cache_confinement(monkeypatch, tmp_path, qapp, assert_private):
    cache = tmp_path / "cache"
    (cache / "views").mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(cache))
    doc = FakeDocument(width=200, height=200)
    blank = QImage(10, 10, QImage.Format_ARGB32)
    blank.fill(0)
    doc.projection = lambda *args: blank
    op = render_op(doc, confine_cache_paths=True)

    outside = tmp_path / "outside.png"
    with pytest.raises(OpError) as err:
        op({"out_path": str(outside)})
    assert err.value.code == protocol.INVALID_PARAMS and not outside.exists()

    view_out = cache / "views" / "zoom.png"
    res = op({"out_path": str(view_out), "region": {"x": 0, "y": 0, "width": 10, "height": 10},
              "max_size": 1024, "grid": True})
    assert res["scale_x"] == 1.0 and res["has_grid"] is True
    assert_private(view_out, 0o600)
    high_zoom = render._grid(blank, 0, 0, 100.0, 100.0)
    assert not high_zoom.isNull() and (high_zoom.width(), high_zoom.height()) == (10, 10)


@pytest.mark.parametrize("origin,size,expect_single_origin", [
    ((180, 380), (680, 720), False),
    ((370, 800), (290, 180), False),
    ((0, 0), (400, 400), True),
])
def test_grid_pills_do_not_overlap_top_left_corner(monkeypatch, qapp, origin, size, expect_single_origin):
    drawn = []
    real_draw_text = render.QPainter.drawText

    def record_text(self, box, flags, text):
        drawn.append((text, box))
        return real_draw_text(self, box, flags, text)

    monkeypatch.setattr(render.QPainter, "drawText", record_text)
    blank = QImage(size[0], size[1], QImage.Format_ARGB32)
    blank.fill(0)
    render._grid(blank, origin[0], origin[1], 1.0, 1.0)
    assert drawn
    for i, (label_a, box_a) in enumerate(drawn):
        for label_b, box_b in drawn[i + 1:]:
            assert not box_a.intersects(box_b), f"overlapping pills {label_a!r} {box_a} and {label_b!r} {box_b}"
    if expect_single_origin:
        assert sum(1 for label, _ in drawn if label == "0") == 1


@pytest.mark.parametrize("count", [2, 4])
def test_render_regions_contact_sheet_with_grid_and_selection(tmp_path, qapp, count):
    sel = FakeSelection(10, 10, 40, 40)
    doc = FakeDocument(width=300, height=200, selection=sel)
    base = QImage(300, 200, QImage.Format_ARGB32)
    base.fill(QColor(80, 120, 160))
    doc.projection = lambda x, y, w, h: base.copy(x, y, w, h)
    regions = [
        {"x": 0, "y": 0, "width": 300, "height": 200, "label": "Full"},
        {"x": 10, "y": 10, "width": 80, "height": 60, "label": "Spot"},
    ]
    if count == 4:
        regions += [
            {"x": 120, "y": 20, "width": 100, "height": 80},
            {"x": 200, "y": 100, "width": 120, "height": 120, "label": "Clamped"},
        ]
    out = tmp_path / "sheet.png"
    res = render_op(doc)({
        "out_path": str(out), "regions": regions, "max_size": 200,
        "grid": True, "show_selection": True,
    })
    sheet = QImage(res["path"])
    assert not sheet.isNull() and (sheet.width(), sheet.height()) == (res["image_width"], res["image_height"])
    assert res["has_grid"] is True and res["selection_shown"] is True
    assert len(res["panels"]) == count
    assert res["panels"][0]["label"] == "Full" and res["panels"][1]["label"] == "Spot"
    if count == 4:
        assert res["panels"][2]["label"] == "#3"
        assert res["panels"][3]["region"] == {"x": 200, "y": 100, "width": 100, "height": 100}
    for panel in res["panels"]:
        ir = panel["image_rect"]
        assert ir["x"] >= 0 and ir["y"] >= 0
        assert ir["x"] + ir["width"] <= sheet.width()
        assert ir["y"] + ir["height"] <= sheet.height()
        assert panel["scale_x"] > 0 and panel["scale_y"] > 0


@pytest.mark.parametrize("params", [
    {"region": {"x": 0, "y": 0, "width": 10, "height": 10}, "regions": [{"x": 0, "y": 0, "width": 10, "height": 10}, {"x": 5, "y": 5, "width": 10, "height": 10}]},
    {"regions": [{"x": 0, "y": 0, "width": 10, "height": 10}]},
    {"regions": [{"x": i, "y": 0, "width": 10, "height": 10} for i in range(7)]},
    {"regions": [{"x": 0, "y": 0, "width": 10, "height": 10, "label": "   "}, {"x": 10, "y": 0, "width": 10, "height": 10}]},
])
def test_render_regions_rejects_invalid_specs(tmp_path, qapp, params):
    doc = FakeDocument(width=100, height=100)
    with pytest.raises(OpError) as error:
        render_op(doc)({"out_path": str(tmp_path / "bad.png"), **params})
    assert error.value.code == protocol.INVALID_PARAMS


def test_render_regions_preserves_alpha_outer_border_and_validates_before_projecting(tmp_path, qapp):
    doc = FakeDocument(width=100, height=100)
    red = QImage(100, 100, QImage.Format_ARGB32)
    red.fill(QColor(255, 0, 0, 255))
    clear = QImage(100, 100, QImage.Format_ARGB32)
    clear.fill(QColor(0, 0, 0, 0))
    calls = []

    def project(x, y, w, h):
        calls.append((x, y, w, h))
        return (clear if x >= 50 else red).copy(0, 0, w, h)

    doc.projection = project
    # Invalid second region fails before first panel projects
    with pytest.raises(OpError) as error:
        render_op(doc)({
            "out_path": str(tmp_path / "bad2.png"),
            "regions": [
                {"x": 0, "y": 0, "width": 20, "height": 20},
                {"x": 200, "y": 200, "width": 20, "height": 20},
            ],
        })
    assert error.value.code == protocol.INVALID_PARAMS and calls == []

    # Valid contact sheet: transparent stays alpha=0, red corners stay pure red (including 1px tall panel)
    res = render_op(doc)({
        "out_path": str(tmp_path / "alpha_border.png"),
        "backdrop": "transparent",
        "regions": [
            {"x": 0, "y": 0, "width": 20, "height": 1, "label": "Thin"},
            {"x": 50, "y": 0, "width": 20, "height": 20, "label": "Clear"},
        ],
    })
    sheet = QImage(res["path"])
    assert sheet.pixelColor(0, 0).getRgb() == (243, 244, 246, 255)
    thin = res["panels"][0]["image_rect"]
    assert sheet.pixelColor(thin["x"], thin["y"]).getRgb() == (255, 0, 0, 255)
    assert sheet.pixelColor(thin["x"] + thin["width"] - 1, thin["y"]).getRgb() == (255, 0, 0, 255)
    assert sheet.pixelColor(thin["x"] - 1, thin["y"]).getRgb() == (203, 213, 225, 255)
    assert sheet.pixelColor(thin["x"] + thin["width"], thin["y"]).getRgb() == (203, 213, 225, 255)
    clr = res["panels"][1]["image_rect"]
    assert sheet.pixelColor(clr["x"] + 5, clr["y"] + 5).getRgb() == (0, 0, 0, 0)


@pytest.mark.parametrize("count", [3, 5, 6])
def test_render_regions_supports_three_five_and_six_panel_layouts(tmp_path, qapp, count):
    doc = FakeDocument(width=120, height=80)
    base = QImage(120, 80, QImage.Format_ARGB32)
    base.fill(QColor(60, 90, 120))
    doc.projection = lambda x, y, w, h: base.copy(x, y, w, h)
    regions = [{"x": i * 10, "y": 0, "width": 40, "height": 30} for i in range(count)]
    res = render_op(doc)({"out_path": str(tmp_path / f"sheet-{count}.png"), "regions": regions, "max_size": 120})
    assert len(res["panels"]) == count
    sheet = QImage(res["path"])
    assert not sheet.isNull()
    if count >= 5:
        # 3-column layout places panel #3 on row 0 (same y as panel #1)
        assert res["panels"][2]["image_rect"]["y"] == res["panels"][0]["image_rect"]["y"]


@pytest.mark.parametrize("origin,size,scale", [
    ((1000, 1000), (91, 91), 0.9),
    ((10000, 10000), (110, 110), 1.0),
])
def test_grid_x_pills_do_not_overlap_on_narrow_large_coordinates(monkeypatch, qapp, origin, size, scale):
    drawn = []
    real_draw_text = render.QPainter.drawText

    def record_text(self, box, flags, text):
        drawn.append((text, box))
        return real_draw_text(self, box, flags, text)

    monkeypatch.setattr(render.QPainter, "drawText", record_text)
    blank = QImage(size[0], size[1], QImage.Format_ARGB32)
    blank.fill(0)
    render._grid(blank, origin[0], origin[1], scale, scale)
    for i, (label_a, box_a) in enumerate(drawn):
        for label_b, box_b in drawn[i + 1:]:
            assert not box_a.intersects(box_b), f"overlapping pills {label_a!r} {box_a} and {label_b!r} {box_b}"
