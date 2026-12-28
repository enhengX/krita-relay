"""Open visible documents and export without changing native history."""
from __future__ import annotations

import os
import shutil
import stat
import struct
import tempfile
import zlib
from contextlib import nullcontext

from .. import protocol
from ..dispatch import OpError
from .common import log, require_abs_path
from .pixels import pixel_format, pixel_size, rect
from .recolor import document_risks, layer_risks
from .source_guard import export_layers


def _destination_stat(path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def _check_export_deadline(deadline_mono, doc_id, phase):
    if deadline_mono is None:
        return
    try:
        protocol.remaining(deadline_mono)
    except OpError as exc:
        raise OpError(exc.code, "The export deadline expired before writing the destination.",
                      details=protocol.write_details(None, fallback="not_applied", phase=phase,
                                                     document_id=doc_id)) from None


def _retry_document(ctx, doc_id, doc, path, deadline_mono):
    # Settle pending work outside the temporary batch mode. Pumping events
    # can change the active view, close the document or create the file.
    _check_export_deadline(deadline_mono, doc_id, "retry_export")
    doc.waitForDone()
    ctx.process_events()
    resolved_id, doc = ctx.documents.resolve(doc_id)
    if resolved_id != doc_id:  # resolve also accepts document names
        raise OpError(protocol.DOCUMENT_CLOSED, "The original export document was closed")
    if _destination_stat(path) is not None:
        raise OpError(protocol.OPERATION_FAILED, f"Krita could not export to {path}. Inspect the existing file.")
    _check_export_deadline(deadline_mono, doc_id, "retry_export")
    return doc


def _check_composite(doc_id, doc, checks, deadline_mono):
    try:
        if not isinstance(checks, list) or not checks:
            raise ValueError
        # Each patch is inserted directly above its source. Validate the
        # newest first so every intervening layer and mask is accounted for.
        verified = {}
        inserted = {}
        for check in reversed(checks):
            if deadline_mono is not None:
                protocol.remaining(deadline_mono)
            x, y, w, h = check["area"]
            area = rect(dict(x=x, y=y, width=w, height=h))
            if min(x, y) < -(2**31) or max(x + w - 1, y + h - 1) >= 2**31:
                raise ValueError
            pixel_size(w, h, pixel_format(doc)["bytes_per_pixel"])
            src, dst = check["source"], check["result"]
            newer = verified.setdefault(src, [])
            # A later operation can use this result as its source. Only its
            # already verified masks are allowed as children of the result.
            masks = tuple(c["mask"] for c in reversed(verified.get(dst, ())) if c["mask"] is not None)
            offset = inserted.get(src, 0)
            source, result = export_layers(doc_id, doc, check, area, newer, offset=offset, masks=masks)
            if any(layer_risks(source, result)):
                raise ValueError
            newer.append(check)
            # Count the result and every patch inserted above it by its
            # dependents when looking up an earlier sibling on this source.
            inserted[src] = offset + 1 + inserted.get(dst, 0)
        # Reads above never pump events. Inspect document-wide clones and
        # filters once per attempt, including after a retry's event pump.
        if deadline_mono is not None:
            protocol.remaining(deadline_mono)
        if any(document_risks(doc)):
            raise ValueError
        if deadline_mono is not None:
            protocol.remaining(deadline_mono)
    except (OpError, AttributeError, KeyError, TypeError, RuntimeError, ValueError, OverflowError) as exc:
        code = protocol.TIMEOUT if isinstance(exc, OpError) and exc.code == protocol.TIMEOUT else protocol.OPERATION_FAILED
        raise OpError(code, "Export stopped. Inspect the full composite, then export separately.",
                      details=protocol.write_details(None, fallback="not_applied", phase="check_composite",
                                                     document_id=doc_id)) from None


def _set_export_mode(path, prior_stat):
    # For a staged export, only chmod our own file, never a racing destination.
    try:
        current = os.lstat(path)
        if not stat.S_ISREG(current.st_mode) or stat.S_IMODE(current.st_mode) != 0o600:
            return
        if prior_stat is None:
            umask = os.umask(0o077)
            try:
                os.chmod(path, 0o666 & ~umask)
            finally:
                os.umask(umask)
        elif stat.S_ISREG(prior_stat.st_mode) and stat.S_IMODE(prior_stat.st_mode) != 0o600:
            os.chmod(path, stat.S_IMODE(prior_stat.st_mode))
    except OSError:
        pass


def _publish_new(staged, path, doc_id, deadline_mono):
    try:
        info = os.lstat(staged)
        if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
            raise OSError("Missing export data")
        # Encoding a staged file can consume the remaining time. This is
        # the final point where stopping still leaves the destination alone.
        _check_export_deadline(deadline_mono, doc_id, "publish_export")
        # Windows rename rejects an existing destination. POSIX rename
        # replaces it, so create a hard link there and let staging clean up.
        if os.name == "nt":
            os.rename(staged, path)
        else:
            os.link(staged, path)
    except OSError as exc:
        log.error("doc.export publish failed document_id=%s reason=%s", doc_id, type(exc).__name__)
        message = ("Export destination already exists" if isinstance(exc, FileExistsError)
                   else "Could not safely publish export")
        raise OpError(protocol.OPERATION_FAILED, f"{message}: {path}",
                      details=protocol.write_details(None, fallback="not_applied", phase="publish_export",
                                                     document_id=doc_id)) from None


def _export_image(ctx, doc_id, doc, path, output, prior_stat, deadline_mono, checks=None, *, fast_png=False):
    from krita import InfoObject

    # Keep paths and document names out of the Bridge log.
    fmt = path.rsplit(".", 1)[-1].lower()
    existed = prior_stat is not None
    for attempt in (1, 2):
        if attempt == 2:
            try:
                doc = _retry_document(ctx, doc_id, doc, path, deadline_mono)
            except OpError as exc:
                reason = "destination_exists" if exc.code == protocol.OPERATION_FAILED else exc.code
                log.error("doc.export retry skipped document_id=%s format=%s reason=%s", doc_id, fmt, reason)
                raise

        batch = doc.batchmode()
        try:
            doc.setBatchmode(True)
            options = InfoObject()
            if fast_png:
                options.setProperty("compression", 1)
            if checks is not None:
                _check_composite(doc_id, doc, checks, deadline_mono)
            _check_export_deadline(deadline_mono, doc_id, "prepare_export")
            exported = doc.exportImage(output, options)
        except OpError:
            raise
        except Exception as exc:
            log.error("doc.export raised %s document_id=%s format=%s attempt=%d",
                      type(exc).__name__, doc_id, fmt, attempt)
            raise OpError(protocol.OPERATION_FAILED, f"{type(exc).__name__}: {exc}") from exc
        finally:
            doc.setBatchmode(batch)
        if exported:
            _set_export_mode(output, prior_stat)
            if output != path:
                _publish_new(output, path, doc_id, deadline_mono)
            if attempt == 2:
                log.info("doc.export retry succeeded document_id=%s format=%s attempt=2", doc_id, fmt)
            return

        if existed or attempt == 2 or _destination_stat(output) is not None:
            log.error("doc.export returned false document_id=%s format=%s attempt=%d existed=%s",
                      doc_id, fmt, attempt, existed)
            suffix = " after two attempts" if attempt == 2 else ""
            raise OpError(protocol.OPERATION_FAILED, f"Krita could not export to {path}{suffix}")
        log.warning("doc.export returned false document_id=%s format=%s attempt=1", doc_id, fmt)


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

    def export(params, *, deadline_mono=None):
        path = require_abs_path(params.get("path"), "path")
        suffix = os.path.splitext(path)[1].lower()
        if suffix not in {".png", ".jpg", ".jpeg"}:
            raise OpError(protocol.INVALID_PARAMS, "export path must end in .png, .jpg or .jpeg")
        overwrite = params.get("overwrite", False)
        if not isinstance(overwrite, bool):
            raise OpError(protocol.INVALID_PARAMS, "overwrite must be a boolean")
        fast_png = params.get("fast_png", False)
        if not isinstance(fast_png, bool):
            raise OpError(protocol.INVALID_PARAMS, "fast_png must be a boolean")
        if fast_png and suffix != ".png":
            raise OpError(protocol.INVALID_PARAMS, "fast_png requires a .png export path")
        if not os.path.isdir(os.path.dirname(path)):
            raise OpError(protocol.INVALID_PARAMS, "export parent directory does not exist")
        prior_stat = _destination_stat(path)
        if not overwrite and prior_stat is not None:
            raise OpError(protocol.INVALID_PARAMS, f"export destination exists: {path}; pass --overwrite to replace it")
        doc_id, doc = ctx.documents.resolve(params.get("document_id"))
        # Give Krita a fresh filename with the original format on the same
        # filesystem. A competing writer can win even during exportImage.
        try:
            staging = nullcontext() if overwrite else tempfile.TemporaryDirectory(
                dir=os.path.dirname(path), prefix=".krita-relay-")
        except OSError:
            raise OpError(protocol.OPERATION_FAILED, "Cannot stage export in the destination directory") from None
        with staging as directory:
            output = path if overwrite else os.path.join(directory, "image." + path.rsplit(".", 1)[1])
            _export_image(ctx, doc_id, doc, path, output, prior_stat, deadline_mono,
                          params.get("recolor_checks"), fast_png=fast_png)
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
