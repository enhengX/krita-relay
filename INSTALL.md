# Install KritaRelay

Install KritaRelay on the user's computer, enable the plugin in Krita and verify the connection. Work from the user's image folder under the same OS account as Krita. No checkout is needed. Reply in the user's language.

## 1. Check Krita and the CLI

- Use macOS or native Windows x64. On Windows, run commands in PowerShell outside WSL.
- Look for **Krita 5** (Qt5 / PyQt5), including portable copies. If missing, install [Krita 5.3.5 from KDE](https://download.kde.org/stable/krita/5.3.5/) using the signed macOS disk image or Windows x64 installer. The Windows portable ZIP also works. Preserve existing installations and settings.
- Check `krita-relay --version`. Reuse version 0.2.0 or later. Upgrade older versions with their original package manager. For a new install, use [uv](https://docs.astral.sh/uv/getting-started/installation/), installing it first if needed.

```sh
uv tool install "krita-relay>=0.2.0"
krita-relay --version
```

If the CLI isn't on PATH yet, run `uv tool dir --bin` to locate the executable and use its full path. If uv is unavailable, run `python -m pip install "krita-relay>=0.2.0"` in a dedicated Python 3.11+ virtual environment and keep using that environment.

## 2. Install the Bridge and project skill

If Krita is already running, check `krita-relay doctor` first. If the Bridge is connected and its version matches the CLI, leave Krita running. Install a missing project skill with `krita-relay skill install` (add `--target claude` for Claude Code), then skip to step 4.

Otherwise, run `krita-relay setup` in the image folder. For Claude Code, run `krita-relay setup --target claude` instead. Check that `ok` is `true` and locate `SKILL.md` under `result.skill.path`. Preserve local changes and report any backups. If the Bridge installed but the skill failed, resolve the conflict and retry just the skill installation.

## 3. Enable KritaRelay Bridge in Krita

Before any restart, let the user save unsaved work. Never force-quit Krita or dismiss a save or recovery dialog.

**With desktop access**, enable the plugin yourself.

1. Launch Krita 5. If it was running during plugin installation, restart it normally so it discovers the plugin.
2. Open **Settings → Configure Krita** on Windows or **Preferences** on macOS. In the [Python Plugin Manager](https://docs.krita.org/en/user_manual/python_scripting/install_custom_python_plugin.html), check **KritaRelay Bridge** and confirm.
3. Restart Krita after enabling the plugin and leave it open.

**With terminal access only**, identify the correct [Krita 5 configuration file](https://docs.krita.org/en/KritaFAQ.html#where-are-the-configuration-files-stored). With Krita closed, back up `kritarc` and set only `enable_krita_relay_bridge=true` in its `[python]` section. Preserve all other settings, then launch Krita 5.

If you can't identify the profile or a step needs user interaction, ask the user to complete just that step and resume verification.

## 4. Verify the connection

Wait for Krita to finish starting, then run `krita-relay doctor`. Report success only when `ok` and `result.bridge_connected` are both `true`. If `modal_open` is true, ask the user to resolve the dialog and check again.

On failure, inspect `error.message` and `error.details.next_step`, fix the cause and retry. If blocked, report the failed step and what the user needs to do. Once connected, read the installed `SKILL.md` and tell the user KritaRelay is ready. Leave their images untouched.
