# KritaRelay

[简体中文](README.zh-CN.md) · [Agent setup](#agent-setup) · [Import the skill](#import-and-use-the-skill) · [Try an edit](#try-an-edit) · [Gallery](#gallery) · [Commands](#commands)

KritaRelay lets visual agents like Codex and Claude Code edit images directly in Krita. Describe the change you want. Your agent looks at the canvas, locates the subject and edits the layers. You can undo the edit, fine-tune it or keep painting in Krita.

![Headphone ad, tiger print, souvenir train ticket and market poster made with KritaRelay](assets/banner-en.png)

## Agent setup

KritaRelay supports **Krita 5 (Qt5 / PyQt5) on macOS and Windows x64**, including the portable Windows build. The [PyPI package](https://pypi.org/project/krita-relay/) includes the CLI, plugin and skill. Windows requires KritaRelay 0.2.0 or later.

Use a local agent that can view images, read and write files and run shell commands. Open **your image project folder** in the agent and send this message.

```text
Install KritaRelay. If uv is missing, follow its official installation guide first.
Install the CLI from PyPI.
- On Windows x64, run uv tool install "krita-relay>=0.2.0"
- On macOS, run uv tool install krita-relay
From the root of this image project, choose one command to install the Krita plugin and skill.
- For Codex, run krita-relay setup
- For Claude Code, run krita-relay setup --target claude
- For a custom skills directory, run krita-relay setup --dest "<absolute path to skills>"
Read SKILL.md in result.skill.path and show me how to enable the plugin.
Wait for me to restart Krita, then run krita-relay doctor and confirm result.bridge_connected is true.
```

**Enable the plugin** in Krita. If Krita was open during installation, restart it first so it can discover the plugin. Open **Settings → Configure Krita** on Windows or **Preferences** on macOS. Under **Python Plugin Manager**, enable **KritaRelay Bridge**, restart Krita and tell your agent you've restarted it. See [Krita's plugin guide](https://docs.krita.org/en/user_manual/python_scripting/install_custom_python_plugin.html).

On Windows, the default plugin directory is `%APPDATA%\krita\pykrita`. For a custom resource folder, set `$env:KRITA_RELAY_PYKRITA_DIR` to its `pykrita` directory before running `setup`. Use absolute file paths such as `krita-relay file +open --path "C:\Image Project\sample.png"`.

## Import and use the skill

`setup` already installed the skill for this project. **For a new project or another agent**, install just the skill from the target project root.

| Agent | Skill-only command | Default directory | Invoke in chat |
| --- | --- | --- | --- |
| [Codex](https://developers.openai.com/codex/skills/) | `krita-relay skill install` | `.agents/skills/krita-relay/` | `$krita-relay` in CLI / IDE |
| [Claude Code](https://code.claude.com/docs/en/skills) | `krita-relay skill install --target claude` | `.claude/skills/krita-relay/` | `/krita-relay` |

- **For all projects**, append `--scope global` to `setup` or either command above. The skill goes in `~/.agents/skills/krita-relay/` or `~/.claude/skills/krita-relay/`, respectively.
- **For other agents**, run `krita-relay skill install --dest "/path/to/skills"`. Pass the parent directory. The installer creates `krita-relay/` inside it. Omit `--target` and `--scope` with `--dest`.
- **To import manually**, copy the entire [`skills/krita-relay/`](skills/krita-relay/) folder into the agent's skills directory, including `SKILL.md` and `references/`. The CLI and plugin are still required. If the current session hasn't picked up the skill, ask the agent to read `SKILL.md` directly.

<details>
<summary>Missing command, connection issues, upgrades and removal</summary>

- Follow the [uv installation guide](https://docs.astral.sh/uv/getting-started/installation/) for your platform. If `krita-relay` isn't on your PATH, run `uv tool update-shell` and reopen the terminal and agent.
- If the required version is unavailable on PyPI, run `uv tool install .` from the root of this checkout, then switch back to your image project for `setup`. For Windows development and testing, see [Contributing](CONTRIBUTING.md#windows-with-conda).
- If the connection fails, check `error.details.next_step` in the output of `krita-relay doctor`. When connected, `doctor` also reports open modal dialogs (`modal_open`) and three-state Krita host capability checks (`host_capabilities`). To add just the plugin to an existing CLI installation, run `krita-relay bridge install`.
- To switch from a GitHub installation to PyPI, run `uv tool install --reinstall krita-relay`. For future updates, run `uv tool upgrade krita-relay`.
- After either change, rerun `setup` with the original options and restart Krita. Update other projects with `skill install`. If previous Bridge or skill files differ, check `result.bridge.warnings` or `result.skill.warnings` for the backup path. Standalone installs report it in `result.warnings`.
- To uninstall, disable the plugin and quit Krita. Run `uv tool uninstall krita-relay` for a uv installation or `python -m pip uninstall krita-relay` in the Conda environment. Remove only `krita_relay_bridge/` and `krita_relay_bridge.desktop` from `~/Library/Application Support/krita/pykrita/` on macOS or `%APPDATA%\krita\pykrita` on Windows. Save any custom edits before removing the installed skill folder.

</details>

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

<details>
<summary>More examples · Print, ticket, glazes and screenshot annotations</summary>

| Remove the white paper and keep fine ink strokes | Extend the canvas and draw a ticket stub |
| --- | --- |
| ![Tiger print](assets/tiger.png) | ![Coastal railway ticket](assets/train.png) |
| **Try three glazes on one teapot** | **Cover an email address and magnify the Save button** |
| ![Blue, green and red glazes](assets/tea.png) | ![Opaque cover, spotlight, close-up and arrow](assets/profile.png) |

</details>

An agent created these examples from synthetic images using `krita-relay` in Krita 5.3.2.1. Sample images are available only in the repository.

## Commands

Run `krita-relay schema` to list commands or `krita-relay schema adjust +recolor` to inspect one. See [colors and photos](skills/krita-relay/references/color.md), [geometry and layers](skills/krita-relay/references/geometry.md), [annotations and covers](skills/krita-relay/references/annotate.md) and [batches and undo](skills/krita-relay/SKILL.md#batch-and-recover) for examples.

If a write fails, inspect `error.details` or, for a batch, `error.details.failed_effect`. Check `outcome`, `phase`, `op_id`, `document_id`, `created_uuids` and `last_action_unknown`. Sending a request does not guarantee delivery. For `partial`, `applied` or `unknown`, check the document and history before acting. Created UUIDs identify objects observed during the edit. Recheck their placement after `recheck_attachments`. An `applied` edit followed by a `cleanup` error has already taken effect.

Batch `completed`, `results` and `undo_steps` cover completed steps only. `confirmed_undo_steps` is a lower bound across the batch, including the failed step. If `undo_steps_unknown` is true, the total is uncertain. Never replay a write or undo automatically.

For faster PNG export, use `krita-relay file +export --path /absolute/result.png --fast-png`. In a batch, set `"fast_png": true` in that export step's `params`. Compression level 1 is lossless and may produce larger files. Speed varies by image. Omit the flag for Krita's defaults. If the Bridge lacks `fast_png_v1`, run `krita-relay bridge install` and restart Krita before using this option.

To save an editable layered `.kra` copy without modifying the open document or its undo history, use `krita-relay file +save-copy --doc "$doc" --path /absolute/copy.kra`. It creates a new file only (refusing existing destinations and the source path), verifies the staged archive and a headless reopen before publishing, and requires `save_copy_v1`.

The Bridge compares the layer tree, the composite, and the current frame’s raw paint, transparency mask, filter mask and selection mask pixels, including hidden layers. `layers_verified` counts tree entries, including masks. It does not certify every animation frame or vector object. If Krita cannot close the verification document, the operation reports `close_save_copy` and leaves the destination untouched.

Exports (including `--overwrite`) check PNG/JPEG structure, decode the staged image and verify its dimensions before publishing. In batches that recolor and then export, `geometry +crop` and `geometry +resize-canvas` recheck the affected layers (requiring `recolor_geometry_v1`). Place `+scale` or `+orient` before recoloring, or export separately after inspecting the composite.

`+enhance`, `+keep-color`, `+remove-background` and `+line-art` require `source_guard_v1`. If the source changes during processing, inspect the layer and any partial edits before trying again.

<details>
<summary>Show editing commands</summary>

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

</details>

## Privacy and license

The CLI and plugin run locally and include no model. External agents may send previews and command output to model providers. Check exports before sharing. Layered files may retain covered content. See [Security and privacy](SECURITY.md).

KritaRelay is an independent community project. The code, skill and tests use the [MIT license](LICENSE). Thanks to the [Krita](https://invent.kde.org/graphics/krita) and [KritaPilot](https://github.com/jowinjohnchemban/kritapilot) communities.
