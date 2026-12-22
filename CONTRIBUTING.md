# Contributing to KritaRelay

Use macOS, Krita 5 with PyQt5, Python 3.11+ and uv. The locked OpenCV wheels for macOS require macOS 15 or later. On older releases, syncing the development environment may require building OpenCV from source.

CI runs Python 3.11 through 3.14 on Intel macOS 26 runners to avoid delays in the ARM64 queue. To run the same checks on Apple silicon, open **Actions → CI → Run workflow** and select **Run on Apple silicon**.

Run the same checks as CI from the repository root.

```bash
uv sync --locked
uv run --locked python scripts/sync_protocol.py --check
uv run --locked ruff check cli bridge scripts tests
QT_QPA_PLATFORM=offscreen uv run --locked pytest -q
uv build
```

The CLI registry in `cli/src/krita_relay/contract/registry/` supplies argument parsing, help and schema output. Update the registry, implementation, relevant tests and [skill](skills/krita-relay/SKILL.md) together. For wire changes, edit `cli/src/krita_relay/contract/wire/protocol.py`, then run `uv run --locked python scripts/sync_protocol.py` to regenerate the Bridge copy. The plugin runs inside Krita and cannot rely on the CLI's Python packages.

For manual checks, install the built wheel in a separate environment. Run `krita-relay bridge install` from that environment, enable the plugin, restart Krita and check `krita-relay doctor`. For local plugin development, `uv run --locked python scripts/dev_install_bridge.py` replaces the installed plugin with links to this checkout. Use a test profile and synthetic images. Verify the exported pixels, the affected layers and native undo in Krita.

Include the CLI and Krita versions, reproduction steps and checks you ran in a change request. Remove identifying paths, filenames and image content from shared logs and examples.

## Publishing a release

Configure a [PyPI Trusted Publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/) for `krita-relay` using `enhengX/krita-relay`, workflow `release.yml` and GitHub environment `pypi`. Keep the version in `pyproject.toml`, the CLI, the Bridge and its desktop entry in sync. Update the changelog before tagging.

After the repository is public, publish a stable GitHub Release with a tag matching `v$(uv version --short)`, for example `v0.1.0`. The workflow checks the tag, builds the wheel and source archive, runs the macOS CI matrix and publishes the checked files to PyPI. Private releases, prereleases and tag pushes alone do not publish packages.
