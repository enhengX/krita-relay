"""Opt-in PNG compression must never silently fall back or leave a partly edited batch."""
import json

import pytest

from krita_relay import app
from krita_relay.contract.wire import protocol
from socket_bridge import socket_bridge


def _run(capsys, *args, ok=True):
    assert app.main(list(args)) == int(not ok)
    return json.loads(capsys.readouterr().out)["result" if ok else "error"]


def test_fast_png_dry_run_and_format(runtime_env, tmp_path, capsys):
    field = _run(capsys, "schema", "file", "+export")["params"]["properties"]["fast_png"]
    assert field["type"] == "boolean" and field["default"] is False
    base = ("file", "+export", "--dry-run", "--path")
    path = str(tmp_path / "output.PNG")
    result = _run(capsys, *base, path, "--fast-png")
    assert result["request"]["params"] == {"path": path, "fast_png": True, "overwrite": False}
    for suffix in ("jpg", "JPEG"):
        jpeg = str(tmp_path / f"image.{suffix}")
        error = _run(capsys, *base, jpeg, "--fast-png", ok=False)
        assert error["code"] == "INVALID_PARAMS" and ".png" in error["message"]
        assert _run(capsys, *base, jpeg, "--no-fast-png")["request"]["params"] == {
            "path": jpeg, "overwrite": False}


@pytest.mark.parametrize("value,suffix", [(1, "png"), ("true", "png"), (None, "png"), (True, "jpg")])
def test_bad_batch_export_rejected_locally(runtime_env, tmp_path, capsys, value, suffix):
    steps = [
        dict(domain="adjust", command="+monochrome"),
        dict(domain="file", command="+export", params=dict(path=str(tmp_path / f"out.{suffix}"), fast_png=value)),
    ]
    error = _run(capsys, "batch", "--steps", json.dumps(steps), ok=False)
    assert error["code"] == "INVALID_PARAMS" and "step 2" in error["message"]


@pytest.mark.parametrize("features", [None, "fast_png_v1", ["fast_png_v10"], ["fast_png_v1"], "timeout"])
def test_single_export_negotiates_fast_png(runtime_env, tmp_path, capsys, features):
    def handler(request, conn):
        if request["op"] == "hello":
            if features == "timeout":
                conn.sendall(protocol.encode(protocol.failure(request["id"], protocol.TIMEOUT, "expired")))
                return None
            return {"protocol_version": 1, "features": features}
        return {}

    doc = "doc-" + "a" * 32 + "-1"
    path = str(tmp_path / "a.png")
    ok = features == ["fast_png_v1"]
    with socket_bridge(protocol.config_dir(), handler) as (_, calls):
        result = _run(capsys, "file", "+export", "--path", path, "--fast-png", "--doc", doc, ok=ok)
    if ok:
        assert [r["op"] for r in calls] == ["hello", "doc.export"]
        assert calls[1]["params"] == dict(document_id=doc, path=path, overwrite=False, fast_png=True)
        assert calls[1]["deadline_mono"] == calls[0]["deadline_mono"]
    else:
        assert [r["op"] for r in calls] == ["hello"]
        assert result["code"] == ("TIMEOUT" if features == "timeout" else "PROTOCOL_MISMATCH")
        effect = result["details"]
        assert effect["outcome"] == "not_applied" and effect["document_id"] == doc
        assert effect["business_sent"] is False and effect["op_id"] is None


@pytest.mark.parametrize("missing,step,phase", [
    ("fast_png_v1", 4, "prepare_export"), ("recolor_export_v1", 2, "prepare_patch"),
])
def test_fast_export_preflight_precedes_open_and_recolor(runtime_env, tmp_path, capsys, missing, step, phase):
    features = ["source_guard_v1", "local_recolor_v2", "recolor_export_v1", "fast_png_v1"]
    features.remove(missing)
    steps = [
        dict(domain="file", command="+open", params=dict(path=str(tmp_path / "in.kra"))),
        dict(domain="adjust", command="+replace-color", params=dict(source_color="#ff0000", target_color="#00ff00")),
        dict(domain="file", command="+export", params=dict(path=str(tmp_path / "first.png"))),
        dict(domain="file", command="+export", params=dict(path=str(tmp_path / "out.png"), fast_png=True)),
    ]
    with socket_bridge(protocol.config_dir(), lambda req, conn: {
        "protocol_version": 1, "features": features,
    }) as (_, calls):
        error = _run(capsys, "batch", "--steps", json.dumps(steps), ok=False)
    assert [r["op"] for r in calls] == ["hello"]
    assert error["code"] == "PROTOCOL_MISMATCH"
    details = error["details"]
    assert details["failed_step"] == step and details["results"] == []
    assert details["completed"] == details["undo_steps"] == details["confirmed_undo_steps"] == 0
    effect = details["failed_effect"]
    assert effect["phase"] == phase and effect["outcome"] == "not_applied"
    assert effect["business_sent"] is False and effect["op_id"] is None


@pytest.mark.parametrize("fast_png,features", [
    (False, ["inline_sample_v1"]),
    (True, ["inline_sample_v1", "fast_png_v1"]),
])
def test_mixed_sample_and_export_batch_handles_fast_png_compat(runtime_env, tmp_path, capsys, fast_png, features):
    doc = "doc-" + "b" * 32 + "-1"
    path = str(tmp_path / "out.png")
    steps = [
        dict(domain="canvas", command="+sample-color", params=dict(x=1, y=2)),
        dict(domain="file", command="+export", params=dict(path=path, fast_png=fast_png)),
    ]
    encoded = json.dumps(steps)
    dry_params = _run(capsys, "batch", "--doc", doc, "--steps", encoded, "--dry-run")["request"]["params"]
    expected_export = {"path": path, "overwrite": False, **({"fast_png": True} if fast_png else {})}
    assert dry_params["steps"][1]["params"] == expected_export

    def handler(request, conn):
        op = request["op"]
        if op == "hello":
            return {"protocol_version": 1, "features": features}
        if op == "doc.info":
            return {"document_id": doc, "width": 8, "height": 8}
        if op == "node.read_pixels":
            return {"document_id": doc, "uuid": "root", "name": "merged", "x": 1, "y": 2, "width": 1, "height": 1,
                    "color_model": "RGBA", "color_depth": "U8", "channel_order": "BGRA", "bytes_per_pixel": 4,
                    "color_profile": "sRGB", "sample_hex": "0000ffff"}
        if op == "doc.export":
            return {"document_id": doc, "path": path, "undo_steps": 0}
        raise AssertionError(f"unexpected op {op}")

    with socket_bridge(protocol.config_dir(), handler) as (_, calls):
        result = _run(capsys, "batch", "--doc", doc, "--steps", encoded)
    assert result["completed"] == 2
    assert [r["op"] for r in calls] == ["hello", "doc.info", "node.read_pixels", "doc.export"]
    assert calls[3]["params"] == {"document_id": doc, **expected_export}
