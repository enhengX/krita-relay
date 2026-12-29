# KritaRelay

[English](README.md) · [让 Agent 安装](#让-agent-安装) · [导入 Skill](#导入和调用-skill) · [试着改一张图](#试着改一张图) · [示例](#示例) · [命令速查](#命令速查)

KritaRelay 让 Codex、Claude Code 等视觉 Agent 直接在 Krita 里修图。你描述想改的地方，Agent 看图、定位并编辑图层。改完可以在 Krita 里撤销、微调或接着画。

![用 KritaRelay 制作的耳机广告、老虎版画、列车纪念票和市集海报](assets/banner-zh.png)

## 让 Agent 安装

KritaRelay 支持 **macOS 和 Windows x64 上的 Krita 5（Qt5 / PyQt5）**，包括 Windows 便携版。[PyPI 安装包](https://pypi.org/project/krita-relay/) 包含 CLI、插件和 Skill。Windows 需要 KritaRelay 0.2.0 或更高版本。

用能看图、读写本地文件和运行终端命令的 Agent 打开**修图项目文件夹**，把下面这段话发给它。

```text
请帮我安装 KritaRelay。如果缺少 uv，先按 uv 官方指南安装。
按操作系统选择命令，从 PyPI 安装 CLI。
- Windows x64 用 uv tool install "krita-relay>=0.2.0"
- macOS 用 uv tool install krita-relay
在当前修图项目根目录选一条命令安装 Krita 插件和 Skill。
- Codex 用 krita-relay setup
- Claude Code 用 krita-relay setup --target claude
- 自定义 Skill 目录用 krita-relay setup --dest "<skills 目录的绝对路径>"
读取 result.skill.path 目录下的 SKILL.md，告诉我如何启用插件。
等我说「已重启」后，运行 krita-relay doctor，确认 result.bridge_connected 为 true。
```

**首次启用插件**时，如果安装过程中 Krita 已经打开，先重启一次让它发现插件。Windows 打开「设置 → 配置 Krita」，macOS 打开「偏好设置」。在「Python 插件管理」中勾选 **KritaRelay Bridge**，重启 Krita，再告诉 Agent「已重启」。[查看 Krita 插件说明](https://docs.krita.org/en/user_manual/python_scripting/install_custom_python_plugin.html)

Windows 默认插件目录为 `%APPDATA%\krita\pykrita`。若更改过资源目录，请在运行 `setup` 前将 `$env:KRITA_RELAY_PYKRITA_DIR` 设为实际的 `pykrita` 目录。文件命令使用带盘符的完整路径，例如 `krita-relay file +open --path "C:\图片 项目\样图.png"`。

## 导入和调用 Skill

`setup` 已经装好当前项目的 Skill。**换项目或添加另一个 Agent** 时，在目标项目根目录只装 Skill 即可。

| Agent | 只安装 Skill | 默认安装目录 | 在对话中调用 |
| --- | --- | --- | --- |
| [Codex](https://developers.openai.com/codex/skills/) | `krita-relay skill install` | `.agents/skills/krita-relay/` | CLI / IDE 中用 `$krita-relay` |
| [Claude Code](https://code.claude.com/docs/en/skills) | `krita-relay skill install --target claude` | `.claude/skills/krita-relay/` | `/krita-relay` |

- **所有项目共用**时，给 `setup` 或上表命令加 `--scope global`，分别装到 `~/.agents/skills/krita-relay/` 或 `~/.claude/skills/krita-relay/`。
- **其他 Agent** 可运行 `krita-relay skill install --dest "/你的/skills"`。传入父目录即可，命令会创建 `krita-relay/`。请勿同时传 `--target` 或 `--scope`。
- **手动导入**时，把整个 [`skills/krita-relay/`](skills/krita-relay/) 复制到 Agent 的 skills 目录，保留 `SKILL.md` 和 `references/`。仍需安装 CLI 和插件。当前会话没识别到 Skill 时，可让 Agent 直接读取 `SKILL.md`。

<details>
<summary>找不到命令、连接失败、升级和卸载</summary>

- 缺少 uv 时，请按[官方指南](https://docs.astral.sh/uv/getting-started/installation/)安装。找不到 `krita-relay` 时，运行 `uv tool update-shell` 后重开终端和 Agent。
- 若 PyPI 暂无所需版本，可在本仓库根目录运行 `uv tool install .`，再切回修图项目文件夹运行 `setup`。Windows 开发和测试步骤见[贡献指南](CONTRIBUTING.md#windows-with-conda)。
- 连接失败时，查看 `krita-relay doctor` 返回的 `error.details.next_step`。连接成功后，`doctor` 也会报告 Krita 弹窗阻塞（`modal_open`）与三态宿主能力诊断（`host_capabilities`）。已装 CLI、只缺插件时运行 `krita-relay bridge install`。
- 如果之前从 GitHub 安装，运行 `uv tool install --reinstall krita-relay` 切换到 PyPI。以后升级时运行 `uv tool upgrade krita-relay`。
- 切换或升级后，用原来的选项重跑 `setup` 并重启 Krita。其他项目用 `skill install` 更新。已有插件或 Skill 文件与新版不同时，备份路径见 `result.bridge.warnings` 或 `result.skill.warnings`。单独安装时查看 `result.warnings`。
- 卸载时先停用插件、退出 Krita。使用 uv 安装的版本运行 `uv tool uninstall krita-relay`，使用 Conda 的版本在对应环境运行 `python -m pip uninstall krita-relay`。在 macOS 的 `~/Library/Application Support/krita/pykrita/` 或 Windows 的 `%APPDATA%\krita\pykrita` 中只移除 `krita_relay_bridge/` 和 `krita_relay_bridge.desktop`。保留自己的修改后，再移除对应的 Skill 目录。

</details>

## 试着改一张图

把[样图](assets/market.png)保存为项目根目录下的 `market.png`。保持 Krita 打开，发给 Agent 这句话。

```text
用 KritaRelay 打开 market.png，只把「市集」两个字改成蓝色。
帽子和下面的小红点别动。导出为 market-blue.png，保留原图。
```

| 原图 | 只改了「市集」 |
| --- | --- |
| ![红色的市集二字、帽子和圆点](assets/market.png) | ![市集二字变蓝，帽子和圆点仍是红色](assets/market-title.png) |

在 Krita 里隐藏新增的换色图层，就能看到原来的红字。想保留分层，请另存为 `.kra`。

## 示例

> 去掉耳机的白底，在背后画一排高低错落的声波。耳机、声波和标题分开放，我还想自己挪一挪。

![从耳机原图到去底、叠加声波和标题的过程](assets/process-zh.png)

<details>
<summary>更多作品 · 版画、车票、釉色和截图标注</summary>

| 去掉纸张的白底，保留虎纹细线 | 向右扩展画布，画上票根 |
| --- | --- |
| ![山君版画](assets/tiger.png) | ![海岸慢车纪念票](assets/train.png) |
| **同一把壶换三种釉色** | **遮住邮箱，放大保存按钮** |
| ![蓝绿红三种釉色](assets/tea.png) | ![实色遮挡、聚光灯、局部放大和箭头](assets/profile.png) |

</details>

示例使用合成素材，由 Agent 在 Krita 5.3.2.1 中执行 `krita-relay` 命令完成。样图仅随仓库提供。

## 命令速查

运行 `krita-relay schema` 查看命令树，`krita-relay schema adjust +recolor` 查看单条命令的参数。操作示例见 [取色与修图](skills/krita-relay/references/color.md)、[几何与图层](skills/krita-relay/references/geometry.md)、[标注与遮挡](skills/krita-relay/references/annotate.md) 和 [批处理与撤销](skills/krita-relay/SKILL.md#batch-and-recover)。

写入失败时，单条命令查看 `error.details`，批处理查看 `error.details.failed_effect`。根据 `outcome`、`phase`、`op_id`、`document_id`、`created_uuids` 和 `last_action_unknown` 核对原文档与撤销记录。尝试发送不保证插件已收到。遇到 `partial`、`applied` 或 `unknown` 时先检查现场。`created_uuids` 记录曾核实创建的对象，`recheck_attachments` 表示需要复查当前位置。`applied` 且阶段为 `cleanup` 表示写入已成功，后续缓存清理失败。

批次 `completed`、`results`、`undo_steps` 只统计完整成功的步骤。`confirmed_undo_steps` 是包含失败步骤的已确认下界，`undo_steps_unknown` 为真时总数未知。切勿自动重发或自动撤销。

要加快 PNG 导出，可运行 `krita-relay file +export --path "C:\Images\result.png" --fast-png`。批量操作时，在对应导出步骤的 `params` 里加上 `"fast_png": true`。该选项使用 1 级无损压缩，文件可能变大，节省的时间取决于图像内容。省略时沿用 Krita 默认设置。若插件不支持 `fast_png_v1`，请运行 `krita-relay bridge install` 并重启 Krita。

要保留可编辑分层且不改动当前打开文档与撤销历史，可运行 `krita-relay file +save-copy --doc "$doc" --path "C:\Images\copy.kra"`。首版仅创建新文件（拒绝覆盖已有文件或源文件自身），会先暂存 `.kra` 并完成归档与无视图重开核验再原子发布，需插件支持 `save_copy_v1`。

插件会对比图层树、合成图以及当前帧中绘画图层、透明度蒙版、滤镜蒙版和选区蒙版的原始像素，隐藏图层也在核验范围内。`layers_verified` 统计图层树中的节点数，包含蒙版。核验不覆盖每一帧动画或每个矢量对象。如果 Krita 无法关闭用于核验的临时文档，操作会报告 `close_save_copy`，目标路径保持不变。

导出（含 `--overwrite` 覆盖模式）会先校验 PNG/JPEG 结构、解码暂存图像并核对画布尺寸，确认成功后再原子发布。批处理在换色后接着导出时，支持搭配 `geometry +crop` 和 `geometry +resize-canvas` 复核相关图层（需插件支持 `recolor_geometry_v1`）。`+scale` 和 `+orient` 请放在换色前，或在检查合成图后单独导出。

`+enhance`、`+keep-color`、`+remove-background` 和 `+line-art` 需要插件支持 `source_guard_v1`。如果处理期间源图层发生变化，请先检查图层和已完成的操作，再决定是否重试。

<details>
<summary>展开编辑命令</summary>

| 用途 | 命令 | 子命令或选项 |
| --- | --- | --- |
| 查看文档、图层和选区 | `krita-relay status` | `--doc` |
| 预览、取色、查色、分析与差异校验 | `krita-relay canvas` | `+view` `+sample-color` `+find-color` `+analyze` `+snapshot` `+diff` |
| 裁剪、缩放、旋转、翻转、扩画布 | `krita-relay geometry` | `+crop` `+scale` `+orient` `+resize-canvas` |
| 铺底、叠图、去底、提取线稿 | `krita-relay layer` | `+fill` `+import` `+remove-background` `+line-art` |
| 增强、换色、替换色值、保色、转黑白 | `krita-relay adjust` | `+enhance` `+recolor` `+replace-color` `+keep-color` `+monochrome` |
| 文字、水印、方框、箭头、聚光、放大 | `krita-relay annotate` | `+text` `+shape` `+spotlight` `+magnify` |
| 马赛克、模糊 | `krita-relay retouch` | `+pixelate` |
| 打开图片、导出 PNG/JPEG、另存 `.kra` 副本 | `krita-relay file` | `+open` `+export` `+save-copy` |
| 撤销、重做 | `krita-relay undo` | `+undo` `+redo` |
| 同一文档连续执行多步 | `krita-relay batch` | `--steps` |

</details>

## 隐私与许可

CLI 和插件在本机运行，不内置模型。外部 Agent 可能把预览图和命令输出发给模型服务商。分享前请检查导出图，分层文件里可能仍有被遮挡的内容。详见[安全说明](SECURITY.md)。

KritaRelay 是独立社区项目，代码、Skill 和测试采用 [MIT 许可证](LICENSE)。感谢 [Krita](https://invent.kde.org/graphics/krita) 和 [KritaPilot](https://github.com/jowinjohnchemban/kritapilot) 社区。
