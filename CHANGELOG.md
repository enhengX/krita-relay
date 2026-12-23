# Changelog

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
