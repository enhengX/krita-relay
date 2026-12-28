"""Local recoloring is based on visible differences after native quantization."""
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from krita_relay import kernel
from krita_relay.contract.wire import protocol
from krita_relay.domain_helpers import create_paint_layer
from krita_relay.imaging import pixels
from krita_relay.imaging.patch import build_patch
from krita_relay.paths import pixel_exchange


@pytest.mark.parametrize("depth,maximum", [("U8", 255), ("U16", 65535)])
def test_native_sparse_patch(depth, maximum):
    meta = dict(x=-5, y=7, color_depth=depth)
    before = np.zeros((2, 5, 4), np.float32)
    before[1, :, 3] = [1, 1 / maximum, 0.5, 1, 1]
    after = before.copy()
    after[0, :, 0] = 1
    after[1, 0, 0] = 0.49 / maximum
    original = pixels.quantize_bgra(before, depth)
    assert build_patch(original, pixels.quantize_bgra(after, depth), meta) is None
    after[1, 1, 0] = 1 / maximum
    after[1, 3, 1] = 1
    result = build_patch(original, pixels.quantize_bgra(after, depth), meta)
    assert result.origin == (-4, 8) and result.changed_pixels == 2
    assert type(result.changed_pixels) is int
    assert result.bgra.shape == (1, 3, 4) and not result.bgra[0, 1].any()
    assert result.hide_mask == bytes([255, 0, 0])
    assert result.bgra[0, 0, 3] == original[1, 1, 3] == 1
    np.testing.assert_array_equal(result.bgra[0, 0], [0, 0, 1, 1])
    np.testing.assert_array_equal(result.bgra[0, 2], [0, maximum, 0, maximum])
    assert before[1, 2, 3] == after[1, 2, 3] == 0.5
    after[1, 1, 0] = 0
    assert build_patch(original, pixels.quantize_bgra(after, depth), meta).hide_mask is None


@pytest.mark.parametrize("depth,maximum", [("U8", 255), ("U16", 65535)])
def test_recolor_rejects_native_alpha_change(depth, maximum):
    before = np.full((1, 1, 4), maximum, pixels.DTYPES[depth])
    after = before.copy()
    after[..., 3] -= 1
    with pytest.raises(ValueError, match="alpha"):
        build_patch(before, after, dict(x=0, y=0, color_depth=depth))


def test_recolor_patch_across_row_blocks():
    before = np.full((514, 512, 4), 65535, pixels.DTYPES["U16"])
    before[511, 3, 3] = before[513, 5, 3] = 32768
    after = before.copy()
    after[511, 3, 0] = after[512, 5, 0] = after[513, 5, 0] = 0
    before.flags.writeable = after.flags.writeable = False
    patch = build_patch(before, after, dict(x=-4, y=-512, color_depth="U16"))
    assert patch.origin == (-1, -1) and patch.changed_pixels == 3
    assert patch.hide_mask == bytes([255, 0, 0, 0, 0, 0, 0, 0, 255])
    np.testing.assert_array_equal(patch.bgra[..., 3], [[32768, 0, 0], [0, 0, 65535], [0, 0, 32768]])


