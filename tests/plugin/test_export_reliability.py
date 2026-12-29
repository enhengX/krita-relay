"""P2-4 and P2-5 contracts for export write outcomes, staging, and artifact verification."""
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from krita_relay import app, kernel
from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from krita_relay_bridge.ops import build_ops, files

from .fakes import (
    FakeDocument,
    FakeInfoObject,
    FakeNode,
    make_context,
    make_ops,
    single_document,
    write_valid_image,
)
from .test_cli_bridge_integration import _LocalOpsClient


@pytest.fixture
def export_env(monkeypatch):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc = FakeDocument(width=12, height=8)
    doc.batchmode = lambda: doc._batch
    doc.setBatchmode = lambda value: setattr(doc, "_batch", value)
    return doc


def _image_bytes(tmp_path, suffix, w, h, color=0xFF224466):
    sample = tmp_path / f"_sample_{w}x{h}_{color:x}{suffix}"
    data = write_valid_image(sample, w, h, color=color)
    sample.unlink()
    return data


def _corrupt_png_crc(data: bytes) -> bytes:
    idx = data.index(b"IHDR")
    crc_pos = idx + 4 + 13
    flipped = bytes([data[crc_pos] ^ 0xFF])
    return data[:crc_pos] + flipped + data[crc_pos + 1:]


def test_existing_target_without_overwrite_reports_not_applied(tmp_path, export_env):
    target = tmp_path / "existing.png"
    old = write_valid_image(target, 12, 8, color=0xFFAA0000)
    calls = []
    export_env.exportImage = lambda *args: calls.append(args) or True
    op = make_ops(single_document(export_env))["doc.export"]
    with pytest.raises(OpError) as caught:
        op({"path": str(target), "overwrite": False})
    assert caught.value.code == protocol.INVALID_PARAMS
    d = caught.value.details
    assert d["outcome"] == "not_applied" and d["phase"] == "prepare_export"
    assert d["confirmed_undo_steps"] == 0
    assert not d["last_action_unknown"] and not d["undo_steps_unknown"]
    assert not calls and target.read_bytes() == old


def test_overwrite_rejects_directory_destination_before_staging(tmp_path, export_env):
    target = tmp_path / "out.png"
    target.mkdir()
    calls = []
    export_env.exportImage = lambda *args: calls.append(args) or True
    with pytest.raises(OpError) as caught:
        make_ops(single_document(export_env))["doc.export"]({"path": str(target), "overwrite": True})
    assert caught.value.code == protocol.INVALID_PARAMS
    d = caught.value.details
    assert d["outcome"] == "not_applied" and d["phase"] == "prepare_export"
    assert not d["last_action_unknown"] and d["confirmed_undo_steps"] == 0
    assert not calls and target.is_dir()


@pytest.mark.parametrize("overwrite", [False, True])
@pytest.mark.parametrize("as_batch", [False, True])
def test_cleanup_failure_after_publish_reports_applied_cleanup(tmp_path, monkeypatch, capsys, export_env, overwrite, as_batch):
    target = tmp_path / "out.png"
    if overwrite:
        write_valid_image(target, 12, 8, color=0xFFAA0000)
    expected = _image_bytes(tmp_path, ".png", 12, 8, color=0xFF00AA00)

    class FailingTemp(tempfile.TemporaryDirectory):
        def __exit__(self, exc_type, exc, tb):
            super().__exit__(exc_type, exc, tb)
            raise PermissionError("temporary directory still in use")

    monkeypatch.setattr(files, "tempfile", SimpleNamespace(TemporaryDirectory=FailingTemp))
    export_env.exportImage = lambda path, info: (Path(path).write_bytes(expected), True)[1]
    ctx = make_context(single_document(export_env))

    if as_batch:
        monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
        monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
        monkeypatch.setattr(kernel, "OpsClient", _LocalOpsClient(build_ops(ctx)))
        steps = [dict(domain="file", command="+export", params=dict(path=str(target), overwrite=overwrite))]
        assert app.main(["batch", "--steps", json.dumps(steps)]) == 1
        reply = json.loads(capsys.readouterr().out)
        d = reply["error"]["details"]["failed_effect"]
        assert reply["error"]["details"]["undo_steps_unknown"] is False
    else:
        with pytest.raises(OpError) as caught:
            build_ops(ctx)["doc.export"]({"path": str(target), "overwrite": overwrite})
        d = caught.value.details

    assert target.read_bytes() == expected
    assert d["outcome"] == "applied" and d["phase"] == "cleanup"
    assert d["confirmed_undo_steps"] == 0
    assert not d["last_action_unknown"] and not d["undo_steps_unknown"]


