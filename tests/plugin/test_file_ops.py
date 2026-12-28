import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt5.QtGui import QImage

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from .fakes import FakeDocument, FakeInfoObject, make_ops, single_document, write_valid_image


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