@pytest.mark.parametrize("depth,maximum", [("U8", 255), ("U16", 65535)])
def test_sparse_patch_matches_channelwise_oracle_on_strided_rows(depth, maximum):
    rng = np.random.default_rng(196)
    before = rng.integers(0, maximum + 1, (19, 37, 4), dtype=pixels.DTYPES[depth])[:, 1:-1]
    before[..., 3] = rng.choice([0, 1, maximum // 2, maximum - 1, maximum], before.shape[:2])
    after = np.empty((19, 39, 4), dtype=before.dtype)[:, 2:-2]
    after[:] = before
    after[1:-1:2, 2:-2:3, :3] ^= 1
    after[3, 1, 2] ^= maximum
    assert not before.flags.c_contiguous and not after.flags.c_contiguous
    before.flags.writeable = after.flags.writeable = False
    inputs = before.tobytes(), after.tobytes()

    changed = (before[..., 3] > 0) & np.any(before != after, axis=2)
    ys, xs = np.nonzero(changed)
    top, left = int(ys.min()), int(xs.min())
    crop = np.s_[top:ys.max() + 1, left:xs.max() + 1]
    expected = np.zeros_like(before)
    expected[changed] = after[changed]
    hidden = (changed & (before[..., 3] < maximum)).astype(np.uint8) * 255
    patch = build_patch(before, after, dict(x=-41, y=-20, color_depth=depth))
    assert patch.origin == (left - 41, top - 20)
    assert patch.changed_pixels == len(ys)
    assert patch.bgra.dtype == before.dtype and patch.bgra.shape == expected[crop].shape
    assert patch.bgra.tobytes() == expected[crop].tobytes()
    assert patch.hide_mask == hidden[crop].tobytes()
    assert inputs == (before.tobytes(), after.tobytes())


@pytest.mark.parametrize("depth,maximum", [("U8", 255), ("U16", 65535)])
def test_dense_patch_reuses_the_native_result(depth, maximum):
    before = np.full((9, 17, 4), maximum, pixels.DTYPES[depth])
    after = before.copy()
    after[..., 2] -= 1
    before.flags.writeable = after.flags.writeable = False
    patch = build_patch(before, after, dict(x=-1, y=2, color_depth=depth))
    assert patch.changed_pixels == 9 * 17 and patch.origin == (-1, 2)
    assert patch.hide_mask is None and np.shares_memory(patch.bgra, after)
    np.testing.assert_array_equal(patch.bgra, after)
    meta = dict(width=17, height=9, color_depth=depth, channel_order="BGRA")
    buffer = pixels.native_buffer(patch.bgra, meta)
    assert len(buffer) == after.nbytes and np.shares_memory(np.frombuffer(buffer, np.uint8), after)


@pytest.mark.parametrize("shape,dtype", [
    ((1, 2, 3), np.uint8), ((1, 2), np.uint8), ((1, 2, 4), np.uint16), ((1, 2, 4), np.float32),
])
def test_native_patch_rejects_invalid_input_format(shape, dtype):
    invalid = np.zeros(shape, dtype)
    valid = np.zeros((1, 2, 4), np.uint8)
    for before, after in ((invalid, invalid), (valid, invalid), (invalid, valid)):
        with pytest.raises(ValueError):
            build_patch(before, after, dict(x=0, y=0, color_depth="U8"))


@pytest.mark.parametrize("wrong", [
    {"width": 2}, {"height": 2}, {"channel_order": "RGBA"}, {"color_depth": "U16"},
])
def test_native_buffer_rejects_inconsistent_metadata(wrong):
    meta = dict(width=1, height=1, channel_order="BGRA", color_depth="U8")
    with pytest.raises(ValueError):
        pixels.native_buffer(np.zeros((1, 1, 4), np.uint8), {**meta, **wrong})


def test_recolor_mask_uses_separate_private_file(runtime_env):
    class Bridge:
        def call(self, op, payload):
            assert op == "node.create_patch" and payload["type"] == "recolor_patch"
            assert payload["source_guard"] == guard
            assert Path(payload["pixels"]["path"]) == dst
            assert src.read_bytes() == b"original"
            assert dst.read_bytes() == bytes([255, 255, 255, 128])
            mask = payload["hide_mask"]
            path = Path(mask["path"])
            assert path.parent == src.parent and path not in (src, dst)
            assert mask == dict(x=-1, y=-3, width=1, height=1, path=str(path),
                                sha256=sha256(bytes([255])).hexdigest())
            assert payload["pixels"]["sha256"] == sha256(bgra).hexdigest()
            assert path.read_bytes() == bytes([255])
            return {"undo_steps": 2}

    guard = {"region": [-2, -3, 2, 1]}
    bgra = pixels.quantize_bgra(np.array([[[1, 1, 1, 0.5]]], np.float32), "U8")
    fmt = dict(color_depth="U8", channel_order="BGRA")
    with pixel_exchange() as (src, dst):
        src.write_bytes(b"original")
        edit, bounds = create_paint_layer(
            Bridge(), "doc", "paint", bgra, (-1, -3), fmt, {"above": "source"}, dst, protocol.monotonic() + 5,
            source_guard=guard, local_recolor=True, hide_mask=bytes([255]),
        )
        assert edit["undo_steps"] == 2 and bounds == dict(x=-1, y=-3, width=1, height=1)
    assert not src.parent.exists()


@pytest.mark.parametrize("depth,maximum", [("U8", 255), ("U16", 65535)])
def test_native_write_preserves_bgra_rows_without_padding(runtime_env, depth, maximum):
    source = np.arange(5 * 7 * 4, dtype=pixels.DTYPES[depth]).reshape(5, 7, 4)
    source[..., 2] += maximum // 4
    source[..., 3] = maximum
    bgra = source[:, 2:5]
    bgra.flags.writeable = False
    assert not bgra.flags.c_contiguous

    def write(op, payload):
        assert op == "node.create_patch" and payload["type"] == "recolor_patch"
        assert Path(payload["pixels"]["path"]).read_bytes() == bgra.tobytes()
        assert "hide_mask" not in payload
        return {"undo_steps": 1}

    with pixel_exchange() as (_, dst):
        edit, bounds = create_paint_layer(
            SimpleNamespace(call=write), "doc", "paint", bgra, (2, 0), dict(color_depth=depth, channel_order="BGRA"),
            {"above": "source"}, dst, protocol.monotonic() + 5, source_guard={"region": [0, 0, 7, 5]},
            local_recolor=True,
        )
        assert edit["undo_steps"] == 1 and bounds == dict(x=2, y=0, width=3, height=5)


@pytest.mark.parametrize("options", [
    dict(local_recolor=True),
    dict(local_recolor=True, source_guard={}, mask_source=True),
    dict(hide_mask=bytes([255])),
    dict(local_recolor=True, source_guard={}, hide_mask=bytes(2)),
])
def test_inconsistent_mask_request_is_rejected_before_write(tmp_path, options):
    dst = tmp_path / "paint.bin"
    with pytest.raises(protocol.OpError) as caught:
        create_paint_layer(
            None, "doc", "paint", np.ones((1, 1, 4), np.float32), (0, 0),
            dict(color_depth="U8", channel_order="BGRA"), {}, dst, protocol.monotonic() + 5, **options,
        )
    assert caught.value.code == protocol.INVALID_PARAMS and not dst.exists()


@pytest.mark.parametrize("first", [{"composite_check_required": True}, {}], ids=["risky", "unknown"])
def test_later_recolors_cannot_clear_pending_composite_check(monkeypatch, first):
    client = SimpleNamespace(
        handshake=lambda: {"features": ["source_guard_v1", "local_recolor_v2", "recolor_export_v1"]},
        call=lambda op, params: {"document_id": "doc-" + "a" * 32 + "-1"},
    )
    edits = [
        dict(changed_pixels=1, **first),
        dict(changed_pixels=1, composite_check_required=False),
        dict(changed_pixels=0, undo_steps=0),
    ]
    replies = iter(edits)

    def execute(domain, command, params, **kwargs):
        assert domain == "adjust"
        return next(replies)

    monkeypatch.setattr(kernel, "execute", execute)
    steps = [dict(domain="adjust", command="+recolor", params={}, layer=None) for _ in edits]
    steps.append(dict(domain="file", command="+export", params={}, layer=None))
    with pytest.raises(protocol.OpError) as caught:
        kernel._batch(steps, client, {}, "batch", protocol.monotonic() + 5, {})
    details = caught.value.details
    assert details["results"] == edits and details["failed_step"] == 4
    assert details["failed_effect"]["phase"] == "check_composite"
    assert not details["failed_effect"]["business_sent"]
