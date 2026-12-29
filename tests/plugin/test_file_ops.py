import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt5.QtGui import QImage

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from .fakes import FakeDocument, FakeInfoObject, FakeSelection, make_ops, single_document, write_valid_image


def open_app(opened):
    app = single_document(FakeDocument())
    app._batch = False
    app.activeWindow = lambda: app.windows()[0]
    app.batchmode = lambda: app._batch
    app.setBatchmode = lambda value: setattr(app, "_batch", value)
    app.openDocument = lambda path: opened if app._batch else None
    return app


def test_open_restores_app_batch_and_keeps_visible_document(tmp_path):
    source = tmp_path / "image.png"
    source.write_bytes(b"image")
    opened = FakeDocument("image.png")
    app = open_app(opened)
    result = make_ops(app)["doc.open"]({"path": str(source)})
    assert result["undo_steps"] == 0 and not app._batch
    assert any(view.document() is opened for view in app.activeWindow().views())
    assert not opened.closed


@pytest.mark.parametrize("kind", ["missing", "explicit", "other"])
def test_open_preserves_source_and_supplies_missing_png_density(tmp_path, kind):
    source = tmp_path / "image.png"
    image = QImage(2, 2, QImage.Format_RGB32)
    image.fill(0xff123456)
    image.setDotsPerMeterX(11811)
    image.setDotsPerMeterY(5906)
    assert image.save(str(source), "BMP" if kind == "other" else "PNG")
    if kind == "missing":
        raw = source.read_bytes()
        start = raw.index(b"pHYs") - 4
        source.write_bytes(raw[:start] + raw[start + 21:])
    before = source.read_bytes()
    opened = FakeDocument()
    app = open_app(opened)
    imported = []

    def load(path):
        imported.append(Path(path))
        opened.setFileName(path)
        loaded = QImage(path)
        assert loaded == image
        if kind == "missing":
            assert (loaded.dotsPerMeterX(), loaded.dotsPerMeterY()) == (2835, 2835)
        return opened

    app.openDocument = load
    result = make_ops(app)["doc.open"]({"path": str(source)})
    assert result["file_name"] == str(source) and result["undo_steps"] == 0
    assert source.read_bytes() == before
    if kind == "missing":
        assert not imported[0].exists()
    else:
        assert imported == [source]


def test_open_failure_closes_unshown_document_and_restores_batch(tmp_path):
    source = tmp_path / "image.png"
    source.write_bytes(b"image")
    opened = FakeDocument()
    app = open_app(opened)
    app.activeWindow().addView = lambda doc: None
    with pytest.raises(OpError):
        make_ops(app)["doc.open"]({"path": str(source)})
    assert opened.closed and not app._batch


@pytest.fixture
def export_doc(monkeypatch):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc = FakeDocument()
    doc.batchmode = lambda: doc._batch
    doc.setBatchmode = lambda value: setattr(doc, "_batch", value)
    return doc


@pytest.mark.parametrize("exported", [True, False, RuntimeError("failed")])
def test_export_restores_batch_and_preserves_source_path(tmp_path, export_doc, exported, caplog):
    doc = export_doc
    calls = []

    def export(path, info):
        assert doc._batch
        calls.append(path)
        if isinstance(exported, Exception):
            raise exported
        if exported:
            written.append(write_valid_image(path, doc.width(), doc.height()))
        return exported

    written = []
    doc.exportImage = export
    op = make_ops(single_document(doc))["doc.export"]
    original = doc.fileName()
    path = str(tmp_path / "result.png")
    if exported is True:
        assert op({"path": path})["undo_steps"] == 0
        assert Path(path).read_bytes() == written[0]
        assert not caplog.records
    else:
        with pytest.raises(OpError) as error:
            op({"path": path})
        assert error.value.code == protocol.OPERATION_FAILED
        assert caplog.records[-1].levelname == "ERROR"
        assert ("attempt=2" if exported is False else "RuntimeError") in caplog.text
        assert "result.png" not in caplog.text
    assert len(calls) == (2 if exported is False else 1)
    assert all(p != path and not Path(p).exists() for p in calls)
    assert list(tmp_path.iterdir()) == ([Path(path)] if exported is True else [])
    assert not doc._batch and doc.fileName() == original


@pytest.mark.parametrize("extension,fast_png", [
    ("png", 1), ("png", 0), ("png", None), ("png", "true"), ("png", {}), ("png", []),
    ("jpg", True), ("JPEG", True),
])
def test_export_rejects_invalid_fast_png_before_writing(tmp_path, export_doc, extension, fast_png):
    target = tmp_path / f"photo.{extension}"
    target.write_bytes(b"original")
    export_doc.exportImage = lambda *args: pytest.fail("unexpected export")
    op = make_ops(single_document(export_doc))["doc.export"]
    with pytest.raises(OpError, match="fast_png") as error:
        op({"path": str(target), "overwrite": True, "fast_png": fast_png})
    assert error.value.code == protocol.INVALID_PARAMS
    assert target.read_bytes() == b"original" and not export_doc.batchmode()


@pytest.mark.parametrize("name", [".png", "..png", "...png", "result.png/", "result.jpg/"])
@pytest.mark.parametrize("fast_png", [False, True])
def test_export_rejects_extensionless_and_trailing_separator_paths(tmp_path, export_doc, name, fast_png):
    target = str(tmp_path) + "/" + name
    export_doc.exportImage = lambda *args: pytest.fail("unexpected export")
    op = make_ops(single_document(export_doc))["doc.export"]
    with pytest.raises(OpError, match=r"\.png, \.jpg or \.jpeg") as error:
        op({"path": target, "overwrite": True, "fast_png": fast_png})
    assert error.value.code == protocol.INVALID_PARAMS and not export_doc.batchmode()


