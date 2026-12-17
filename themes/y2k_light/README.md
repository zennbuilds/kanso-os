# Y2K Futurism V2

Liquid chrome, cyan acrylic and blue reflections, with pearl daylight and
midnight-blue night palettes. Curved static reflections, fine silver edges, glossy
controls and ordinary compositor gradient borders carry the material across the
bar, device panels, notifications, launcher, Settings, wallpaper picker, Speech
HUD and window switcher. No animation loop, new package or compositor plugin.
Existing palette adapters cover Kitty, Rofi, Hyprlock, Qt/KDE, prompt and Neovim.

`theme.json` is the semantic palette source; its app assets were created through
`theme_engine.compile_theme`. Hyprland has an intentionally authored chrome frame.
[`wp.png`](wp.png) is night; [`wp-light.png`](wp-light.png) is the same scene in
daylight. The standard appearance toggle/scheduler selects them when the theme background is in use.
Choosing a personal still/video preserves it across mode changes. Reapplying with
`--reset-wallpaper` returns to the mode's theme image.

Both images are original built-in image_gen outputs, with no living beings.
Day is a lighting edit of night; exact prompts are in
[wallpaper-prompt.txt](wallpaper-prompt.txt).
4K was requested, but the tool returned 1672×941 for each. These are the original
pixels, without an upscale. Distribution licensing remains undecided with the
project. Root-owned login/boot artwork follows only after its explicit refresh.

The historical V1 design is preserved in git history and the `codex/y2k-futurism-theme` branch at
`42aa937`. Y2K Light is selected with `y2k_light`.

`typography` in theme.json supplies a readable Exo 2 body face and Audiowide
for display headings and the full top bar. The gentle heading slant is CSS, not a
modified font. The owned GTK apps register bundled TTFs privately through
Fontconfig, then refresh Pango. No font downloads at runtime or global font
installation. Other themes fall back to Sans 11. Bar settings can opt out with
an explicit personal font. Unsupported glyphs fall back through Pango’s normal
font selection; Kitty, other third-party apps and Hyprlock keep their fonts.
See [font notices](fonts/README.md) for sources, hashes and redistribution terms.

`emblem.svg` is original editable artwork: two spare, swept chrome ribbons
with an open center, two paths, one gradient and no filters,
embedded bitmaps, text glyphs or external resources. Colored Gio.FileIcon keeps
its metallic shading. Theme emblem is the default; explicit built-in symbols or
personal files take precedence. Inspect at 20/24/28/32/40 pixels on both palettes,
then in the native bar: large-size SVG correctness alone is insufficient.

The bar’s workspace numbers, center title/media, CPU readout and clock use the
display face. Battery inlaid numbers retain their own fitted font; beside-mode
battery labels use Exo 2. A personal bar font still overrides the theme choice.

Daylight uses a soft diagonal beam and an upper-right reflection. Night uses a
short reflection along the upper edge, leaving the pane clear of broad beams.
Both are painted as static gradients. The status glyphs use the
existing silhouettes with a restrained chrome fill; mode-specific SVGs preserve
contrast without changing warning/charge colors. See [icon details](icons/README.md).

Display headings and the bar's status glyphs/text use a small GTK foreground
inlay (`scripts/shell_inlay.py`): blue/mint faces, a fine upper edge and contact
shadow borrow their tint from a blurred sample of the current wallpaper.
Pointer movement adds a localized glint to nearby glyphs; reduced motion keeps
the static finish. Day bar pills are pale translucent acrylic with darker ink;
night keeps its deep blue glass. Bar transparency still follows its existing
setting, including the opaque option. No idle frame loop is added.

These remain native GTK labels/images, so personal fonts, text measurement,
ellipsizing, accessibility and input are preserved. Launcher artwork, album art,
battery numerals and ordinary reading text retain their own rendering. Minimal,
other themes and GTK older than 4.10 use their normal foreground. Wallpaper tint
is a low-resolution still-image sample, not live window reflection/refraction;
future live wallpapers are outside this implementation.
