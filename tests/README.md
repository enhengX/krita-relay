# Tests

Run `QT_QPA_PLATFORM=offscreen uv run --locked pytest -q` on macOS. The suite uses local Unix sockets, Qt in offscreen mode and temporary directories. Distribution tests build and install packages with uv.

- `cli/` covers command parsing, image calculations, responses, socket delivery and installation.
- `contract/` checks the registry and the generated Bridge protocol.
- `plugin/` exercises the Bridge with Qt and test documents.
- `skills/` checks documented commands against the CLI.

Changes to rendering, selection handling or undo also need a check in Krita with a test document. See [Contributing](../CONTRIBUTING.md).