@pytest.mark.parametrize("extension,flags", [
    ("png", {}), ("JPEG", {}), ("jpg", {"fast_png": False}),
    ("png", {"fast_png": False}), ("PNG", {"fast_png": True}),
])
def test_retry_exports_only_the_original_document(tmp_path, export_doc, extension, flags, caplog):
    caplog.set_level("INFO", logger="krita_relay_bridge")
    doc = export_doc
    app = single_document(doc)
    target = tmp_path / f"私密 图片.{extension}"
    params = {"path": str(target), **flags}
    calls = []

    def export(path, info):
        assert doc.batchmode() and not target.exists()
        assert Path(path).suffix == target.suffix and Path(path).parent.parent == tmp_path
        calls.append(info)
        if len(calls) == 1:
            return False
        written.append(write_valid_image(path, doc.width(), doc.height()))
        return True

    def switch_active():
        assert not doc.batchmode() and doc.wait_calls == 1
        app.activeDocument = lambda: FakeDocument("other.png")
        params["fast_png"] = not flags.get("fast_png", False)

    written = []
    doc.exportImage = export
    result = make_ops(app, switch_active)["doc.export"](params)
    assert target.read_bytes() == written[0] and not doc.batchmode()
    assert len(calls) == 2 and calls[0] is not calls[1]
    expected = [("compression", 1)] if flags.get("fast_png") else []
    assert [info.calls for info in calls] == [expected, expected]
    assert result["undo_steps"] == 0 and result["path"] == str(target)
    assert [r.levelname for r in caplog.records] == ["WARNING", "INFO"]
    assert "retry succeeded" in caplog.text and result["document_id"] in caplog.text
    assert target.name not in caplog.text and str(tmp_path) not in caplog.text


@pytest.mark.parametrize("change", ["existing", "partial", "created", "closed", "expired"])
def test_retry_stops_if_unsafe(tmp_path, export_doc, change, monkeypatch, caplog):
    doc = export_doc
    target = tmp_path / "private.png"
    calls = []
    now = 1
    monkeypatch.setattr(protocol, "monotonic", lambda: now)
    if change == "existing":
        target.write_bytes(b"original")

    def export(path, info):
        calls.append(path)
        if change == "partial":
            target.write_bytes(b"partial")
        return False

    def on_events():
        nonlocal now
        if change == "created":
            target.write_bytes(b"external")
        elif change == "closed":
            doc.close()
        elif change == "expired":
            now = 3

    doc.exportImage = export
    op = make_ops(single_document(doc), on_events)["doc.export"]
    with pytest.raises(OpError) as error:
        op({"path": str(target), "overwrite": change == "existing"}, deadline_mono=2)
    codes = {"closed": protocol.DOCUMENT_CLOSED, "expired": protocol.TIMEOUT}
    assert error.value.code == codes.get(change, protocol.OPERATION_FAILED)
    if change == "expired":
        assert error.value.details["outcome"] == "not_applied"
    assert len(calls) == 1 and not doc.batchmode()
    assert calls[0] != str(target) and Path(calls[0]).parent.parent == tmp_path
    assert caplog.records[-1].levelname == "ERROR" and target.name not in caplog.text
    contents = {"existing": b"original", "partial": b"partial", "created": b"external"}
    if change in contents:
        assert target.read_bytes() == contents[change]
    else:
        assert not target.exists()
    assert list(tmp_path.iterdir()) == ([target] if change in contents else [])


@pytest.mark.parametrize("attempt,overwrite", [(1, True), (1, False), (2, True), (2, False)])
@pytest.mark.parametrize("expires_during", ["batch", "options", "compression"])
def test_plain_export_rechecks_deadline_immediately_before_native_write(
    tmp_path, export_doc, monkeypatch, attempt, overwrite, expires_during,
):
    target = tmp_path / "photo.png"
    existing = overwrite and attempt == 1
    if existing:
        target.write_bytes(b"original")
    clock, calls = 1, []
    monkeypatch.setattr(protocol, "monotonic", lambda: clock)

    def batch(enabled):
        nonlocal clock
        export_doc._batch = enabled
        if enabled and expires_during == "batch" and len(calls) + 1 == attempt:
            clock = 2

    def options():
        nonlocal clock
        if expires_during == "options" and len(calls) + 1 == attempt:
            clock = 2
        return FakeInfoObject()

    def compression(self, key, value):
        nonlocal clock
        if len(calls) + 1 == attempt:
            clock = 2

    def export(path, info):
        calls.append(path)
        if len(calls) < attempt:
            return False
        Path(path).write_bytes(b"too late")
        return True

    monkeypatch.setattr(sys.modules["krita"], "InfoObject", options)
    monkeypatch.setattr(FakeInfoObject, "setProperty", compression)
    export_doc.setBatchmode = batch
    export_doc.exportImage = export
    op = make_ops(single_document(export_doc))["doc.export"]
    with pytest.raises(OpError) as error:
        op({"path": str(target), "overwrite": overwrite, "fast_png": expires_during == "compression"},
           deadline_mono=2)
    assert error.value.code == protocol.TIMEOUT
    details = error.value.details
    assert details["outcome"] == "not_applied" and details["document_id"]
    assert not details["last_action_unknown"] and details["confirmed_undo_steps"] == 0
    assert not export_doc.batchmode() and len(calls) == attempt - 1
    assert list(tmp_path.iterdir()) == ([target] if existing else [])
    if existing:
        assert target.read_bytes() == b"original"


