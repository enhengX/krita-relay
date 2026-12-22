# Screenshot annotations and covers

Use `$doc` for the document ID. Replace the example bounds with measured document coordinates. For a scaled preview, use `region.x + preview_x / scale_x` and `region.y + preview_y / scale_y`, rounded to document pixels. On a contact sheet, first subtract the panel's `image_rect` origin. Alternatively, use `--coord-space norm1000` with `--coord-region` set to the preview's document region.

## Spotlight or magnify a detail

Measure the target once. Use either command on its own, or apply the spotlight first so the inset appears above the dimmed area. Each command creates one layer. Both require a source rectangle fully inside the canvas.

```bash
krita-relay annotate +spotlight --doc "$doc" --rect '{"x":640,"y":380,"width":240,"height":80}'
krita-relay annotate +magnify --doc "$doc" --rect '{"x":640,"y":380,"width":240,"height":80}' --scale 2
```

- `+spotlight` dims the surrounding canvas with `--dim-color '#00000099'`. Its 3 px yellow outline sits outside the rectangle. Change it with `--stroke-color` or disable it with `--stroke-width 0`.
- `+magnify` copies the visible composite with nearest-neighbor scaling. It defaults to 2× with a 3 px white border. Set `--border-width 0` to remove the border. Automatic placement avoids the source rectangle. Check the returned `bounds` for overlap with other important details. To place the outer top-left corner yourself, pass both `--x` and `--y`. Explicit placement may cover the source. Reduce the scale or choose a smaller rectangle if the inset does not fit.

## Box, arrow and label

Group the rectangle and arrow in one shape layer. Place the label in open space on its own layer. Check that the arrow points to the control and the label leaves the control visible.

```bash
krita-relay annotate +shape --doc "$doc" --items '[{"kind":"rect","rect":{"x":640,"y":380,"width":240,"height":80},"corner_radius":12},{"kind":"arrow","from_point":{"x":480,"y":420},"to_point":{"x":628,"y":420}}]' --name Callout
krita-relay annotate +text --doc "$doc" --text '点击保存' --x 465 --y 420 --anchor right --font-size 30 --color '#D92839'
```

For a watermark, anchor the text inside the image. Eight-digit colors use #RRGGBBAA.

```bash
krita-relay annotate +text --doc "$doc" --text 'STUDIO' --x 980 --y 680 --anchor bottom_right --color '#FFFFFFA0'
```

## Cover or soften a rectangle

To hide sensitive text, use an opaque rectangle above the content and check the exported pixels at full size. Mosaic and blur are visual effects. Choose just one of these alternatives for the measured area.

```bash
krita-relay annotate +shape --doc "$doc" --kind rect --rect '{"x":90,"y":120,"width":275,"height":45}' --stroke-width 0 --fill-color '#181818' --position top
krita-relay retouch +pixelate --doc "$doc" --rect '{"x":90,"y":120,"width":275,"height":45}' --style mosaic --block-size 19
krita-relay retouch +pixelate --doc "$doc" --rect '{"x":90,"y":120,"width":275,"height":45}' --style blur --blur-radius 12
```

Pixelation samples the target layer. To sample the visible composite, use `--sample-merged` without `--layer`. The result is a separate paint layer.
