# Tests

Use the [development environment](../CONTRIBUTING.md) and run `python -m pytest -q --ignore=tests/cli/test_distribution.py` for the source tests. On macOS and Linux use `QT_QPA_PLATFORM=offscreen uv run --locked pytest -q --ignore=tests/cli/test_distribution.py`. Routine CI exercises named pipes on Windows and Unix sockets on Linux. Run the separate macOS checks manually before a release. Tests that need Windows symlink privileges skip when those privileges are unavailable.

Run `python -m pytest -q tests/cli/test_distribution.py` separately for [package checks](../CONTRIBUTING.md#github-actions). A plain `python -m pytest -q` includes both suites.

- `cli/` covers command parsing, image calculations, responses, socket delivery and installation.
- `contract/` checks the registry and the generated Bridge protocol.
- `plugin/` exercises the Bridge with Qt and test documents.
- `skills/` checks documented commands against the CLI.

Changes to rendering, selection handling or undo also need a check in Krita with a test document. See [Contributing](../CONTRIBUTING.md).
