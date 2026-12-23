# Security and privacy

KritaRelay Bridge accepts requests over a Unix socket on macOS or a local named pipe on Windows while Krita runs. Programs running under the same account can use that connection to inspect open documents, edit them and export files. Use the plugin only with trusted local software and agents. Disable it in Krita's Python Plugin Manager and restart Krita when you no longer need it.

Treat configuration, connection details, previews and temporary pixel data as private. An external agent may send command output and previews to its own model provider.

| Platform | Configuration and connection details | Previews and pixel data |
| --- | --- | --- |
| macOS | `~/.config/krita-relay` | `~/.cache/krita-relay` |
| Windows | `%APPDATA%\krita-relay` | `%LOCALAPPDATA%\krita-relay\cache` |

On Windows, `setup` and `doctor` check ownership and access control lists (ACLs). Keep these directories under your own account with access limited to you, SYSTEM and local administrators. For elevated processes, the checks also accept the local Administrators group as a file or directory owner only when it is the process token's default owner. The Bridge pipe must belong to the current user. The checks reject junctions and other reparse points. Review a reported path before changing permissions.

For sensitive text, use an opaque cover and inspect the exported PNG or JPEG. Keep the layered document private. Blur and mosaic are visual effects and can leave information recognizable.

## Report a security issue

On GitHub, open this repository's **Security → Advisories → Report a vulnerability** to [send a private report](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/report-privately). Include the KritaRelay, Krita and operating system versions and steps to reproduce with a sample image.

If the button is missing, open a public issue asking the maintainers to enable private reporting. Keep the details private. Omit personal images, full paths, document names and raw diagnostic output from public issues.
