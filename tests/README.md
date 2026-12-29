# Tests

Use the [development environment](../CONTRIBUTING.md) and run `python -m pytest -q --ignore=tests/cli/test_distribution.py` for the source tests. On macOS and Linux use `QT_QPA_PLATFORM=offscreen uv run --locked pytest -q --ignore=tests/cli/test_distribution.py`. Routine CI exercises named pipes on Windows and Unix sockets on Linux. Run the separate macOS checks manually before a release. Tests that need Windows symlink privileges skip when those privileges are unavailable.

Run `python -m pytest -q tests/cli/test_distribution.py` separately for [package checks](../CONTRIBUTING.md#github-actions). A plain `python -m pytest -q` includes both suites.

- `cli/` covers command parsing, image calculations, responses, socket delivery and installation.
- `contract/` checks the registry and the generated Bridge protocol.
- `plugin/` exercises the Bridge with Qt and test documents.
- `skills/` checks documented commands against the CLI.

Changes to rendering, selection handling or undo also need a check in Krita with a test document. See [Contributing](../CONTRIBUTING.md).

## CLI startup and repeated calls

Run `python -m pytest -q tests/cli/test_startup_imports.py tests/cli/test_startup_dependencies.py tests/cli/test_common_commands.py tests/cli/test_startup_p1.py tests/cli/test_schema_cache.py`. These checks cover dependency loading, parity with full validation, configuration changes, timeouts, mixed batches and independent schema results. When changing common command options, compare against the model schema and add a boundary case. Measure new CLI processes separately from repeated calls to `app.main`.

## Write and recolor regressions

Run these tests with temporary files and simulated documents. The groups cover write outcomes and undo history, source and selection checks, native RGB and hue calculations, and Bridge validation and export safety.

```shell
python -m pytest -q --runxfail tests/plugin/test_write_outcome_regressions.py tests/cli/test_write_cleanup_regressions.py tests/cli/test_timeout_delivery.py
python -m pytest -q --runxfail tests/plugin/test_source_guard_regressions.py tests/plugin/test_cli_bridge_integration.py tests/plugin/test_node_wrappers.py
python -m pytest -q --runxfail tests/cli/test_recolor_patch.py tests/cli/test_recolor_precision.py tests/cli/test_recolor_native.py tests/cli/test_recolor_selected.py
python -m pytest -q --runxfail tests/plugin/test_local_recolor_regressions.py tests/plugin/test_recolor_final_state.py
python -m pytest -q --runxfail tests/plugin/test_recolor_extent.py tests/plugin/test_recolor_active_node.py tests/plugin/test_recolor_integrity.py tests/plugin/test_file_ops.py tests/cli/test_hue_tolerance.py
python -m pytest -q --runxfail tests/plugin/test_transform_mask_guard.py tests/plugin/test_recolor_geometry_batch.py tests/plugin/test_export_reliability.py
```

These newer suites also cover:

- Losing the target document/window during post-recolor layer restoration, strokes delivered during initial `setActiveNode`, foreign edits during attachment event pumps (never claiming foreign `undo_command`), no-cursor detection, and capacity eviction controls.
- Transform and colorize masks (visible source rejection, hidden source state drift, parent-group mask risk flags and drift, unrelated sibling control).
- Bottom and `below`-bottom anchor drift before attachment and before `move_layer_down`, plus canonical `document_id` validation on `doc.info` summaries and `doc.open`.
- `recolor` + `crop` / `resize-canvas` + `export` verification (`recolor_geometry_v1`), pre-flight rejection of `scale` / `orient` between recolor and export, and external crop blocking.
- Export staging for both new and `--overwrite` exports, full PNG/JPEG structural and dimension verification without retrying reported successes, directory-target rejection, `not_applied` pre-write rejections, `applied` + `cleanup` post-publish cleanup errors, and zero-step undo evidence on `doc.open`, `doc.export`, and no-op edits.

Check U8 and U16 output byte for byte against the floating-point reference. Include soft selections, transparent pixels, narrow patches that skip source columns between rows, and images wider than a processing block.

For a batch that exports after recoloring, verify that the CLI stops before the first edit if the Bridge lacks `recolor_export_v1`. With an updated Bridge, test disjoint and overlapping patch rectangles on one source. Disjoint patches can pass verification. Overlapping rectangles must leave the export destination unchanged. Inspect the composite and export separately.

On a red 256 × 256 layer, replace red with green in the left half and then in the right half, naming the same original layer each time. In the same batch, crop to the left half and export. Repeat with a fresh document and the right half. Both PNGs must be green, 128 × 256, with the original alpha. Run once with alpha 255 and once with 128.

For a linked-layer save-copy test, place a blue `link.png` beside a test project and an orange `link.png` one folder above it. Add the blue image as a file layer. Run `file +save-copy` to a new name beside the project. Reopen the published copy in Krita and verify that the linked layer and canvas are blue. Check that the original path, unsaved state and undo history are unchanged.

In a disposable Krita session, add a hidden paint layer with an off-canvas stroke and a transparency mask. Check that saving succeeds with a global selection. During verification, change one hidden paint or mask pixel in the reopened document only. The composite should remain identical and publication must fail. Simulate a failure while restoring batch mode and check that only the original document remains. A persistent refusal to close the copy must stop publication with `close_save_copy`.

With a soft selection active, crop and undo. Disable the native horizontal mirror action and try `geometry +orient --flip horizontal`. Check that the selection is unchanged and redo still reapplies the crop. Undo the crop again, re-enable the action, flip and immediately close the disposable document. Check that Krita stays responsive.

In a fresh document, batch a crop, a scaled image import and an export. Inject an OpenCV resize failure or a memory allocation failure during import. Expect one completed step, one confirmed undo step, no new layer and no export. Undo once to restore the original canvas.

Repeat with `"fast_png": true` in the export step. With a Bridge missing `fast_png_v1`, even a preceding open or ordinary export must remain unexecuted. Compare `file +export` with and without `--fast-png` on a photo, a recolored illustration and a transparent document. Use new paths, alternate the order after warming up, and record elapsed time and bytes. Decode each PNG and compare all pixels, alpha and color profile against the reference. Check that export preserves the document and undo history.

Recolor commands also require `local_recolor_v2`. Check that same-length changes to the patch or mask stop the first write. In a fresh half-transparent red document, chain two replacements from red to green to blue, first using the active layer and then in a separate run naming the first result as the second source. Both batches must export the same blue PNG with the original alpha. Replacing a mask or adding a stroke outside the patch must stop export. Race a second file into a new destination and check that the default export preserves it.

### Local recoloring in Krita 5

Use disposable copies on Windows portable 5.3.5 and macOS Krita 5. Record versions, step numbers, change counts, elapsed time and whether the file can be restored. Exclude user paths and images from shared logs.

1. On a transparent 8 by 8 document, paint a uniform half-alpha red layer. Select one pixel at (1, 2), replace #FF0000 with #00FF00 and enable the selection. Expect one changed pixel, a 1 by 1 patch and exactly one hidden source pixel. Sample the composite before and after. Alpha must stay fixed.
2. Repeat both commands with selection weights 255, 0 and 128. Verify the selection bounds and exact weights before and after each command. Check that the half-weight color blended once and alpha stayed fixed. Repeat with opaque U8, translucent U16, negative offsets and an inverted selection.
3. In a separate paint test copy, verify the selection after recoloring, then manually deselect. Select the original paint layer, paint a contrasting stroke at the zero-weight hole and another outside the former selection. Sample the full composite at both points. Both strokes must show.
4. Use fresh copies for visibility and history checks. Hiding only the translucent patch leaves a hole. In the history copy, avoid painting, deselecting or toggling visibility. Inspect status before each action. With confirmed untouched history, undo twice to restore the original and redo twice to restore the edit. Opaque patches require one step each way.
5. Enable Inherit Alpha on a red source above a base with a transparent hole. Both commands must refuse the source without adding a layer or changing history. The hole must stay transparent. Toggle inheritance between the two attachments in the automated regression and verify a partial result without a mask.
6. Run the market.png rectangle example in references/color.md. Compare the full composite against the original, including alpha and all pixels outside the rectangle. Repeat with a layer style, clone and spreading filter. Check risk flags. A batch containing a risky edit, analysis and export must stop at export and leave the destination unchanged. Inspect the composite. If correct, export separately to a new PNG, reopen it and resample.
7. Time a 4096 by 4096 U16 layer with and without a 256 by 256 selection. Record the initial native payload, selection bytes, source guard rereads, patch bytes, validation time and total elapsed time separately.

## CLI startup, layer lookup and batching

```shell
python -m pytest -q --runxfail tests/cli/test_startup_p1.py tests/cli/test_mount_help_schema.py
python -m pytest -q --runxfail tests/plugin/test_node_wrappers.py tests/plugin/test_native_node_lookup.py tests/plugin/test_batch_metadata.py tests/plugin/test_inline_sample.py tests/plugin/test_cli_bridge_integration.py
```

For cold startup measurements, use a fresh interpreter per sample with the same Python installation and an empty temporary configuration directory. Alternate revisions and compare exit codes and JSON fields after excluding the request ID. Check an invalid configuration separately. A configuration file must still be checked even for help and version queries. Keep repeated calls to `app.main` in a separate series.

For batch tests, keep the target document fixed. Verify that closing the document cannot redirect later steps to a new file of the same name. Use a previous Bridge to exercise the full metadata response and file-based color sampling. With matching versions, ensure a point sample needs no exchange directory and a malformed reply cannot trigger a retry. Test a failed export followed by a retry with a new filter mask or clone layer.

## Windows portable Krita checks

Run from an editable checkout with the development dependencies installed. Close other Krita sessions first. Use a trusted Windows x64 Krita 5 portable directory or ZIP. Each command needs a new, empty output directory outside the portable tree. The runner stages a private copy with this checkout's Bridge, a test plugin, a fresh profile and a separate named pipe. It verifies the host PID, the pipe and the test document. It never installs plugins into your regular profile. Keep the generated profile, logs and artwork local.

```powershell
$krita = ".local/krita-x64-5.3.5"
python -m scripts.krita_live --portable $krita --output .local/live-qa/smoke
python -m scripts.krita_live --portable $krita --output .local/live-qa/flip-close --only flip-close
python -m scripts.krita_live --portable $krita --output .local/live-qa/edit-close --only edit-close
python -m scripts.krita_live --portable $krita --output .local/live-qa/scenes --suite scenes --download
python -m scripts.krita_live --portable $krita --output .local/live-qa/stress --suite stress --size 4096 --cycles 100
```

The smoke, flip-close and edit-close checks use generated 256 × 256 images and need no network. The first `--download` run caches the reference files in `.local/live-qa/fixtures`. Omit the flag to require existing files, or point `--fixtures` at an offline cache. Filenames and required SHA-256 hashes are in [fixtures.py](../scripts/krita_live/fixtures.py). Reference images and exports stay outside the package.

- The illustration is Tyson Tan’s [Kiki Paints Over the Waves](https://tysontan.com/gallery/gallery-mascots/kiki-splash-2026/). The transparent character is Kasuga’s [Adult Wikipe-tan](https://commons.wikimedia.org/wiki/File:Adult_Wikipe-tan.png) (CC BY-SA 3.0).
- The oil painting is Vincent van Gogh’s [The Starry Night](https://commons.wikimedia.org/wiki/File:Vincent_van_Gogh_-_Starry_Night_-_Google_Art_Project.jpg) (public domain). The landscape is Raita Futo’s [Autumn colored Japanese Alps](https://commons.wikimedia.org/wiki/File:Autumn_colored_Japanese_Alps_%2851830705742%29.jpg) (CC BY 2.0).

`--only flip-close` tests both flip axes with and without a soft selection. `--only edit-close` tests closing immediately after cropping, rotating a non-square canvas, scaling, undoing a crop or flip, and redoing either edit. It checks 14 fresh documents, half with soft selections. The selected flip requires three native steps each way to include the selection changes.

Both close checks reuse the CLI interpreter so process shutdown cannot hide a pending layer update. The next request closes the document immediately. The probe acknowledges the close after 300 ms, giving Krita's layer timer time to fire. An exit before acknowledgement fails the test.

`--suite scenes` includes both close checks, smoke, a 0.00001° exact color match, four artworks, soft selection weights, a saved and reopened 64-layer KRA, a filter group with a transparency mask, and an 8192 × 8192 illustration. The reopened KRA also runs 16 point samples in one batch against the source layer's UUID. The probe checks each result against the host's native pixel values. The scene records the batch time in `batch_16_samples_ms`. Each CLI command outside the two close checks starts a new process in this suite. Check the layer and mask counts, source and selection hashes, undo and redo composites, and decoded export pixels. The filter case must stop the batch before export. Use `--only soft`, `--only layers`, `--only complex` or `--only large` to isolate a case.

`--suite stress` reuses the CLI interpreter and one real document. It alternates RGB replacement and hue recoloring on a half-transparent layer over the illustration. Each cycle undoes both steps, redoes them, exports and decodes a PNG, and undoes again. Only a verified temporary PNG is removed. The default canvas edge is 1024. Pass `--size 4096` for the full workload. `--suite all` runs scenes and stress in sequence.

Inspect `measurements.jsonl` and `summary.json` under the output directory. Cycle duration includes inspection and file checks. Each command duration excludes those checks. Compare like runs separately for fresh and reused CLI processes. The stress memory series samples Windows private bytes for the Krita process after each reset. Its maximum can miss allocations during an edit. The final sample after closing the document is separate. A failed check returns a nonzero exit code and preserves the available evidence.

For a repeatable memory check, add `--max-growth-mib-per-cycle 5` to a 100-cycle 4096 run. This example compares the least-squares slope of all end-of-cycle samples against 5 MiB per cycle. Choose a limit from a known-good run on your machine. The option is disabled by default and requires at least two stress cycles. A flat trend over a finite run cannot rule out all leaks.

Run the offline driver tests on any supported platform with `python -m pytest -q tests/cli/test_live_driver.py tests/cli/test_live_portable.py tests/cli/test_live_fixtures.py tests/cli/test_live_stress.py`.
