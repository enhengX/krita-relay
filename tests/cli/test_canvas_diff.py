"""Tests for canvas +snapshot and canvas +diff (offline, fake Bridge, and batch guard)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import sys
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from krita_relay import app, kernel, paths
from krita_relay.contract.wire import protocol
from krita_relay.imaging import diff
from krita_relay_bridge.ops import build_ops

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugin.fakes import FakeDocument, FakeInfoObject, FakeNode, Selection, make_context, single_document, write_valid_image
from plugin.test_cli_bridge_integration import _LocalOpsClient


def _bgra_from_png(path: Path) -> np.ndarray:
    img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    assert img is not None
    if img.shape[2] == 3:
        img = np.concatenate([img, np.full(img.shape[:2] + (1,), 255, dtype=np.uint8)], axis=-1)
    return img


def _make_snapshot_env(tmp_path, monkeypatch, capsys, *, width=8, height=6, pixels=None, depth="U8"):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(Selection=Selection, InfoObject=FakeInfoObject))
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    bpp = 4 if depth == "U8" else 8
    raw = pixels if pixels is not None else (bytes([10, 20, 30, 255]) * (width * height) if bpp == 4 else struct.pack("<4H", 100, 200, 300, 65535) * (width * height))
    color = ("RGBA", depth, "sRGB-elle-V2-srgbtrc.icc")
    layer = FakeNode("Photo", bounds=(0, 0, width, height), color=color, pixels=raw)
    layer.layerStyleToAsl = lambda: ""
    doc = FakeDocument("art.kra", width=width, height=height, layers=[layer], active_node=layer, color=color)
    doc.rootNode().pixels = raw
    doc.batchmode = lambda: doc._batch
    doc.setBatchmode = lambda flag: setattr(doc, "_batch", flag)
    ctx = make_context(single_document(doc), confine_cache_paths=True)
    client = _LocalOpsClient(build_ops(ctx))
    monkeypatch.setattr(kernel, "OpsClient", client)

    def run(*args):
        code = app.main(list(args))
        reply = json.loads(capsys.readouterr().out)
        assert code == int(not reply["ok"]), reply
        return reply

    return SimpleNamespace(doc=doc, layer=layer, ctx=ctx, client=client, run=run, raw=raw)


def _save_pair(tmp_path, monkeypatch, before_bgra: np.ndarray, after_bgra: np.ndarray, *,
               depth="U8", full_canvas=True, origin=(0, 0), canvas_size=None):
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    h, w = before_bgra.shape[:2]
    bpp = 4 if depth == "U8" else 8
    src = tmp_path / "before.bin"
    after = tmp_path / "after.bin"
    src.write_bytes(before_bgra.tobytes())
    paths.private_file(src)
    after.write_bytes(after_bgra.tobytes())
    paths.private_file(after)
    csize = canvas_size or ({"width": w, "height": h} if full_canvas else {"width": w + 4, "height": h + 4})
    meta = {
        "document_id": "doc-" + "a" * 32 + "-1",
        "uuid": "merged",
        "name": "merged",
        "x": origin[0], "y": origin[1], "width": w, "height": h,
        "color_model": "RGBA", "color_depth": depth, "color_profile": "sRGB-elle-V2-srgbtrc.icc",
        "channel_order": "BGRA", "bytes_per_pixel": bpp, "frame": 0,
    }
    snap = diff.save_snapshot(src, meta, scope="composite", canvas_size=csize)
    record, bin_path = diff.load_snapshot(snap["snapshot_id"])
    return record, bin_path, after


def test_market_fixture_exact_diff_metrics(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    before = _bgra_from_png(root / "assets" / "market.png")
    after = _bgra_from_png(root / "assets" / "market-title.png")
    record, bin_path, after_path = _save_pair(tmp_path, monkeypatch, before, after)

    metrics, preview = diff.diff_files(
        bin_path, after_path, record,
        allow_rect={"x": 40, "y": 370, "width": 390, "height": 220},
        preserve_alpha=True,
    )
    assert preview is None
    assert metrics["changed_pixels"] == 20165
    assert metrics["changed_bbox"] == {"x": 48, "y": 392, "width": 357, "height": 180}
    assert metrics["outside_pixels"] == 0
    assert metrics["alpha_changed_pixels"] == 0
    assert metrics["verdict"] == "pass"
    assert metrics["violations"] == []


def test_outside_leak_and_alpha_only_and_hidden_rgb(tmp_path, monkeypatch):
    before = np.full((6, 6, 4), (10, 20, 30, 255), dtype=np.uint8)
    before[0, 0] = (1, 2, 3, 0)
    after = before.copy()
    # Hidden RGB change under alpha == 0 must be ignored.
    after[0, 0] = (200, 210, 220, 0)
    record, bin_path, after_path = _save_pair(tmp_path, monkeypatch, before, after)
    m, _ = diff.diff_files(bin_path, after_path, record, allow_rect={"x": 1, "y": 1, "width": 3, "height": 3}, preserve_alpha=True)
    assert m["changed_pixels"] == 0 and m["outside_pixels"] == 0 and m["alpha_changed_pixels"] == 0
    assert m["verdict"] == "unchanged" and m["changed_bbox"] is None

    # One leaked pixel outside allow_rect fails.
    after[5, 5] = (99, 20, 30, 255)
    after_path.write_bytes(after.tobytes())
    m, _ = diff.diff_files(bin_path, after_path, record, allow_rect={"x": 1, "y": 1, "width": 3, "height": 3})
    assert m["outside_pixels"] == 1 and m["verdict"] == "fail" and m["violations"] == ["outside_changed"]

    # Alpha-only change inside allow_rect fails only when preserve_alpha=True.
    after = before.copy()
    after[2, 2, 3] = 200
    after_path.write_bytes(after.tobytes())
    m_strict, _ = diff.diff_files(bin_path, after_path, record, allow_rect={"x": 1, "y": 1, "width": 3, "height": 3}, preserve_alpha=True)
    m_loose, _ = diff.diff_files(bin_path, after_path, record, allow_rect={"x": 1, "y": 1, "width": 3, "height": 3}, preserve_alpha=False)
    assert m_strict["alpha_changed_pixels"] == 1 and m_strict["verdict"] == "fail" and m_strict["violations"] == ["alpha_changed"]
    assert m_loose["alpha_changed_pixels"] == 1 and m_loose["verdict"] == "pass" and m_loose["outside_pixels"] == 0


@pytest.mark.parametrize("depth,dtype", [("U8", np.uint8), ("U16", np.uint16)])
def test_preserve_alpha_is_exact_even_with_rgb_tolerance(tmp_path, monkeypatch, depth, dtype):
    before = np.full((4, 4, 4), 20, dtype=dtype)
    before[0, 0, 3] = 0
    after = before.copy()
    after[0, 0, 3] = 1
    after[1, 1, 3] -= 1
    after[2, 2, 0] += 1
    record, path, current = _save_pair(tmp_path, monkeypatch, before, after, depth=depth)
    loose, _ = diff.diff_files(path, current, record, threshold=1)
    strict, _ = diff.diff_files(path, current, record, threshold=1, preserve_alpha=True)
    assert loose["verdict"] == "unchanged" and loose["changed_pixels"] == 0
    assert strict["verdict"] == "fail" and strict["violations"] == ["alpha_changed"]
    assert strict["changed_pixels"] == strict["alpha_changed_pixels"] == 2
    assert strict["changed_bbox"] == {"x": 0, "y": 0, "width": 2, "height": 2}


def test_u16_native_threshold_and_hidden_rgb(tmp_path, monkeypatch):
    before = np.full((4, 4, 4), (1000, 2000, 3000, 65535), dtype=np.uint16)
    before[0, 0] = (1, 2, 3, 0)
    after = before.copy()
    after[0, 0] = (50000, 40000, 30000, 0)
    after[2, 2, 0] = 1001  # 1 U16 unit delta
    record, bin_path, after_path = _save_pair(tmp_path, monkeypatch, before, after, depth="U16")

    m0, _ = diff.diff_files(bin_path, after_path, record, threshold=0)
    m1, _ = diff.diff_files(bin_path, after_path, record, threshold=1)
    assert m0["changed_pixels"] == 1 and m0["changed_bbox"] == {"x": 2, "y": 2, "width": 1, "height": 1}
    assert m1["changed_pixels"] == 0 and m1["verdict"] == "unchanged"

    after[1, 1, 3] = 65000
    after_path.write_bytes(after.tobytes())
    ma, _ = diff.diff_files(bin_path, after_path, record, preserve_alpha=True)
    assert ma["alpha_changed_pixels"] == 1 and ma["verdict"] == "fail"


def test_partial_snapshot_never_claims_zero_outside(tmp_path, monkeypatch):
    before = np.full((4, 4, 4), (10, 20, 30, 255), dtype=np.uint8)
    after = before.copy()
    after[1, 1] = (200, 20, 30, 255)
    record, bin_path, after_path = _save_pair(tmp_path, monkeypatch, before, after, full_canvas=False, origin=(2, 2))
    assert not record["full_canvas"]

    m_ok, _ = diff.diff_files(bin_path, after_path, record, allow_rect={"x": 2, "y": 2, "width": 3, "height": 3})
    assert m_ok["outside_pixels"] is None and m_ok["verdict"] == "partial"

    m_leak, _ = diff.diff_files(bin_path, after_path, record, allow_rect={"x": 2, "y": 2, "width": 1, "height": 1})
    assert m_leak["outside_pixels"] == 1 and m_leak["verdict"] == "fail"


@pytest.mark.parametrize("mutation", ["doc_switch", "resize", "depth", "profile", "frame", "scope"])
def test_diff_rejects_unverifiable_state_changes(tmp_path, monkeypatch, capsys, mutation):
    env = _make_snapshot_env(tmp_path, monkeypatch, capsys)
    snap = env.run("canvas", "+snapshot")["result"]
    assert "snapshots" in {p.name for p in (paths.cache_dir()).iterdir()}
    assert "snapshot" not in json.dumps(snap).lower() or "snapshot_id" in snap
    assert str(tmp_path) not in json.dumps(snap)

    if mutation == "doc_switch":
        other = FakeDocument("other.kra", width=8, height=6)
        other.rootNode().pixels = env.raw
        env.ctx.app().docs.append(other)
        env.ctx.app().active = other
        env.ctx.app().windows()[0].addView(other)
        code_implicit = app.main(["canvas", "+diff", "--before", snap["snapshot_id"]])
        assert code_implicit == 1 and "Document changed" in json.loads(capsys.readouterr().out)["error"]["message"]
        code = app.main(["canvas", "+diff", "--before", snap["snapshot_id"], "--doc", "other.kra"])
        assert code == 1 and "Document changed" in json.loads(capsys.readouterr().out)["error"]["message"]
        return
    if mutation == "resize":
        env.doc._w = 10
    elif mutation == "depth":
        env.doc._color = env.doc.rootNode()._color = ("RGBA", "U16", "sRGB-elle-V2-srgbtrc.icc")
    elif mutation == "profile":
        env.doc._color = env.doc.rootNode()._color = ("RGBA", "U8", "sRGB-elle-V2-g10.icc")
    elif mutation == "frame":
        env.doc._frame = 3
    elif mutation == "scope":
        code = app.main(["canvas", "+diff", "--before", snap["snapshot_id"], "--layer", "Photo"])
        assert code == 1
        assert "composite" in json.loads(capsys.readouterr().out)["error"]["message"]
        return

    code = app.main(["canvas", "+diff", "--before", snap["snapshot_id"]])
    out = json.loads(capsys.readouterr().out)
    assert code == 1 and not out["ok"]


def test_hidden_layer_edit_differs_between_composite_and_layer_scope(tmp_path, monkeypatch, capsys):
    env = _make_snapshot_env(tmp_path, monkeypatch, capsys)
    env.layer._visible = False
    snap_comp = env.run("canvas", "+snapshot")["result"]
    snap_layer = env.run("canvas", "+snapshot", "--layer", "Photo")["result"]
    env.layer.pixels = bytes([255, 0, 0, 255]) * (8 * 6)
    res_comp = env.run("canvas", "+diff", "--before", snap_comp["snapshot_id"])["result"]
    res_layer = env.run("canvas", "+diff", "--before", snap_layer["snapshot_id"], "--layer", "Photo")["result"]
    assert res_comp["changed_pixels"] == 0 and res_comp["verdict"] == "unchanged"
    assert res_layer["changed_pixels"] == 48 and res_layer["full_canvas"] is False


def test_snapshot_storage_security_ttl_tamper_and_eviction(tmp_path, monkeypatch):
    before = np.full((4, 4, 4), (10, 20, 30, 255), dtype=np.uint8)
    record, bin_path, after_path = _save_pair(tmp_path, monkeypatch, before, before)

    # Tampered bytes fail SHA-256 verification.
    orig = bin_path.read_bytes()
    tampered = bytearray(orig)
    tampered[0] ^= 0xFF
    bin_path.write_bytes(bytes(tampered))
    with pytest.raises(protocol.OpError, match="corrupted"):
        diff.diff_files(bin_path, after_path, record)
    bin_path.write_bytes(orig)

    # Oversized snapshot is rejected without deleting existing valid snapshots.
    src = tmp_path / "huge.bin"
    src.write_bytes(b"")
    monkeypatch.setattr(paths, "SNAPSHOT_MAX_BYTES", 16)
    with pytest.raises(protocol.OpError, match="limit"):
        diff.save_snapshot(src, {
            "document_id": "doc-" + "a" * 32 + "-1", "uuid": "merged", "name": "merged",
            "x": 0, "y": 0, "width": 4, "height": 4,
            "color_model": "RGBA", "color_depth": "U8", "color_profile": "sRGB-elle-V2-srgbtrc.icc",
            "channel_order": "BGRA", "bytes_per_pixel": 4, "frame": 0,
        }, scope="composite", canvas_size={"width": 4, "height": 4})
    assert bin_path.exists()

    # Expired TTL is rejected (and GC removes the expired snapshot).
    with pytest.raises(protocol.OpError, match="expired"):
        diff.load_snapshot(record["snapshot_id"], now=time.time() + paths.SNAPSHOT_TTL_SECONDS + 5)
    assert not bin_path.exists()

    # Re-create and verify 5th snapshot evicts the 1st.
    monkeypatch.setattr(paths, "SNAPSHOT_MAX_BYTES", 256 * 1024 * 1024)
    ids = []
    for _ in range(5):
        src.write_bytes(before.tobytes())
        paths.private_file(src)
        ids.append(diff.save_snapshot(src, {
            "document_id": "doc-" + "a" * 32 + "-1", "uuid": "merged", "name": "merged",
            "x": 0, "y": 0, "width": 4, "height": 4,
            "color_model": "RGBA", "color_depth": "U8", "color_profile": "sRGB-elle-V2-srgbtrc.icc",
            "channel_order": "BGRA", "bytes_per_pixel": 4, "frame": 0,
        }, scope="composite", canvas_size={"width": 4, "height": 4})["snapshot_id"])
    with pytest.raises(protocol.OpError, match="expired"):
        diff.load_snapshot(ids[0])
    assert diff.load_snapshot(ids[-1])[0]["snapshot_id"] == ids[-1]

    # Symlink rejection (skip cleanly when Windows denies symlink privilege).
    json_path = paths.cache_dir() / "snapshots" / f"snap-{ids[-1]}.json"
    fake_target = tmp_path / "target.json"
    fake_target.write_text(json_path.read_text("utf-8"), encoding="utf-8")
    json_path.unlink()
    try:
        os.symlink(fake_target, json_path)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(protocol.OpError):
        diff.load_snapshot(ids[-1])


def test_striped_streaming_matches_full_and_diff_preview_preserves_leak(tmp_path, monkeypatch, capsys):
    env = _make_snapshot_env(tmp_path, monkeypatch, capsys, width=64, height=48, pixels=bytes([10, 20, 30, 255]) * (64 * 48))
    snap = env.run("canvas", "+snapshot")["result"]
    buf = bytearray(env.raw)
    # 1 leaked pixel near bottom-right corner.
    idx = (47 * 64 + 63) * 4
    buf[idx:idx + 4] = bytes([0, 0, 255, 255])
    env.doc.rootNode().pixels = bytes(buf)
    env.layer.pixels = bytes(buf)

    monkeypatch.setattr(diff, "_STRIP_PIXELS", 128)
    result = env.run(
        "canvas", "+diff", "--before", snap["snapshot_id"],
        "--allow-rect", '{"x":0,"y":0,"width":20,"height":20}', "--diff-preview",
    )["result"]
    assert result["changed_pixels"] == 1 and result["outside_pixels"] == 1 and result["verdict"] == "fail"
    preview_path = Path(result["diff_image_path"])
    assert preview_path.exists() and preview_path.parent == paths.cache_dir() / "views"
    img = cv2.imread(str(preview_path), cv2.IMREAD_COLOR)
    assert img is not None and img.shape == (48, 64, 3)
    assert tuple(img[47, 63].tolist()) == (40, 40, 255)


def test_diff_preview_downscaled_keeps_single_leak_red(tmp_path, monkeypatch):
    before = np.full((20, 20, 4), (40, 40, 40, 255), dtype=np.uint8)
    after = before.copy()
    after[19, 19] = (0, 255, 0, 255)
    record, bin_path, after_path = _save_pair(tmp_path, monkeypatch, before, after)
    metrics, preview = diff.diff_files(
        bin_path, after_path, record,
        allow_rect={"x": 0, "y": 0, "width": 5, "height": 5},
        preview_max_size=4,
    )
    assert metrics["outside_pixels"] == 1 and preview is not None and preview.shape == (4, 4, 3)
    assert (preview == (40, 40, 255)).all(axis=2).any()


def test_alpha_change_within_color_tolerance_blocks_batch_export(tmp_path, monkeypatch, capsys):
    env = _make_snapshot_env(tmp_path, monkeypatch, capsys)
    snapshot = env.run("canvas", "+snapshot")["result"]
    env.doc.rootNode().pixels = env.raw[:3] + b"\xfe" + env.raw[4:]
    env.doc.exportImage = lambda *args: pytest.fail("unexpected export")
    steps = [
        dict(domain="canvas", command="+diff", params=dict(before=snapshot["snapshot_id"],
                                                          threshold=1, preserve_alpha=True)),
        dict(domain="file", command="+export", params=dict(path=str(tmp_path / "out.png"))),
    ]
    failure = env.run("batch", "--steps", json.dumps(steps))["error"]["details"]
    assert failure["results"][0]["alpha_changed_pixels"] == 1
    assert failure["failed_step"] == 2 and failure["failed_effect"]["phase"] == "check_diff"


def test_batch_export_blocked_on_diff_fail_and_diff_pass_never_clears_composite_risk(tmp_path, monkeypatch, capsys):
    red = bytes([0, 0, 255, 128])
    env = _make_snapshot_env(tmp_path, monkeypatch, capsys, width=4, height=4, pixels=red * 16)
    # FakeDocument does not auto-composite new child layers onto rootNode().pixels.
    env.doc.rootNode().projectionPixelData = lambda x, y, w, h: env.doc.rootNode().childNodes()[-1].pixels
    dest = tmp_path / "out.png"
    dest.write_bytes(b"old")
    env.doc.exportImage = lambda path, info: (write_valid_image(path, 4, 4), True)[1]

    snap = env.run("canvas", "+snapshot")["result"]
    # Fail diff -> subsequent export stopped at check_diff without auto-undo.
    steps_fail = [
        dict(domain="adjust", command="+replace-color", layer="Photo",
             params=dict(source_color="#ff0000", target_color="#00ff00")),
        dict(domain="canvas", command="+diff",
             params=dict(before=snap["snapshot_id"], allow_rect=dict(x=0, y=0, width=1, height=1))),
        dict(domain="file", command="+export", params=dict(path=str(dest), overwrite=True)),
    ]
    code = app.main(["batch", "--steps", json.dumps(steps_fail)])
    reply = json.loads(capsys.readouterr().out)
    assert code == 1 and not reply["ok"]
    details = reply["error"]["details"]
    assert details["failed_step"] == 3
    assert details["failed_effect"]["phase"] == "check_diff"
    assert details["failed_effect"]["outcome"] == "not_applied"
    assert details["results"][1]["verdict"] == "fail"
    assert dest.read_bytes() == b"old"
    assert len(env.doc.stack.done) == 2  # no auto-undo

    # Composite risk still blocks export even if +diff passes.
    blue_src = FakeNode("Photo2", uuid="00000000-0000-0000-0000-000000000099", bounds=(0, 0, 4, 4),
                        color=("RGBA", "U8", "sRGB-elle-V2-srgbtrc.icc"), pixels=red * 16)
    blue_src.layerStyleToAsl = lambda: "<style/>"
    env.doc.rootNode().addChildNode(blue_src, None)
    snap2 = env.run("canvas", "+snapshot")["result"]
    steps_risk = [
        dict(domain="adjust", command="+replace-color", layer="Photo2",
             params=dict(source_color="#ff0000", target_color="#0000ff")),
        dict(domain="canvas", command="+diff", params=dict(before=snap2["snapshot_id"])),
        dict(domain="file", command="+export", params=dict(path=str(dest), overwrite=True)),
    ]
    code = app.main(["batch", "--steps", json.dumps(steps_risk)])
    reply = json.loads(capsys.readouterr().out)
    assert code == 1 and reply["error"]["details"]["failed_step"] == 3, reply
    assert reply["error"]["details"]["results"][1]["verdict"] == "pass"
    assert reply["error"]["details"]["failed_effect"]["phase"] == "check_composite"
    assert dest.read_bytes() == b"old"


def test_legacy_bridge_without_frame_or_canvas_size_still_works(tmp_path, monkeypatch, capsys):
    env = _make_snapshot_env(tmp_path, monkeypatch, capsys)
    orig_call = env.client.call

    def legacy_call(op, params=None):
        res = orig_call(op, params)
        if op == "node.read_pixels":
            res = {k: v for k, v in res.items() if k not in ("frame", "canvas_width", "canvas_height")}
        return res

    env.client.call = legacy_call
    snap = env.run("canvas", "+snapshot")["result"]
    assert snap["frame"] is None and snap["canvas_size"] == {"width": 8, "height": 6} and snap["full_canvas"] is True
    res = env.run("canvas", "+diff", "--before", snap["snapshot_id"])["result"]
    assert res["verdict"] == "unchanged" and res["frame"] is None


def test_snapshot_rejects_malformed_document_id(tmp_path, monkeypatch, capsys):
    env = _make_snapshot_env(tmp_path, monkeypatch, capsys)
    orig_call = env.client.call

    def bad_id_call(op, params=None):
        res = orig_call(op, params)
        if op == "node.read_pixels":
            res = {**res, "document_id": "art.kra"}
        return res

    env.client.call = bad_id_call
    code = app.main(["canvas", "+snapshot"])
    reply = json.loads(capsys.readouterr().out)
    assert code == 1 and reply["error"]["code"] == protocol.PROTOCOL_MISMATCH
    snap_dir = paths.cache_dir() / "snapshots"
    assert not snap_dir.exists() or not list(snap_dir.iterdir())


@pytest.mark.parametrize("shrink_to", ["partial", "empty"])
def test_single_layer_diff_succeeds_when_layer_bounds_shrink_or_empty(tmp_path, monkeypatch, capsys, shrink_to):
    env = _make_snapshot_env(tmp_path, monkeypatch, capsys, width=4, height=4)
    snap = env.run("canvas", "+snapshot", "--layer", "Photo")["result"]
    if shrink_to == "partial":
        env.layer._bounds = (1, 1, 2, 2)
        env.layer.pixels = bytes([10, 20, 30, 255]) * 4
        expected_changed = 12
    else:
        env.layer._bounds = (0, 0, 0, 0)
        env.layer.pixels = b""
        expected_changed = 16
    res = env.run("canvas", "+diff", "--before", snap["snapshot_id"], "--layer", "Photo", "--preserve-alpha")["result"]
    assert res["changed_pixels"] == expected_changed
    assert res["alpha_changed_pixels"] == expected_changed
    assert res["verdict"] == "fail" and res["violations"] == ["alpha_changed"]


def test_save_and_load_snapshot_validate_strict_schema_and_redact_paths(tmp_path, monkeypatch):
    before = np.full((4, 4, 4), (10, 20, 30, 255), dtype=np.uint8)
    record, bin_path, _ = _save_pair(tmp_path, monkeypatch, before, before, full_canvas=False, origin=(1, 1))
    json_path = paths.cache_dir() / "snapshots" / f"snap-{record['snapshot_id']}.json"

    # Spoofed full_canvas ("false" string or True on partial snapshot) must be rejected.
    for spoof in ("false", True):
        bad = {**record, "full_canvas": spoof}
        json_path.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(protocol.OpError, match="expired"):
            diff.load_snapshot(record["snapshot_id"])

    # Malformed Bridge metadata raises PROTOCOL_MISMATCH (never KeyError) and missing file redacts path.
    src = tmp_path / "missing-secret.bin"
    with pytest.raises(protocol.OpError) as err:
        diff.save_snapshot(src, {
            "document_id": "doc-" + "a" * 32 + "-1", "uuid": "merged", "name": "merged",
            "x": 0, "y": 0, "width": 4, "height": 4,
            "color_model": "RGBA", "color_depth": "U8", "color_profile": "sRGB",
            "channel_order": "BGRA", "bytes_per_pixel": 4, "frame": 0,
        }, scope="composite", canvas_size={"width": 4, "height": 4})
    assert str(tmp_path) not in err.value.message

    with pytest.raises(protocol.OpError) as bad_meta:
        diff.save_snapshot(bin_path, {"document_id": "doc-" + "a" * 32 + "-1"}, scope="composite",
                           canvas_size={"width": 4, "height": 4})
    assert bad_meta.value.code == protocol.PROTOCOL_MISMATCH


def test_diff_norm1000_partial_batch_block_u16_preview_and_f16_rejected(tmp_path, monkeypatch, capsys):
    # norm1000 allow_rect + partial snapshot blocks batch export at check_diff.
    env = _make_snapshot_env(tmp_path, monkeypatch, capsys, width=10, height=10)
    dest = tmp_path / "out.png"
    dest.write_bytes(b"old")
    snap = env.run("canvas", "+snapshot", "--region", '{"x":0,"y":0,"width":5,"height":5}')["result"]
    assert snap["full_canvas"] is False
    steps = [
        dict(domain="canvas", command="+diff",
             params=dict(before=snap["snapshot_id"], coord_space="norm1000",
                         allow_rect=dict(x=0, y=0, width=500, height=500))),
        dict(domain="file", command="+export", params=dict(path=str(dest), overwrite=True)),
    ]
    code = app.main(["batch", "--steps", json.dumps(steps)])
    reply = json.loads(capsys.readouterr().out)
    assert code == 1 and reply["error"]["details"]["results"][0]["verdict"] == "partial"
    assert reply["error"]["details"]["failed_effect"]["phase"] == "check_diff"
    assert dest.read_bytes() == b"old"

    # U16 diff preview writes valid PNG and preserves highlight.
    u16_before = np.full((6, 6, 4), (1000, 2000, 3000, 65535), dtype=np.uint16)
    u16_after = u16_before.copy()
    u16_after[5, 5] = (60000, 1000, 1000, 65535)
    rec, bpath, apath = _save_pair(tmp_path, monkeypatch, u16_before, u16_after, depth="U16")
    metrics, preview = diff.diff_files(bpath, apath, rec, allow_rect={"x": 0, "y": 0, "width": 2, "height": 2},
                                       preview_max_size=6)
    assert metrics["outside_pixels"] == 1 and preview is not None and tuple(preview[5, 5].tolist()) == (40, 40, 255)

    # Unsupported F16 rejected cleanly.
    with pytest.raises(protocol.OpError) as err:
        diff.save_snapshot(bpath, {
            "document_id": "doc-" + "a" * 32 + "-1", "uuid": "merged", "name": "merged",
            "x": 0, "y": 0, "width": 4, "height": 4,
            "color_model": "RGBA", "color_depth": "F16", "color_profile": "sRGB",
            "channel_order": "RGBA", "bytes_per_pixel": 8, "frame": 0,
        }, scope="composite", canvas_size={"width": 4, "height": 4})
    assert err.value.code == protocol.UNSUPPORTED_OPERATION


def test_save_snapshot_exdev_fallback_preserves_privacy_and_removes_source(tmp_path, monkeypatch):
    import errno

    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    before = np.full((4, 4, 4), (10, 20, 30, 255), dtype=np.uint8)
    src = tmp_path / "cross-device.bin"
    src.write_bytes(before.tobytes())
    paths.private_file(src)

    real_replace = os.replace
    failed_once = [False]

    def cross_device_once(old, new):
        if not failed_once[0] and Path(old) == src:
            failed_once[0] = True
            raise OSError(errno.EXDEV, "cross-device link")
        return real_replace(old, new)

    monkeypatch.setattr(os, "replace", cross_device_once)
    snap = diff.save_snapshot(src, {
        "document_id": "doc-" + "a" * 32 + "-1", "uuid": "merged", "name": "merged",
        "x": 0, "y": 0, "width": 4, "height": 4,
        "color_model": "RGBA", "color_depth": "U8", "color_profile": "sRGB-elle-V2-srgbtrc.icc",
        "channel_order": "BGRA", "bytes_per_pixel": 4, "frame": 0,
    }, scope="composite", canvas_size={"width": 4, "height": 4})
    assert failed_once[0] is True
    assert not src.exists()
    record, bin_path = diff.load_snapshot(snap["snapshot_id"])
    assert bin_path.read_bytes() == before.tobytes()
    if os.name != "nt":
        assert (bin_path.stat().st_mode & 0o777) == 0o600
        json_path = paths.cache_dir() / "snapshots" / f"snap-{record['snapshot_id']}.json"
        assert (json_path.stat().st_mode & 0o777) == 0o600
