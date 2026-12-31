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
python -m pytest -q --ignore=tests/cli/test_distribution.py
Remove-Item Env:QT_QPA_PLATFORM
```

Use the native Windows Qt backend for the actual Krita application. For an editable checkout, run `python scripts/dev_install_bridge.py` to copy the plugin to `%APPDATA%\krita\pykrita`. Repeat after Bridge edits and restart Krita. Set `KRITA_RELAY_PYKRITA_DIR` to the test profile's plugin directory to override the default. Use a built wheel to test `setup` and `bridge install`, which read bundled resources.

## macOS

The locked OpenCV wheels for macOS require macOS 15 or later. On older releases, syncing the development environment may require building OpenCV from source.

Run the source checks from the repository root.

```bash
uv sync --locked
uv run --locked python scripts/sync_protocol.py --check
uv run --locked ruff check cli bridge scripts tests
QT_QPA_PLATFORM=offscreen uv run --locked pytest -q --ignore=tests/cli/test_distribution.py
```

## GitHub Actions

| Workflow | When | Checks |
| --- | --- | --- |
| CI | Pull requests, pushes to `main`, default manual runs | Ubuntu checks protocol sync and Ruff on Python 3.13. Windows and Linux run source tests on 3.11 and 3.14. |
| CI with **Test all Python versions** | Manual | Runs source tests on Windows and Linux with Python 3.11 through 3.14. Neither CI mode builds distributions. |
| macOS pre-release checks | Manual only | One Mac runs Python 3.11 through 3.14 in separate environments, in sequence. Package installation tests are optional. |
| Package checks and PyPI release | Manual or stable GitHub Release | Builds a wheel and source archive on Ubuntu, runs the full Windows and Linux suite and checks the same artifacts on both systems with Python 3.13. Manual runs never publish. |

Linux exercises the Unix socket and file permission paths shared with macOS. The supported Krita desktop platforms remain Windows x64 and macOS.

To test packaging locally, run `python -m pytest -q tests/cli/test_distribution.py` in the development environment. With `KRITA_RELAY_DIST_DIR` set to a directory containing one wheel and one source archive, the tests install that wheel and independently build and install a temporary wheel from that archive. Without the variable, the tests build from a copy of the checkout with extra files to check the packaging allowlist.

## Development checks

The CLI registry in `cli/src/krita_relay/contract/registry/` supplies argument parsing, help and schema output. Update the registry, implementation, relevant tests and [skill](skills/krita-relay/SKILL.md) together. For wire changes, edit `cli/src/krita_relay/contract/wire/protocol.py`, then run `python scripts/sync_protocol.py` in the development environment to regenerate the Bridge copy.

For manual checks, install the built wheel in a separate environment. Run `krita-relay bridge install` from that environment, enable the plugin, restart Krita and check `krita-relay doctor`. On macOS, `uv run --locked python scripts/dev_install_bridge.py` replaces the installed plugin with links to this checkout. Use a test profile and synthetic images. Verify the exported pixels, the affected layers and native undo in Krita.

Include the CLI and Krita versions, reproduction steps and checks you ran in a change request. Remove identifying paths, filenames and image content from shared logs and examples.

## Publishing a release

Configure a [PyPI Trusted Publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/) for `krita-relay` using `enhengX/krita-relay`, workflow `release.yml` and GitHub environment `pypi`. Keep the version in `pyproject.toml`, `npm/package.json`, the CLI, the Bridge and its desktop entry in sync. Update the changelog before tagging.

After CI passes and the pull request is merged, verify the release candidate before publishing.

1. In **Actions → macOS pre-release checks → Run workflow**, select the candidate ref. Choose Intel (default) or Apple silicon. Enable the package option to test temporary installs from that checkout on Python 3.13. Review the result for the exact commit you plan to release. This is a manual check. The publishing workflow does not start or wait for a Mac.
2. To check the Ubuntu-built artifacts before publishing, run **Package checks and PyPI release** manually on the same ref.
3. Publish a stable GitHub Release from `main` with a tag matching `v$(uv version --short)`, for example `v0.2.0`. The workflow verifies the tag and runs the package checks on the tagged commit. Only a stable GitHub Release in the public upstream repository can publish those verified files to PyPI. Tag pushes alone do not publish packages.
4. Once the matching version is available on PyPI, run `node --test npm/test.cjs` and `npm pack ./npm` from the tagged checkout. Inspect the file list, test the tarball in a temporary prefix on Windows or macOS, then run `npm publish <tarball> --access public` with the npm maintainer account. Verify a fresh install from the registry.
