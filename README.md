<p align="center"><img src="packages/alcor-secretary/src/assets/alcor-avatar.svg" alt="Alcor" width="112" /></p>

# Alcor

[English](README.md) · [中文](product/README.md) · [繁體中文（舊版）](docs/zh/README-Hant.md) · [日本語（旧版）](docs/ja/README.md)

Alcor is a personal assistant plugin for the official DeepSeek Harness (DSH) desktop app. It adds tasks, a calendar, bills, briefings and automation, with its own bear branding and sidebar. Use the top-left menu to switch between Alcor and the native DSH interface in the same window.

Both views share the same running host, profile, models, conversations, workspaces, configuration and plugin directory. Alcor installs through the standard plugin manager and leaves the official app, signature and updater intact. DSH can update independently; compatibility is checked for each supported release.

## A look inside

Alcor keeps its application and system groups; switching back restores the official DSH sidebar. The workspace named `shared-workspace` below is the same workspace in both views.

| Alcor | Official DSH |
| --- | --- |
| ![Alcor task page with application groups and the shared workspace](docs/images/alcor-shared-tasks.png) | ![Native DSH interface with the same shared workspace](docs/images/dsh-shared-workspace.png) |

These are real renderer captures from official DSH 0.2.2-rc.2 with Alcor 0.1.104 in a disposable test profile. All visible records are synthetic. See the [product guide](product/README.md#自动化) for the automation view.

## Desktop installation

In official DSH Desktop 0.2.2-rc.5, open **Plugins → Add Plugin**, enter `@starpickerr/dsh-alcor-secretary`, and enable it after installation. The [same 0.1.185 package](https://github.com/starpickerr/dsh-alcor-secretary/releases/tag/secretary-v0.1.185) supports Apple silicon Macs and Windows x64. No npm account or custom registry is needed.

If you have an older `@alcor/secretary` installation, disable it without uninstalling, restart DSH, and install the new package in the same profile. Check your bills, tasks and calendar before retiring the old entry.

Optional plugins have independent releases: [Apple Sync (macOS)](https://github.com/starpickerr/dsh-apple-sync/releases), [Email](https://github.com/starpickerr/dsh-email/releases) and [Fudan eLearning](https://github.com/starpickerr/dsh-fudan-elearning/releases). The [current installation and development guide](https://github.com/starpickerr/dsh-alcor-secretary/blob/develop/product/README.md) follows the development branch.

## Local development

Use Node.js 24.9 or later and Python 3.9 or later. Building the macOS helpers also requires the Xcode Command Line Tools. On macOS, run these commands from the repository root; Windows setup is in the [development guide](product/README.md#开发与打包).

```sh
npm ci --ignore-scripts
npm run product:build
npm test
npm run dev
```

The web preview uses a separate development profile and does not replace official desktop acceptance. To build the secretary plugin, run `npm run product:pack`; its `.tgz` is written to `.local/artifacts/`. Windows development setup and desktop checks are documented in the [product guide](product/README.md#开发与打包). School and mail bundles require the adjacent MCP repositories and pinned build dependencies; see the [connector guide](product/mcp-connections.md).

Native plugin sources live under `packages/`, build scripts under `scripts/product/`, and integration tests under `product/tests/`. The earlier standalone Python/Electron application is documented in the [legacy guide](docs/guide.md).

Run `make audit` for the complete current plugin build and test suite. Every applicable PR checks current plugin tests, builds and safety boundaries. Before merging or releasing, run Native CI manually on the exact candidate commit for complete native packages, frozen connector protocols and a temporary macOS Keychain; official Mac/Windows installation and upgrade acceptance require separate desktop evidence. Historical Python/Electron audits run weekly or manually with `make audit-legacy`, while relevant changes retain automatic Linux safety checks. See the [CI coverage map](docs/development/ci-coverage.md) for triggers, preserved coverage, verified results and the desktop installation gaps.

The [candidate evidence](docs/development/ci-coverage.md#候选验收记录) separates the verified `4c214748` CI results, the older Legacy audit and the equivalent product's Mac rc.1 installation. A fresh rc.1-to-rc.2 upgrade and Windows candidate installation remain unverified this round; CI success does not complete desktop acceptance.

## Source and license

Alcor is independently developed from [CowAgent](https://github.com/zhayujie/CowAgent) (formerly `chatgpt-on-wechat`) by zhayujie and contributors. It reuses the upstream Agent, model, tool, skill, memory, and messaging foundations, and adds desktop workflows plus shared business services for tasks, calendars, bills, briefings, and security management.

See [third-party notices](THIRD_PARTY_NOTICES.md) for source attribution and the [MIT license](LICENSE) for license terms.

## A note from the author

This is the first open-source project I completed on my own. Thanks to Codex and Cursor for help during development. There is still work to do; suggestions and bug reports through [Issues](https://github.com/starpickerr/dsh-alcor-secretary/issues) are welcome.
