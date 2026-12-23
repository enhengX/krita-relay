# Contributing to KritaRelay

Use Krita 5 with PyQt5 and Python 3.11 or newer. The CLI and the Python interpreter embedded in Krita are separate. The Bridge relies on the standard library and Krita's own Qt bindings.

## Windows with Conda

Use Windows x64 and a PowerShell session with Conda available. Run these commands from the checkout. The project uses uv to read its lockfile and build isolated distributions. Development and test commands use Python from the active Conda environment.

```powershell
conda create -n krita-relay -c conda-forge --override-channels python=3.13 pip uv -y
conda activate krita-relay
uv export --locked --python "$env:CONDA_PREFIX\python.exe" --no-emit-project --quiet --output-file "$env:TEMP\krita-relay-requirements.txt"
python -m pip install -r "$env:TEMP\krita-relay-requirements.txt"
python -m pip install --no-deps -e .
python scripts/sync_protocol.py --check
python -m ruff check cli bridge scripts tests
$env:QT_QPA_PLATFORM = "offscreen"
python -m pytest -q
Remove-Item Env:QT_QPA_PLATFORM
uv build --python "$env:CONDA_PREFIX\python.exe"
```

Use the native Windows Qt backend for the actual Krita application. For an editable checkout, run `python scripts/dev_install_bridge.py` to copy the plugin to `%APPDATA%\krita\pykrita`. Repeat after Bridge edits and restart Krita. Set `KRITA_RELAY_PYKRITA_DIR` to the test profile's plugin directory to override the default. Use a built wheel to test `setup` and `bridge install`, which read bundled resources.

## macOS

The locked OpenCV wheels for macOS require macOS 15 or later. On older releases, syncing the development environment may require building OpenCV from source.

CI runs Python 3.11 through 3.14 on Windows and macOS 26. Automated runs use Intel Macs first. Re-running macOS jobs uses Apple silicon so a retry can get a runner from a different pool. For manual runs, **Actions → CI → Run workflow → Run on Apple silicon** controls the architecture for all attempts.

Run the same checks as CI from the repository root.

```bash
uv sync --locked
uv run --locked python scripts/sync_protocol.py --check
uv run --locked ruff check cli bridge scripts tests
QT_QPA_PLATFORM=offscreen uv run --locked pytest -q
uv build
```

## Development checks

The CLI registry in `cli/src/krita_relay/contract/registry/` supplies argument parsing, help and schema output. Update the registry, implementation, relevant tests and [skill](skills/krita-relay/SKILL.md) together. For wire changes, edit `cli/src/krita_relay/contract/wire/protocol.py`, then run `python scripts/sync_protocol.py` in the development environment to regenerate the Bridge copy.

For manual checks, install the built wheel in a separate environment. Run `krita-relay bridge install` from that environment, enable the plugin, restart Krita and check `krita-relay doctor`. On macOS, `uv run --locked python scripts/dev_install_bridge.py` replaces the installed plugin with links to this checkout. Use a test profile and synthetic images. Verify the exported pixels, the affected layers and native undo in Krita.

Include the CLI and Krita versions, reproduction steps and checks you ran in a change request. Remove identifying paths, filenames and image content from shared logs and examples.

## Publishing a release

Configure a [PyPI Trusted Publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/) for `krita-relay` using `enhengX/krita-relay`, workflow `release.yml` and GitHub environment `pypi`. Keep the version in `pyproject.toml`, the CLI, the Bridge and its desktop entry in sync. Update the changelog before tagging.

After both CI matrices pass and the pull request is merged, publish a stable GitHub Release from `main` with a tag matching `v$(uv version --short)`, for example `v0.2.0`. The workflow checks the tag, builds the wheel and source archive, runs both CI matrices and publishes the checked files to PyPI. Private releases, prereleases and tag pushes alone do not publish packages.
