"""Native patch validation must agree with the per-pixel rules at both depths."""
import random
import struct

import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.ops.recolor import validate_recolor_pixels


def _reference(before, after, selection, hide, maximum):
    if any(mask != (255 if 0 < pixel[3] < maximum else 0) for pixel, mask in zip(after, hide)):
        return "hide_mask"
    changed = False
    for old, new, weight in zip(before, after, selection):
        if not new[3]:
            continue
        if not weight or old[3] != new[3] or old[:3] == new[:3]:
            return "conflicts"
        changed = True
    return None if changed else "no changes"


@pytest.mark.parametrize("depth", ["U8", "U16"])
@pytest.mark.parametrize("mode", ["constant", "scattered", "sparse", "empty"])
def test_native_patch_matches_scalar_rules(depth, mode):
    pixel = struct.Struct("<4B" if depth == "U8" else "<4H")
    maximum = 255 if depth == "U8" else 65535
    alphas = [maximum, 1, maximum - 1, 127, 255]
    if depth == "U16":
        alphas.extend([0x100, 0xFF00, 0x8080, 0x10FF, 0x8001])
    rng = random.Random(8425)
    width, height = 31, 5
    before, after, selection, hide = [], [], bytearray(), bytearray()
    for i in range(width * height):
        alpha = maximum if mode == "constant" else alphas[i % len(alphas)]
        color = [rng.randint(0, maximum) for _ in range(3)]
        if mode == "constant":
            color[2] = maximum
        before.append([*color, alpha])
        if mode == "constant":
            color[2] = 0
        else:
            # Alternate byte planes so no single channel proves the whole block.
            color[i % 3] ^= 256 if depth == "U16" and i % 2 else 1
        if mode == "empty" or mode == "sparse" and i % 3:
            alpha = 0
            color = before[-1][:3]  # A transparent hole may contain the old color.
        after.append([*color, alpha])
        selection.append(rng.choice([1, 2, 127, 254, 255]) if alpha else 0)
        hide.append(255 if 0 < alpha < maximum else 0)

    def pack(pixels):
        return b"".join(pixel.pack(*p) for p in pixels)

    def check():
        expected = _reference(before, after, selection, hide, maximum)
        # Place each row inside a padded source and selection with negative origin.
        src, weights = bytearray(), bytearray()
        for i in range(0, len(before), width):
            src.extend(bytes(pixel.size) + pack(before[i:i + width]) + bytes(pixel.size))
            weights.extend(b"\0" + selection[i:i + width] + b"\0")
        args = ((-8, -5, width + 2, height), (-7, -5, width, height), depth,
                pack(after), bytes(src), bytes(weights), bytes(hide) if any(hide) else None)
        if expected:
            with pytest.raises(OpError, match=expected) as caught:
                validate_recolor_pixels(*args)
            assert caught.value.code == protocol.INVALID_PARAMS
        else:
            validate_recolor_pixels(*args)

    check()
    for i in (0, width, len(after) - 1):
        hide[i] ^= 1
        check()
        hide[i] ^= 1
        if after[i][3] == 0:
            continue
        good = after[i]
        after[i] = before[i]
        check()
        after[i] = good
        weight = selection[i]
        selection[i] = 0
        check()
        selection[i] = weight
        for bit in ([1, 256] if depth == "U16" else [1]):
            before[i][3] ^= bit
            check()
            before[i][3] ^= bit


@pytest.mark.parametrize("depth", ["U8", "U16"])
@pytest.mark.parametrize("channel", [0, 1, 2])
def test_opaque_source_with_holes_checks_each_visible_byte_across_blocks(depth, channel):
    from PyQt5.QtCore import QByteArray

    size = 1 if depth == "U8" else 2
    stride = size * 4
    width = 16384 + 5
    area = (-5, 9, width, 1)
    old = bytes(3 * size) + b"\xff" * size
    source = QByteArray(old * width)
    view = memoryview(source).cast("B").toreadonly()
    patch = bytearray(stride * width)
    selected = bytearray(width)
    for i in (0, 16383, 16385, 16387):
        patch[i * stride:(i + 1) * stride] = old
        patch[i * stride + channel * size + (i % size)] = 1
        selected[i] = 1

    def validate():
        validate_recolor_pixels(area, area, depth, bytes(patch), view, bytes(selected), None)

    validate()
    selected[16385] = 0
    with pytest.raises(OpError, match="conflicts"):
        validate()
    selected[16385] = 1
    patch[16385 * stride:(16385 + 1) * stride] = old
    with pytest.raises(OpError, match="conflicts"):
        validate()
    assert bytes(source) == old * width


@pytest.mark.parametrize("src_alpha", [b"\x7f", b"\x7f\xff", b"\xff\x7f"])
def test_opaque_patch_cannot_cover_translucent_source_at_visible_pixel(src_alpha):
    size = len(src_alpha)
    area = (0, 0, 3, 1)
    old = bytes(3 * size) + src_alpha
    new = bytes(2 * size) + b"\xff" * (2 * size)
    patch = bytes(4 * size) + new + bytes(4 * size)
    with pytest.raises(OpError, match="conflicts"):
        validate_recolor_pixels(area, area, "U8" if size == 1 else "U16", patch, old * 3, None, None)


@pytest.mark.parametrize("alpha", [b"\x80", b"\x80\xff", b"\xff\x80"])
def test_opaque_source_cannot_be_replaced_with_translucent_pixels_even_with_hide(alpha):
    size = len(alpha)
    area = (0, 0, 1, 1)
    old = bytes(3 * size) + b"\xff" * size
    new = bytes(2 * size) + b"\xff" * size + alpha
    with pytest.raises(OpError, match="conflicts"):
        validate_recolor_pixels(area, area, "U8" if size == 1 else "U16", new, old, None, b"\xff")
