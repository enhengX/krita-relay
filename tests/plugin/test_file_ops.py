import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt5.QtGui import QImage

from krita_relay_bridge import protocol
from krita_relay_bridge.dispatch import OpError
from .fakes import FakeDocument, FakeInfoObject, make_ops, single_document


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


@pytest.mark.parametrize("exported", [True, False, RuntimeError("failed")])
def test_export_restores_batch_and_preserves_source_path(tmp_path, monkeypatch, exported):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc = FakeDocument()
    doc.batchmode = lambda: doc._batch
    doc.setBatchmode = lambda value: setattr(doc, "_batch", value)
    def export(path, info):
        assert doc._batch
        if isinstance(exported, Exception):
            raise exported
        return exported
    doc.exportImage = export
    op = make_ops(single_document(doc))["doc.export"]
    original = doc.fileName()
    if exported is True:
        assert op({"path": str(tmp_path / "result.png")})["undo_steps"] == 0
    else:
        with pytest.raises((OpError, RuntimeError)):
            op({"path": str(tmp_path / "result.png")})
    assert not doc._batch and doc.fileName() == original


@pytest.fixture
def export_op(monkeypatch):
    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc = FakeDocument()
    doc.batchmode = lambda: doc._batch
    doc.setBatchmode = lambda value: setattr(doc, "_batch", value)

    def export(path, info):
        assert doc.batchmode()
        Path(path).write_bytes(b"exported")
        return True

    doc.exportImage = export
    return make_ops(single_document(doc))["doc.export"]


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
    assert output.read_bytes() == b"exported"


def test_export_rejects_non_boolean_overwrite(export_op, tmp_path):
    output = tmp_path / "output.png"
    with pytest.raises(OpError) as error:
        export_op({"path": str(output), "overwrite": "false"})
    assert error.value.code == protocol.INVALID_PARAMS
    assert not output.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows exports inherit ACLs, not POSIX mode bits")
def test_export_normalizes_private_0600_mode_to_umask_or_prior_mode(tmp_path, monkeypatch):
    import os
    import stat

    monkeypatch.setitem(sys.modules, "krita", SimpleNamespace(InfoObject=FakeInfoObject))
    doc = FakeDocument()
    doc.batchmode = lambda: doc._batch
    doc.setBatchmode = lambda value: setattr(doc, "_batch", value)

    def private_export(path, info):
        Path(path).write_bytes(b"exported")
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
