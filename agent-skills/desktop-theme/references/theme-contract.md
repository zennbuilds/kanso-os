# Portable theme contract v1

The source is a JSON object with `schema: 1`, a lowercase `id` (letter first,
maximum 48 characters; digits, `_` and `-` allowed), a human `name`, a `source`
object and `palettes`. `source.author`, `source.license` and `source.wallpaper`
are nonempty strings. Record the actual wallpaper origin, license and generator
when applicable; mark user-owned files accurately instead of inventing a license.

`palettes` has exactly `light` and `dark`. Each contains exactly these opaque
`#RRGGBB` roles, in this semantic order:

| Role | Purpose |
| --- | --- |
| bg | Main background |
| surface | Cards, popups and terminal black |
| elevated | Raised controls and inactive borders |
| fg | Main text |
| fg-muted | Secondary text |
| primary | Focus, active border, accent and cursor |
| red | Errors and ANSI red |
| yellow | Warnings and ANSI yellow |
| green | Success and ANSI green |
| blue | Informational and ANSI blue |

Both `fg` and `fg-muted` need at least 4.5:1 contrast on `bg`, `surface` and
`elevated`. `primary` needs at least 3:1 on `bg`. Alpha colors, shell snippets,
network assets and arbitrary configuration directives are outside this schema.

Use `theme_engine.seed_palettes('#RRGGBB')` as a valid starting point, then refine
and validate. `compile_theme` converts an image to a real PNG and produces
palette TOML (`palette.toml`, `palette-light.toml`), Hyprland, Kitty and Rofi assets. The existing switcher derives the
native GTK-owned UI, Hyprlock, Hyprshell, Oh My Posh, Qt6ct and KDE/Dolphin assets.
GTK/portal mode and WhiteSur icons follow light/dark; arbitrary third-party GTK
internal widgets are not recolored. Neovim's existing built-in mappings remain
for old themes; generated themes publish a shared Neovim palette.

Compiled local themes live in `~/.local/state/kanso/themes/ID`; built-in
source themes are preserved. Compilation does not activate anything. Installation
publishes only the local theme directory. The switcher's `--dry-run` is read-only.
Live wallpaper video stays separate, with one still poster for lock/login assets.
Theme selection does not grant privilege or refresh root-owned login/boot assets.

Built-in theme directories may include `wp-light.png` / `wp-dark.png` (or `.jpg`)
for mode-specific stills. The switcher prefers the current mode's file and falls
back to the ordinary wallpaper. A theme-owned pair follows manual/automatic
appearance changes; a personally selected still or video is preserved until an
explicit wallpaper reset. The JSON compiler still accepts one fallback image;
keep additional mode assets and their provenance with the theme source.
