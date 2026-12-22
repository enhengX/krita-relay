"""Open visible documents and export without changing native history."""
from __future__ import annotations

import os
import shutil
import stat
import struct
import tempfile
import zlib

from .. import protocol
from ..dispatch import OpError
from .common import require_abs_path


def ops(ctx):
    def open_file(params):
        path = require_abs_path(params.get("path"), "path")
        if not os.path.isfile(path):
            raise OpError(protocol.INVALID_PARAMS, f"file does not exist: {path}")
        app = ctx.app()
        window = app.activeWindow()
        if window is None:
            raise OpError(protocol.OPERATION_FAILED, "opening a document requires a Krita window")
        batch = app.batchmode()
        try:
            app.setBatchmode(True)
            doc = _open_document(app, path)
        finally:
            app.setBatchmode(batch)
        if doc is None:
            raise OpError(protocol.OPERATION_FAILED, f"Krita could not open {path}")
        try:
            view = window.addView(doc)
            if view is None:
                raise OpError(protocol.OPERATION_FAILED, "Krita could not show the opened document")
        except Exception:
            doc.close()
            raise
        return {"document_id": ctx.documents.id_for(doc), "name": doc.name(),
                "file_name": doc.fileName(), "width": doc.width(), "height": doc.height(),
                "undo_steps": 0, "undo_command": None,
                "undo_note": "Opening a document is not a native undo operation"}

    def export(params):
        path = require_abs_path(params.get("path"), "path")
        if not path.lower().endswith((".png", ".jpg", ".jpeg")):
            raise OpError(protocol.INVALID_PARAMS, "export path must end in .png, .jpg or .jpeg")
        overwrite = params.get("overwrite", False)
        if not isinstance(overwrite, bool):
            raise OpError(protocol.INVALID_PARAMS, "overwrite must be a boolean")
        if not os.path.isdir(os.path.dirname(path)):
            raise OpError(protocol.INVALID_PARAMS, "export parent directory does not exist")
        try:
            prior_stat = os.lstat(path)
        except FileNotFoundError:
            existed = False
            prior_mode = None
        else:
            existed = True
            prior_mode = stat.S_IMODE(prior_stat.st_mode) if stat.S_ISREG(prior_stat.st_mode) else None
        if not overwrite and existed:
            raise OpError(protocol.INVALID_PARAMS, f"export destination exists: {path}; pass --overwrite to replace it")
        doc_id, doc = ctx.documents.resolve(params.get("document_id"))
        from krita import InfoObject
        batch = doc.batchmode()
        try:
            doc.setBatchmode(True)
            exported = doc.exportImage(path, InfoObject())
        finally:
            doc.setBatchmode(batch)
        if not exported:
            raise OpError(protocol.OPERATION_FAILED, f"Krita could not export to {path}")
        try:
            current_stat = os.lstat(path)
            if stat.S_ISREG(current_stat.st_mode):
                current_mode = stat.S_IMODE(current_stat.st_mode)
                if not existed and current_mode == 0o600:
                    umask = os.umask(0o077)
                    try:
                        os.chmod(path, 0o666 & ~umask)
                    finally:
                        os.umask(umask)
                elif prior_mode is not None and current_mode == 0o600 and prior_mode != 0o600:
                    os.chmod(path, prior_mode)
        except OSError:
            pass
        return {"document_id": doc_id, "path": path, "undo_steps": 0, "undo_command": None,
                "undo_note": "Exporting a file is not a native undo operation"}

    return {"doc.open": open_file, "doc.export": export}


def _open_document(app, path):
    # Krita 5.3 can invent extreme densities without pHYs. Setting resolution
    # after import would add a native undo step, even before the first view.
    with open(path, "rb") as source:
        if not _needs_png_density(source):
            return app.openDocument(path)
        with tempfile.TemporaryDirectory(prefix="krita-relay-png-") as directory:
            copy = os.path.join(directory, os.path.basename(path))
            source.seek(0)
            with open(copy, "wb") as target:
                target.write(source.read(33))  # signature and fixed-size IHDR
                density = struct.pack(">4sIIB", b"pHYs", 2835, 2835, 1)  # 72 PPI in pixels/metre
                target.write(struct.pack(">I", 9) + density + struct.pack(">I", zlib.crc32(density)))
                shutil.copyfileobj(source, target)
            doc = app.openDocument(copy)
            if doc is not None:
                doc.setFileName(path)
            return doc


def _needs_png_density(stream):
    if stream.read(8) != b"\x89PNG\r\n\x1a\n":
        return False
    # pHYs must precede the first IDAT. Skip payloads and CRCs.
    while len(header := stream.read(8)) == 8:
        if header[4:] == b"pHYs":
            return False
        if header[4:] == b"IDAT":
            return True
        stream.seek(int.from_bytes(header[:4], "big") + 4, os.SEEK_CUR)
    return False
