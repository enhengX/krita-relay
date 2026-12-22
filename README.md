# KritaRelay

[简体中文](README.zh-CN.md) · [Agent setup](#agent-setup) · [Import the skill](#import-and-use-the-skill) · [Try an edit](#try-an-edit) · [Gallery](#gallery) · [Commands](#commands)

KritaRelay lets visual agents like Codex and Claude Code edit images directly in Krita. Describe the change you want. Your agent looks at the canvas, locates the subject and edits the layers. You can undo the edit, fine-tune it or keep painting in Krita.

![Headphone ad, tiger print, souvenir train ticket and market poster made with KritaRelay](assets/banner-en.png)

## Agent setup

KritaRelay supports **Krita 5 (Qt5 / PyQt5) on macOS**. Use a local agent that can view images, read and write files and run shell commands. Open **your image project folder** in the agent and send this message.

```text
Install KritaRelay. Check for Git and uv first. Use the official guides to install any missing tools.
Run this command to install the CLI from GitHub.
uv tool install git+https://github.com/enhengX/krita-relay.git
From the root of this image project, choose one command to install the Krita plugin and skill.
- For Codex, run krita-relay setup
- For Claude Code, run krita-relay setup --target claude
- For a custom skills directory, run krita-relay setup --dest "/absolute/path/to/skills"
Read SKILL.md in result.skill.path and show me how to enable the plugin.
Wait for me to restart Krita, then run krita-relay doctor and confirm result.bridge_connected is true.
```

**Enable the plugin** in Krita under **Preferences → Python Plugin Manager → KritaRelay Bridge**. Restart Krita and tell your agent you've restarted it. If Krita was open during installation, restart it first so it can discover the plugin. See [Krita's plugin guide](https://docs.krita.org/en/user_manual/python_scripting/install_custom_python_plugin.html).

This installs the latest commit on `main`. To use a local checkout, replace the `uv` command with `uv tool install "/absolute/path/to/krita-relay"`.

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

- You can install [uv](https://docs.astral.sh/uv/getting-started/installation/) with Homebrew. If `krita-relay` isn't on your PATH, use `"$(uv tool dir --bin)/krita-relay" setup` for this session. Run `uv tool update-shell` and reopen the terminal and agent.
- If the connection fails, check `error.details.next_step` in the output of `krita-relay doctor`. To add just the plugin to an existing CLI installation, run `krita-relay bridge install`.
- To update a GitHub installation, run `uv tool upgrade krita-relay`, rerun `setup` with the original options and restart Krita. Update other projects with `skill install`. Changed skill files are backed up by default. Check `result.skill.warnings` or `result.warnings` for the backup path.
- To uninstall, disable the plugin, quit Krita and run `uv tool uninstall krita-relay`. Remove only `krita_relay_bridge/` and `krita_relay_bridge.desktop` from `~/Library/Application Support/krita/pykrita/`. Save any custom edits before removing the installed skill folder.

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

<details>
<summary>Show editing commands</summary>

| Task | Command | Subcommands or flags |
| --- | --- | --- |
| Inspect documents, layers and selections | `krita-relay status` | `--doc` |
| Preview, sample a pixel, locate colors and analyze | `krita-relay canvas` | `+view` `+sample-color` `+find-color` `+analyze` |
| Crop, resize, rotate, flip, extend the canvas | `krita-relay geometry` | `+crop` `+scale` `+orient` `+resize-canvas` |
| Add backgrounds, import images, remove solid backgrounds, extract ink | `krita-relay layer` | `+fill` `+import` `+remove-background` `+line-art` |
| Enhance, recolor, replace RGB, isolate a color, desaturate | `krita-relay adjust` | `+enhance` `+recolor` `+replace-color` `+keep-color` `+monochrome` |
| Add text, watermarks, shapes, spotlights and insets | `krita-relay annotate` | `+text` `+shape` `+spotlight` `+magnify` |
| Pixelate or blur | `krita-relay retouch` | `+pixelate` |
| Open images and export PNG or JPEG | `krita-relay file` | `+open` `+export` |
| Undo and redo | `krita-relay undo` | `+undo` `+redo` |
| Run steps on one document | `krita-relay batch` | `--steps` |

</details>

## Privacy and license

The CLI and plugin run locally and include no model. External agents may send previews and command output to model providers. Check exports before sharing. Layered files may retain covered content. See [Security and privacy](SECURITY.md).

KritaRelay is an independent community project. The code, skill and tests use the [MIT license](LICENSE). Thanks to the [Krita](https://invent.kde.org/graphics/krita) and [KritaPilot](https://github.com/jowinjohnchemban/kritapilot) communities.
