"""Open visible documents and export without changing native history."""
from __future__ import annotations

import os
import shutil
import stat
import struct
import sys
import tempfile
import zlib

from .. import protocol
from ..dispatch import OpError
from .common import log, require_abs_path
from .outcomes import WriteEffect

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_VALID_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
_JPEG_SOF_MARKERS = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})
_VERIFY_CHUNK = 256 * 1024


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
    from .source_guard import verify_composite_checks

    try:
        verify_composite_checks(doc_id, doc, checks, deadline_mono)
    except (OpError, AttributeError, KeyError, TypeError, RuntimeError, ValueError, OverflowError) as exc:
        code = protocol.TIMEOUT if isinstance(exc, OpError) and exc.code == protocol.TIMEOUT else protocol.OPERATION_FAILED
        raise OpError(code, "Export stopped. Inspect the full composite, then export separately.",
                      details=protocol.write_details(None, fallback="not_applied", phase="check_composite",
                                                     document_id=doc_id)) from None


def _read_exact(stream, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("truncated")
    return data


def _verify_png(stream, file_size: int, expected_size: tuple[int, int]) -> None:
    if file_size < 33 or _read_exact(stream, 8) != _PNG_SIGNATURE:
        raise ValueError("bad_png_signature")
    ihdr_seen = idat_seen = idat_closed = False
    idat_bytes = 0
    zlib_header = bytearray()
    while True:
        header = stream.read(8)
        if not header:
            raise ValueError("missing_iend")
        if len(header) != 8:
            raise ValueError("truncated_chunk_header")
        length, chunk_type = struct.unpack(">I4s", header)
        if length > 0x7FFFFFFF or not all(65 <= b <= 90 or 97 <= b <= 122 for b in chunk_type):
            raise ValueError("invalid_chunk_header")
        if not ihdr_seen and (chunk_type != b"IHDR" or length != 13):
            raise ValueError("missing_ihdr")
        if chunk_type == b"IDAT":
            if idat_closed:
                raise ValueError("noncontiguous_idat")
            idat_seen = True
            idat_bytes += length
        elif idat_seen:
            idat_closed = True
        crc = zlib.crc32(chunk_type)
        ihdr_data = bytearray() if chunk_type == b"IHDR" else None
        remaining = length
        while remaining:
            piece = _read_exact(stream, min(remaining, _VERIFY_CHUNK))
            crc = zlib.crc32(piece, crc)
            if ihdr_data is not None:
                ihdr_data.extend(piece)
            elif chunk_type == b"IDAT" and len(zlib_header) < 2:
                zlib_header.extend(piece[:2 - len(zlib_header)])
            remaining -= len(piece)
        expected_crc = struct.unpack(">I", _read_exact(stream, 4))[0]
        if (crc & 0xFFFFFFFF) != expected_crc:
            raise ValueError("bad_crc")
        if chunk_type == b"IHDR":
            w, h, bit_depth, color_type, compression, filter_method, interlace = struct.unpack(">IIBBBBB", ihdr_data)
            if (w, h) != expected_size:
                raise ValueError("wrong_dimensions")
            if (color_type not in _PNG_VALID_DEPTHS or bit_depth not in _PNG_VALID_DEPTHS[color_type]
                    or compression != 0 or filter_method != 0 or interlace not in (0, 1)):
                raise ValueError("invalid_ihdr")
            ihdr_seen = True
        elif chunk_type == b"IEND":
            if length != 0 or not ihdr_seen or idat_bytes < 6 or len(zlib_header) != 2:
                raise ValueError("incomplete_png")
            cmf, flg = zlib_header
            if (cmf & 0x0F) != 8 or (cmf >> 4) > 7 or ((cmf << 8) + flg) % 31 != 0:
                raise ValueError("bad_zlib_header")
            if stream.read(1):
                raise ValueError("trailing_bytes")
            return


def _verify_jpeg(stream, file_size: int, expected_size: tuple[int, int]) -> None:
    if file_size < 4 or _read_exact(stream, 2) != b"\xff\xd8":
        raise ValueError("bad_jpeg_signature")
    sof_seen = False
    scan_start = None
    while True:
        marker_prefix = _read_exact(stream, 1)[0]
        if marker_prefix != 0xFF:
            raise ValueError("bad_jpeg_marker")
        marker = 0xFF
        while marker == 0xFF:
            marker = _read_exact(stream, 1)[0]
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if marker in (0x00, 0xD8, 0xD9):
            raise ValueError("unexpected_jpeg_marker")
        length = struct.unpack(">H", _read_exact(stream, 2))[0]
        if length < 2 or stream.tell() + length - 2 > file_size:
            raise ValueError("bad_jpeg_segment_length")
        if marker in _JPEG_SOF_MARKERS:
            if sof_seen or length < 8:
                raise ValueError("bad_jpeg_sof")
            precision, h, w, comps = struct.unpack(">BHHB", _read_exact(stream, 6))
            if precision not in (8, 12, 16) or comps not in (1, 3, 4):
                raise ValueError("invalid_jpeg_sof")
            if (w, h) != expected_size:
                raise ValueError("wrong_dimensions")
            stream.seek(length - 8, os.SEEK_CUR)
            sof_seen = True
        elif marker == 0xDA:
            if not sof_seen or length < 6:
                raise ValueError("missing_jpeg_sof")
            stream.seek(length - 2, os.SEEK_CUR)
            scan_start = stream.tell()
            break
        else:
            stream.seek(length - 2, os.SEEK_CUR)
    if not sof_seen or scan_start is None or file_size - scan_start < 3:
        raise ValueError("incomplete_jpeg")
    stream.seek(file_size - 2)
    if _read_exact(stream, 2) != b"\xff\xd9":
        raise ValueError("missing_eoi")


def _verify_exported_file(staged, suffix, expected_size, doc_id, effect):
    fmt = suffix.lstrip(".")
    try:
        info = os.lstat(staged)
        if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
            raise ValueError("missing_or_empty")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(staged, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(info, opened) or opened.st_size != info.st_size:
                raise ValueError("file_changed")
            if suffix == ".png":
                _verify_png(stream, opened.st_size, expected_size)
            else:
                _verify_jpeg(stream, opened.st_size, expected_size)
    except (OSError, ValueError, struct.error) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        log.error("doc.export verification failed document_id=%s format=%s reason=%s", doc_id, fmt, reason)
        effect.phase = "verify_export"
        raise OpError(
            protocol.OPERATION_FAILED,
            "Krita reported export success, but the exported file is missing, incomplete, or invalid",
        ) from None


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


def _publish_export(staged, path, doc_id, deadline_mono, *, overwrite, effect):
    # Encoding and verifying a staged file can consume the remaining time.
    # This is the final point where stopping still leaves the destination alone.
    _check_export_deadline(deadline_mono, doc_id, "publish_export")
    effect.begin("publish_export")
    try:
        if overwrite:
            os.replace(staged, path)
        elif os.name == "nt":
            # Windows rename rejects an existing destination.
            os.rename(staged, path)
        else:
            # POSIX rename replaces it, so create a hard link and let staging clean up.
            os.link(staged, path)
    except OSError as exc:
        effect.pending = False
        log.error("doc.export publish failed document_id=%s reason=%s", doc_id, type(exc).__name__)
        message = ("Export destination already exists" if isinstance(exc, FileExistsError) and not overwrite
                   else "Could not safely publish export")
        raise OpError(protocol.OPERATION_FAILED, f"{message}: {path}",
                      details=protocol.write_details(None, fallback="not_applied", phase="publish_export",
                                                     document_id=doc_id)) from None
    effect.pending = False
    effect.applied = True


def _export_image(ctx, doc_id, doc, path, output, prior_stat, deadline_mono, checks=None, *,
                  fast_png=False, overwrite=False, effect):
    from krita import InfoObject

    # Keep paths and document names out of the Bridge log.
    suffix = os.path.splitext(path)[1].lower()
    fmt = suffix.lstrip(".")
    existed = prior_stat is not None
    expected_size = (doc.width(), doc.height())
    for attempt in (1, 2):
        if attempt == 2:
            try:
                doc = _retry_document(ctx, doc_id, doc, path, deadline_mono)
            except OpError as exc:
                reason = "destination_exists" if exc.code == protocol.OPERATION_FAILED else exc.code
                log.error("doc.export retry skipped document_id=%s format=%s reason=%s", doc_id, fmt, reason)
                raise
            expected_size = (doc.width(), doc.height())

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
            _verify_exported_file(output, suffix, expected_size, doc_id, effect)
            _set_export_mode(output, prior_stat)
            _publish_export(output, path, doc_id, deadline_mono, overwrite=overwrite, effect=effect)
            if attempt == 2:
                log.info("doc.export retry succeeded document_id=%s format=%s attempt=2", doc_id, fmt)
            return

        if existed or attempt == 2 or _destination_stat(output) is not None:
            log.error("doc.export returned false document_id=%s format=%s attempt=%d existed=%s",
                      doc_id, fmt, attempt, existed)
            suffix_msg = " after two attempts" if attempt == 2 else ""
            raise OpError(protocol.OPERATION_FAILED, f"Krita could not export to {path}{suffix_msg}")
        log.warning("doc.export returned false document_id=%s format=%s attempt=1", doc_id, fmt)


def ops(ctx):
    def open_file(params):
        with WriteEffect(None) as effect:
            effect.phase = "prepare_open"
            path = require_abs_path(params.get("path"), "path")
            if not os.path.isfile(path):
                raise OpError(protocol.INVALID_PARAMS, f"file does not exist: {path}")
            app = ctx.app()
            window = app.activeWindow()
            if window is None:
                raise OpError(protocol.OPERATION_FAILED, "opening a document requires a Krita window")
            batch = app.batchmode()
            effect.begin("open_document")
            try:
                app.setBatchmode(True)
                doc = _open_document(app, path)
            finally:
                app.setBatchmode(batch)
            if doc is None:
                effect.pending = False
                raise OpError(protocol.OPERATION_FAILED, f"Krita could not open {path}")
            try:
                view = window.addView(doc)
                if view is None:
                    raise OpError(protocol.OPERATION_FAILED, "Krita could not show the opened document")
            except Exception:
                doc.close()
                effect.pending = False
                raise
            doc_id = ctx.documents.id_for(doc)
            effect.document_id = doc_id
            effect.pending = False
            effect.applied = True
            return effect.success({"document_id": doc_id, "name": doc.name(),
                                   "file_name": doc.fileName(), "width": doc.width(), "height": doc.height(),
                                   "undo_steps": 0, "undo_command": None,
                                   "undo_note": "Opening a document is not a native undo operation"})

    def export(params, *, deadline_mono=None):
        with WriteEffect(None) as effect:
            effect.phase = "prepare_export"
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
            if prior_stat is not None and stat.S_ISDIR(prior_stat.st_mode):
                raise OpError(protocol.INVALID_PARAMS, f"export destination is a directory: {path}")
            if not overwrite and prior_stat is not None:
                raise OpError(protocol.INVALID_PARAMS, f"export destination exists: {path}; pass --overwrite to replace it")
            doc_id, doc = ctx.documents.resolve(params.get("document_id"))
            effect.document_id = doc_id
            # Always stage to a fresh filename with the original format on the same
            # filesystem so both new and overwrite exports verify before replacing.
            try:
                staging = tempfile.TemporaryDirectory(dir=os.path.dirname(path), prefix=".krita-relay-")
            except OSError:
                raise OpError(protocol.OPERATION_FAILED, "Cannot stage export in the destination directory") from None
            directory = staging.__enter__()
            try:
                output = os.path.join(directory, "image." + path.rsplit(".", 1)[1])
                _export_image(ctx, doc_id, doc, path, output, prior_stat, deadline_mono,
                              params.get("recolor_checks"), fast_png=fast_png, overwrite=overwrite, effect=effect)
            except BaseException:
                try:
                    staging.__exit__(*sys.exc_info())
                except OSError:
                    log.warning("doc.export staging cleanup failed document_id=%s", doc_id)
                raise
            effect.phase = "cleanup"
            try:
                staging.__exit__(None, None, None)
            except OSError:
                log.warning("doc.export staging cleanup failed document_id=%s", doc_id)
                raise OpError(protocol.OPERATION_FAILED,
                              "Export published, but temporary staging cleanup failed") from None
            return effect.success({"document_id": doc_id, "path": path, "undo_steps": 0, "undo_command": None,
                                   "undo_note": "Exporting a file is not a native undo operation"})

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
