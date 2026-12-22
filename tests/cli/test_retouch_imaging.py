import numpy as np
import pytest

from krita_relay.imaging import retouch


def test_pixelate_mosaic_and_blur_preserve_premultiplied_alpha_without_dark_halo():
    rgba = np.zeros((32, 32, 4), dtype=np.float32)
    rgba[:16, :] = (2.0, 1.0, 0.0, 1.0)

    mask = np.zeros((32, 32), dtype=np.uint8)
    mask[4:28, 4:28] = 255

    mosaic, _ = retouch.pixelate_region(
        rgba, mask, style="mosaic", block_size=8, blur_radius=0.0, feather=0.0,
    )
    assert mosaic.dtype == np.float32
    assert mosaic[12, 12, 3] == pytest.approx(1.0)
    np.testing.assert_allclose(mosaic[12, 12, :3], [2.0, 1.0, 0.0], atol=1e-5)
    assert np.all(mosaic[:4, :, 3] == 0.0)
    assert np.all(mosaic[16:, :, 3] == 0.0)

    # Straddling mosaic block with mask covering both opaque & transparent halves
    full_mask = np.full((32, 32), 255, dtype=np.uint8)
    rgba_straddle = np.zeros((32, 32, 4), dtype=np.float32)
    rgba_straddle[:12, :] = (2.0, 1.0, 0.0, 1.0)  # block y=8..16 is half opaque, half transparent
    mosaic_straddle, _ = retouch.pixelate_region(
        rgba_straddle, full_mask, style="mosaic", block_size=8, blur_radius=0.0, feather=0.0,
    )
    assert mosaic_straddle[12, 12, 3] == pytest.approx(0.5, abs=1e-5)
    np.testing.assert_allclose(mosaic_straddle[12, 12, :3], [2.0, 1.0, 0.0], atol=1e-5)

    # Non-multiple dimensions exercise all edge remainder strips in _mosaic_blocks
    odd_rgba = np.ones((21, 19, 4), dtype=np.float32)
    odd_rgba[16:, 16:, :3] = (0.2, 0.4, 0.8)
    odd_mask = np.full((21, 19), 255, dtype=np.uint8)
    odd_mosaic, _ = retouch.pixelate_region(
        odd_rgba, odd_mask, style="mosaic", block_size=8, blur_radius=0.0, feather=0.0,
    )
    np.testing.assert_allclose(odd_mosaic[20, 18], [0.2, 0.4, 0.8, 1.0], atol=1e-6)
    np.testing.assert_allclose(odd_mosaic[17, 17], [0.2, 0.4, 0.8, 1.0], atol=1e-6)

    blur_mask = np.zeros((32, 32), dtype=np.uint8)
    blur_mask[4:28, 10:22] = 255
    blurred, _ = retouch.pixelate_region(
        rgba, blur_mask, style="blur", block_size=0, blur_radius=3.0, feather=2.0,
    )
    assert blurred.dtype == np.float32
    semi = (blurred[..., 3] > 1e-3) & (blurred[..., 3] < 0.99)
    assert np.any(semi)
    assert np.all(blurred[semi, 0] > 1.99)
    assert np.all(blurred[semi, 1] > 0.99)
    assert np.all(blurred[semi, 2] < 1e-5)
    assert np.all(blurred[29:, :, 3] == 0.0)
    assert np.all(blurred[:, :3, 3] == 0.0)
    assert np.all(blurred[:, 29:, 3] == 0.0)


@pytest.mark.parametrize("style", ["mosaic", "blur"])
def test_pixelate_opaque_hdr_keeps_full_alpha_in_feathered_core(style):
    rgba = np.full((48, 48, 4), (2.0, 1.5, 0.5, 1.0), np.float32)
    mask = np.zeros((48, 48), np.uint8)
    mask[8:40, 8:40] = 255
    patch, _ = retouch.pixelate_region(
        rgba, mask, style=style, block_size=16, blur_radius=12.0, feather=1.0,
    )
    assert patch[24, 24, 3] == 1
    np.testing.assert_allclose(patch[24, 24, :3], [2.0, 1.5, 0.5], atol=1e-5)
    assert 0 < patch[8, 24, 3] < 1
    assert not patch[:5].any()


@pytest.mark.parametrize("alpha", [0.0, 1.0])
def test_pixelate_large_gaussian_kernels_preserve_constant_alpha(alpha):
    rgba = np.full((16, 16, 4), alpha, np.float32)
    mask = np.full((16, 16), 255, np.uint8)
    patch, _ = retouch.pixelate_region(
        rgba, mask, style="blur", block_size=0, blur_radius=131.4, feather=131.4,
    )
    assert np.all(patch[..., 3] == alpha)


def test_mosaic_only_extends_singleton_axes_for_sampling():
    rgba = np.ones((17, 17, 4), np.float32)
    rgba[..., 0] = np.arange(17)
    rgba[..., 1] = np.arange(17)[:, None]
    mask = np.full((17, 17), 255, np.uint8)
    patch, _ = retouch.pixelate_region(
        rgba, mask, style="mosaic", block_size=16, blur_radius=0.0, feather=0.0,
    )
    np.testing.assert_array_equal(patch[15, 15], [7.5, 7.5, 1, 1])
    np.testing.assert_array_equal(patch[15, 16], [8.5, 7.5, 1, 1])
    np.testing.assert_array_equal(patch[16, 15], [7.5, 8.5, 1, 1])
    np.testing.assert_array_equal(patch[16, 16], [8.5, 8.5, 1, 1])


def test_non_finite_alpha_does_not_propagate_into_mosaic():
    rgba = np.ones((8, 8, 4), dtype=np.float32)
    rgba[0, 0, 3] = np.nan
    mask = np.full((8, 8), 255, dtype=np.uint8)
    px, _ = retouch.pixelate_region(rgba, mask, style="mosaic", block_size=4, blur_radius=0.0, feather=0.0)
    assert np.isfinite(px).all()
