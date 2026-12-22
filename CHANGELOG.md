# Changelog

## 0.1.0 (unreleased)

- Introduced the `krita-relay` CLI, KritaRelay Bridge and the `krita-relay` agent skill for macOS and Krita 5.
- Added `krita-relay setup` to check local permissions and install both the Bridge and the project skill. Use `--target claude` for Claude Code.
- Added previews, crop and resize, rotation and mirroring, solid backgrounds, image overlays, monochrome masks, text, rectangles, arrows, mosaic and blur.
- Added automatic contrast and color enhancement, backlight correction, hue replacement and selective color by hue, rectangle or Krita selection.
- Added edge-connected solid background removal and transparent black line art extraction, with undoable transparency masks to hide the source when needed.
- Added screenshot spotlights and magnified insets from the visible canvas.
- Added PNG and JPEG export, document inspection, native undo and redo, and installation diagnostics.
- JPEG overlays follow EXIF orientation. Selection-only fills require a nonempty selection. Undo and redo reject layer targets.
- Reinstalling the skill now backs up changed files by default and reports where to find them.
