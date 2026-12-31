# KritaRelay

[English](README.md) · [让 Agent 安装](#让-agent-安装) · [试着改一张图](#试着改一张图) · [示例](#示例) · [导入 Skill](#导入和调用-skill) · [命令速查](#命令速查) · [常见问题](#常见问题)

KritaRelay 让 Codex、Claude Code、WorkBuddy 等 Agent 直接在 Krita 里修图。你说想改哪里，Agent 查看画布、定位目标并编辑图层。你可以在 Krita 里撤销、微调或接着画。

![用 KritaRelay 制作的耳机广告、老虎版画、列车纪念票和市集海报](assets/banner-zh.png)

## 让 Agent 安装

用本地 Agent 打开**图片所在的文件夹**，把这句话发给它。

```text
请按 https://github.com/enhengX/krita-relay 里的 INSTALL.md 安装 KritaRelay，启用插件并验证连接。
```

如果 Agent 打不开链接，直接把 [INSTALL.md](INSTALL.md) 发给它。无需克隆仓库。

支持 macOS 和 Windows x64（含便携版），需要 **[Krita 5](https://krita.org/zh-cn/download/)（Qt5 / PyQt5）**。如果还没装，Agent 会先安装 [Krita 5.3.5](https://download.kde.org/stable/krita/5.3.5/)。

已有 Node.js 20+ 和 npm，可用 `npm install -g krita-relay`，[npm 启动器](https://www.npmjs.com/package/krita-relay)会在首次运行时自动准备 uv 和 Python。已有 uv，可用 `uv tool install krita-relay` 从 [PyPI](https://pypi.org/project/krita-relay/) 安装。两种方式任选其一，然后[继续安装并启用插件](INSTALL.md#2-install-the-bridge-and-project-skill)。

<details>
<summary>在哪里发送提示词？</summary>

选择能看图、读写文件和执行命令的本地 Agent。请使用与 Krita 相同的系统账号，Windows 上用 PowerShell 等原生终端。

在 Codex、Claude Code、WorkBuddy 等 Agent 中打开图片文件夹，把提示词粘贴到本地会话里。

</details>

<details>
<summary>Agent 无法启用插件时，如何手动操作？</summary>

1. 插件装好后，打开 Krita。如果安装时 Krita 已经开着，先保存作品并重启 Krita，让它发现新插件。
2. Windows 打开 **设置 → 配置 Krita**，macOS 打开 **偏好设置**。进入 **Python 插件管理**，勾选 **KritaRelay Bridge** 并确认。
3. 重启 Krita，保持窗口打开，让 Agent 运行 `krita-relay doctor` 验证连接。

`ok` 和 `result.bridge_connected` 都为 `true`，就说明已连上 Krita。若 `result.modal_open` 为 `true`，先处理 Krita 中的弹窗。[连接失败怎么办？](#常见问题)

</details>

已经装好插件，只想换个项目或 Agent？[查看如何复用或单独安装 Skill](#导入和调用-skill)。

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

| 去掉纸张的白底，保留虎纹细线 | 向右扩展画布，画上票根 |
| --- | --- |
| ![山君版画](assets/tiger.png) | ![海岸慢车纪念票](assets/train.png) |
| **同一把壶换三种釉色** | **遮住邮箱，放大保存按钮** |
| ![蓝绿红三种釉色](assets/tea.png) | ![实色遮挡、聚光灯、局部放大和箭头](assets/profile.png) |

示例使用合成素材，由 Agent 在 Krita 5.3.2.1 中执行 `krita-relay` 命令完成。样图仅随仓库提供。

## 导入和调用 Skill

`setup` 默认把 Skill 安装到 `.agents/skills/krita-relay/`。Codex、Cursor、Gemini CLI、OpenCode 和 GitHub Copilot CLI 在同一项目中可以共用这一份。Claude Code 使用 `.claude/skills/krita-relay/`。

换项目或需要另一个目录时，在目标项目根目录运行对应的命令即可，无需重装 Krita 插件。

| Agent | 只安装 Skill | 在聊天中调用 |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/skills/) | `krita-relay skill install` | 在 CLI 或 IDE 中输入 `$krita-relay` |
| [Cursor](https://cursor.com/docs/skills) | `krita-relay skill install` | 输入 `/`，选择 `krita-relay` |
| Gemini CLI、OpenCode、GitHub Copilot CLI | `krita-relay skill install` | 说「用 KritaRelay 修图」 |
| [Claude Code](https://code.claude.com/docs/en/skills) | `krita-relay skill install --target claude` | 输入 `/krita-relay` |

- **所有项目共用**时，给 `setup` 或 `skill install` 加 `--scope global`。默认安装到 `~/.agents/skills/krita-relay/`，加 `--target claude` 则安装到 `~/.claude/skills/krita-relay/`。
- **自定义目录**时，用 `krita-relay setup --dest "/你的/skills"`。只装 Skill 则用 `krita-relay skill install --dest "/你的/skills"`。传入父目录，安装器会在下面创建 `krita-relay/`。`--dest` 不能与 `--target` 或 `--scope` 同用。
- **手动导入**时，复制整个 [`skills/krita-relay/`](skills/krita-relay/) 到 Agent 的 skills 目录，保留 `SKILL.md` 和 `references/`。仍需安装 CLI 和插件。当前会话没识别到 Skill 时，可让 Agent 直接读取 `SKILL.md`。

## 命令速查

运行 `krita-relay schema` 查看已安装版本的命令，或用 `krita-relay schema adjust +recolor` 查看换色参数。各版本的变化见[更新日志](CHANGELOG.md)。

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

操作示例见 [取色与修图](skills/krita-relay/references/color.md)、[几何与图层](skills/krita-relay/references/geometry.md)、[标注与遮挡](skills/krita-relay/references/annotate.md) 和 [批处理与撤销](skills/krita-relay/SKILL.md#batch-and-recover)。

### 导出图片和保存分层副本

文件命令使用绝对路径，例如 `krita-relay file +open --path "C:\图片 项目\样图.png"`。下文的 `$doc` 代表打开图片后返回的文档 ID。

**导出 PNG 或 JPEG** 时，插件会先检查临时文件的格式、解码图像并核对尺寸。检查通过后才会以原子操作创建或替换目标文件，使用 `--overwrite` 时也一样。

- 要**加快 PNG 导出**，可以用 `krita-relay file +export --path "C:\Images\result.png" --fast-png`。在批处理的导出步骤中，给 `params` 加上 `"fast_png": true`。该选项使用 1 级无损压缩，文件可能变大，节省的时间取决于图像内容。省略时沿用 Krita 默认设置。若插件缺少 `fast_png_v1`，运行 `krita-relay bridge install` 并重启 Krita。
- **在同一批次中换色并导出**时，可以在两步之间使用 `geometry +crop` 或 `geometry +resize-canvas`。插件会复核换色图层，需支持 `recolor_geometry_v1`。请把 `+scale` 和 `+orient` 放在换色前，或检查合成图后单独导出。

要**保留可编辑图层**，可以用 `krita-relay file +save-copy --doc "$doc" --path "C:\Images\copy.kra"`。这条命令只创建新文件，不会覆盖源文件或其他已有文件，也不改变当前文档和撤销历史。需要插件支持 `save_copy_v1`。

插件会检查临时 `.kra` 归档，在后台重新打开它，再比对图层树、合成图以及当前帧中绘画图层、透明度蒙版、滤镜蒙版和选区蒙版的原始像素。核验包含隐藏图层，但不覆盖每一帧动画或每个矢量对象。`layers_verified` 统计图层树中的节点数，包含蒙版。若临时文档无法关闭，命令会报告 `close_save_copy`，目标路径保持不变。

### 写入失败与批处理恢复

**先检查文档和撤销记录，切勿自动重发或撤销。** 请求发出后，插件可能没有收到，也可能已经完成了部分操作。单条命令查看 `error.details`，批处理查看 `error.details.failed_effect`。

- 用 `op_id` 和 `document_id` 核对操作和文档。若 `outcome` 为 `partial`、`applied` 或 `unknown`，检查实际改动和 `last_action_unknown`。若 `outcome` 为 `applied` 且 `phase` 为 `cleanup`，说明编辑已生效，失败的是缓存清理。
- `created_uuids` 列出编辑时确认创建的对象。出现 `recheck_attachments` 时，请重新检查这些对象在图层树中的位置。
- 批次的 `completed`、`results` 和 `undo_steps` 只统计完整成功的步骤。`confirmed_undo_steps` 是已确认的最少撤销步数，包含失败步骤中已确认的操作。`undo_steps_unknown` 为真时，总步数未知。

`+enhance`、`+keep-color`、`+remove-background` 和 `+line-art` 需要插件支持 `source_guard_v1`。如果处理期间源图层发生变化，请先检查图层和已完成的操作，再决定是否重试。

## 常见问题

| 遇到的问题 | 处理方法 |
| --- | --- |
| 找不到 `krita-relay` | 按[安装指南](INSTALL.md#1-check-krita-and-the-cli)查找 npm 或 uv 的命令目录。修改 PATH 后重开终端和 Agent。 |
| Krita 找不到插件 | 安装插件后先重启 Krita，再检查 [Python 插件管理](https://docs.krita.org/en/user_manual/python_scripting/install_custom_python_plugin.html)。只缺插件时运行 `krita-relay bridge install`。 |
| Windows 上无法安装 | 在原生 Windows x64 环境中安装 KritaRelay 0.2.0 或更高版本。WSL 中的 Linux 版 uv 会把插件装到另一套目录。 |
| 改过 Krita 资源目录 | 在运行 `setup` 前将环境变量 `KRITA_RELAY_PYKRITA_DIR` 设为实际的 `pykrita` 目录。Windows 默认为 `%APPDATA%\krita\pykrita`。 |
| 插件已启用，Agent 仍连不上 | 保持 Krita 打开，运行 `krita-relay doctor`，查看 `error.details.next_step`。如果 `modal_open` 为 `true`，先在 Krita 里处理弹窗，再检查连接。支持 `host_capabilities` 的版本还会列出可用、缺失和未检查的能力。 |
| 插件装好了，Skill 安装失败 | 查看报错中的目录，保留本地修改。解决冲突后，[只重装 Skill](#导入和调用-skill)。 |
| PyPI 上没有需要的版本 | 在源码仓库根目录运行 `uv tool install .`，再切回修图项目运行对应的 `setup`。Windows 开发和测试步骤见[贡献指南](CONTRIBUTING.md#windows-with-conda)。 |

## 升级和卸载

**升级**时沿用原安装方式，运行 `npm install -g krita-relay@latest` 或 `uv tool upgrade krita-relay`。如果之前从源码安装，可用 `uv tool install --reinstall krita-relay` 切换到 PyPI。

如果手动修改过插件或 Skill，请在升级前自行备份。升级或切换后，在项目根目录用原来的选项重跑 `setup`，重启 Krita，再运行 `krita-relay doctor`。其他项目用 `skill install` 更新。安装器如有备份，会在 `result.bridge.warnings` 或 `result.skill.warnings` 中列出路径。单独安装时查看 `result.warnings`。

**卸载**时按以下顺序操作。

1. 停用 KritaRelay Bridge，退出 Krita。
2. 按原安装方式运行 `npm uninstall -g krita-relay`、`uv tool uninstall krita-relay` 或在对应环境运行 `python -m pip uninstall krita-relay`。用 npm 卸载后，还可以删除启动器缓存 `%LOCALAPPDATA%\krita-relay-npm` 或 `~/Library/Caches/krita-relay-npm`。
3. 在 Krita 的插件目录中只移除 `krita_relay_bridge/` 和 `krita_relay_bridge.desktop`。默认目录为 macOS 的 `~/Library/Application Support/krita/pykrita/` 或 Windows 的 `%APPDATA%\krita\pykrita`。
4. 备份自己的修改后，移除各 Agent 的 `krita-relay/` Skill 目录。

## 隐私与许可

CLI 和插件在本机运行，不内置模型。外部 Agent 可能把预览图和命令输出发给模型服务商。分享前请检查导出图，分层文件里可能仍有被遮挡的内容。详见[安全说明](SECURITY.md)。

KritaRelay 是独立社区项目，代码、Skill 和测试采用 [MIT 许可证](LICENSE)。感谢 [Krita](https://invent.kde.org/graphics/krita) 和 [KritaPilot](https://github.com/jowinjohnchemban/kritapilot) 社区。