@pytest.mark.parametrize("attempt", [1, 2])
def test_expired_staged_export_never_publishes(tmp_path, export_doc, monkeypatch, attempt):
    target = tmp_path / "late.jpg"
    clock, calls = 1, []
    monkeypatch.setattr(protocol, "monotonic", lambda: clock)

    def export(path, info):
        nonlocal clock
        calls.append(path)
        if len(calls) < attempt:
            return False
        write_valid_image(path, export_doc.width(), export_doc.height())
        clock = 3
        return True

    export_doc.exportImage = export
    op = make_ops(single_document(export_doc))["doc.export"]
    with pytest.raises(OpError) as error:
        op({"path": str(target)}, deadline_mono=2)
    assert error.value.code == protocol.TIMEOUT
    assert error.value.details["phase"] == "publish_export"
    assert error.value.details["outcome"] == "not_applied"
    assert len(calls) == attempt and not export_doc.batchmode()
    assert not list(tmp_path.iterdir())


def test_completed_staged_overwrite_is_not_reported_as_unapplied(tmp_path, export_doc, monkeypatch):
    target = tmp_path / "photo.png"
    target.write_bytes(b"original")
    clock = 1
    written = []
    monkeypatch.setattr(protocol, "monotonic", lambda: clock)

    def export(path, info):
        nonlocal clock
        written.append(write_valid_image(path, export_doc.width(), export_doc.height()))
        clock = 3
        return True

    export_doc.exportImage = export
    op = make_ops(single_document(export_doc))["doc.export"]
    with pytest.raises(OpError) as error:
        op({"path": str(target), "overwrite": True}, deadline_mono=2)
    assert error.value.code == protocol.TIMEOUT
    assert error.value.details["phase"] == "publish_export"
    assert error.value.details["outcome"] == "not_applied"
    assert target.read_bytes() == b"original" and not export_doc.batchmode()
    assert len(written) == 1 and list(tmp_path.iterdir()) == [target]


def test_partial_staged_write_is_not_retried_and_keeps_original(tmp_path, export_doc, monkeypatch):
    target = tmp_path / "photo.png"
    target.write_bytes(b"original")
    clock = 1
    monkeypatch.setattr(protocol, "monotonic", lambda: clock)

    def export(path, info):
        nonlocal clock
        Path(path).write_bytes(b"partial")
        clock = 3
        return False

    export_doc.exportImage = export
    op = make_ops(single_document(export_doc))["doc.export"]
    with pytest.raises(OpError) as error:
        op({"path": str(target), "overwrite": True}, deadline_mono=2)
    assert error.value.code == protocol.OPERATION_FAILED
    assert error.value.details["outcome"] == "not_applied"
    assert target.read_bytes() == b"original" and export_doc.wait_calls == 0
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("attempt", [1, 2])
@pytest.mark.parametrize("when", ["composite", "native", "publication"])
def test_no_overwrite_survives_destination_race(
    tmp_path, export_doc, monkeypatch, attempt, when, caplog,
):
    from krita_relay_bridge.ops import files

    target = tmp_path / "竞争.png"
    calls = []
    operation = "rename" if sys.platform == "win32" else "link"
    publish = getattr(files.os, operation)

    def verify(*args):
        if when == "composite" and len(calls) + 1 == attempt:
            target.write_bytes(b"foreign")

    def export(path, info):
        calls.append(path)
        if len(calls) < attempt:
            return False
        if when == "native":
            target.write_bytes(b"foreign")
        write_valid_image(path, export_doc.width(), export_doc.height())
        return True

    def race_at_publication(src, dst, *args, **kwargs):
        if Path(dst) == target and when == "publication":
            target.write_bytes(b"foreign")
        return publish(src, dst, *args, **kwargs)

    monkeypatch.setattr(files, "_check_composite", verify)
    monkeypatch.setattr(files.os, operation, race_at_publication)
    export_doc.exportImage = export
    op = make_ops(single_document(export_doc))["doc.export"]
    with pytest.raises(OpError) as error:
        op({"path": str(target), "overwrite": False, "recolor_checks": [{}]})
    assert error.value.code == protocol.OPERATION_FAILED
    assert error.value.details["outcome"] == "not_applied"
    assert len(calls) == attempt and not export_doc.batchmode()
    assert target.read_bytes() == b"foreign" and list(tmp_path.iterdir()) == [target]
    assert target.name not in caplog.text and str(tmp_path) not in caplog.text


@pytest.mark.parametrize("result", ["missing", "empty", "partial", "exception"])
def test_failed_export_leaves_no_partial_file(tmp_path, export_doc, result):
    target = tmp_path / "photo.jpeg"

    def export(path, info):
        if result != "missing":
            Path(path).write_bytes(b"" if result == "empty" else b"partial")
        if result == "exception":
            raise RuntimeError("interrupted")
        return result != "partial"

    export_doc.exportImage = export
    with pytest.raises(OpError) as error:
        make_ops(single_document(export_doc))["doc.export"]({"path": str(target)})
    assert error.value.code == protocol.OPERATION_FAILED
    assert not export_doc.batchmode() and not list(tmp_path.iterdir())


