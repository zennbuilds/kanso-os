---
name: desktop-theme
description: Create or revise a coordinated theme for this Arch/Hyprland desktop, with light and dark palettes, wallpaper provenance, contrast validation and native application previews.
---

Create a complete theme through the desktop's shared compiler. The same contract
applies to every coding agent; keep agent-specific discovery outside this skill.

Locate the desktop source supplied by the user or registered at
`~/.local/share/kanso/source`. Follow its `AGENTS.md` (worktree isolation,
private-development boundaries, and `docs/THEMES.md` when changing switcher or
picker behavior) without pre-reading unrelated docs. Preserve the user's
existing preferences and unrelated applications.

Read [the theme contract](references/theme-contract.md) before creating assets.
Use an original or user-supplied wallpaper and record its actual provenance.
A locally generated palette does not grant rights to redistribute its wallpaper.

Author `theme.json` with both palettes, then run the deterministic compiler:

```sh
python scripts/theme_engine.py validate /path/to/theme.json
python scripts/theme_engine.py compile /path/to/theme.json /path/to/wallpaper.png /path/to/new-preview-directory
```

Run these commands from the desktop source. The destination must not already
exist. Inspect both mode palettes and render the generated `palette*.toml` files through
the existing Hyprlock, Qt, KDE, Hyprshell and prompt renderers. Fix contrast or
syntax failures in the theme source. Never patch generated user config files to
hide a compiler error. Keep the semantic roles consistent across both modes.

For a wallpaper-derived request, use `flex_document` from `theme_engine` or the
Flex preview in Settings. Matugen is optional; use its isolated dry-run adapter
rather than executing the user's Matugen templates or hooks.

Present the light/dark preview, application coverage and wallpaper source. If
theme installation/activation is requested, install with `theme_engine.py install`
and run `scripts/switch_theme.sh --dry-run --mode light THEME_ID` and the dark
variant first. Then activate through the same switcher; use `--reset-wallpaper` when replacing
an already-active theme’s wallpaper. A theme request does not
authorize changing host services, publishing login assets or loading compositor
plugins. Use the repository's VM workflow for native acceptance.

Report the source files, checks, actual visual evidence and untested applications.
Do not promise arbitrary third-party app theming or universal agent discovery.
