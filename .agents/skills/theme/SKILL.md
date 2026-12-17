---
name: theme
description: Create or modify a Kanso OS theme with light/dark palettes, contrast checks, and wallpaper compilation.
---

# Kanso OS Themes

Build themes through the deterministic compiler (`scripts/theme_engine.py`) rather than hand-editing generated config files.

## Theme schema (`theme.json`)

- `schema`: `1`
- `id`: lowercase identifier (letter first, max 48 chars; digits, `_`, `-` allowed)
- `name`: human-readable label
- `source`: `{ "author", "license", "wallpaper" }` (non-empty strings; record accurate provenance)
- `palettes`: both `light` and `dark`, each defining these opaque `#RRGGBB` keys:
  - `bg`, `surface`, `elevated`
  - `fg`, `fg-muted` (>= 4.5:1 contrast against `bg`, `surface`, and `elevated`)
  - `primary` (>= 3:1 contrast against `bg`)
  - `red`, `yellow`, `green`, `blue`

Use `theme_engine.seed_palettes('#RRGGBB')` as a starting point, then refine and validate.

## Workflow

```bash
# Validate theme.json schema and WCAG contrast ratios
python3 scripts/theme_engine.py validate /path/to/theme.json

# Compile into a new preview directory (generates palette*.toml, Hyprland, Kitty)
python3 scripts/theme_engine.py compile /path/to/theme.json /path/to/wallpaper.png /path/to/out-dir

# Install a custom user theme into ~/.local/state/kanso/themes/<id>/
python3 scripts/theme_engine.py install /path/to/theme.json /path/to/wallpaper.png

# Dry-run and activate on a live system
kanso theme set <id> --mode dark --dry-run
kanso theme set <id> --mode dark
```

## Rules

- Custom user themes live in `~/.local/state/kanso/themes/<id>/` and are auto-discovered alongside built-in themes in `/usr/share/kanso/themes/`.
- Fix contrast or syntax errors in `theme.json` / `palette*.toml` — never patch generated `~/.local/state/kanso/*` files to hide a compiler error.
- Built-in theme folders may include `wp-dark.png` and `wp-light.png` (as relative symlinks to `../../assets/wallpapers/` when shared with the gallery).
- A theme change never grants root privilege or modifies boot/login assets.
