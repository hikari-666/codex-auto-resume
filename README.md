<p align="center"><img src="codex_resume/static/icon.svg" width="80" alt="Upstream Codex Auto Resume icon"></p>

# Codex Auto Resume · Personal customization source showcase

**Source showcase only.** This is hikari-666's personal customization record of [progressrdx/codex-auto-resume](https://github.com/progressrdx/codex-auto-resume). It preserves local changes for future manual comparison with upstream. This fork is not a distribution project and provides no installer, download package, or automatic update workflow.

[简体中文](README.zh-CN.md) · [Customizations](#preserved-customizations) · [Windows source references](examples/windows/README.md) · [MIT license](LICENSE)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/relay-dark.webp">
  <img src="docs/assets/relay-light.webp" alt="Codex Relay dashboard with separate five-hour and weekly quota cards and two sample tasks">
</picture>

**Liquid Glass dashboard** · [Light](docs/assets/relay-light.webp) · [Dark](docs/assets/relay-dark.webp) · Both previews use synthetic tasks and quota data.

The top bar keeps the theme picker and task count together. The five-hour and weekly cards show remaining quota and reset times separately. The glass surfaces use local CSS and inline SVG. Browsers without backdrop blur use solid panels. Reduced motion, reduced transparency and forced colors are supported where the browser exposes those preferences.

> **Compatibility update on 2026-12-07:** App `26.1201.5006.0` runs CLI `0.174.0-alpha.17` from its user-cache installation again. The bridge now supports both packaged and App-owned relocated engines, retaining process and package verification. The console periodically refreshes its selected engine after App updates. This update was checked with real read-only connections and a running chat; no new test message was sent.

> **Windows compatibility checked on 2026-12-02:** Codex App `26.1120.6357.0` no longer exposes the old `codex-ipc` channel. This fork now connects to the App-owned `codex-app-tools` bridge for live checks and original-chat delivery. The user has confirmed automatic delivery in an actual quota-recovery scenario; the supplied screenshot shows `继续，并且不要重复已完成步骤` in the original chat. This verifies message delivery, without establishing downstream task completion or exact delivery timing. The watcher still requires matching structured quota-failure evidence and a fresh quota read before sending. See the [local compatibility and optimization record](docs/local-customization-status.md).

## Snapshot scope

Starting a watcher reads quota in the background without opening a chat. Reset scheduling uses the five-hour window by default and switches to the weekly window only when its remaining quota is zero. Window identity comes from its duration; both windows and live task safeguards are still rechecked before delivery.

Existing upstream source, launchers, tests, and useful behavior are preserved. Customizations focus on Windows background windows, dashboard access, and recent conversation selection. Installation, update, download, and promotional entry points have been removed from this page.

This repository uses `e5cc1a8` (upstream v0.3.6) as its base. The local customization originated on v0.3.5 and was later upgraded to v0.3.6 while preserving it. Subsequent fixes cover packaged-engine discovery, avoiding conversation popups when the channel is missing, and accurate compatibility status. Reviewable source and sanitized scripts are stored here; personal runtime configuration and state remain on the computer. Future updates remain manual comparisons, without an automatic updater.

## Preserved customizations

| Customization | Existing behavior | Source |
| --- | --- | --- |
| Hidden Windows child processes | `CREATE_NO_WINDOW` for version discovery, read-only App queries, notifications, and Web command calls reduces background console flashes | `codex_resume/runtime.py`, `app.py`, `rpc.py`, `__main__.py`, `web.py` |
| Recent conversation selection | Show the 10 most recently updated conversations by default; expand all; search the full list while retaining the archive filter | `codex_resume/static/app.js`, `index.html` |
| Faster lists and live checks | Read display metadata through the official index; check one native App chat independently of the list connection | `codex_resume/tasks.py`, `web.py` |
| Dashboard after Windows login | The existing local scheduled task starts the Web service without a console window; no conversation is automatically enrolled | [Windows source references](examples/windows/README.md) |
| Desktop entry and automatic connection | Validate a running service and open the browser directly; retain the PowerShell startup fallback without a console window | `examples/windows/web-control.ps1`, `web-open.vbs` |
| Liquid Glass dashboard | Follow the system or choose Light or Dark from the top bar. This preference stays in the current browser. | [Layout](codex_resume/static/index.html) · [Styles](codex_resume/static/style.css) |
| Enrollment feedback | The dialog can close once the new watcher confirms its process ID and lock. Quota checks continue in the background. | `codex_resume/__main__.py`, `static/app.js` |
| Matching desktop icon | Use the upstream dashboard icon style for the desktop entry | [ICO asset](docs/assets/relay.ico) |

Windows examples preserve the existing local scripts with sanitized paths. They contain no installer or task registration. Private task definitions, shortcut files, and runtime data are excluded. See the [script notes and limitations](examples/windows/README.md).

## Preserved upstream behavior and boundaries

- The Web dashboard and CLI retain the same guarded entry point. Python runtime logic uses the standard library.
- Each monitored task requires explicit selection of its exact UUID and a state check. Continuation waits for actual usage windows to reset and stays in the original conversation.
- After quota recovery is confirmed, wait 15 seconds and revalidate before choosing one of the two short continuation prompts. Healthy online operation targets delivery within one minute of recovery; disconnects or failed checks defer sending.
- Each enrollment gets a fresh budget of one resume by default; historical attempts do not consume it. Cancellation, process locks, and historical deduplication remain. Uncertain delivery stops automation without resending.
- Task and permission checks remain. Approval requests, user input, normal completion, other errors, and missing required state do not trigger automatic continuation.
- The Web server remains bound to `127.0.0.1` with a fresh random credential per run. No account switching, paid/reset workarounds, automatic approvals, or enrollment of every unfinished conversation was added.
- macOS source is preserved; local Windows checks do not establish macOS compatibility. The upstream [desktop](docs/latest-compatibility-check.md) and [Windows](docs/windows-compatibility.md) compatibility notes remain historical records, not current guarantees.

Closing a browser does not stop a watcher. Starting the dashboard at login does not automatically restore all monitoring. The computer must remain logged in, online, and awake; sleep, hibernation, or loss of power prevents a guarantee of immediate continuation.

## Source map

| Location | Purpose |
| --- | --- |
| `codex_resume/` | Runtime logic and customized dashboard |
| `resume`, `resume.cmd`, `resume.ps1` | Preserved original launchers |
| `.agents/skills/codex-auto-resume/`, `AGENTS.md` | Existing operating and development boundaries |
| `examples/windows/` | Sanitized local launch script references, not installers |
| `tests/`, `.github/workflows/ci.yml` | Isolated checks without real business tasks or Release publishing |
| `docs/`, `CHANGELOG.md`, `RELEASE_PLAN.md` | Assets and preserved upstream history, not a release plan for this fork |

## Offline checks

Development checks from the source directory:

```text
python -m unittest discover -s tests -v
node --test tests/test_ui.cjs
node --check codex_resume/static/app.js
python scripts/verify_release.py
```

These checks use fake App services, temporary databases, and loopback HTTP. They do not send continuation messages to real tasks. Syntax checks and isolated tests do not establish a successful real quota-reset cycle. Local deployment uses a separate backup, service restart, and read-only verification; changing monitoring, login startup, or Codex configuration is not a substitute for verification.

## Attribution, assets, and license

- Original project and author: [progressrdx/codex-auto-resume](https://github.com/progressrdx/codex-auto-resume), progressrdx. Original commit history and the copyright notice in [MIT LICENSE](LICENSE) are preserved.
- Fork customization maintainer: hikari-666. Custom changes use the same MIT license.
- The dashboard adapts the layered surfaces and edge highlights from [dpawlikowski/liquid-glass](https://github.com/dpawlikowski/liquid-glass) under its [MIT license](docs/liquid-glass-LICENSE.txt). SVG refraction is limited to the decorative lens. No external scripts or runtime packages are required.
- Custom contributions include original-chat integration with the newer Windows App, a 15-second wait and randomized continuation text after quota recovery, separate resume budgets for each enrollment (one attempt by default), faster conversation lists and live checks, and Windows background execution and desktop-entry improvements.
- `codex_resume/static/icon.svg` and `docs/assets/dashboard.png` come from upstream. 
- `docs/assets/relay.ico` was converted from the upstream SVG for the desktop icon reference, with the same source and license.
- Third-party notice: Codex, ChatGPT, and the CLI and tools bridge bundled with the Codex App are OpenAI products. This fork is an unofficial, personally maintained integration tool. The repository contains local integration code, not the Codex App, its bundled CLI, or the official tools-bridge implementation. Third-party product licenses and terms are separate from this repository's MIT license.
- Local credentials, account passwords, conversations, real task UUIDs, runtime logs, state databases, and personal configuration are excluded. Runtime connection credentials remain in the protected local environment.
