# Install KritaRelay

Install KritaRelay on the user's computer, enable the plugin in Krita and verify the connection. Work from the user's image folder under the same OS account as Krita. No checkout is needed. Reply in the user's language.

## 1. Check Krita and the CLI

- Use macOS or native Windows x64. On Windows, run commands in PowerShell outside WSL.
- Look for **Krita 5** (Qt5 / PyQt5), including portable copies. If missing, install [Krita 5.3.5 from KDE](https://download.kde.org/stable/krita/5.3.5/) using the signed macOS disk image or Windows x64 installer. The Windows portable ZIP also works. Preserve existing installations and settings.
- Check `krita-relay --version`. Reuse version 0.4.1 or later. Earlier releases shipped a skill that delegated plugin activation to the user. Upgrade with the original package manager and refresh the plugin and skill in step 2.

For a new installation, check `npm --version` and `node --version` first. **Use npm** if it's available with Node.js 20+, even when uv is also installed. Otherwise, use uv and [install it first](https://docs.astral.sh/uv/getting-started/installation/) if needed.

| Available tools | New installation | Upgrade |
| --- | --- | --- |
| [Node.js](https://nodejs.org/) 20+ and npm | `npm install -g krita-relay` | `npm install -g krita-relay@latest` |
| uv | `uv tool install "krita-relay>=0.4.1"` | `uv tool upgrade krita-relay` |

To upgrade a pip installation, run `python -m pip install --upgrade krita-relay` in the original virtual environment.

Verify `krita-relay --version` from the image folder. The npm launcher downloads a checksum-verified copy of uv on first use and lets it prepare Python and the matching PyPI package. Allow time for this first run.

If the CLI isn't on PATH, use its full path. Check `uv tool dir --bin` for uv. For npm, use `npm prefix -g` on Windows or its `bin/` subdirectory on macOS. If PowerShell blocks a script, use `npm.cmd` and `krita-relay.cmd`. Keep using the same environment.

## 2. Install the Bridge and project skill

If Krita is already running, check `krita-relay doctor` first. If the Bridge is connected and its version matches the CLI, leave Krita running. Install or refresh the project skill with `krita-relay skill install` (add `--target claude` for Claude Code), locate `SKILL.md` under `result.path` and skip to step 4.

Otherwise, run `krita-relay setup` in the image folder. For Claude Code, run `krita-relay setup --target claude` instead. Check that `ok` is `true` and locate `SKILL.md` under `result.skill.path`. Preserve local changes and report any backups. If the Bridge installed but the skill failed, resolve the conflict and retry just the skill installation.

## 3. Enable KritaRelay Bridge in Krita

Before any restart, let the user save unsaved work. Never force-quit Krita or dismiss a save or recovery dialog.

**With desktop access**, enable the plugin yourself.

1. Launch Krita 5. If it was running during plugin installation, restart it normally so it discovers the plugin.
2. Open **Settings → Configure Krita** on Windows or **Preferences** on macOS. In the [Python Plugin Manager](https://docs.krita.org/en/user_manual/python_scripting/install_custom_python_plugin.html), check **KritaRelay Bridge** and confirm.
3. Restart Krita after enabling the plugin and leave it open.

**With terminal access only**, close Krita normally and identify the [active Krita 5 configuration file](https://docs.krita.org/en/KritaFAQ.html#where-are-the-configuration-files-stored). Standard locations are `%LOCALAPPDATA%\kritarc` on Windows and `~/Library/Preferences/kritarc` on macOS. Store installations and custom profiles can differ.

- **First launch** — If the correct profile has no `kritarc` yet, create it as a new UTF-8 text file containing just the two lines below. No preliminary launch or backup is needed.
- **Existing file** — Back it up first. Update only this key in the existing `[python]` section. Add the section or key if missing. Preserve all other settings and avoid duplicate sections.

```ini
[python]
enable_krita_relay_bridge=true
```

Launch Krita 5 and leave it open.

If you can't identify the profile or a step needs user interaction, ask the user to complete just that step and resume verification.

## 4. Verify the connection

Run `krita-relay doctor`. On a cold start, retry `KRITA_NOT_CONNECTED` every few seconds for up to 90 seconds while Krita starts. Report success only when `ok` and `result.bridge_connected` are both `true`. If `modal_open` is true, ask the user to resolve the dialog and check again.

On failure, inspect `error.message` and `error.details.next_step`, fix the cause and retry. If blocked, report the failed step and what the user needs to do. Once connected, read the installed `SKILL.md` and tell the user KritaRelay is ready. Leave their images untouched.
