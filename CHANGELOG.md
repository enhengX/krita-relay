# Changelog

## Unreleased

- Fixed a Krita 5.3.5 crash when closing a document immediately after a flip or after redoing a flip with a selection. The Bridge now delivers pending node changes and flushes the active layer model after a flip and after each native undo or redo step.
- Save-copy keeps relative file-layer links valid after publication and checks the original path and unsaved state even if the exporter raises. PNG and JPEG exports must decode successfully before publication.
- Before publishing a KRA copy, the Bridge compares raw paint and mask pixels on the current frame, including hidden layers, and confirms that Krita closed the temporary verification document.
- A disabled flip action leaves the selection and redo history intact. Image import failures during decoding, conversion or resizing preserve completed batch results and confirmed undo counts.
- Geometry commands check the deadline immediately before editing. Crop, resize and scale stop the batch if Krita returns the wrong dimensions. Cropped-out recolor layers and masks retain their positions during export verification.
- Enhancement, selective color, background removal and line art require `source_guard_v1` and recheck the source before applying results. `canvas +diff --preserve-alpha` checks alpha exactly even with a nonzero color tolerance.
- Bridge installs retain a backup of changed or additional files and report its location.
- Added `file +save-copy` / `doc.save_copy` (`save_copy_v1`) to save an editable layered `.kra` copy without modifying the open document or its undo history. It is create-new-only (rejects existing destinations and the source path), stages a sibling `.kra`, verifies ZIP structure/CRCs and a headless reopen (dimensions, color space, layer/mask tree without relying on UUIDs, and projection digest) before atomic non-overwrite publishing, and reports zero-step undo evidence.
- Added Bridge modal dialog guard (`modal_guard_v1`) and three-state read-only host capability diagnostics (`host_capabilities_v1`). Pre-existing or in-flight modal dialogs now report `BUSY` with `details.reason="modal_open"` (`not_applied` before execution, `unknown` when a dialog opens mid-write) without leaking dialog text or auto-dismissing, and `krita-relay doctor` surfaces `modal_open` and `available`/`missing`/`unchecked` host capabilities.
- Added `canvas +snapshot` and `canvas +diff` to compare native U8/U16 composite or layer pixels against bounded private snapshots (10-minute TTL, max 4 snapshots, 256 MiB total), reporting `changed_pixels`, `changed_bbox`, `outside_pixels`, `alpha_changed_pixels`, `verdict`, optional `--diff-preview` PNGs, and blocking later batch exports on `fail`/`partial` (`phase="check_diff"`).
- `canvas +find-color` now returns a guaranteed-matching `sample_point` (`{x, y}` in document coordinates) for each connected region.
- `geometry +crop` and `geometry +resize-canvas` now verify single-step native undo attribution and populate `confirmed_undo_steps` / `undo_steps_unknown` in write evidence.

## 0.3.0 - 2026-12-28

### Recolor safety, source guards & patch integrity

- Update the CLI and Bridge together and restart Krita before recoloring. New Bridge capabilities `local_recolor_v2` and `recolor_export_v1` verify exact patch and transparency mask bytes before the first document write and recheck live recolor results plus document-wide compositing risks before batch export or retries.
- `+recolor` and `+replace-color` now write only changed pixels using bounded blocks (up to four independent blocks for large hue edits) and reused native BGRA buffers, keeping alpha at its original precision while validating patches without copying the full source projection.
- Exact source RGB values now match at narrow positive hue tolerances smaller than color-conversion rounding error. Hue tolerances that round to zero are rejected pre-write. Verified recolor results can chain directly as the source of the next recolor, including when Krita auto-selects the mask.
- Visible `transformmask` or `colorizemask` nodes on a recolor source and `inheritAlpha` sources are rejected before the first write. Hidden source masks, parent-group masks (`transform` / `colorize`), animated source or ancestor layers (`animated`), overlapping patches on the same source, layer styles, clones, and filters are reported in `composite_risks` and block unsafe same-batch export.
- Undo history continuity is now checked across initial layer activation, document/window view switches while restoring the active layer, full-history eviction, and gaps between attachments. Foreign edits stop subsequent attachment and export, report unknown undo counts when needed, and are never claimed as `undo_command`.

### Recolor + geometry batches & strict document binding

