# Prebuilt `whitesur-icon-theme` Package (Option A)

This directory contains the reproducible Arch Linux `PKGBUILD` used to prebuild
a pinned binary `whitesur-icon-theme-*.pkg.tar.zst` package for the OS pacman
repository and ISO image.

## Why we package WhiteSur this way

1. **Omarchy-fast installs**: Installing `whitesur-icon-theme-git` from the AUR
   on an end user's machine clones git history and runs `./install.sh` over
   40,000+ icon files (~70+ seconds). Prebuilding once in CI and serving the
   `.pkg.tar.zst` from your OS pacman repo (or baking it directly into the ISO)
   reduces install time to ~1-2 seconds (`0s` in an ISO) with zero AUR helper
   needed.
2. **Clean GPL-3.0 compliance**:
   - Upstream [WhiteSur-icon-theme](https://github.com/vinceliuice/WhiteSur-icon-theme)
     is licensed under **GPL-3.0-only**.
   - Zero WhiteSur SVG files are copied into the main desktop repository. At
     runtime, `scripts/render_icon_theme.py` tints the installed
     `/usr/share/icons/WhiteSur` package and overlays our own original SVGs from
     `assets/icons/kanso-dot-src/` (`dolphin`, `books`, `openclaw`, and bar glyphs).
   - Shipping `whitesur-icon-theme` as a separate package alongside your desktop
     packages in an ISO or pacman repo is **mere aggregation** under GPL-3.0, so
     the rest of the OS repository keeps complete licensing independence.
   - Unlike the AUR `-git` package, this `PKGBUILD` explicitly installs
     upstream's `COPYING` to `/usr/share/licenses/whitesur-icon-theme/COPYING`
     and pins an exact upstream release commit.

## Building in CI / clean chroot

```sh
cd packaging/whitesur-icon-theme
makepkg -s --noconfirm
```

Publish the resulting `whitesur-icon-theme-*-any.pkg.tar.zst` (plus signature)
to your OS pacman repository or include it in your ISO package list, and keep
this `PKGBUILD` (and upstream source reference) publicly available alongside
releases.