@pytest.mark.parametrize("first_kind", ["export", "open", "noop_crop"])
def test_zero_undo_write_then_failed_step_keeps_undo_steps_known(tmp_path, monkeypatch, capsys, export_env, first_kind):
    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    source = FakeNode("Photo", bounds=(0, 0, 12, 8), pixels=bytes([0, 0, 255, 255]) * 96)
    export_env.rootNode().addChildNode(source, None)
    export_env.setActiveNode(source)
    app_host = single_document(export_env)
    export_env.stack.done.clear()
    if first_kind == "open":
        inp = tmp_path / "in.png"
        write_valid_image(inp, 12, 8)
        app_host._batch = False
        app_host.activeWindow = lambda: app_host.windows()[0]
        app_host.batchmode = lambda: app_host._batch
        app_host.setBatchmode = lambda v: setattr(app_host, "_batch", v)
        app_host.openDocument = lambda path: export_env
        first = dict(domain="file", command="+open", params=dict(path=str(inp)))
    elif first_kind == "noop_crop":
        first = dict(domain="geometry", command="+crop", params=dict(x=0, y=0, width=12, height=8))
    else:
        out = tmp_path / "out.png"
        export_env.exportImage = lambda path, info: (write_valid_image(path, 12, 8), True)[1]
        first = dict(domain="file", command="+export", params=dict(path=str(out)))
    ctx = make_context(app_host)
    monkeypatch.setattr(kernel, "OpsClient", _LocalOpsClient(build_ops(ctx)))
    steps = [
        first,
        dict(domain="adjust", command="+replace-color", layer="Absent",
             params=dict(source_color="#ff0000", target_color="#00ff00")),
    ]
    assert app.main(["batch", "--steps", json.dumps(steps)]) == 1
    reply = json.loads(capsys.readouterr().out)
    details = reply["error"]["details"]
    assert details["completed"] == 1 and details["failed_step"] == 2
    assert details["undo_steps"] == 0 and details["confirmed_undo_steps"] == 0
    assert details["undo_steps_unknown"] is False


@pytest.mark.parametrize("overwrite", [False, True])
def test_unexpected_non_os_error_during_publish_remains_unknown(tmp_path, monkeypatch, export_env, overwrite):
    target = tmp_path / "out.png"
    if overwrite:
        write_valid_image(target, 12, 8, color=0xFFAA0000)
    export_env.exportImage = lambda path, info: (write_valid_image(path, 12, 8), True)[1]
    publish_op = "replace" if overwrite else ("rename" if sys.platform == "win32" else "link")

    def boom(src, dst, *args, **kwargs):
        raise RuntimeError("unexpected host failure")

    monkeypatch.setattr(files.os, publish_op, boom)
    with pytest.raises(OpError) as caught:
        make_ops(single_document(export_env))["doc.export"]({"path": str(target), "overwrite": overwrite})
    d = caught.value.details
    assert d["outcome"] == "unknown" and d["last_action_unknown"] and d["undo_steps_unknown"]


