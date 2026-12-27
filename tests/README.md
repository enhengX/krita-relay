# Tests

Use the [development environment](../CONTRIBUTING.md) and run `python -m pytest -q --ignore=tests/cli/test_distribution.py` for the source tests. On macOS and Linux use `QT_QPA_PLATFORM=offscreen uv run --locked pytest -q --ignore=tests/cli/test_distribution.py`. Routine CI exercises named pipes on Windows and Unix sockets on Linux. Run the separate macOS checks manually before a release. Tests that need Windows symlink privileges skip when those privileges are unavailable.

Run `python -m pytest -q tests/cli/test_distribution.py` separately for [package checks](../CONTRIBUTING.md#github-actions). A plain `python -m pytest -q` includes both suites.

- `cli/` covers command parsing, image calculations, responses, socket delivery and installation.
- `contract/` checks the registry and the generated Bridge protocol.
- `plugin/` exercises the Bridge with Qt and test documents.
- `skills/` checks documented commands against the CLI.

Changes to rendering, selection handling or undo also need a check in Krita with a test document. See [Contributing](../CONTRIBUTING.md).

## Pending write and recolor regressions

These cases use temporary files and test documents. Run them with `-rxX` to see the expected failures on the current implementation.

```shell
python -m pytest -q -rxX tests/plugin/test_write_outcome_regressions.py tests/cli/test_write_cleanup_regressions.py
python -m pytest -q -rxX tests/plugin/test_source_guard_regressions.py
python -m pytest -q -rxX tests/cli/test_recolor_precision.py tests/plugin/test_local_recolor_regressions.py tests/plugin/test_cli_bridge_integration.py::test_local_recolor_selection
```

Use `--runxfail --tb=short` in place of `-rxX` to reproduce the failures. Each strict `xfail` is limited to a known failure type. The direct patch tests stop at the missing feature on an older Bridge. When implementing that handler, remove the feature check in the test helper so that the payload assertions run before the Bridge starts advertising support. Remove each resolved marker, keep an assertion for each required behavior and rerun the group with `--runxfail`.
