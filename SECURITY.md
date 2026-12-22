# Security and privacy

KritaRelay Bridge accepts requests over a local socket while Krita runs. Programs running under the same account can use that socket to inspect open documents, edit them and export files. Use the plugin only with trusted local software and agents. Disable it in Krita's Python Plugin Manager and restart Krita when you no longer need it.

By default, configuration and connection details live in `~/.config/krita-relay`, with previews and temporary pixel data in `~/.cache/krita-relay`. Treat both as private. An external agent may send command output and previews to its own model provider.

For sensitive text, use an opaque cover and inspect the exported PNG or JPEG. Keep the layered document private. Blur and mosaic are visual effects and can leave information recognizable.

## Report a security issue

On GitHub, open this repository's **Security → Advisories → Report a vulnerability** to [send a private report](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/report-privately). Include the KritaRelay, Krita and macOS versions and steps to reproduce with a sample image.

If the button is missing, open a public issue asking the maintainers to enable private reporting. Keep the details private. Omit personal images, full paths, document names and raw diagnostic output from public issues.
