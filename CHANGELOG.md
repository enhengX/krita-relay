# Changelog

## Unreleased

- Recolor history and view-switch hardening: switching documents or windows while restoring the active layer after recolor now reports unknown undo history and blocks same-batch export without switching back or undoing user strokes.
- History continuity checks now cover initial layer activation and gaps between attachments. Foreign edits stop subsequent mask attachment and export, and unverified attachment results no longer claim a foreign command as `undo_command`.
- Transform and colorize masks: visible `transformmask` or `colorizemask` nodes on a recolor source are rejected before the first write. Hidden source masks and parent-group masks are snapshotted across attachments and flagged in `composite_risks` (`transform` / `colorize`), blocking same-batch export.
- Animated source or ancestor group layers are now flagged in `composite_risks` (`animated`) to prevent silent cross-frame occlusion during same-batch export.
- Bottom insertion anchors are re-verified after switching a background document to the front and again immediately before `move_layer_down`, preventing misplaced inserts and stray `Lower Nodes` history entries.
- Recolor batches now advertise `recolor_geometry_v1` to verify and carry patch evidence through `geometry +crop` and `geometry +resize-canvas` before exporting. Resampling/transforming geometry (`+scale`, `+orient`) between recolor and export is rejected before the first write.
- Document ID binding now strictly validates `doc.info` summaries and first-step `doc.open` responses against the canonical `protocol.DOCUMENT_ID` format, preventing cross-document binding to filenames from malformed responses.
- Export reliability: `doc.export` and `doc.open` report `not_applied` on pre-write rejections, `applied` with `phase="cleanup"` on post-publish staging cleanup errors, and zero-step undo evidence on success (`write_result` also reports zero-step evidence for no-op edits). Both new and `--overwrite` exports stage to a temporary sibling file, verify PNG (signature, chunk structure/CRC, IHDR dimensions/format, contiguous IDAT/zlib header, IEND, no trailing bytes) or JPEG (SOI, SOF dimensions/format, SOS, trailing EOI) integrity before atomic replacement, and never retry after a reported success.
- Reduced CLI startup work for status, document-coordinate pixel samples, sample-only batches, file exports, undo and redo. Repeated schema queries reuse a template and still reflect the current configuration.

- Added `file +export --fast-png` and batch `fast_png: true` for optional lossless PNG compression at level 1. Files may be larger. The CLI checks for Bridge support before starting the batch. Default exports are unchanged.
- Hue recoloring now processes smaller blocks and keeps alpha at its original precision. The Bridge validates patches without copying the entire source projection. Batch exports reuse the verified patch digest and still check the live pixels before every export attempt.
- Reduced CLI startup work for version, top-level help, group help and the command list when no configuration file exists. Repeated calls in one interpreter reuse the parser for each selected command.
- Released temporary wrappers returned by Krita's document, window and view lists. Canonical layer UUIDs can now use Krita's native lookup, with the existing tree search as a fallback.
- Batch and geometry commands can request just the document ID and dimensions. Export checks still verify every recolor and scan document-wide risks once per attempt.
- Sampling one U8 or U16 pixel now returns its native bytes over the existing connection when the Bridge advertises `inline_sample_v1`. Older plugins keep the file exchange path. Inconsistent document or sample responses stop the command.
- Preserved write outcomes when closing a failed connection also fails. Batches now report completed steps and the failed step even if the initial document lookup fails or an import scale overflows.
- Stopped claiming undo entries when a full history could have displaced the original edit. Filter masks now check the deadline again immediately before attachment.
- Fixed a case where a missing layer UUID could select an unrelated layer with that name during recoloring. Changes to selection bounds or the exterior weight during cropping now stop the edit.
- Verified the requested region and the exact source pixels and selection weights used by `+replace-color` and `+recolor` before writing.
- Rechecked new layers and recolor masks after Krita processes events. Batch exports and retries now verify the live recolor results and check for new compositing risks before writing the file.
- Exporting after a recolor in the same batch requires an updated Bridge with `recolor_export_v1`. If patch rectangles on the same source overlap, inspect the composite and export separately.
- Released temporary Krita wrappers for child layers, selected nodes and transparency mask selections after their last use. This prevents repeated edits and undo from retaining the retired paint devices.
- Reused native BGRA buffers for RGB replacements, including soft selections. Both selection blending and hue edits now use bounded blocks. The Bridge validates narrow patches in groups of rows.
- If history changes while Krita restores the active layer after a recolor, the Bridge reports an applied edit with an unknown undo count and stops batch export.
- Update the CLI and Bridge together and restart Krita before recoloring. The new `local_recolor_v2` check verifies the exact patch and transparency mask bytes before the first document write.
- Recheck the original paint and selection after attaching a source mask. Edits outside the expected result or mask area now stop batch export. A verified result can be the source of the next recolor, including when Krita automatically selects its mask.
- Exact source RGB values now match even when a very narrow positive hue tolerance is smaller than the color conversion rounding error. Soft selection and visibility checks still apply.
- Reject hue tolerances that round to zero before starting an edit. This prevents black output from extremely small tolerances.
- Exports without `--overwrite` now stage the file beside the destination and publish it only if the name is still free. Export attempts and retries check the deadline immediately before writing.
- Large hue edits run in up to four independent blocks at a time. The Bridge checks native pixels in byte planes and reads the live undo cursor from the History docker when available. CLI argument parsing loads the selected command's schema on demand.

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
