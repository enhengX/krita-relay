# Changelog

## 0.4.1 - 2026-12-31

- The bundled skill now guides agents through enabling KritaRelay Bridge and verifying the live connection. It explains how to create a minimal `kritarc` before the first launch or back up an existing file and change only the plugin setting.
- Added an npm launcher for Windows x64 and macOS. It prepares a private uv and Python environment on first use and runs the matching PyPI release.
- Update the CLI, rerun `krita-relay setup` with your original options and restart Krita to refresh the plugin and project skill.

## 0.4.0 - 2026-12-29

Update the CLI and the Krita Bridge together, then restart Krita to load the new plugin.

### Save a layered copy

- Use `file +save-copy` (`doc.save_copy`, `save_copy_v1`) to create an editable `.kra` without changing the open document or its undo history. The command rejects the source path and existing destinations. A successful copy reports zero undo steps.
- The Bridge stages the copy beside its destination, preserves relative file-layer links and verifies the archive before publication. It reopens the copy to compare dimensions, color space, layer and mask structure, composite pixels and raw paint and mask pixels on the current frame, including hidden layers.
- The Bridge confirms that the verification document closed and checks the original path and unsaved state even if the exporter raises. PNG and JPEG exports must decode successfully before publication.

### Inspect and compare pixels

- `canvas +snapshot` and `canvas +diff` compare native U8 or U16 composite or layer pixels. Private snapshots expire after 10 minutes and are limited to four entries and 256 MiB in total.
- A diff reports the changed pixel count and bounds, changes outside the requested area, alpha changes and a verdict. Use `--diff-preview` for a PNG or `--preserve-alpha` for exact alpha checks even with a nonzero color tolerance. A failed or partial check blocks later batch exports at `check_diff`.
- `canvas +find-color` returns a matching `sample_point` in document coordinates for each connected region.

### Editing, undo and export reliability

- Fixed a Krita 5.3.5 crash when closing a document immediately after a flip or after redoing a flip with a selection. The Bridge flushes pending layer updates after flips and each native undo or redo step. A disabled flip preserves the selection and redo history.
- Geometry commands check the deadline immediately before editing. Crop, canvas resize and scale stop the batch if Krita returns unexpected dimensions. Crop and canvas resize also verify native undo attribution and report `confirmed_undo_steps` or `undo_steps_unknown`.
- Export verification preserves the positions of cropped-out recolor layers and masks. Import failures during decoding, conversion or resizing retain completed batch results and confirmed undo counts.
- Enhancement, selective color, background removal and line art require `source_guard_v1` and recheck the source before applying results.

### Bridge diagnostics and installation

- `krita-relay doctor` reports open modal dialogs and whether host capabilities are available, missing or unchecked (`modal_guard_v1`, `host_capabilities_v1`).
- A modal dialog returns `BUSY` with `details.reason="modal_open"` without exposing dialog text or dismissing it. The write outcome is `not_applied` before execution or `unknown` if the dialog opens during a write.
- Bridge installation keeps a backup of changed or additional files and reports its location.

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
