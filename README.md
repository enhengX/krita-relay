# KritaRelay

[简体中文](README.zh-CN.md) · [Agent setup](#agent-setup) · [Try an edit](#try-an-edit) · [Gallery](#gallery) · [Skills](#import-and-use-the-skill) · [Commands](#commands) · [Troubleshooting](#troubleshooting)

KritaRelay lets agents such as Codex, Claude Code and WorkBuddy edit images directly in Krita. Describe what you want to change. Your agent inspects the canvas, locates the subject and edits the layers. You can undo the edit, fine-tune it or keep painting in Krita.

![Headphone ad, tiger print, souvenir train ticket and market poster made with KritaRelay](assets/banner-en.png)

## Agent setup

Open **your image folder** in a local agent and send this message.

```text
Follow INSTALL.md in https://github.com/enhengX/krita-relay to install KritaRelay, enable the plugin and verify the connection.
```

If your agent can't open the link, send it [INSTALL.md](INSTALL.md) directly. You don't need to clone this repository.

KritaRelay requires **[Krita 5](https://krita.org/en/download/) (Qt5 / PyQt5)** on macOS or Windows x64, including portable Windows builds. If needed, the agent installs [Krita 5.3.5](https://download.kde.org/stable/krita/5.3.5/) first.

Already have Node.js 20+ and npm? Use `npm install -g krita-relay`. The [npm launcher](https://www.npmjs.com/package/krita-relay) sets up uv and Python on first use. If you already have uv, install from [PyPI](https://pypi.org/project/krita-relay/) with `uv tool install krita-relay`. Either way, [continue with plugin setup](INSTALL.md#2-install-the-bridge-and-project-skill).

<details>
<summary>Where do I paste the prompt?</summary>

Choose a local agent that can view images, read and write files and run commands. Use the same system account as Krita. On Windows, use a native shell such as PowerShell.

Start a local session in Codex, Claude Code, WorkBuddy or another agent in your image folder and paste the prompt into chat.

</details>

<details>
<summary>How do I enable the plugin if my agent can't?</summary>

1. Open Krita once the agent finishes installing the plugin. If Krita was already running, save your work and restart Krita so it can discover the plugin.
2. Open **Settings → Configure Krita** on Windows or **Preferences** on macOS. In **Python Plugin Manager**, check **KritaRelay Bridge** and confirm.
3. Restart Krita, leave it open and ask the agent to run `krita-relay doctor`.

If both `ok` and `result.bridge_connected` are `true`, the agent is connected. If `result.modal_open` is `true`, close the dialog in Krita before editing. [Connection failed?](#troubleshooting)

</details>

Already have the plugin and want to switch projects or agents? [Reuse or install just the skill](#import-and-use-the-skill).

## Try an edit

Save the [sample poster](assets/market.png) as `market.png` in your project root. Leave Krita open and send this message.

```text
Use KritaRelay to open market.png and change only “市集” to blue.
Leave the hat and the little red dot alone. Export market-blue.png and keep the original.
```

| Original | Only the second line turns blue |
| --- | --- |
| ![Red lettering, hat and dot](assets/market.png) | ![Blue lettering with the hat and dot still red](assets/market-title.png) |

Hide the new color layer in Krita to see the original red lettering. Save as `.kra` to keep the layers editable.

## Gallery

> Remove the white background from the headphones and draw a waveform behind them. Keep the headphones, waveform and headline on separate layers so I can move them around.

![Original headphones, transparent cutout, waveform background and finished ad](assets/process-en.png)

| Remove the white paper and keep fine ink strokes | Extend the canvas and draw a ticket stub |
| --- | --- |
| ![Tiger print](assets/tiger.png) | ![Coastal railway ticket](assets/train.png) |
| **Try three glazes on one teapot** | **Cover an email address and magnify the Save button** |
| ![Blue, green and red glazes](assets/tea.png) | ![Opaque cover, spotlight, close-up and arrow](assets/profile.png) |

An agent created these examples from synthetic images using `krita-relay` in Krita 5.3.2.1. Sample images are available only in the repository.

## Import and use the skill

`setup` installs the skill in `.agents/skills/krita-relay/` by default. Codex, Cursor, Gemini CLI, OpenCode and GitHub Copilot CLI can share this copy in the same project. Claude Code uses `.claude/skills/krita-relay/`.

For a new project or a different skill directory, run the matching command from the target project root. You can keep the existing Krita plugin.

| Agent | Install just the skill | Invoke in chat |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/skills/) | `krita-relay skill install` | Type `$krita-relay` in the CLI or IDE |
| [Cursor](https://cursor.com/docs/skills) | `krita-relay skill install` | Type `/` and select `krita-relay` |
| Gemini CLI, OpenCode, GitHub Copilot CLI | `krita-relay skill install` | Ask to edit with KritaRelay |
| [Claude Code](https://code.claude.com/docs/en/skills) | `krita-relay skill install --target claude` | Type `/krita-relay` |

- **For all projects**, add `--scope global` to `setup` or `skill install`. The default directory is `~/.agents/skills/krita-relay/`. With `--target claude`, it is `~/.claude/skills/krita-relay/`.
- **For a custom directory**, run `krita-relay setup --dest "/path/to/skills"` or just `krita-relay skill install --dest "/path/to/skills"`. Pass the parent directory. The installer creates `krita-relay/` inside it. Omit `--target` and `--scope` with `--dest`.
- **To import manually**, copy the entire [`skills/krita-relay/`](skills/krita-relay/) folder into the agent's skills directory, including `SKILL.md` and `references/`. The CLI and plugin are still required. If the current session hasn't picked up the skill, ask the agent to read `SKILL.md` directly.

## Commands

Run `krita-relay schema` to see what your installed version supports or `krita-relay schema adjust +recolor` to inspect one command. See the [changelog](CHANGELOG.md) for version details.

| Task | Command | Subcommands or flags |
| --- | --- | --- |
| Inspect documents, layers and selections | `krita-relay status` | `--doc` |
| Preview, sample a pixel, locate colors, analyze and verify changes | `krita-relay canvas` | `+view` `+sample-color` `+find-color` `+analyze` `+snapshot` `+diff` |
| Crop, resize, rotate, flip, extend the canvas | `krita-relay geometry` | `+crop` `+scale` `+orient` `+resize-canvas` |
| Add backgrounds, import images, remove solid backgrounds, extract ink | `krita-relay layer` | `+fill` `+import` `+remove-background` `+line-art` |
| Enhance, recolor, replace RGB, isolate a color, desaturate | `krita-relay adjust` | `+enhance` `+recolor` `+replace-color` `+keep-color` `+monochrome` |
| Add text, watermarks, shapes, spotlights and insets | `krita-relay annotate` | `+text` `+shape` `+spotlight` `+magnify` |
| Pixelate or blur | `krita-relay retouch` | `+pixelate` |
| Open images, export PNG/JPEG, and save `.kra` copies | `krita-relay file` | `+open` `+export` `+save-copy` |
| Undo and redo | `krita-relay undo` | `+undo` `+redo` |
| Run steps on one document | `krita-relay batch` | `--steps` |

See [colors and photos](skills/krita-relay/references/color.md), [geometry and layers](skills/krita-relay/references/geometry.md), [annotations and covers](skills/krita-relay/references/annotate.md) and [batches and undo](skills/krita-relay/SKILL.md#batch-and-recover) for examples.

### Export images and save layered copies

Use absolute paths for files, for example `krita-relay file +open --path "C:\Image Project\sample.png"` on Windows. In the examples below, `$doc` is the document ID returned when you open the image.

**For PNG and JPEG exports**, the plugin checks the file structure, decodes the temporary image and verifies its dimensions before atomically publishing the file. The same checks apply with `--overwrite`.

- **For faster PNG export**, run `krita-relay file +export --path /absolute/result.png --fast-png`. In a batch, set `"fast_png": true` in that export step's `params`. Compression level 1 is lossless and may produce larger files. Speed varies by image. Omit the flag for Krita's defaults. If the Bridge lacks `fast_png_v1`, run `krita-relay bridge install` and restart Krita.
- **To recolor and export in one batch**, you can run `geometry +crop` or `geometry +resize-canvas` between those steps. The plugin rechecks the affected layers using `recolor_geometry_v1`. Place `+scale` and `+orient` before recoloring, or export separately after inspecting the composite.

**To keep editable layers**, run `krita-relay file +save-copy --doc "$doc" --path /absolute/copy.kra`. This requires `save_copy_v1`. It creates a new file, refuses to overwrite the source or any existing file, and leaves the open document and its undo history unchanged.

The Bridge checks the temporary `.kra` archive and reopens it in the background. It compares the layer tree, the composite and the current frame's raw pixels for paint layers, transparency masks, filter masks and selection masks. It checks hidden layers too. This check doesn't cover every animation frame or vector object. `layers_verified` counts tree entries, including masks. If Krita cannot close the verification document, the command reports `close_save_copy` and leaves the destination untouched.

### Recover from a failed edit or batch

**Check the document and its history before acting. Never replay a write or undo automatically.** The plugin may have missed the request or already applied some changes. Inspect `error.details` for a single command or `error.details.failed_effect` for a batch.

- Match the operation and document using `op_id` and `document_id`. If `outcome` is `partial`, `applied` or `unknown`, review the actual changes and `last_action_unknown`. If `outcome` is `applied` and `phase` is `cleanup`, the edit succeeded and cache cleanup failed.
- `created_uuids` lists objects confirmed during the edit. If you see `recheck_attachments`, verify their current placement in the layer tree.
- Batch `completed`, `results` and `undo_steps` cover completed steps only. `confirmed_undo_steps` is a lower bound that includes confirmed changes in the failed step. If `undo_steps_unknown` is true, the total is uncertain.

`+enhance`, `+keep-color`, `+remove-background` and `+line-art` require `source_guard_v1`. If the source changes during processing, inspect the layer and any partial edits before trying again.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| `krita-relay` is missing | Follow the [installation guide](INSTALL.md#1-check-krita-and-the-cli) to find the executable for npm or uv. After changing PATH, reopen the terminal and agent. |
| Krita can't find the plugin | Restart Krita after installation and check the [Python Plugin Manager](https://docs.krita.org/en/user_manual/python_scripting/install_custom_python_plugin.html). If only the plugin is missing, run `krita-relay bridge install`. |
| Installation fails on Windows | Install KritaRelay 0.2.0 or later on native Windows x64. Running Linux uv inside WSL puts the plugin in a different directory. |
| You changed Krita's resource folder | Set `KRITA_RELAY_PYKRITA_DIR` to the actual `pykrita` directory before running `setup`. Windows defaults to `%APPDATA%\krita\pykrita`. |
| The plugin is enabled but the agent can't connect | Keep Krita open, run `krita-relay doctor` and check `error.details.next_step`. If `modal_open` is `true`, close the dialog in Krita and check again. Versions with `host_capabilities` also report available, missing and unchecked capabilities. |
| The plugin installed but the skill failed | Check the directory in the error and preserve local changes. Resolve any conflict and retry just the [skill installation](#import-and-use-the-skill). |
| The version you need isn't on PyPI | Run `uv tool install .` from the repository root, then switch back to your image project for `setup`. For Windows development and testing, see [Contributing](CONTRIBUTING.md#windows-with-conda). |

## Upgrade and uninstall

**To upgrade**, use the original installer. Run `npm install -g krita-relay@latest` or `uv tool upgrade krita-relay`. If you installed from a source checkout, switch to PyPI with `uv tool install --reinstall krita-relay`.

Back up any custom edits to the plugin or skill before upgrading. After either change, rerun `setup` with the original options from your project root. Restart Krita and run `krita-relay doctor`. Update other projects with `skill install`. If the installer made backups, look for the paths in `result.bridge.warnings` or `result.skill.warnings`. Standalone installs report them in `result.warnings`.

**To uninstall**, follow these steps.

1. Disable KritaRelay Bridge and quit Krita.
2. Run `npm uninstall -g krita-relay`, `uv tool uninstall krita-relay` or `python -m pip uninstall krita-relay` in the original environment. After uninstalling with npm, you can remove the launcher's cache at `%LOCALAPPDATA%\krita-relay-npm` or `~/Library/Caches/krita-relay-npm`.
3. Remove only `krita_relay_bridge/` and `krita_relay_bridge.desktop` from Krita's plugin directory. The default is `~/Library/Application Support/krita/pykrita/` on macOS or `%APPDATA%\krita\pykrita` on Windows.
4. Save any custom edits before removing each agent's `krita-relay/` skill folder.

## Privacy and license

The CLI and plugin run locally and include no model. External agents may send previews and command output to model providers. Check exports before sharing. Layered files may retain covered content. See [Security and privacy](SECURITY.md).

KritaRelay is an independent community project. The code, skill and tests use the [MIT license](LICENSE). Thanks to the [Krita](https://invent.kde.org/graphics/krita) and [KritaPilot](https://github.com/jowinjohnchemban/kritapilot) communities.
