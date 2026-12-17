# Dot Spectrum (`dot_spectrum`)

Sister variant to `Dot Monochrome` sharing the same matte obsidian/mineral-paper
surfaces, `20px` squircle geometry, and `Doto` + `Inter` typography, paired with
a restrained multi-pastel semantic signal system (iris primary, mint battery,
sky network, butter highlights, coral alerts) and pastel-spectrum Hyprland
borders and companion orb.

- **Palettes & assets**: `theme.json` is the semantic palette source; palette TOML,
  Kitty, and Rofi assets are compiled via `scripts/theme_engine.py`. Hyprland
  borders (`hyprland.lua`, `hyprland-light.lua`) sweep smoothly across the
  pastel-spectrum stops.
- **Wallpapers**: [`wp.png`](wp.png) (dark) and [`wp-light.png`](wp-light.png)
  (light) are 4K pastel-mapped typographic ASCII renders derived from the same
  original chiaroscuro sculpture as `dot_mono`; see
  [wallpaper-prompt.txt](wallpaper-prompt.txt).
- **Fonts**: Bundled unmodified SIL OFL 1.1 `Doto` and `Inter` variable TTFs
  under [`fonts/`](fonts/README.md), registered privately in owned GTK
  processes.
- **Emblem**: [`emblem.svg`](emblem.svg) is an original `32×32` dot-matrix
  glyph badge tinted in the pastel spectrum palette.
