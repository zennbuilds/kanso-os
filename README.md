<div align="center">

<img src="assets/brand/kanso-logo.svg" alt="Kanso OS" width="76" height="76" />

# Kanso OS

**A cohesive Arch Linux + Hyprland desktop built with a native Rust/GTK4 shell, integrated Settings, a graphical Store, and a unified theme compiler.**

[![CI](https://github.com/zennbuilds/kanso-os/actions/workflows/checks.yml/badge.svg)](https://github.com/zennbuilds/kanso-os/actions/workflows/checks.yml)
[![Download Beta ISO](https://img.shields.io/badge/Download-0.1.0--beta.1%20ISO-00a896)](https://kanso-os.pages.dev/#download)
[![Website & Wiki](https://img.shields.io/badge/Website_%26_Wiki-kanso--os.pages.dev-1f2937)](https://kanso-os.pages.dev)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)

<br />

[![Watch the Kanso OS launch film](assets/media/kanso-os-launch-poster.png)](https://kanso-os.pages.dev/#film)

[Watch the 47-second launch film](https://kanso-os.pages.dev/#film) · [User Wiki](https://kanso-os.pages.dev) · [Beta Guide](docs/BETA.md) · [Report a bug](https://github.com/zennbuilds/kanso-os/issues/new?template=bug_report.md) · [Discussions](https://github.com/zennbuilds/kanso-os/discussions)

</div>

---

## What makes Kanso OS different

- **Native Rust + GTK4 Shell (`kanso-shell`)**: Top/edge bar, workspace pill strip, quick controls, notifications, native screenshots with OCR Live Text, visual window switcher, lock/power overlays, and an optional desktop companion.
- **Integrated GTK4 Settings (`kanso-settings`)**: Searchable control center for Network (Wi-Fi/VPN/DNS), Bluetooth, per-app Sound, Displays (with a 20-second revert guard), Appearance, Keyboard & Mouse (interactive shortcut recorder), Power & Smart Charging, Backups, Agent Access, and System Updates — backed by a versioned, lossless, auto-backing-up schema migration engine.
- **Graphical Store & Signed Updates (`kanso-store`)**: Curated Arch packages, agent harnesses, and local AI models with unified `pacman` updates verified by the signed `[kanso]` repository (`kanso.asc` + `x86_64/`).
- **One Coordinated Theme Compiler**: Switch themes, light/dark modes, sunrise/sunset scheduling, wallpapers, and live icon tinting across Hyprland, `kanso-shell`, GTK4, Qt6/Dolphin, Kitty, Rofi, Neovim, Oh My Posh, and Hyprlock in one step.
- **Offline Btrfs + Limine Installer**: Boot **Try Kanso Live** in RAM without touching local disks, or install onto compressed Btrfs subvolumes (`@`, `@home`, `@snapshots`, `@factory`) with optional LUKS2 encryption and bootable Limine snapshots (UEFI and BIOS).
- **Built for Humans and AI Agents**: Strict separation between read-only packaged OS assets (`/usr/share/kanso`), user preferences (`~/.config/kanso/preferences.json`), and custom user themes (`~/.local/state/kanso/themes/`), exposed through a single JSON-capable `kanso` CLI and MCP tools.

---

## One Unified CLI (`kanso`)

Inspect, diagnose, theme, and update a live Kanso OS desktop from one discoverable command — every inspection subcommand supports `--json` for scripts and AI agents:

```bash
kanso status --json                 # Version, active theme/mode, paths, user services
kanso doctor --json                 # Audit themes, GTK icons, preferences schema & configs
kanso theme list                    # List built-in and custom ~/.local/state/kanso/themes/
kanso theme set sea_glass --mode dark
kanso theme toggle                  # Switch between dark and light mode
kanso list --harnesses              # Curated apps, CLI/desktop agent harnesses & AI models
kanso update --check                # Check official Kanso + Arch pacman updates
```

---

## Built-in Themes

| Theme ID | Name | Character |
| :--- | :--- | :--- |
| `sea_glass` | Sea Glass | Default translucent sea-glass surfaces (dark & light) |
| `dot_mono` | Dot Monochrome | Minimalist high-contrast monochrome with dot typography |
| `dot_spectrum` | Dot Spectrum | Dot geometry with chromatic accents |
| `catpuccin_mocha` | Catppuccin Mocha | Warm dark pastel palette |
| `catppuccin_macchiato` | Catppuccin Macchiato | Medium-dark pastel variant |
| `catppuccin_frappe` | Catppuccin Frappé | Soft muted pastel variant |
| `cloud` | Cloud Real | Atmospheric soft cloud palette with custom audio cues |
| `cloud_ink` | Cloud Ink | Editorial ink-on-paper cloud variant |
| `y2k` | Y2K Max | Glossy retro-futuristic glass & chrome |
| `y2k_light` | Y2K Light | Bright Y2K variant |
| `y2k_air` | Y2K Air | Light airy glass variant |

Custom themes live in `~/.local/state/kanso/themes/<id>/` and are auto-discovered by both the Theme Picker and `kanso theme list`. See [docs/THEMES.md](docs/THEMES.md) and [agent-skills/desktop-theme/SKILL.md](agent-skills/desktop-theme/SKILL.md).

---

## Trying & Installing

User guides, installation walkthroughs, dual-boot steps, and troubleshooting live in the **Kanso OS User Wiki** at **[kanso-os.pages.dev](https://kanso-os.pages.dev)**.

1. [Download the latest x86_64 ISO and verify its SHA-256](https://kanso-os.pages.dev/#download).
2. Review [docs/BETA.md](docs/BETA.md) and [docs/INSTALLER.md](docs/INSTALLER.md) (disable Secure Boot in firmware; test in a VM or spare machine first).
3. Boot the ISO and choose **Try Kanso Live** to test in RAM, or run **Install Kanso OS**.

### Signed Pacman Channel
Installed systems verify `[kanso]` updates automatically via `pacman` (`SigLevel = Required TrustedOnly`):
- Public GPG key: [`kanso.asc`](kanso.asc)
- Signed package index: [`x86_64/`](x86_64/)
- Signed package archives (`.pkg.tar.zst` + `.sig`): served from GitHub Releases (`CacheServer` in [`iso/pacman.conf`](iso/pacman.conf))

---

## Repository Architecture

```text
kanso-os/
├── native/          # Rust/GTK4 shell (kanso-shell) & C++ Hyprland plugin (kanso-material)
├── scripts/         # Python GTK4 apps (Settings, Store, Welcome, menus), CLI & theme renderers
├── configs/         # Default user configs (hypr, kanso, kitty, nvim, rofi, zsh, ...)
├── system/          # System boot, login & power tuning assets (greeter, plymouth, tuned)
├── themes/          # Built-in coordinated themes (palettes, wallpapers, OFL fonts, icons)
├── settings/        # Factory defaults & shortcuts schema (defaults.json)
├── catalog/         # Kanso Store curated apps, agent harnesses & local AI models
├── packaging/       # Arch PKGBUILD suite (kanso-meta, kanso-shell, kanso-settings, ...)
├── iso/             # Offline Btrfs + Limine installer & ArchISO builder
├── packages/        # Package manifests & pinned runtime descriptors
├── assets/          # Brand marks, store tiles, shell icons & cleared wallpapers
├── agent-skills/    # Portable skills for live-desktop agents & contributors
├── tests/           # Automated Python unit & integration test suite (920+ tests)
├── docs/            # Engineering architecture, development, themes, installer & release specs
├── vendor/          # Vendored Rust crate (hyprshell-windows-lib)
├── x86_64/          # Signed [kanso] pacman repository index
└── AGENTS.md        # Definitive guide for live-system & cloud workspace AI agents
```

---

## Contributing & Cloud Workspaces

Kanso OS works out of the box in **cloud coding workspaces** (Codex, Antigravity, GitHub Codespaces) and local Linux clones — no KVM VM or host desktop access is required.

```bash
make help                                    # List all developer commands
make test TEST=test_kanso_cli.py             # Fast targeted test run
make release-check                           # Validate VERSION, CHANGELOG.md & schema migrations
make check                                   # Full isolated Arch CI gate in Docker
make check-local                             # Full gate directly on Arch Linux
```

- **AI agents**: Start with [AGENTS.md](AGENTS.md).
- **Contributors**: Start with [CONTRIBUTING.md](CONTRIBUTING.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), and [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
- **Security**: Report vulnerabilities privately per [SECURITY.md](SECURITY.md).
- **Licensing**: MIT for original Kanso code and docs ([LICENSE](LICENSE)); see [LICENSING.md](LICENSING.md) for artwork, font, and third-party notices.
