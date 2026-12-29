# Colors, photos and line art

Use the document ID as `$doc`. Choose the example that matches the task and substitute measured document coordinates and colors.

## Inspect pixels

Queries read the visible composite by default. To measure the layer you intend to edit, pass the same `--layer` UUID to both calls. RGB values use the document profile. RGBA U8 and U16 are supported. For colors taken from a preview, prefer an sRGB document.

```bash
krita-relay canvas +sample-color --doc "$doc" --x 120 --y 80
krita-relay canvas +find-color --doc "$doc" --color '#2266FF' --limit 3
krita-relay canvas +analyze --doc "$doc" --region '{"x":40,"y":20,"width":200,"height":120}'
```

- Sampling returns native `rgba` and an 8-bit `color` rounded to #RRGGBB.
- Finding returns the largest 8-connected patches first. Each `matches` entry gives a pixel count, a bounding `rect`, and a guaranteed-matching `sample_point` (`{x, y}` in document coordinates) inside that patch. A rectangle may also enclose unrelated patches. Check ambiguous matches before editing.
- Analysis returns frequent colors, nontransparent coverage, and grayscale mean and standard deviation on a 0–255 scale. Finding and analysis both accept `--region` and exclude fully transparent pixels.

## Edit a paint layer

For the effects below, choose a visible, unlocked RGBA U8 or U16 paint layer with Normal blending and 100% opacity. Edits with visible changes create a layer above the source. Check the active layer before the next edit.

### Recolor a photo or replace a flat color

```bash
krita-relay adjust +recolor --doc "$doc" --source-color '#C82A16' --target-color '#255D98' --rect '{"x":40,"y":370,"width":390,"height":220}'
krita-relay adjust +replace-color --doc "$doc" --source-color '#2266FF' --target-color '#185ADB' --use-selection
```

- Use `+recolor` to shift hue and keep shading. The example targets the second line on the repository's `market.png` poster. Hue matching uses ±15° by default. Supply colors with HSV saturation above 10%.
- Use `+replace-color` to set a specific RGB value, including black, white or gray. Match with the same per-channel `--tolerance` as `+find-color` (0–255, default 0).
- Both preserve alpha. Limit either edit to a rectangle with `--rect` or to an existing Krita selection with `--use-selection`. Omitting both matches across the layer.
- For `+recolor` and `+replace-color`, update the Bridge and restart Krita if the CLI reports missing patch support. Never fall back to an unguarded write.
- Choose a source with Inherit Alpha off. A separate paint layer could otherwise reveal color over a transparent area. Batches containing either command check support before the first edit, including opening a document.
- A failed read or timeout may leave a verified result layer. Check `outcome` and `created_uuids` before acting.
- On `STALE_SOURCE`, inspect the document, source layer, frame and selection. If `outcome` is `not_applied`, read the current state before planning a new edit. If it is `partial`, inspect `created_uuids` and history first. Do not automatically retry or undo.
- Check `changed_pixels` and `bounds`. Only changed pixels cover the original. Unmatched pixels inside the box stay transparent on the new layer. A match with no native color change returns zero changes, null bounds and zero undo steps. No matching color is a parameter error.
- A soft selection blends the color once. For translucent changes, `source_mask` hides only those source pixels. Hiding the new layer alone leaves the mask in place. After checking history, undo the mask and the layer to restore both edits. Opaque changes take one undo step.
- When `composite_check_required` is true, inspect the full composite before export. Check `composite_risks` for styles, clones, filters or unavailable checks. Local layer bounds alone cannot establish that the rest of the canvas is unchanged.
- A later export in the same batch stops before writing with `failed_effect.phase=check_composite`. Earlier edits remain. Inspect the composite and, if correct, issue only the export in a separate command. Analysis and previews do not clear this check.

### Enhance or keep selected colors

`+enhance`, `+keep-color`, `+remove-background` and `+line-art` all require `source_guard_v1`. Update the Bridge and restart Krita if support is missing. On `STALE_SOURCE`, inspect the source and any created layers before planning another edit.

```bash
krita-relay adjust +enhance --doc "$doc" --mode backlight
krita-relay adjust +keep-color --doc "$doc" --use-selection
krita-relay adjust +keep-color --doc "$doc" --source-color '#FF0000'
```

Enhancement defaults to automatic contrast and color. Choose `backlight` to lift midtones. Reduce `--strength` from 1 toward 0 for a subtler change.

`+keep-color` turns **everything outside the match** gray. Keep a hue, a rectangle or the selection. Combine a hue and an area to keep only that hue inside the area. Hue matching follows the same rules as `+recolor`.

### Remove a solid background or extract ink

```bash
krita-relay layer +remove-background --doc "$doc" --color '#FFFFFF' --tolerance 12
krita-relay layer +line-art --doc "$doc" --paper 245
```

Background removal clears matching pixels connected to the edges and preserves enclosed areas. For dark strokes on light paper, `+line-art` makes black ink and clears paper even inside outlines. Lower the brightness threshold for darker paper.

When the original would show through a new layer, an undoable transparency mask hides the affected area of the source. Lower layers can still show through. Inspect with `krita-relay canvas +view --doc "$doc" --backdrop checker` and export PNG. Keep the original if hidden RGB values matter. Krita may zero them in fully transparent pixels on export.

## Verify changes

Capture a native-pixel snapshot before editing and compare after editing to catch unintended changes outside the target region or unexpected alpha edits. With `--preserve-alpha`, even a one-unit change in alpha fails the check and `--threshold` applies only to RGB. Snapshots stay in the private cache (up to 4 snapshots, 256 MiB total, 10-minute TTL) and compare composite against composite or layer against the same layer UUID.

```bash
krita-relay canvas +snapshot --doc "$doc"
krita-relay canvas +diff --doc "$doc" --before 0123456789abcdef0123456789abcdef --allow-rect '{"x":40,"y":370,"width":390,"height":220}' --preserve-alpha
```

- Replace `0123456789abcdef0123456789abcdef` with the `snapshot_id` returned by `+snapshot`.
- Only a full-canvas composite snapshot can prove `outside_pixels: 0` across the whole image. A partial `--region` or single-layer snapshot reports `full_canvas: false` and `verdict: "partial"` (with `outside_pixels: null`) when constraints are set and no violation was seen inside the checked region.
- `verdict` is `unchanged`, `pass`, `partial` or `fail`. A `fail` or `partial` result blocks a subsequent export in the same batch with `failed_effect.phase=check_diff` and never clears `composite_check_required`. Add `--diff-preview` to write a highlighted PNG to the private views cache. KritaRelay never undoes automatically.

## Add a grayscale filter mask

```bash
krita-relay adjust +monochrome --doc "$doc"
```

This adds a filter mask to an RGBA paint layer and uses the current global selection if present. Without a selection, it affects the whole layer. Use `--ignore-selection` only for an explicit whole-layer edit.