def test_no_overwrite_does_not_fall_back_to_unsafe_publication(tmp_path, export_op, monkeypatch):
    from krita_relay_bridge.ops import files

    target = tmp_path / "image.jpg"

    def unsupported(src, dst):
        raise OSError("atomic publication unavailable")

    monkeypatch.setattr(files.os, "rename" if sys.platform == "win32" else "link", unsupported)
    with pytest.raises(OpError) as error:
        export_op({"path": str(target)})
    assert error.value.details["phase"] == "publish_export"
    assert not list(tmp_path.iterdir())


@pytest.fixture
def export_op(export_doc):
    doc = export_doc

    def export(path, info):
        assert doc.batchmode()
        written.append(write_valid_image(path, doc.width(), doc.height()))
        return True

    written = []
    doc.exportImage = export
    op = make_ops(single_document(doc))["doc.export"]
    op._written = written
    return op


@pytest.mark.parametrize("dangling_symlink", [False, True])
def test_export_refuses_existing_path_without_overwrite(export_op, tmp_path, dangling_symlink, make_symlink):
    output = tmp_path / "output.png"
    missing = tmp_path / "missing.png"
    if dangling_symlink:
        make_symlink(output, missing)
        # Windows readlink() can return a path with an extended-length prefix.
        original_target = output.readlink()
    else:
        output.write_bytes(b"original")

    with pytest.raises(OpError, match="--overwrite") as error:
        export_op({"path": str(output)})
    assert error.value.code == protocol.INVALID_PARAMS
    if dangling_symlink:
        assert output.readlink() == original_target and not missing.exists()
    else:
        assert output.read_bytes() == b"original"


def test_export_overwrite_is_explicit_and_has_no_undo_step(export_op, tmp_path):
    output = tmp_path / "output.png"
    output.write_bytes(b"original")
    result = export_op({"path": str(output), "overwrite": True})
    assert result["undo_steps"] == 0 and result["undo_command"] is None
    assert output.read_bytes() == export_op._written[-1]


def test_export_rejects_non_boolean_overwrite(export_op, tmp_path):
    output = tmp_path / "output.png"
    with pytest.raises(OpError) as error:
        export_op({"path": str(output), "overwrite": "false"})
    assert error.value.code == protocol.INVALID_PARAMS
    assert not output.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows exports inherit ACLs, not POSIX mode bits")
def test_export_normalizes_private_0600_mode_to_umask_or_prior_mode(tmp_path, export_doc):
    import os
    import stat

    doc = export_doc

    def private_export(path, info):
        write_valid_image(path, doc.width(), doc.height())
        os.chmod(path, 0o600)
        return True

    doc.exportImage = private_export
    op = make_ops(single_document(doc))["doc.export"]
    umask = os.umask(0o022)
    os.umask(umask)

    fresh = tmp_path / "fresh.png"
    op({"path": str(fresh)})
    assert stat.S_IMODE(fresh.stat().st_mode) == (0o666 & ~umask)

    existing = tmp_path / "existing.png"
    existing.write_bytes(b"old")
    os.chmod(existing, 0o640)
    op({"path": str(existing), "overwrite": True})
    assert stat.S_IMODE(existing.stat().st_mode) == 0o640


def test_export_requires_png_or_jpeg(export_op, tmp_path):
    path = tmp_path / "share.kra"
    with pytest.raises(OpError) as error:
        export_op({"path": str(path)})
    assert error.value.code == protocol.INVALID_PARAMS and not path.exists()


def _write_kra_zip(path, *, mimetype=b"application/x-krita", include_mimetype=True,
                   include_maindoc=True, corrupt_crc=False):
    import zipfile

    with zipfile.ZipFile(path, "w") as zf:
        if include_mimetype:
            zf.writestr("mimetype", mimetype)
        if include_maindoc:
            zf.writestr("maindoc.xml", "<DOC/>")
    if corrupt_crc:
        data = bytearray(Path(path).read_bytes())
        xml_pos = data.find(b"<DOC/>")
        assert xml_pos >= 0
        data[xml_pos] ^= 0xFF
        Path(path).write_bytes(bytes(data))
    return Path(path).read_bytes()


def _make_kra_doc(name="art.kra", *, width=4, height=4, depth="U8", filter_name="hsvadjustment", uuid_suffix="1"):
    from .fakes import FakeNode

    raw = bytes((10, 20, 30, 255)) * (width * height) * (1 if depth == "U8" else 2)
    color = ("RGBA", depth, "sRGB-elle-V2-srgbtrc.icc")
    fmask = FakeNode("Filter", node_type="filtermask", uuid=f"00000000-0000-0000-0000-0000000000f{uuid_suffix}",
                     bounds=(0, 0, width, height), color=color)
    fmask.filter = lambda: SimpleNamespace(name=lambda: filter_name)
    tmask = FakeNode("Mask", node_type="transparencymask", uuid=f"00000000-0000-0000-0000-0000000000a{uuid_suffix}",
                     bounds=(0, 0, width, height), color=color)
    for mask in (tmask, fmask):
        mask.setSelection(FakeSelection(0, 0, width, height))
    layer = FakeNode("Layer", uuid=f"00000000-0000-0000-0000-0000000000b{uuid_suffix}",
                     children=(tmask, fmask), bounds=(0, 0, width, height), color=color, pixels=raw)
    doc = FakeDocument(name, width=width, height=height, layers=[layer], active_node=layer, color=color)
    doc.setFileName(name)
    doc.rootNode().pixels = raw
    doc.batchmode = lambda: doc._batch
    doc.setBatchmode = lambda value: setattr(doc, "_batch", value)
    return doc