- Recolor batches now advertise `recolor_geometry_v1` to verify and carry patch evidence through `geometry +crop` and `geometry +resize-canvas` before batch export (using visible-projection digesting and `refreshProjection()`). Resampling or transforming geometry (`+scale`, `+orient`) between recolor and export is rejected before the first write.
- Document ID binding strictly validates `doc.info` summaries and first-step `doc.open` responses against the canonical `protocol.DOCUMENT_ID` format, preventing cross-document binding to filenames from malformed responses.
- Fixed a case where a missing layer UUID could select an unrelated layer with the same name during recoloring. Bottom insertion anchors are re-verified after switching a background document to the front and immediately before `move_layer_down`.

### Export reliability & `--fast-png`

- Added opt-in `file +export --fast-png` and batch `"fast_png": true` (`fast_png_v1`) for lossless PNG compression at level 1. Files may be larger and speed varies by image; CLI checks Bridge support before starting the batch. Default exports are unchanged.
- Both new and `--overwrite` exports stage to a temporary sibling file, check deadlines immediately before writing, verify PNG (signature, chunk structure/CRC, IHDR dimensions/format, contiguous IDAT/zlib header, IEND, no trailing bytes) or JPEG (SOI, SOF dimensions/format, SOS, trailing EOI) integrity before atomic replacement, and never retry after a reported success.
- Preserved structured write outcomes (`not_applied`, `partial`, `applied` with `phase="cleanup"`, `unknown`, `created_uuids`, `confirmed_undo_steps`, `undo_steps_unknown`) even when closing a failed connection also fails or initial document lookup / import scale fails. `doc.open`, `doc.export`, and no-op edits report zero-step undo evidence. Filter masks check deadlines again immediately before attachment.

### Performance, inline sampling & wrapper lifecycle

- Single U8 or U16 pixel samples return native bytes inline over the existing connection when the Bridge advertises `inline_sample_v1`, with file-exchange fallback for older plugins. Inconsistent document or sample responses stop the command.
- Reduced CLI cold-start and repeated-call overhead via lazy imports, lightweight validation for common commands (`status`, point samples, sample-only batches, exports, undo/redo, version, help, command list), on-demand schema loading, and reused parsers/schema templates that still reflect current configuration.
- Added summary-only `doc.info` metadata, native UUID layer lookup with tree search fallback, and prompt release of temporary Krita wrappers for documents, windows, views, child layers, selected nodes, and transparency mask selections.

### Testing & verification

- Added an offline-tested Windows portable Krita live verification and stress harness (`scripts/krita_live`) alongside expanded write-outcome, source-guard, recolor, transform/colorize mask, geometry-batch, and export reliability regression suites.

## 0.2.0 - 2026-12-23

- Added Windows x64 support for Krita 5, including the portable build. The CLI and Bridge use local named pipes and support Unicode file paths.
- Added Windows permission checks to `setup` and `doctor`. Set `KRITA_RELAY_PYKRITA_DIR` to install the Bridge in a custom Krita resource directory.
- Separated Windows and Linux source tests from package checks. A manual pre-release workflow tests Python 3.11 through 3.14 on a single Mac.
- Added one automatic retry for PNG and JPEG exports when Krita returns false and the destination is still absent. The Bridge logs failures and successful retries without recording image names or paths.

## 0.1.0 - 2026-12-23

- Introduced the `krita-relay` CLI, KritaRelay Bridge and the `krita-relay` agent skill for macOS and Krita 5.
- Added `krita-relay setup` to check local permissions and install KritaRelay Bridge and the agent skill. Use `--target claude` for Claude Code, `--scope global` for all projects or `--dest` for a custom skills directory.
- Added previews, crop and resize, rotation and mirroring, solid backgrounds, image overlays, monochrome masks, text, rectangles, arrows, mosaic and blur.
- Added automatic contrast and color enhancement, backlight correction, hue replacement and selective color by hue, rectangle or Krita selection.
- Added canvas color sampling, connected color regions and image statistics for RGBA U8/U16, plus flat RGB replacement on a separate layer.
- Added single-document batches with parameter validation before execution, one connection and partial results on failure.
- Added edge-connected solid background removal and transparent black line art extraction, with undoable transparency masks to hide the source when needed.
- Added screenshot spotlights and magnified insets from the visible canvas.
- Added PNG and JPEG export, document inspection, native undo and redo, and installation diagnostics.
- JPEG overlays follow EXIF orientation. Selection-only fills require a nonempty selection. Undo and redo reject layer targets.
- Reinstalling the skill backs up changed files by default and reports where to find them.
