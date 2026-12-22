# KritaRelay

[English](README.md) · [让 Agent 安装](#让-agent-安装) · [试着改一张图](#试着改一张图) · [示例](#示例) · [还可以这样说](#还可以这样说)

KritaRelay 让你的 Agent 直接在 Krita 5 里修图。你说想改哪里，Agent 看图、找位置、编辑图层。改完以后，你可以在 Krita 里撤销、微调或接着画。

![耳机广告、木刻风格的老虎、海边列车纪念票和市集海报](assets/banner-zh.png)

## 让 Agent 安装

目前支持 **macOS 上的 Krita 5（Qt5 / PyQt5）**。你用的 Agent（Codex、Claude Code 等）需要能看图、读写本地文件和运行终端命令。

用 Agent 打开你要修图的项目文件夹，把这段话发给它。

```text
请用 uv 从 PyPI 安装 krita-relay，在当前项目运行 krita-relay setup。
如果你是 Claude Code，请用 krita-relay setup --target claude。
告诉我如何启用插件，等我重启 Krita 后，用 krita-relay doctor 确认连接。
```

等 Agent 提示后，在 Krita 的 **偏好设置 → Python 插件管理** 里勾选 **KritaRelay Bridge**，重启 Krita，然后告诉 Agent「已重启」。

<details>
<summary>给 Agent 的安装步骤</summary>

先检查 [uv](https://docs.astral.sh/uv/getting-started/installation/)。在用户的修图项目根目录运行下表中的一条命令。uv 为 [KritaRelay](https://pypi.org/project/krita-relay/) 准备独立的 Python 3.11+ 环境，`setup` 检查本地目录权限，安装 Krita 插件和当前项目的 [Skill](skills/krita-relay/SKILL.md)。

| Agent | 安装命令 |
| --- | --- |
| Codex 等使用 `.agents/skills/` 的工具 | `uv tool install krita-relay && krita-relay setup` |
| Claude Code | `uv tool install krita-relay && krita-relay setup --target claude` |

首次发布前或测试本地源码时，把上表中的 `uv tool install krita-relay` 换成 `uv tool install "/本地仓库的绝对路径/krita-relay"`，保持当前目录为用户的修图项目。

安装成功后提示用户启用插件并重启 Krita。用户确认后运行 `krita-relay doctor`，检查 `result.bridge_connected` 是否为 `true`。当前会话若未加载 Skill，可读取 `setup` 返回的 `result.skill.path` 下的 `SKILL.md`。只用命令行时，可在安装 CLI 后单独运行 `krita-relay bridge install`。

</details>

<details>
<summary>找不到 krita-relay、升级和卸载</summary>

- 终端找不到 `krita-relay` 时，运行 `uv tool update-shell` 并重开终端。当前会话可以用 `"$(uv tool dir --bin)/krita-relay" setup` 继续，Claude Code 加上 `--target claude`。
- **升级**时，运行 `uv tool upgrade krita-relay && krita-relay setup`，Claude Code 在末尾加上 `--target claude`，然后重启 Krita。在其他项目内用 `krita-relay skill install` 更新 Skill，保留相同的目标选项。如果已有 Skill 文件内容不同，默认会备份旧文件，备份路径见 `setup` 返回的 `result.skill.warnings` 或单独安装 Skill 时的 `result.warnings`。
- **卸载**时，先在 Python 插件管理中取消勾选 KritaRelay Bridge，退出 Krita，再运行 `uv tool uninstall krita-relay`。在 `~/Library/Application Support/krita/pykrita/` 中只移除 `krita_relay_bridge/` 和 `krita_relay_bridge.desktop`。如需移除项目里的 Skill，先保留自己的改动，再删除对应的 `.agents/skills/krita-relay/` 或 `.claude/skills/krita-relay/`。

</details>

## 试着改一张图

把[样图](assets/market.png)保存到修图项目根目录，命名为 `market.png`。连接成功后，保持 Krita 打开，在同一段对话里发这句话。

```text
用 KritaRelay 打开当前项目里的 market.png，把「市集」两个字换成蓝色。
帽子和下面的小红点别动。导出一份新的 PNG，保留原图。
```

| 原图 | 只把「市集」改成蓝色 |
| --- | --- |
| ![红色的市集二字、帽子和圆点](assets/market.png) | ![市集二字变蓝，帽子和圆点仍是红色](assets/market-title.png) |

在 Krita 里隐藏新增的 `Recolor` 图层，就能看到原来的红字。样图仅随仓库提供，Python 安装包和源码包不含样图。

**换到其他项目时**，让 Agent 在新项目里运行 `krita-relay skill install`，Claude Code 加上 `--target claude`。命令行工具和 Krita 插件只需安装一次。

## 示例

### 耳机海报

> 去掉耳机的白底，在背后画一排高低错落的声波。耳机、声波和标题分开放，我还想自己挪一挪。

背景里的 87 根竖条画在同一个图层上。想保留各个图层，请在 Krita 里另存为 `.kra`。下图是合并后的 PNG。

![去掉耳机的白底，画出声波，再把耳机叠到标题和声波上](assets/process-zh.png)

### 版画、车票和釉色样本

<table>
  <tr>
    <td width="45%">
      <img src="assets/tiger.png" alt="朱红底色上的黑色虎纹和米黄色日轮"><br>
      <b>山君</b> · 去掉纸张的白底，保留老虎身上的细线。
    </td>
    <td width="55%">
      <img src="assets/train.png" alt="海边列车照片和蓝色票根"><br>
      <b>海岸慢车</b> · 裁好照片，向右扩展画布，画上票根。<br><br>
      <img src="assets/tea.png" alt="同一把茶壶的蓝、绿、红三种釉色"><br>
      <b>一壶三色</b> · 三把壶用的是同一张照片，只换了釉色。
    </td>
  </tr>
</table>

<details>
<summary>截图标注 · 遮住邮箱，放大保存按钮</summary>

![邮箱已遮挡，放大图下方的箭头指向保存按钮](assets/profile.png)

> 用实色块盖住邮箱，把保存按钮周围压暗。下面放一张按钮的放大图，再加个箭头指向它。

</details>

示例原图均为合成素材。Agent 在 Krita 5.3.2.1 里逐条运行 `krita-relay` 命令，完成修图和排版。

## 还可以这样说

- 「人脸有点暗，帮我提亮一点，别把窗外的天空弄得太白。」
- 「我已经圈好了花，保留选区里的颜色，其他地方都变成黑白。」
- 「把白纸上的黑色线稿提出来，导出透明底 PNG。」
- 「给四周各加 96 像素白边，原图大小别变。」

<details>
<summary>给 Agent 的命令速查</summary>

运行 `krita-relay schema` 查看全部命令，或用 `krita-relay schema annotate +shape` 查看单条命令的参数。

| 用途 | 命令 | 子命令或选项 |
| --- | --- | --- |
| 查看图层和选区 | `krita-relay status` | `--doc` |
| 预览画布 | `krita-relay canvas` | `+view` |
| [裁剪、缩放、旋转、翻转、扩画布](skills/krita-relay/references/geometry.md) | `krita-relay geometry` | `+crop` `+scale` `+orient` `+resize-canvas` |
| 铺底、叠图、去底、提取线稿 | `krita-relay layer` | `+fill` `+import` `+remove-background` `+line-art` |
| 增强、换色、保色、转黑白 | `krita-relay adjust` | `+enhance` `+recolor` `+keep-color` `+monochrome` |
| [文字、水印、方框、箭头、聚光、放大](skills/krita-relay/references/annotate.md) | `krita-relay annotate` | `+text` `+shape` `+spotlight` `+magnify` |
| 马赛克、局部模糊 | `krita-relay retouch` | `+pixelate` |
| 打开图片、导出 PNG 或 JPEG | `krita-relay file` | `+open` `+export` |
| 撤销、重做 | `krita-relay undo` | `+undo` `+redo` |

</details>

<details>
<summary>照片和线稿的常用参数</summary>

增强、换色、保色、去底和提取线稿都会在原图层上方新建图层。请选中可见、未锁定的 RGBA 绘画图层（U8 或 U16），混合模式为正常，不透明度为 100%。

| 用途 | 示例 |
| --- | --- |
| 调整对比度和色彩 | `krita-relay adjust +enhance` |
| 提亮逆光照片的中间调 | `krita-relay adjust +enhance --mode backlight` |
| 只保留选区内的颜色，其他部分转黑白 | `krita-relay adjust +keep-color --use-selection` |
| 只保留红色 | `krita-relay adjust +keep-color --source-color '#FF0000'` |
| 去掉与画面边缘连通的白底 | `krita-relay layer +remove-background --color '#FFFFFF'` |
| 从白纸上提取透明底黑色线稿 | `krita-relay layer +line-art --paper 245` |

- **换色和保色**可以用 `--rect` 或 `--use-selection` 限定范围，二选一。指定源色后，只匹配范围内的相近色相。默认容差为 ±15°，指定颜色的 HSV 饱和度须高于 10%。颜色参数使用图层本身的 RGB 值，从预览取色时建议使用 sRGB 文档。
- **去底**会保留封闭区域里的白色。处理白纸黑线时，想把轮廓内的白色也去掉，可以用 `+line-art`。如果原图会透出来，插件会给原图层加透明度蒙版。用 `krita-relay canvas +view --backdrop checker` 检查透明区域，导出时选 PNG。
- **转黑白**时，`krita-relay adjust +monochrome` 优先处理当前选区，没有选区则处理整个绘画图层。

</details>

<details>
<summary>在脚本中指定文档、检查结果和撤销</summary>

`krita-relay status` 列出已打开的文档。`krita-relay canvas +view` 返回预览路径 `result.image_path` 和文档 ID `result.document_id`。把 ID 传给后续命令的 `--doc`，切换标签页也不会改错图。

逐条检查 JSON 中的 `ok`。如果写入超时，先用 `krita-relay status --doc "$doc"` 查看文档和撤销历史。撤销和重做作用于整个文档，不接受 `--layer`。撤销前核对最近的操作和编辑结果中的 `undo_steps`。导出使用绝对路径，不增加撤销步数。

</details>

## 隐私与许可

命令行工具和 Bridge 在本机运行，不内置模型。外部 Agent 可能把预览图和命令输出发送给模型服务商。分享截图前请检查导出的图片，带图层的工程文件里仍可能留有被遮住的内容。详见[安全说明](SECURITY.md)。

项目代码、Skill 和测试采用 [MIT 许可证](LICENSE)。KritaRelay 是独立社区项目，与 Krita 和 Stichting Krita Foundation 没有官方隶属关系。