@pytest.mark.parametrize("overwrite", [False, True])
@pytest.mark.parametrize("fault", [
    "missing",
    "empty",
    "png_sig_only",
    "png_truncated_idat",
    "png_bad_crc",
    "png_duplicate_header",
    "png_bad_pixels",
    "png_bad_size",
    "png_trailing_bytes",
    "jpeg_as_png",
    "png_as_jpeg",
    "jpeg_truncated",
    "jpeg_empty_scan",
    "jpeg_bad_size",
    "unchanged",
])
def test_export_rejects_invalid_output_without_retry(tmp_path, export_env, overwrite, fault):
    if fault == "unchanged" and not overwrite:
        return
    suffix = ".jpg" if fault in ("png_as_jpeg", "jpeg_truncated", "jpeg_bad_size", "jpeg_empty_scan") else ".png"
    target = tmp_path / f"out{suffix}"
    old = None
    if overwrite:
        old = write_valid_image(target, 12, 8, color=0xFFAA0000)
    calls = []

    def simulate(path, info):
        calls.append(path)
        dest = Path(path)
        if fault == "missing" or fault == "unchanged":
            return True
        if fault == "empty":
            dest.write_bytes(b"")
        elif fault == "png_sig_only":
            dest.write_bytes(b"\x89PNG\r\n\x1a\n")
        elif fault == "png_truncated_idat":
            good = _image_bytes(tmp_path, ".png", 12, 8)
            dest.write_bytes(good[:-20])
        elif fault == "png_bad_crc":
            dest.write_bytes(_corrupt_png_crc(_image_bytes(tmp_path, ".png", 12, 8)))
        elif fault == "png_duplicate_header":
            good = _image_bytes(tmp_path, ".png", 12, 8)
            dest.write_bytes(good[:33] + good[8:33] + good[33:])
        elif fault == "png_bad_pixels":
            import zlib

            # Keep a valid zlib header and chunk checksum, but omit most rows.
            good = _image_bytes(tmp_path, ".png", 12, 8)
            chunk = b"IDAT" + zlib.compress(bytes(8))
            dest.write_bytes(good[:33] + (len(chunk) - 4).to_bytes(4, "big") + chunk
                             + zlib.crc32(chunk).to_bytes(4, "big") + good[-12:])
        elif fault == "png_bad_size":
            write_valid_image(dest, 10, 10)
        elif fault == "png_trailing_bytes":
            dest.write_bytes(_image_bytes(tmp_path, ".png", 12, 8) + b"\x00")
        elif fault == "jpeg_as_png":
            dest.write_bytes(_image_bytes(tmp_path, ".jpg", 12, 8))
        elif fault == "png_as_jpeg":
            dest.write_bytes(_image_bytes(tmp_path, ".png", 12, 8))
        elif fault == "jpeg_truncated":
            good = _image_bytes(tmp_path, ".jpg", 12, 8)
            dest.write_bytes(good[:-2])
        elif fault == "jpeg_empty_scan":
            good = _image_bytes(tmp_path, ".jpg", 12, 8)
            count = good.index(b"\xff\xda") + 4
            dest.write_bytes(good[:count] + b"\0" + good[count + 1:])
        elif fault == "jpeg_bad_size":
            write_valid_image(dest, 10, 10)
        return True

    export_env.exportImage = simulate
    with pytest.raises(OpError) as caught:
        make_ops(single_document(export_env))["doc.export"]({"path": str(target), "overwrite": overwrite})
    assert caught.value.code == protocol.OPERATION_FAILED
    assert len(calls) == 1
    d = caught.value.details
    assert d["outcome"] == "not_applied" and d["phase"] == "verify_export"
    assert not d["last_action_unknown"] and d["confirmed_undo_steps"] == 0
    if overwrite:
        assert target.read_bytes() == old
        assert list(tmp_path.iterdir()) == [target]
    else:
        assert not target.exists()
        assert list(tmp_path.iterdir()) == []


def test_overwrite_uses_staged_file_and_preserves_old_on_timeout(tmp_path, monkeypatch, export_env):
    target = tmp_path / "out.png"
    old = write_valid_image(target, 12, 8, color=0xFFAA0000)
    clock = [1.0]
    monkeypatch.setattr(protocol, "monotonic", lambda: clock[0])
    calls = []

    def simulate(path, info):
        calls.append(path)
        write_valid_image(path, 12, 8, color=0xFF00AA00)
        clock[0] = 3.0
        return True

    export_env.exportImage = simulate
    with pytest.raises(OpError) as caught:
        make_ops(single_document(export_env))["doc.export"](
            {"path": str(target), "overwrite": True}, deadline_mono=2.0,
        )
    assert caught.value.code == protocol.TIMEOUT
    assert caught.value.details["phase"] == "publish_export"
    assert caught.value.details["outcome"] == "not_applied"
    assert calls != [str(target)] and target.read_bytes() == old
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("suffix", [".png", ".jpg"])
def test_overwrite_with_unicode_path_replaces_atomically(tmp_path, export_env, suffix):
    target = tmp_path / f"输出 图片{suffix}"
    old = write_valid_image(target, 12, 8, color=0xFFAA0000)
    expected = _image_bytes(tmp_path, suffix, 12, 8, color=0xFF00BB55)
    assert expected != old
    calls = []
    export_env.exportImage = lambda path, info: (calls.append(path), Path(path).write_bytes(expected), True)[2]
    result = make_ops(single_document(export_env))["doc.export"]({"path": str(target), "overwrite": True})
    assert result["undo_steps"] == 0 and result["path"] == str(target)
    assert calls != [str(target)] and target.read_bytes() == expected
    assert list(tmp_path.iterdir()) == [target]