def _kra_app(doc, reopened):
    app = single_document(doc)
    app._batch = False
    app.batchmode = lambda: app._batch
    app.setBatchmode = lambda value: setattr(app, "_batch", value)
    seen = []

    def open_doc(path):
        assert app._batch is True
        seen.append(path)
        return reopened

    app.openDocument = open_doc
    app._seen = seen
    return app


def test_save_copy_stages_verifies_reopen_without_uuid_match_and_preserves_source(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc = _make_kra_doc(str(tmp_path / "source.kra"), uuid_suffix="1")
    reopened = _make_kra_doc("reopened.kra", uuid_suffix="2")
    app = _kra_app(doc, reopened)
    staged_paths = []
    written = []

    def export(path, info):
        assert doc._batch is True
        assert Path(path).suffix == ".kra" and Path(path).parent == tmp_path and Path(path) != dest
        staged_paths.append(path)
        written.append(_write_kra_zip(path))
        return True

    doc.exportImage = export
    dest = tmp_path / "副本-テスト.kra"
    result = make_ops(app)["doc.save_copy"]({"path": str(dest)})

    assert result["format"] == "kra" and result["verified"] == "reopen"
    assert result["bytes"] == len(written[0]) and result["layers_verified"] == 3
    assert result["undo_steps"] == 0 and result["undo_command"] is None
    assert result.confirmed_undo_steps == 0 and result.undo_steps_unknown is False
    assert dest.read_bytes() == written[0]
    assert not doc._batch and not app._batch
    assert not doc.closed and doc.fileName() == str(tmp_path / "source.kra")
    assert reopened.closed
    assert app._seen == staged_paths
    assert list(tmp_path.iterdir()) == [dest]


@pytest.mark.parametrize("failure", ["restore_batch", "clear_modified", "close_false", "close_raises", "original"])
def test_save_copy_owns_and_closes_only_its_verification_document(tmp_path, monkeypatch, failure):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc = _make_kra_doc()
    doc.setModified(True)
    doc.exportImage = lambda path, info: bool(_write_kra_zip(path))
    reopened = _make_kra_doc()
    app = _kra_app(doc, doc if failure == "original" else reopened)
    calls = []

    def restore(value):
        app._batch = value
        if not value and failure == "restore_batch":
            raise RuntimeError("cannot restore batch mode")

    def clear_modified(value):
        if failure == "clear_modified":
            raise RuntimeError("cannot reset dirty flag")

    def close():
        calls.append("close")
        if failure == "close_raises":
            raise RuntimeError("close failed")
        if failure == "close_false":
            return False
        return FakeDocument.close(reopened)

    app.setBatchmode = restore
    reopened.setModified = clear_modified
    reopened.close = close
    with pytest.raises(OpError) as err:
        make_ops(app)["doc.save_copy"]({"path": str(tmp_path / "copy.kra")})
    assert err.value.code == protocol.OPERATION_FAILED
    assert err.value.details["outcome"] == "not_applied"
    if failure.startswith("close_"):
        assert err.value.details["phase"] == "close_save_copy"
    assert calls == ([] if failure == "original" else ["close"])
    assert reopened.closed == (failure in {"restore_batch", "clear_modified"})
    assert not doc.closed and doc.modified() and not app._batch
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("retry", ["success", "refused", "renamed"])
def test_save_copy_retries_close_only_for_the_same_staged_document(tmp_path, monkeypatch, retry):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc, reopened = _make_kra_doc(), _make_kra_doc()
    doc.exportImage = lambda path, info: bool(_write_kra_zip(path))
    app = _kra_app(doc, reopened)
    calls = []

    def close():
        calls.append("close")
        if len(calls) == 1:
            app.docs.append(reopened)
            reopened.setFileName("other.kra" if retry == "renamed" else app._seen[0])
            return False
        return retry == "success" and FakeDocument.close(reopened)

    reopened.close = close
    save = make_ops(app)["doc.save_copy"]
    dest = tmp_path / "copy.kra"
    if retry == "success":
        assert save({"path": str(dest)})["verified"] == "reopen"
        assert reopened.closed and dest.is_file()
    else:
        with pytest.raises(OpError) as err:
            save({"path": str(dest)})
        assert err.value.details["phase"] == "close_save_copy"
        assert not dest.exists()
    assert len(calls) == (1 if retry == "renamed" else 2)
    assert not doc.closed


def test_save_copy_preserves_relative_file_layer_after_publication(tmp_path, monkeypatch):
    import os
    import zipfile

    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc = _make_kra_doc(str(tmp_path / "original.kra"))
    dest = tmp_path / "copies" / "project.kra"
    dest.parent.mkdir()
    linked = tmp_path / "blue.png"
    linked.write_bytes(b"blue")

    def export(path, info):
        # Krita stores file-layer paths relative to the exported project.
        _write_kra_zip(path)
        with zipfile.ZipFile(path, "a") as archive:
            archive.writestr("link", os.path.relpath(linked, Path(path).parent))
        return True

    doc.exportImage = export
    make_ops(_kra_app(doc, _make_kra_doc()))["doc.save_copy"]({"path": str(dest)})
    with zipfile.ZipFile(dest) as archive:
        assert (dest.parent / archive.read("link").decode()).resolve() == linked.resolve()
    assert list(dest.parent.iterdir()) == [dest]


@pytest.mark.parametrize("kind", [
    "non_kra", "dot_kra", "dotdot_kra", "trailing_slash", "missing_parent",
    "existing_file", "existing_dir", "same_path", "same_path_case", "overwrite",
])
def test_save_copy_validation_rejects_before_export(tmp_path, monkeypatch, kind):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    source = tmp_path / "source.kra"
    doc = _make_kra_doc(str(source))
    doc.exportImage = lambda *args: pytest.fail("unexpected export")
    app = _kra_app(doc, None)
    params = {}
    if kind == "non_kra":
        target = str(tmp_path / "copy.png")
    elif kind == "dot_kra":
        target = str(tmp_path / ".kra")
    elif kind == "dotdot_kra":
        target = str(tmp_path / "..kra")
    elif kind == "trailing_slash":
        target = str(tmp_path) + "/out.kra/"
    elif kind == "missing_parent":
        target = str(tmp_path / "missing" / "copy.kra")
    elif kind == "existing_file":
        existing = tmp_path / "exists.kra"
        existing.write_bytes(b"keep")
        target = str(existing)
    elif kind == "existing_dir":
        existing_dir = tmp_path / "dir.kra"
        existing_dir.mkdir()
        target = str(existing_dir)
    elif kind == "same_path":
        target = str(source)
    elif kind == "same_path_case":
        if sys.platform != "win32":
            pytest.skip("case-insensitive filesystem check is Windows-specific")
        target = str(source).upper()
    else:
        target = str(tmp_path / "copy.kra")
        params["overwrite"] = True
    params["path"] = target
    with pytest.raises(OpError) as err:
        make_ops(app)["doc.save_copy"](params)
    assert err.value.code == protocol.INVALID_PARAMS
    assert err.value.details["outcome"] == "not_applied"
    if kind == "existing_file":
        assert Path(target).read_bytes() == b"keep"


@pytest.mark.parametrize("failure", [
    "bad_zip", "missing_mimetype", "wrong_mimetype", "missing_maindoc", "corrupt_crc",
    "reopen_none", "wrong_size", "wrong_depth", "wrong_profile", "wrong_tree", "wrong_filter", "wrong_projection",
])
def test_save_copy_rejects_corrupt_or_mismatched_archive(tmp_path, monkeypatch, failure):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc = _make_kra_doc(str(tmp_path / "source.kra"))
    reopened = _make_kra_doc("reopened.kra", uuid_suffix="2")
    if failure == "reopen_none":
        reopened = None
    elif failure == "wrong_size":
        reopened._w = 5
    elif failure == "wrong_depth":
        reopened._color = ("RGBA", "U16", "sRGB-elle-V2-srgbtrc.icc")
    elif failure == "wrong_profile":
        reopened._color = ("RGBA", "U8", "sRGB-elle-V2-g10.icc")
    elif failure == "wrong_tree":
        reopened.rootNode().childNodes()[0]._name = "Renamed"
    elif failure == "wrong_filter":
        reopened.rootNode().childNodes()[0].childNodes()[1].filter = lambda: SimpleNamespace(name=lambda: "desaturate")
    elif failure == "wrong_projection":
        reopened.rootNode().pixels = bytes((99, 20, 30, 255)) * 16

    def export(path, info):
        if failure == "bad_zip":
            Path(path).write_bytes(b"not a zip")
        elif failure == "missing_mimetype":
            _write_kra_zip(path, include_mimetype=False)
        elif failure == "wrong_mimetype":
            _write_kra_zip(path, mimetype=b"application/zip")
        elif failure == "missing_maindoc":
            _write_kra_zip(path, include_maindoc=False)
        elif failure == "corrupt_crc":
            _write_kra_zip(path, corrupt_crc=True)
        else:
            _write_kra_zip(path)
        return True

    doc.exportImage = export
    app = _kra_app(doc, reopened)
    dest = tmp_path / "copy.kra"
    with pytest.raises(OpError) as err:
        make_ops(app)["doc.save_copy"]({"path": str(dest)})
    assert err.value.code == protocol.OPERATION_FAILED
    assert err.value.details["outcome"] == "not_applied"
    assert err.value.details["phase"] == "verify_save_copy"
    assert not dest.exists() and list(tmp_path.iterdir()) == []
    assert not doc.closed and not doc._batch and not app._batch
    if failure in {"bad_zip", "missing_mimetype", "wrong_mimetype", "missing_maindoc", "corrupt_crc"}:
        assert not reopened.closed
    elif reopened is not None:
        assert reopened.closed


@pytest.mark.parametrize("damage", [
    "hidden", "off_canvas", "masked", "transparency", "mask_default", "off_canvas_mask", "filter", "short_pixels",
])
def test_save_copy_rejects_damaged_pixels_even_with_identical_composite(tmp_path, monkeypatch, damage):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc, reopened = _make_kra_doc(), _make_kra_doc()
    for d in (doc, reopened):
        d.rootNode().pixels = bytes(64)
        layer = d.activeNode()
        layer.setVisible(damage == "masked")
        if damage == "off_canvas":
            layer._bounds = (-4, -4, 4, 4)
        if damage == "masked":
            layer.childNodes()[0].setSelection(FakeSelection())
            # A mask can shrink the projected bounds without erasing native paint.
            layer.bounds = FakeSelection
        if damage == "off_canvas_mask":
            layer.childNodes()[0].setSelection(FakeSelection(-1, 0, 5, 4))
    copy = reopened.activeNode()
    mask, flt = copy.childNodes()
    if damage == "mask_default":
        mask.selection().default_pixel = 255
    elif damage in {"transparency", "off_canvas_mask", "filter"}:
        selection = (flt if damage == "filter" else mask).selection()
        selection.mask = b"\x00" + b"\xff" * (selection.width() * selection.height() - 1)
    elif damage == "short_pixels":
        for d in (doc, reopened):
            d.activeNode().pixelData = lambda *args: b"\x00"
        doc.exportImage = lambda *args: pytest.fail("cannot verify incomplete native pixels")
    else:
        copy.pixels = bytes(64)
    if damage != "short_pixels":
        doc.exportImage = lambda path, info: bool(_write_kra_zip(path))
    with pytest.raises(OpError) as err:
        make_ops(_kra_app(doc, reopened))["doc.save_copy"]({"path": str(tmp_path / "copy.kra")})
    assert err.value.code == protocol.OPERATION_FAILED
    assert err.value.details["outcome"] == "not_applied"
    assert reopened.closed == (damage != "short_pixels")
    assert not doc.closed and not list(tmp_path.iterdir())


@pytest.mark.parametrize("change", ["move_selection", "change_selection", "swap_layers"])
def test_save_copy_normalizes_only_the_position_of_the_global_selection(tmp_path, monkeypatch, change):
    from .fakes import FakeNode

    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc, reopened = _make_kra_doc(), _make_kra_doc()
    for d in (doc, reopened):
        selection = FakeNode("Selection", "selectionmask", bounds=(0, 0, 4, 4))
        selection.setSelection(FakeSelection(0, 0, 4, 4))
        selection.pixelData = selection.selection().pixelData
        hidden = FakeNode("Hidden", bounds=(0, 0, 4, 4), pixels=b"\xff" * 64)
        hidden.setVisible(False)
        nodes = d.rootNode()._children
        if d is doc:
            nodes.extend([selection, hidden])
        else:
            nodes.append(hidden)
            if change == "swap_layers":
                nodes.reverse()
            if change == "change_selection":
                selection.selection().mask = bytes(16)
            nodes.append(selection)
    doc.exportImage = lambda path, info: bool(_write_kra_zip(path))
    save = make_ops(_kra_app(doc, reopened))["doc.save_copy"]
    dest = tmp_path / "copy.kra"
    if change == "move_selection":
        assert save({"path": str(dest)})["layers_verified"] == 5 and dest.is_file()
    else:
        with pytest.raises(OpError) as err:
            save({"path": str(dest)})
        assert err.value.details["phase"] == "verify_save_copy" and not dest.exists()
    assert reopened.closed


@pytest.mark.parametrize("expire", [False, True])
def test_save_copy_checks_native_pixels_in_bounded_chunks_with_deadline(tmp_path, monkeypatch, expire):
    from krita_relay_bridge.ops import files

    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    monkeypatch.setattr(files, "_PIXEL_CHUNK", 16)
    doc, reopened = _make_kra_doc(depth="U16"), _make_kra_doc(depth="U16")
    read = doc.activeNode().pixelData
    reads = []
    monkeypatch.setattr(protocol, "monotonic", lambda: 2 if expire and reads else 0)

    def bounded(x, y, w, h):
        assert w * h * 8 <= 16
        reads.append((x, y, w, h))
        return read(x, y, w, h)

    doc.activeNode().pixelData = bounded
    doc.exportImage = lambda path, info: bool(_write_kra_zip(path))
    save = make_ops(_kra_app(doc, reopened))["doc.save_copy"]
    dest = tmp_path / "bounded.kra"
    if expire:
        with pytest.raises(OpError) as err:
            save({"path": str(dest)}, deadline_mono=1)
        assert err.value.code == protocol.TIMEOUT and err.value.details["outcome"] == "not_applied"
        assert len(reads) == 1 and not list(tmp_path.iterdir())
    else:
        assert save({"path": str(dest)}, deadline_mono=1)["color_depth"] == "U16"
        assert sum(w * h for x, y, w, h in reads) == 16


def test_save_copy_refreshes_projection_once_and_guards_source_path_race_and_deadline(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc = _make_kra_doc(str(tmp_path / "source.kra"))
    reopened = _make_kra_doc("reopened.kra", uuid_suffix="2")
    good_pixels = reopened.rootNode().pixels
    reopened.rootNode().pixels = bytes((1, 2, 3, 255)) * 16
    refreshed = [False]
    reopened.refreshProjection = lambda: (setattr(reopened.rootNode(), "pixels", good_pixels), refreshed.__setitem__(0, True))
    doc.exportImage = lambda path, info: (_write_kra_zip(path), True)[1]
    app = _kra_app(doc, reopened)
    dest = tmp_path / "refreshed.kra"
    assert make_ops(app)["doc.save_copy"]({"path": str(dest)})["verified"] == "reopen"
    assert refreshed[0] is True and reopened.closed

    # Source fileName mutated by exportImage stops before publish.
    mutated = tmp_path / "mutated.kra"
    doc2 = _make_kra_doc(str(tmp_path / "orig.kra"))
    doc2.exportImage = lambda path, info: (doc2.setFileName(path), _write_kra_zip(path), True)[2]
    with pytest.raises(OpError) as err:
        make_ops(_kra_app(doc2, _make_kra_doc()))["doc.save_copy"]({"path": str(mutated)})
    assert err.value.details["outcome"] == "not_applied" and not mutated.exists()
    assert doc2.fileName() == str(tmp_path / "orig.kra")

    # Racing file created right before publish leaves existing content intact.
    raced = tmp_path / "raced.kra"
    doc3 = _make_kra_doc(str(tmp_path / "orig3.kra"))
    doc3.exportImage = lambda path, info: (raced.write_bytes(b"winner"), _write_kra_zip(path), True)[2]
    with pytest.raises(OpError) as err:
        make_ops(_kra_app(doc3, _make_kra_doc()))["doc.save_copy"]({"path": str(raced)})
    assert err.value.details["phase"] == "publish_save_copy"
    assert err.value.details["outcome"] == "not_applied"
    assert raced.read_bytes() == b"winner"

    # Expired deadline stops before native write.
    now = 10
    monkeypatch.setattr(protocol, "monotonic", lambda: now)
    expired = tmp_path / "expired.kra"
    doc4 = _make_kra_doc(str(tmp_path / "orig4.kra"))
    doc4.exportImage = lambda *args: pytest.fail("expired export must not run")
    with pytest.raises(OpError) as err:
        make_ops(_kra_app(doc4, None))["doc.save_copy"]({"path": str(expired)}, deadline_mono=5)
    assert err.value.code == protocol.TIMEOUT and err.value.details["outcome"] == "not_applied"


@pytest.mark.parametrize("failure", ["changed_name", "cleared_modified", "raised", "restore_refused", "new_edit"])
def test_save_copy_recovers_source_on_exporter_failure(tmp_path, monkeypatch, failure):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc = _make_kra_doc("")
    doc.setModified(failure != "new_edit")
    dest = tmp_path / "copy.kra"

    def export(path, info):
        _write_kra_zip(path)
        if failure == "new_edit":
            doc.setModified(True)
            return True
        if failure != "cleared_modified":
            doc.setFileName(path)
        doc.setModified(False)
        if failure == "raised":
            raise RuntimeError("export interrupted")
        if failure == "restore_refused":
            doc.setFileName = lambda name: None
        return True

    doc.exportImage = export
    with pytest.raises(OpError) as err:
        make_ops(_kra_app(doc, _make_kra_doc()))["doc.save_copy"]({"path": str(dest)})
    assert not dest.exists() and not doc.batchmode() and doc.modified()
    details = err.value.details
    if failure in ("restore_refused", "new_edit"):
        assert details["outcome"] == "unknown" and details["phase"] == "restore_source"
    else:
        assert details["outcome"] == "not_applied"
    if failure == "restore_refused":
        assert Path(doc.fileName()).is_file()
    else:
        assert doc.fileName() == "" and not list(tmp_path.iterdir())


def test_cli_save_copy_feature_gate_and_modal_busy_reason(tmp_path, monkeypatch, capsys):
    import json
    from krita_relay import app, kernel

    monkeypatch.setenv("KRITA_RELAY_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("KRITA_RELAY_CACHE_DIR", str(tmp_path / "cache"))
    calls = []

    class OldBridge:
        def __init__(self, *args, **kwargs):
            self.last_write = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def handshake(self):
            return {"protocol_version": 1, "plugin_version": "0.3.0", "features": ["fast_png_v1"]}

        def call(self, op, params=None):
            calls.append(op)
            raise AssertionError(f"unexpected call {op}")

    monkeypatch.setattr(kernel, "OpsClient", OldBridge)
    dest = tmp_path / "copy.kra"
    code = app.main(["file", "+save-copy", "--path", str(dest)])
    reply = json.loads(capsys.readouterr().out)
    assert code == 1 and reply["error"]["code"] == protocol.PROTOCOL_MISMATCH
    assert reply["error"]["details"]["phase"] == "prepare_save_copy"
    assert reply["error"]["details"]["outcome"] == "not_applied"
    assert calls == []

    steps = json.dumps([
        {"domain": "canvas", "command": "+analyze"},
        {"domain": "file", "command": "+save-copy", "params": {"path": str(dest)}},
    ])
    code = app.main(["batch", "--steps", steps])
    reply = json.loads(capsys.readouterr().out)
    assert code == 1 and reply["error"]["code"] == protocol.PROTOCOL_MISMATCH
    assert reply["error"]["details"]["failed_step"] == 2
    assert reply["error"]["details"]["completed"] == 0
    assert reply["error"]["details"]["failed_effect"]["phase"] == "prepare_save_copy"
    assert calls == []

    class ModalBridge(OldBridge):
        def handshake(self):
            from krita_relay.contract.wire import protocol as cli_protocol

            raise cli_protocol.OpError(
                cli_protocol.BUSY, "modal open",
                details={"outcome": "not_applied", "phase": "modal_guard", "reason": "modal_open"},
            )

    monkeypatch.setattr(kernel, "OpsClient", ModalBridge)
    code = app.main(["file", "+save-copy", "--path", str(dest)])
    reply = json.loads(capsys.readouterr().out)
    assert code == 1 and reply["error"]["code"] == protocol.BUSY
    assert reply["error"]["details"]["reason"] == "modal_open"
    assert reply["error"]["details"]["phase"] == "prepare_save_copy"
    assert calls == []
