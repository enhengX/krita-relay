# KritaRelay

Use a local agent such as Codex, Claude Code or WorkBuddy to edit images in Krita 5. Supports Windows x64 and macOS on Intel or Apple silicon.

## Install

With Node.js 20+ and npm, run these commands from your image folder.

```sh
npm install -g krita-relay
krita-relay setup
```

For Claude Code, use `krita-relay setup --target claude`. The first command that runs KritaRelay downloads a checksum-verified copy of [uv](https://github.com/astral-sh/uv/releases/tag/0.14.0). It prepares Python 3.13 and the matching [PyPI release](https://pypi.org/project/krita-relay/) in a user cache. You need internet access for the first run. You don't need to install uv or Python yourself.

Open or restart [Krita 5](https://download.kde.org/stable/krita/5.3.5/), enable **KritaRelay Bridge** in the Python Plugin Manager and restart Krita. Keep it open and run `krita-relay doctor` to check the connection.

Your agent can also follow the [installation guide](https://github.com/enhengX/krita-relay/blob/main/INSTALL.md) to install Krita, enable the Bridge and verify the connection.

## Update or remove

Run `npm install -g krita-relay@latest`, repeat setup and restart Krita. To remove the launcher, run `npm uninstall -g krita-relay`. See the [uninstall guide](https://github.com/enhengX/krita-relay#upgrade-and-uninstall) for the plugin, skill and cache.

[Examples and commands](https://github.com/enhengX/krita-relay) · [简体中文](https://github.com/enhengX/krita-relay/blob/main/README.zh-CN.md) · [Privacy](https://github.com/enhengX/krita-relay/blob/main/SECURITY.md)
