import json

import numpy as np
import pytest

from krita_relay import app
from krita_relay.imaging.adjust import enhance, keep_color, recolor


@pytest.mark.parametrize("mode", ["auto", "backlight"])
def test_enhance_keeps_gray_ramp_monotonic_and_highlights_distinct(mode):
    ramp = np.linspace(0, 1, 256, dtype=np.float32)
    rgba = np.ones((1, 256, 4), np.float32)
    rgba[0, :, :3] = ramp[:, None]
    rgba[..., 3] = 0.5
    rgba.flags.writeable = False
    out = enhance(rgba, mode=mode)
    assert out.dtype == np.float32
    np.testing.assert_array_equal(out[..., 3], rgba[..., 3])
    np.testing.assert_array_equal(out[..., 0], out[..., 1])
    np.testing.assert_array_equal(out[..., 0], out[..., 2])
    values = out[0, :, 0]
    assert values[0] == 0 and values[-1] == 1
    assert np.all(np.diff(values) > 0)
    assert round(values[-2] * 255) < 255
    if mode == "auto":
        assert values[64] < ramp[64] and values[192] > ramp[192]
    else:
        assert values[128] == pytest.approx(0.558, abs=0.002)
        weaker = enhance(rgba, mode=mode, strength=0.5)
        assert ramp[128] < weaker[0, 128, 0] < values[128]


def test_auto_boosts_muted_colors_and_ignores_hidden_pixels():
    rgba = np.array([[[0.5, 0.25, 0.25, 1], [0.6, 0.6, 0.6, 1], [0, 0.6, 1, 0]]], np.float32)
    out = enhance(rgba, mode="auto")
    assert out[0, 0, 0] == 0.5
    assert 0 < out[0, 0, 1] < 0.25
    np.testing.assert_array_equal(out[:, 2], rgba[:, 2])
    np.testing.assert_allclose(out[:, :2], enhance(rgba[:, :2], mode="auto"))


def test_recolor_wraps_red_hues_and_preserves_shading_and_transparency():
    rgba = np.array([[
        [1, 0, 0.1, 1], [0.5, 0.05, 0, 0.4], [1, 0.5, 0, 1], [1, 0.96, 0.96, 1], [1, 0, 0, 0],
    ]], np.float32)
    rgba.flags.writeable = False
    out = recolor(rgba, source_color="#ff0000", target_color="#00ff00")
    assert out.dtype == np.float32
    np.testing.assert_allclose(out[0, :2], [[0.1, 1, 0, 1], [0, 0.5, 0.05, 0.4]], atol=1e-6)
    np.testing.assert_array_equal(out[:, 2:], rgba[:, 2:])


def test_recolor_respects_target_saturation_and_soft_selection():
    rgba = np.full((1, 3, 4), (1, 0, 0, 1), np.float32)
    mask = np.array([[1, 0.5, 0]], np.float32)
    mask.flags.writeable = False
    out = recolor(rgba, source_color="#ff0000", target_color="#80ff80", mask=mask)
    np.testing.assert_allclose(out[0, 0], [128 / 255, 1, 128 / 255, 1], atol=1e-6)
    np.testing.assert_allclose(out[0, 1], [0.751, 0.5, 0.251, 1], atol=0.001)
    np.testing.assert_array_equal(out[0, 2], rgba[0, 2])


def test_keep_color_limits_hue_to_selected_area_and_fades_near_tolerance():
    rgba = np.array([[
        [1, 0, 0, 1], [1, 0.2, 0, 1], [1, 0.5, 0, 1], [1, 0, 0, 0.5], [0, 1, 1, 0],
    ]], np.float32)
    rgba.flags.writeable = False
    mask = np.array([[1, 1, 1, 0, 0]], np.float32)
    out = keep_color(rgba, source_color="#ff0000", mask=mask)
    assert out.dtype == np.float32
    np.testing.assert_array_equal(out[..., 3], rgba[..., 3])
    np.testing.assert_array_equal(out[0, 0], rgba[0, 0])
    assert 0 < out[0, 1, 0] - out[0, 1, 2] < 1
    assert np.all(np.ptp(out[0, 2:4, :3], axis=1) == 0)
    np.testing.assert_array_equal(out[0, 4], rgba[0, 4])
    wider = keep_color(rgba, source_color="#ff0000", tolerance=60)
    np.testing.assert_array_equal(wider, rgba)


def test_keep_color_by_selection_alone_preserves_all_selected_hues():
    rgba = np.array([[[1, 0, 0, 1], [0, 0, 1, 1], [0, 1, 0, 1], [1, 1, 0, 1]]], np.float32)
    out = keep_color(rgba, mask=np.array([[1, 1, 0.5, 0]], np.float32))
    np.testing.assert_array_equal(out[:, :2], rgba[:, :2])
    assert np.ptp(out[0, 2, :3]) == pytest.approx(0.5)
    assert np.ptp(out[0, 3, :3]) == 0


@pytest.mark.parametrize("args,field", [
    (["+keep-color", "--source-color", "#000000"], "source_color"),
    (["+keep-color", "--source-color", "#fdf8f8"], "source_color"),
    (["+recolor", "--source-color", "#c8b4b4", "--target-color", "#ff0000"], "source_color"),
    (["+recolor", "--source-color", "#ff0000", "--target-color", "#ffffff"], "target_color"),
])
def test_dry_run_rejects_colors_without_a_reliable_hue(runtime_env, capsys, args, field):
    assert app.main(["adjust", *args, "--dry-run"]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "INVALID_PARAMS"
    assert field in error["message"] and "saturation" in error["message"]


def test_empty_match_cannot_silently_desaturate_the_whole_image():
    rgba = np.array([[[1, 0, 0, 1], [1, 0, 0, 0], [0, 1, 0, 1]]], np.float32)
    mask = np.array([[0, 1, 1]], np.float32)
    with pytest.raises(ValueError, match="no visible"):
        keep_color(rgba, source_color="#ff0000", mask=mask)
    with pytest.raises(ValueError, match="no visible"):
        recolor(rgba, source_color="#0000ff", target_color="#ffaa00")
    with pytest.raises(ValueError, match="no visible"):
        keep_color(rgba, mask=np.array([[0, 1, 0]], np.float32))
