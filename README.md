# KritaRelay

[简体中文](README.zh-CN.md) · [Agent setup](#agent-setup) · [Try an edit](#try-an-edit) · [Gallery](#gallery) · [More prompts](#more-prompts)

KritaRelay lets agents like Codex and Claude Code edit images directly in Krita 5. Describe the change you want. Your agent looks at the canvas, finds the area and edits the layers. You can undo the edit, fine-tune it or keep painting in Krita.

![Headphone ad, tiger print, souvenir train ticket and market poster made with KritaRelay](assets/banner-en.png)

## Agent setup

KritaRelay currently supports **Krita 5 (Qt5 / PyQt5) on macOS only**. Your agent needs to be able to view images, read and write local files and run shell commands.

Open your image project folder in your agent and send this message.

```text
Install krita-relay from PyPI with uv and run krita-relay setup in this project.
If you're Claude Code, use krita-relay setup --target claude.
Show me how to enable the plugin. After I restart Krita, run krita-relay doctor to verify the connection.
```

When prompted, open **Preferences → Python Plugin Manager** in Krita and enable **KritaRelay Bridge**. Restart Krita and tell your agent you've restarted it.

<details>
<summary>Installation steps for agents</summary>

Check for [uv](https://docs.astral.sh/uv/getting-started/installation/). Run one command below from the user's image project root. uv sets up an isolated Python 3.11+ environment for [KritaRelay](https://pypi.org/project/krita-relay/). The `setup` command checks local directory permissions, installs the Krita plugin and adds the [skill](skills/krita-relay/SKILL.md) to this project.

| Agent | Install command |
| --- | --- |
| Codex and other agents that use `.agents/skills/` | `uv tool install krita-relay && krita-relay setup` |
| Claude Code | `uv tool install krita-relay && krita-relay setup --target claude` |

Before the first release or when testing a local checkout, replace `uv tool install krita-relay` with `uv tool install "/absolute/path/to/krita-relay"`. Stay in the user's image project.

Ask the user to enable the plugin and restart Krita. Once they confirm, run `krita-relay doctor` and check that `result.bridge_connected` is `true`. If the current session hasn't loaded the skill, read `SKILL.md` in the directory that `setup` returned in `result.skill.path`. For CLI use without a skill, run `krita-relay bridge install` after installing the CLI.

</details>

<details>
<summary>Missing command, upgrades and removal</summary>

- If your shell can't find `krita-relay`, run `uv tool update-shell` and open a new terminal. In the current session, use `"$(uv tool dir --bin)/krita-relay" setup` and append `--target claude` for Claude Code.
- **To upgrade**, run `uv tool upgrade krita-relay && krita-relay setup`, adding `--target claude` for Claude Code, then restart Krita. Update other projects with `krita-relay skill install` using the same target. If existing skill files differ, the installer saves a backup by default. Its path appears in `result.skill.warnings` for setup or `result.warnings` for skill installation alone.
- **To uninstall**, disable KritaRelay Bridge in the Python Plugin Manager, quit Krita and run `uv tool uninstall krita-relay`. Remove only `krita_relay_bridge/` and `krita_relay_bridge.desktop` from `~/Library/Application Support/krita/pykrita/`. To remove a project skill, save your edits first, then remove its `.agents/skills/krita-relay/` or `.claude/skills/krita-relay/` directory.

</details>

## Try an edit

Save the [sample poster](assets/market.png) as `market.png` in your project root. Once connected, leave Krita open and send this in the same chat.

```text
Use KritaRelay to open market.png in this project and change “市集” to blue.
Leave the hat and the little red dot alone. Export a new PNG and keep the original.
```

| Original | Only the second line turns blue |
| --- | --- |
| ![Red lettering, hat and dot](assets/market.png) | ![Blue lettering with the hat and dot still red](assets/market-title.png) |

Hide the new `Recolor` layer in Krita to see the original red lettering. Only the repository includes the sample images. The Python wheel and source distribution omit them.

**Switching projects?** Ask your agent to run `krita-relay skill install` in that folder. Append `--target claude` for Claude Code. The CLI and Krita plugin only need to be installed once.

## Gallery

### Headphone ad

> Remove the white background from the headphones and draw a waveform behind them. Keep the headphones, waveform and headline on separate layers so I can move them around.

All 87 bars in the waveform share one layer. Save as `.kra` in Krita to keep the layers editable. The PNG below is flattened.

![Original headphones, transparent cutout, waveform background and finished ad](assets/process-en.png)

### Print, ticket and color samples

<table>
  <tr>
    <td width="45%">
      <img src="assets/tiger.png" alt="Black tiger linework on a cream disc and red background"><br>
      <b>Tiger print</b> · Remove the white paper while keeping the fine ink strokes.
    </td>
    <td width="55%">
      <img src="assets/train.png" alt="Coastal railway photo with a blue ticket stub"><br>
      <b>Coastal railway</b> · Crop the photo and extend the canvas to make room for a ticket stub.<br><br>
      <img src="assets/tea.png" alt="One teapot in blue, green and red"><br>
      <b>Three glazes</b> · All three pots use the same photo. Only the glaze changes color.
    </td>
  </tr>
</table>

<details>
<summary>Screenshot guide · Cover an email address and magnify a button</summary>

![Covered email address and a magnified view of the Save changes button](assets/profile.png)

> Cover the email address with a solid rectangle and dim the area around the Save button. Add a close-up below it and point an arrow at the button.

</details>

The examples use synthetic source images. An agent ran individual `krita-relay` commands in Krita 5.3.2.1 to edit the images and lay out the designs.

## More prompts

- “Brighten this backlit portrait a little. Keep the detail in the sky outside the window.”
- “Keep the flowers in my selection in color and turn everything else black and white.”
- “Extract the black ink from this white paper and export a PNG with a transparent background.”
- “Add a 96-pixel white border on all four sides. Keep the original image at its current size.”

<details>
<summary>Command reference for agents</summary>

Run `krita-relay schema` for the full list or `krita-relay schema annotate +shape` for the parameters of a single command.

| Task | Command | Subcommands or flags |
| --- | --- | --- |
| Inspect layers and the selection | `krita-relay status` | `--doc` |
| Preview the canvas | `krita-relay canvas` | `+view` |
| [Crop, resize, rotate, flip, extend the canvas](skills/krita-relay/references/geometry.md) | `krita-relay geometry` | `+crop` `+scale` `+orient` `+resize-canvas` |
| Add backgrounds, import images, remove solid backgrounds, extract ink | `krita-relay layer` | `+fill` `+import` `+remove-background` `+line-art` |
| Enhance, recolor, isolate a color, desaturate | `krita-relay adjust` | `+enhance` `+recolor` `+keep-color` `+monochrome` |
| [Add text, watermarks, boxes, arrows, spotlights and insets](skills/krita-relay/references/annotate.md) | `krita-relay annotate` | `+text` `+shape` `+spotlight` `+magnify` |
| Pixelate or blur a region | `krita-relay retouch` | `+pixelate` |
| Open images and export PNG or JPEG | `krita-relay file` | `+open` `+export` |
| Undo and redo | `krita-relay undo` | `+undo` `+redo` |

</details>

<details>
<summary>Photo and line art options</summary>

Enhancement, recoloring, selective color, background removal and ink extraction each create a new layer above the original. Select a visible, unlocked RGBA paint layer (U8 or U16) with Normal blending and 100% opacity.

| Task | Example |
| --- | --- |
| Boost contrast and color | `krita-relay adjust +enhance` |
| Lift midtones in a backlit photo | `krita-relay adjust +enhance --mode backlight` |
| Keep a selection in color and turn the rest gray | `krita-relay adjust +keep-color --use-selection` |
| Keep only reds in color | `krita-relay adjust +keep-color --source-color '#FF0000'` |
| Remove white connected to the edges | `krita-relay layer +remove-background --color '#FFFFFF'` |
| Extract black ink on a transparent background | `krita-relay layer +line-art --paper 245` |

- **Recolor and selective color** accept either `--rect` or `--use-selection`. Combine a source color with a region to match only that hue inside it. Hue tolerance defaults to ±15°. Use colors with HSV saturation above 10%. Colors use the layer's own RGB values, so sRGB works best when sampling previews.
- **Background removal** leaves enclosed areas intact. For black ink on white paper, `+line-art` clears the white inside outlines too. If the original would show through, the plugin hides it with a transparency mask. Check with `krita-relay canvas +view --backdrop checker` and export PNG to preserve transparency.
- **Grayscale** applies to the current selection with `krita-relay adjust +monochrome`. Without a selection, it affects the entire paint layer.

</details>

<details>
<summary>Targeting a document and handling undo in scripts</summary>

`krita-relay status` lists open documents. `krita-relay canvas +view` returns a preview path in `result.image_path` and a document ID in `result.document_id`. Pass that ID to `--doc` on subsequent calls to keep editing the same document even if you switch tabs.

Check `ok` in each JSON response. If a write times out, inspect the document and its undo history with `krita-relay status --doc "$doc"` before retrying. Undo and redo act on the whole document and reject `--layer`. Before undoing, check the latest edit and its `undo_steps` value. Exports require an absolute path and add no undo steps.

</details>

## Privacy and license

The CLI and Bridge run locally and include no AI model. External agents may send previews and command output to their model providers. Check exported screenshots before sharing them. A layered document may still contain the text under a cover. See [Security and privacy](SECURITY.md).

The code, skill and tests use the [MIT license](LICENSE). KritaRelay is an independent community project with no official affiliation with Krita or the Stichting Krita Foundation.
