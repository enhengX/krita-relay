"""Hue tolerance must never turn a valid pixel into a NaN or a black patch."""
import json

import numpy as np
import pytest

from krita_relay import app, kernel
from krita_relay.contract.registry.models import KeepColorParams, RecolorParams
from krita_relay.imaging import adjust


@pytest.mark.parametrize("command", ["+recolor", "+keep-color"])
@pytest.mark.parametrize("mode", ["command", "batch", "dry_run"])
def test_underflowing_tolerance_stops_before_dispatch(runtime_env, monkeypatch, capsys, command, mode):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid tolerance reached the Bridge")

    monkeypatch.setattr(kernel, "OpsClient", unexpected)
    params = dict(source_color="#ff0000", tolerance=1e-47)
    if command == "+recolor":
        params["target_color"] = "#ff0000"
    if mode == "batch":
        args = ["batch", "--steps", json.dumps([dict(domain="adjust", command=command, params=params)])]
    else:
        args = ["adjust", command]
        for key, value in params.items():
            args.extend(["--" + key.replace("_", "-"), str(value)])
        if mode == "dry_run":
            args.append("--dry-run")
    assert app.main(args) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "INVALID_PARAMS" and "tolerance" in error["message"]


@pytest.mark.parametrize("tolerance", [0.0, 1e-47, 2**-150, float("nan"), float("inf")])
def test_hue_computation_rejects_invalid_divisors_without_model_validation(tolerance):
    rgba = np.array([[[1, 0, 0, 0.5]]], np.float32)
    params = dict(source_color="#ff0000", tolerance=tolerance)
    with np.errstate(all="raise"):
        with pytest.raises(ValueError, match="tolerance"):
            adjust.keep_color(rgba, **params)
        with pytest.raises(ValueError, match="tolerance"):
            adjust.recolor(rgba, target_color="#ff0000", **params)
        for dtype in (np.uint8, np.uint16):
            bgra = np.array([[[0, 0, np.iinfo(dtype).max, 128]]], dtype)
            with pytest.raises(ValueError, match="tolerance"):
                adjust.recolor_native(bgra, target_color="#ff0000", **params)


@pytest.mark.parametrize("tolerance", [2**-149, 1e-45, 1e-38, 1e-36, 1e-5, 15.0])
@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
def test_small_representable_tolerances_keep_only_matching_hues(tolerance, dtype):
    params = dict(source_color="#ff0000", tolerance=tolerance)
    assert RecolorParams(target_color="#ff0000", **params).tolerance == tolerance
    assert KeepColorParams(**params).tolerance == tolerance
    maximum = np.iinfo(dtype).max
    bgra = np.array([[[0, 0, maximum, 128], [maximum, maximum, 0, maximum], [0, 0, maximum, 0]]], dtype)
    expected = bgra.copy()
    expected[0, 0] = [0, maximum, 0, 128]
    rgba = np.array([[[1, 0, 0, 0.5], [0, 1, 1, 1], [1, 0, 0, 0]]], np.float32)
    with np.errstate(all="raise"):
        same = adjust.recolor_native(bgra, target_color="#ff0000", **params)
        changed = adjust.recolor_native(bgra, target_color="#00ff00", **params)
        kept = adjust.keep_color(rgba, **params)
    np.testing.assert_array_equal(same, bgra)
    np.testing.assert_array_equal(changed, expected)
    np.testing.assert_array_equal(kept[:, ::2], rgba[:, ::2])
    np.testing.assert_allclose(kept[0, 1], [0.701, 0.701, 0.701, 1], atol=1e-6)


@pytest.mark.parametrize("source", ["#31C3FF", "#FFFF00", "#010100", "#000101"])
@pytest.mark.parametrize("dtype,unit", [(np.uint8, 1), (np.uint16, 257)])
@pytest.mark.parametrize("tolerance", [1e-45, 1e-6, 1e-5])
def test_exact_source_in_narrow_band_preserves_selection_and_excludes_neighbor(source, dtype, unit, tolerance):
    # The final sample differs by a single native green code, even at U16.
    bgr = [channel * unit for channel in bytes.fromhex(source[1:])[::-1]]
    bgra = np.full((1, 37, 4), [*bgr, 128 * unit], dtype=dtype)
    bgra[0, 3, 3] = 0
    bgra[0, -1, 1] -= 1
    rgba = np.divide(bgra[..., [2, 1, 0, 3]], 255 * unit, dtype=np.float32)
    weights = np.full((1, 37), 255, dtype=np.uint8)
    weights[0, 1:3] = [128, 0]
    # A wider band matches identical colors reliably. Force only the
    # neighbor to be outside that band for the reference calculation.
    reference = weights.copy()
    reference[0, -1] = 0
    for render in (adjust.recolor_native, adjust.recolor, adjust.keep_color):
        kwargs = {"source_color": source}
        if render is not adjust.keep_color:
            kwargs["target_color"] = "#FF0080"
        if render is adjust.recolor_native:
            image, mask, expected_mask = bgra, weights, reference
        else:
            image = rgba
            mask = np.divide(weights, 255, dtype=np.float32)
            expected_mask = np.divide(reference, 255, dtype=np.float32)
        expected = render(image, mask=expected_mask, tolerance=15, **kwargs)
        actual = render(image, mask=mask, tolerance=tolerance, **kwargs)
        np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("source", ["#010100", "#000101"])
def test_narrow_hue_tolerance_handles_dark_colors_at_single_pixel_width(source):
    # One RGB8 chroma step can amplify HSV rounding above 0.001 degrees.
    bgra = np.array([[[*bytes.fromhex(source[1:])[::-1], 255]]], dtype=np.uint8)
    params = dict(source_color=source, target_color="#FF0000")
    np.testing.assert_array_equal(adjust.recolor_native(bgra, tolerance=0.001, **params),
                                  adjust.recolor_native(bgra, tolerance=15, **params))
