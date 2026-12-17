<div align="center">

<img src="assets/brand/kanso-logo.svg" alt="Kanso OS" width="72" height="72" />

# Kanso OS

**A calm, fast Linux desktop designed to feel cohesive, effortless, and genuinely fun to use.**

[![CI](https://github.com/zennbuilds/kanso-os/actions/workflows/checks.yml/badge.svg)](https://github.com/zennbuilds/kanso-os/actions/workflows/checks.yml)
[![Download Beta ISO](https://img.shields.io/badge/Download-0.1.0--beta.1%20ISO-00a896)](https://kanso-os.pages.dev/#download)
[![Website & Wiki](https://img.shields.io/badge/Website_%26_Wiki-kanso--os.pages.dev-1f2937)](https://kanso-os.pages.dev)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)

<br />

[![Watch the Kanso OS launch film](assets/media/kanso-os-launch-poster.png)](https://kanso-os.pages.dev/#film)

[Watch the launch film](https://kanso-os.pages.dev/#film) · [Wiki](https://kanso-os.pages.dev) · [Report a bug](https://github.com/zennbuilds/kanso-os/issues/new?template=bug_report.md) · [Discussions](https://github.com/zennbuilds/kanso-os/discussions)

</div>

---

## Why Kanso OS

- **Feels like one system, not a pile of parts**: Shell, Settings, Store, notifications, lock screen, boot splash, and wallpapers share one visual language that adapts cleanly across themes and light/dark modes.
- **Fast, quiet, and yours**: Zero ads, zero telemetry, zero bloatware. Tiling and keyboard shortcuts are there when you want speed; mouse, trackpad, and graphical Settings are there whenever you don't.
- **Real Settings & Store**: Manage displays, Wi-Fi, Bluetooth, audio, power, backups, apps, local voice/AI tools, and system updates from clear graphical apps instead of editing config files.
- **Safe, snapshot-backed updates**: Updates run pre-flight space, power, and signature checks, take an automatic bootable rollback snapshot before changing packages, and verify boot integrity before you restart.
- **Try Live or Install**: Boot into a full live desktop without touching your drives, or install directly from the ISO. Supports both UEFI and legacy BIOS.
- **Built for power users and automation**: One clean `kanso` CLI (`--json` supported) for inspecting status, running health checks, switching themes, and managing apps or updates.

```bash
kanso status                        # Version, active theme/mode, paths, services
kanso doctor                        # Check themes, icons, preferences & configs
kanso theme list                    # List built-in and custom themes
kanso theme set sea_glass --mode dark
kanso update --check                # Check signed system updates
```

---

## Trying & Installing

Guides, shortcuts, and troubleshooting live on the **Kanso OS Wiki** at **[kanso-os.pages.dev](https://kanso-os.pages.dev)**.

1. [Download the x86_64 ISO and verify its SHA-256 checksum](https://kanso-os.pages.dev/#download).
2. Disable Secure Boot in firmware and test in a VM or spare machine first while in beta.
3. Boot the ISO and choose **Try Kanso Live** to explore without commitment, or run **Install Kanso OS**.

Installed systems verify signed `[kanso]` updates automatically using [`kanso.asc`](kanso.asc) and the [`x86_64/`](x86_64/) package index.

---

## Contributing

```bash
make help                           # List developer commands
make wallpapers                     # Fetch curated 4K wallpapers (SHA-256 verified)
make test TEST=test_kanso_cli.py    # Run a targeted test module
make release-check                  # Validate version, changelog & settings schema
make check                          # Full isolated Arch validation (Docker)
make check-local                    # Full validation directly on Arch Linux
```

- **Contributors**: Start with [CONTRIBUTING.md](CONTRIBUTING.md).
- **AI agents**: Start with [AGENTS.md](AGENTS.md) and `.agents/skills/`.
- **Security**: Report vulnerabilities privately per [SECURITY.md](SECURITY.md).
- **Licensing**: MIT for original Kanso code ([LICENSE](LICENSE)); see [LICENSING.md](LICENSING.md) for font, icon, wallpaper, and third-party notices.
