# Dot Monochrome (`dot_mono`)

Tactile matte hardware minimalism in obsidian dark and cool mineral-paper light,
paired with heavy dot-matrix telemetry typography (`Doto`), geometric sans body
copy (`Inter`), high-contrast monochrome inversion on active pills/controls, and
a sparing signal-red telemetry accent (`#e02424` dark / `#c9181f` light).

Replaces the legacy `monochrome` built-in theme (`monochrome` remains accepted
as a compatibility alias in `scripts/switch_theme.sh`).

- **Palettes & assets**: `theme.json` is the semantic palette source; palette TOML,
  Kitty, and Rofi assets are compiled via `scripts/theme_engine.py`. Hyprland
  borders (`hyprland.lua`, `hyprland-light.lua`) use crisp `2px` hairline frames
  and `20px` squircle rounding.
- **Wallpapers**: [`wp.png`](wp.png) (dark) and [`wp-light.png`](wp-light.png)
  (light) are 4K monochrome typographic ASCII renders derived from an original
  chiaroscuro studio sculpture; see [wallpaper-prompt.txt](wallpaper-prompt.txt).
- **Fonts**: Bundled unmodified SIL OFL 1.1 `Doto` and `Inter` variable TTFs
  under [`fonts/`](fonts/README.md), registered privately in owned GTK
  processes.
- **Emblem**: [`emblem.svg`](emblem.svg) is an original `32×32` dot-matrix
  glyph badge with a signal-red upper-right telemetry dot.
