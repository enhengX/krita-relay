# Composition and layers

Use the document ID as `$doc`. These examples are independent. Check each result before continuing.

## Crop, resize and orient

To isolate a subject near the left edge, choose a left-anchored crop only after checking that the crop will contain the subject. For exact bounds, use the rectangle form. Coordinates are document pixels by default.

```bash
krita-relay geometry +crop --doc "$doc" --aspect-ratio 3:4 --anchor left
krita-relay geometry +crop --doc "$doc" --x 30 --y 60 --width 480 --height 640
krita-relay geometry +scale --doc "$doc" --width 1080
krita-relay geometry +orient --doc "$doc" --degrees 90
krita-relay geometry +orient --doc "$doc" --flip horizontal
```

Supply just one dimension to preserve aspect ratio. Geometry affects the document as a whole. Recalculate coordinates after a geometry change.

## Borders and overlays

For a 1536 × 1024 image with 96 pixels of white border on each side, enlarge the canvas around the center, then put a fill underneath. The original pixels keep their resolution.

```bash
krita-relay geometry +resize-canvas --doc "$doc" --width 1728 --height 1216 --anchor center
krita-relay layer +fill --doc "$doc" --color '#FFFFFF' --position bottom
```

By default, `layer +fill` covers the canvas. For a selection-only fill, pass `--use-selection`. If the selection is absent or empty, ask the user to make a selection before retrying. Keep the flag when retrying.

For a 120 × 120 transparent logo on a 1536-pixel-wide canvas, use x = 1536 − 120 − 40 for a 40-pixel right margin. Replace the path with the actual asset. For JPEGs, use the dimensions after EXIF orientation when calculating placement.

```bash
krita-relay layer +import --doc "$doc" --path /absolute/logo.png --x 1376 --y 40 --position top
```
