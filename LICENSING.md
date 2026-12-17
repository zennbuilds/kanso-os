# Kanso OS Licensing

The [MIT License](LICENSE) covers original Kanso OS software, scripts, packaging, `native/shell`, `native/material`, and documentation in this repository. Keep its copyright and permission notice with copies or substantial portions. Built ISO images include many separately licensed upstream Arch Linux and open-source components; the MIT license does not override third-party component licenses.

## Artwork, Icons, and Fonts

- **Kanso wallpapers**: Cleared Kanso wallpapers under `assets/wallpapers/` and `themes/` are documented with generation notes and hashes in [assets/wallpapers/RELEASE_WALLPAPERS.md](assets/wallpapers/RELEASE_WALLPAPERS.md) and [assets/wallpapers/quality.csv](assets/wallpapers/quality.csv).
- **Kanso branding**: The Kanso OS name, logos, and marks under `assets/brand/` are project branding; please avoid implying official endorsement in forks or derivatives.
- **Bundled fonts**: Fonts under `themes/*/fonts/` carry their own open licenses (such as SIL OFL 1.1 `OFL.txt`) beside each font file. Preserve those license files in any redistribution.
- **Third-party icons**: Fluent and Phosphor shell icons retain their upstream MIT/NOTICE files under [assets/shell/icons/licenses/](assets/shell/icons/licenses/) and provenance in `assets/shell/icons/fluent-sources.json`. Optional WhiteSur icon packaging (`packaging/whitesur-icon-theme/`) is GPL-3.0-only and keeps upstream `COPYING` verbatim.

## Preparing a Distribution

- Install applicable license texts and notices under `/usr/share/licenses/<package>/`.
- Keep the Rust shell's dependency notices (`packaging/kanso/kanso-shell/THIRD-PARTY.txt`) with distributed binaries. `kanso-shell` uses `wayland-protocols-hyprland` under LGPL-3.0-only; preserve the corresponding source and rebuild instructions per [LGPLv3 section 4](https://spdx.org/licenses/LGPL-3.0-only.html).
- For any ISO or offline mirror redistribution, preserve corresponding sources/notices for GPL/LGPL upstream packages as required by their respective licenses.
