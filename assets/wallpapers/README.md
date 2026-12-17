# Curated Original Wallpapers (`Super + W` Default)

This folder is the default gallery opened by the `Super + W` wallpaper picker
(`scripts/switch_wallpaper.sh`). Every image in this directory is an original
creation. See the [wallpaper provenance notes](RELEASE_WALLPAPERS.md) for generation
details and release status.

See the [4K status and processing notes](4K.md) and [per-file inventory](quality.csv).

## Included sets
- **Dot — Prism (4K ASCII)**: `dot-prism-monochrome-{dark,light}.png`, `dot-prism-spectrum-{dark,light}.png`
- **Dot — Ferrofluid (4K ASCII)**: `dot-ferrofluid-monochrome-{dark,light}.png`, `dot-ferrofluid-spectrum-{dark,light}.png`
- **Y2K — Orbital Chrome**: `y2k-orbital-{dark,light}.png` (defaults) and `y2k-orbital-v2-{dark,light}.png`.
- **Sea Glass**: the Platform light and dark defaults, plus the Tidal and Coastal pairs. [Artwork provenance](../../themes/sea_glass/wallpaper-prompt.txt)
- **Cloudscape & Cloud Ink**: `cloudscape-{dark,light}.png`, `cloud-ink-scroll-{dark,light}.png`
- **Cloudscape Halftone**: `cloudscape-halftone-{day,night}.png`. [Artwork provenance](../../themes/cloud/wallpaper-prompt.txt)
- **Flex**: `flex-onboarding-{dark,light}.png` (starter).
- **Catppuccin**: Terraces Cloudy (default), Terraces Clear, and Balcony. Ceramic is in the general gallery.

The Dot Prism `*-live.webp` variants animate the authored ASCII artwork with an
orbiting accent. They are separate from the still defaults and can be
reproduced with [the loop renderer](../../scripts/render_dot_wallpaper_loops.py).

## Generating / adding new wallpapers
See `WALLPAPER_PROMPTS.txt` in this folder for copy-paste Dark & Light image
generation prompts for **Catppuccin**, **Flex**, **Y2K**, and **Sea Glass**.
Drop newly generated finals (and upcoming **Cloud** theme wallpapers) here and
`Super + W` will pick them up automatically.
