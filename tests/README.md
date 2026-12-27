# Tests

Use the [development environment](../CONTRIBUTING.md) and run `python -m pytest -q --ignore=tests/cli/test_distribution.py` for the source tests. On macOS and Linux use `QT_QPA_PLATFORM=offscreen uv run --locked pytest -q --ignore=tests/cli/test_distribution.py`. Routine CI exercises named pipes on Windows and Unix sockets on Linux. Run the separate macOS checks manually before a release. Tests that need Windows symlink privileges skip when those privileges are unavailable.

Run `python -m pytest -q tests/cli/test_distribution.py` separately for [package checks](../CONTRIBUTING.md#github-actions). A plain `python -m pytest -q` includes both suites.

- `cli/` covers command parsing, image calculations, responses, socket delivery and installation.
- `contract/` checks the registry and the generated Bridge protocol.
- `plugin/` exercises the Bridge with Qt and test documents.
- `skills/` checks documented commands against the CLI.

Changes to rendering, selection handling or undo also need a check in Krita with a test document. See [Contributing](../CONTRIBUTING.md).

## Write and recolor regressions

Run these tests with temporary files and simulated documents. They cover write failures and history ownership, changes between reading and writing, native pixel precision, and export safety.

```shell
python -m pytest -q --runxfail tests/plugin/test_write_outcome_regressions.py tests/cli/test_write_cleanup_regressions.py
python -m pytest -q --runxfail tests/plugin/test_source_guard_regressions.py
python -m pytest -q --runxfail tests/cli/test_recolor_precision.py tests/plugin/test_local_recolor_regressions.py tests/plugin/test_cli_bridge_integration.py::test_local_recolor_selection
```

### Local recoloring in Krita 5

Use disposable copies on Windows portable 5.3.5 and macOS Krita 5. Record versions, step numbers, change counts, elapsed time and whether the file can be restored. Exclude user paths and images from shared logs.

1. On a transparent 8 by 8 document, paint a uniform half-alpha red layer. Select one pixel at (1, 2), replace #FF0000 with #00FF00 and enable the selection. Expect one changed pixel, a 1 by 1 patch and exactly one hidden source pixel. Sample the composite before and after. Alpha must stay fixed.
2. Repeat both commands with selection weights 255, 0 and 128. Verify the selection bounds and exact weights before and after each command. Check that the half-weight color blended once and alpha stayed fixed. Repeat with opaque U8, translucent U16, negative offsets and an inverted selection.
3. In a separate paint test copy, verify the selection after recoloring, then manually deselect. Select the original paint layer, paint a contrasting stroke at the zero-weight hole and another outside the former selection. Sample the full composite at both points. Both strokes must show.
4. Use fresh copies for visibility and history checks. Hiding only the translucent patch leaves a hole. In the history copy, avoid painting, deselecting or toggling visibility. Inspect status before each action. With confirmed untouched history, undo twice to restore the original and redo twice to restore the edit. Opaque patches require one step each way.
5. Enable Inherit Alpha on a red source above a base with a transparent hole. Both commands must refuse the source without adding a layer or changing history. The hole must stay transparent. Toggle inheritance between the two attachments in the automated regression and verify a partial result without a mask.
6. Run the market.png rectangle example in references/color.md. Compare the full composite against the original, including alpha and all pixels outside the rectangle. Repeat with a layer style, clone and spreading filter. Check risk flags. A batch containing a risky edit, analysis and export must stop at export and leave the destination unchanged. Inspect the composite. If correct, export separately to a new PNG, reopen it and resample.
7. Time a 4096 by 4096 U16 layer with and without a 256 by 256 selection. Record the initial native payload, selection bytes, source guard rereads, patch bytes, validation time and total elapsed time separately.
