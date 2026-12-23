# Tests

On Windows, use the [Conda development environment](../CONTRIBUTING.md#windows-with-conda) and run `python -m pytest -q`. On macOS run `QT_QPA_PLATFORM=offscreen uv run --locked pytest -q`. Qt runs offscreen in tests. The suite uses local named pipes on Windows and Unix sockets on macOS. Tests that need Windows symlink privileges skip when those privileges are unavailable. Distribution tests build and install packages with uv in temporary directories.

- `cli/` covers command parsing, image calculations, responses, socket delivery and installation.
- `contract/` checks the registry and the generated Bridge protocol.
- `plugin/` exercises the Bridge with Qt and test documents.
- `skills/` checks documented commands against the CLI.

Changes to rendering, selection handling or undo also need a check in Krita with a test document. See [Contributing](../CONTRIBUTING.md).
