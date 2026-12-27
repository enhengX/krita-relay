"""Local recoloring is based on visible differences after native quantization."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from krita_relay import kernel
from krita_relay.contract.wire import protocol
from krita_relay.domain_helpers import create_paint_layer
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
    assert build_patch(before, after, meta) is None
    after[1, 1, 0] = 1 / maximum
    after[1, 3, 1] = 1
    result = build_patch(before, after, meta)
    assert result.origin == (-4, 8) and result.changed_pixels == 2
    assert type(result.changed_pixels) is int
    assert result.rgba.shape == (1, 3, 4) and not result.rgba[0, 1].any()
    assert result.hide_mask == bytes([255, 0, 0])
    assert result.rgba[0, 0, 3] == before[1, 1, 3]
    assert before[1, 2, 3] == after[1, 2, 3] == 0.5
    after[1, 1, 0] = 0
    assert build_patch(before, after, meta).hide_mask is None


@pytest.mark.parametrize("depth,maximum", [("U8", 255), ("U16", 65535)])
def test_recolor_rejects_native_alpha_change(depth, maximum):
    before = np.ones((1, 1, 4), np.float32)
    after = before.copy()
    after[..., 3] -= 1 / maximum
    with pytest.raises(ValueError, match="alpha"):
        build_patch(before, after, dict(x=0, y=0, color_depth=depth))


def test_recolor_patch_across_row_blocks():
    before = np.ones((514, 512, 4), np.float32)
    before[511, 3, 3] = before[513, 5, 3] = 0.5
    after = before.copy()
    after[511, 3, 0] = after[512, 5, 0] = after[513, 5, 0] = 0
    before.flags.writeable = after.flags.writeable = False
    patch = build_patch(before, after, dict(x=-4, y=-512, color_depth="U16"))
    assert patch.origin == (-1, -1) and patch.changed_pixels == 3
    assert patch.hide_mask == bytes([255, 0, 0, 0, 0, 0, 0, 0, 255])
    np.testing.assert_array_equal(patch.rgba[..., 3], [[0.5, 0, 0], [0, 0, 1], [0, 0, 0.5]])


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
            assert mask == dict(x=-1, y=-3, width=1, height=1, path=str(path))
            assert path.read_bytes() == bytes([255])
            return {"undo_steps": 2}

    guard = {"region": [-2, -3, 2, 1]}
    rgba = np.array([[[1, 1, 1, 0.5]]], np.float32)
    fmt = dict(color_depth="U8", channel_order="BGRA")
    with pixel_exchange() as (src, dst):
        src.write_bytes(b"original")
        edit, bounds = create_paint_layer(
            Bridge(), "doc", "paint", rgba, (-1, -3), fmt, {"above": "source"}, dst, protocol.monotonic() + 5,
            source_guard=guard, local_recolor=True, hide_mask=bytes([255]),
        )
        assert edit["undo_steps"] == 2 and bounds == dict(x=-1, y=-3, width=1, height=1)
    assert not src.parent.exists()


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
        handshake=lambda: {"features": ["source_guard_v1", "local_recolor_v1"]},
        call=lambda op, params: {"document_id": "doc"},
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
