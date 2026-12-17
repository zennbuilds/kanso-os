# Flex and portable theme authoring

Open Settings → Appearance → Background and select **Create from image**
under **Flex theme**. Preview both palettes, then select **Apply**. The built-in generator extracts an accent locally with Pillow.
An optional accent override accepts `#RRGGBB`. Matugen is an alternate generator:
install it through Kanso Store or your package manager (`matugen`).
The adapter uses an empty private config and dry-run, never the user's templates,
hooks or wallpaper setter. Matugen 4's role-oriented JSON and older
scheme-oriented output are mapped into the same strict theme schema.

Flex follows subsequent wallpaper selections. Video selection derives its
palette from a poster frame. Compiled local palettes and original provenance
live under `~/.local/state/kanso/themes/`. Built-in theme sources and
tracked preferences remain in their existing locations. Changing wallpaper while
Flex is active recompiles both modes; ordinary themes keep their palette. Light/dark changes within the same theme
preserve personally selected backgrounds and active video. Themes can provide
`wp-light.png` / `wp-dark.png` (or `.jpg`) ahead of their ordinary fallback
`wp.png` / `wp.jpg`. When a theme's own pair is selected, appearance changes
(including the existing automatic scheduler) switch the background with the
palette. Themes without a pair keep their existing wallpaper behavior. `--reset-wallpaper` explicitly
restores/replaces a theme background.

The compiler is `scripts/theme_engine.py`; the authoring procedure and role
contract live in [`desktop-theme`](../agent-skills/desktop-theme/SKILL.md).
Its portable JSON schema includes a name/ID, author/license/wallpaper provenance
and light/dark semantic palettes. Validation rejects missing roles, translucent
colors and insufficient contrast. Compilation writes a new preview directory;
installation publishes a local theme; the ordinary transactional switcher owns
activation and app reloads. `--dry-run` switches validate without activation.

Supported outputs are the desktop bar and owned GTK UI, Hyprland borders, Kitty,
Rofi, Hyprlock, Hyprshell, Oh My Posh, Qt6ct, KDE/Dolphin and a generated Neovim
colorscheme for local themes. Existing Neovim theme mappings stay available for
built-in palettes. GTK/portal appearance mode and WhiteSur icon mode also follow.
This is not arbitrary third-party app styling: programs with their own theme
engines or locked internal palettes need their own adapter. Managed login/boot
assets are published separately by the greeter tooling. The published photo is
shown only when your account is selected. Updating greeter code preserves the last published
appearance. Hyprlock follows theme changes immediately. Both screens use the
same clock renderer as the ambient screen.

| Theme | Clock face |
| --- | --- |
| Dot Monochrome and Dot Spectrum | Upright beveled seven-segment digits with round separators |
| Cloud Real | Nunito ExtraBold at its natural proportions |
| Cloud Ink | Fraunces with sharper serifs and a lighter weight |
| Catppuccin Mocha, Macchiato, and Frappé | Nunito ExtraBold at its natural proportions |
| Sea Glass | Nunito ExtraBold at its natural proportions |
| Y2K Max, Light, and Air | Manrope SemiBold with wallpaper refracted through the digits |
| Flex and imported themes | Nunito ExtraBold at its natural proportions |

The bundled clock fonts ship under SIL Open Font License 1.1. Their
copyright and license notices accompany the font files in the themes and
managed greeter bundle. The Dot digits are drawn in code.

The ambient screen places the clock directly over a softly blurred copy of the
current wallpaper. The Kanso mark bounces off the screen edges and the clock’s
outline. The logo animation follows each output’s frame clock and stays still
when desktop animations are disabled. The screen uses the still poster for
video wallpapers. Input dismisses the scene, and locking follows its own timer.


## Window Effects

In **Settings → Appearance**, choose **Desktop theme** and set **Mode**.
**Window Effects** controls the compositor's corner rounding. Turn off
**Rounded corners** for square corners, or use **Corner radius** to set the
amount of rounding. The chosen radius is remembered when rounding is off.
**Dim inactive windows** applies fixed dimming to unfocused windows.

## Wallpapers picker

Press **Super + W** to browse wallpapers. **Theme tailored** starts with the
current theme's default for your appearance mode, followed by artwork for that
theme. **General** includes other bundled wallpapers, the selected folder and
imports. The theme name shows which theme is active, and identical copies share a card.
The folder control chooses
an additional folder to browse and always opens in the bundled wallpapers
directory.

The **+** button opens a file chooser in Downloads and copies selected files to
`${XDG_DATA_HOME:-~/.local/share}/kanso/wallpapers`. Animated images and video
show a **Live** badge. Hover over a live wallpaper to play a small, silent
preview. Scrolling stops the preview, and the picker honors reduced motion.
**Shortcut Reference** under **Theme tailored** uses the active light or dark
palette and leaves room around each display's bar. While selected, it refreshes
when shortcuts or display geometry change. Theme switches render the new colors
before applying the regular wallpaper transition. The picker caches a
preview of the category cards with the shortcuts left blank.

Put single-line Lua bindings under a `-- Shortcuts: Category` heading in
`hyprland.lua`. A bare `-- Shortcuts:` ends the section. Ungrouped bindings go
under **Extra**, and a trailing `-- Label` can name a custom action. Kanso also
reads the window-switching chord from Hyprshell's config. Rendering uses the
Pillow package already included with Kanso OS.

The picker stays open when you apply a wallpaper. Press **Esc** to close it.
In **Settings → Appearance**, **Wallpaper transition** defaults to **Grow**.

Sea Glass uses the Platform light and dark stills by default. Tidal and
Coastal remain available in **Theme tailored**. Catppuccin Mocha, Macchiato,
and Frappé default to Terraces Cloudy. Terraces Clear and the illustrated
Balcony pair are also in **Theme tailored**. Ceramic appears in **General**.
Open the **Catppuccin** family in Themes and select a variant to apply it.
Y2K keeps its Orbital defaults and offers Orbital V2 in **Theme tailored**.
In **Settings → Appearance**, choose **Use starter** to preview Flex with its
bundled wallpaper pair.

## Live wallpapers

Dot Monochrome and Dot Spectrum each offer light and dark animated WebP loops
in the picker. They play through awww. Both themes default to their still
versions.

Choose a local MP4, WebM, MKV or MOV in Appearance → Choose video. Optional
packages are installed on demand from Settings or your package manager (`ffmpeg` from
Arch, `mpvpaper` from AUR).
Normal installation does not add these packages. A still frame is decoded first
and remains available to hyprpaper, lock screens and system visuals. Video itself
is never sent to a lock/login image loader.

The session-owned `kanso-live-wallpaper.service` runs a silent, looping mpvpaper on
all outputs. Pause on battery retires playback to reveal the still background
and resumes on AC (within five seconds). Stopping video or selecting a still
theme/wallpaper retires only that unit's player, never arbitrary mpv processes.
Missing codecs, packages and files are reported; the still fallback remains.
Restart the desktop session or apply the video again after a playback failure.
Physical GPU decoding, multi-output video performance and battery behavior need
hardware acceptance beyond the reusable VM.

## Cloud Real

The Cloud family contains Real and Ink in the Themes picker. Open it with
**Show themes** in Settings → Appearance or with the Themes shortcut.
In the picker, the active dot follows the selected variant when its family is
expanded, and moves beside the family name when it is collapsed.

Cloud Real is a built-in light and dark theme with matching 4K cloudscapes,
alabaster and indigo glass, and softly lit borders. Settings uses a translucent
backdrop. Pickers and notifications use smooth gradients. It bundles Fraunces and Plus Jakarta Sans and includes its own
launcher emblem and shell status icons. In the Themes picker, expand Cloud and choose Real. The clean wallpaper pair follows manual or automatic
day/night changes when the theme wallpaper is active. The generated Neovim
colorscheme pairs the same day and night palettes with Cloud syntax colors and
refreshes when the editor regains focus. Choose **Cloudscape Halftone Day** or
**Cloudscape Halftone Night** from the default Wallpapers gallery or the
**Assets** folder to use the optional printed variants.
See the [Cloud Real theme source and provenance](../themes/cloud/README.md).

## Cloud Ink

Cloud Ink pairs original xiangyun illustrations with ivory and celadon by day
and blue-black ink by night. Near-black window outlines and a vermilion cloud
launcher emblem echo the inkwork. With Cloud Ink active, open **Wallpapers**
and select **Cloud Ink** beside the folder control to browse the original
Cloud Scroll pair. The default wallpaper follows light and dark mode.
See the [Cloud Ink source and artwork provenance](../themes/cloud_ink/README.md).

## Y2K Futurism

The built-in Y2K Futurism theme includes matching day/night chrome-orbit images,
light/dark palettes, silver specular bands and glossy shell controls. It uses
static GTK/CSS and ordinary compositor effects. Bar opacity, corners, outline,
shadow and minimal-style choices remain available; no native plugin is required.
See [theme source and image provenance](../themes/y2k/README.md).

## Theme typography and identity

Y2K Max (`y2k`) and Y2K Light (`y2k_light`) use cyan acrylic styling and custom chrome emblems. Wallpapers are shared
in content and retain automatic day/night switching.

An optional `typography` object in theme.json has `body` and `display` family
names plus a Pango `bar` description (8–20 points). Omit it for existing Sans
behavior. Names are validated before CSS generation. Built-in theme TTFs under
`fonts/` register privately in owned GTK processes; include each upstream
license/notice alongside them. This does not install fonts globally or change
third-party application/terminal fonts. Portable theme imports can reference
installed families; their current archive format does not bundle font files.

Bar → Use theme font follows the theme; turn it off to select a personal font.
Alt+Tab workspace badges and their matching close controls use the theme
accent with legible foreground ink and the active bar typography.
Bar → Launcher icon → Theme emblem follows theme artwork, falling back to the
star. Explicit symbols and personal SVG/PNG files override it. Schema 11 moves
previous stock Sans 11/star selections to these theme defaults, keeps personal
alternatives and saves an exact migration backup.

## Dot theme family (`dot_mono` & `dot_spectrum`)

`Dot` replaces the legacy `monochrome` built-in theme (which remains accepted as
a compatibility alias to `dot_mono` in `scripts/switch_theme.sh` and
`scripts/theme_engine.py`). The Themes picker groups both variants under a
collapsible **`Dot`** row:

- **`Dot Monochrome` (`dot_mono`)**: matte obsidian (`#0a0a0c`) dark and mineral
  paper (`#eceef2`) light surfaces, `1px` neutral hairline borders, inverted
  monochrome active workspace/selection pills, sparing signal-red telemetry
  accents (`#e02424` / `#c9181f`), and 4K monochrome ASCII wallpapers.
- **`Dot Spectrum` (`dot_spectrum`)**: the same matte geometry and typography
  paired with a restrained multi-pastel semantic signal palette (iris primary,
  mint battery, sky network, butter highlights, coral alerts), pastel-spectrum
  Hyprland borders and companion orb, and 4K pastel-mapped ASCII wallpapers.

Both variants bundle unmodified SIL OFL 1.1 `Doto` (bar, display headings,
section titles) and `Inter` (UI body copy) variable TTFs under
`themes/dot_*/fonts/`, registered privately in owned GTK processes.

## Dynamic OS icon tinting

Settings → Appearance → **Icons** configures `appearance.icon_style` (schema 16)
across `Match theme`, `Monochrome`, `Custom tint` (8 curated swatches, `#RRGGBB`
entry, or color dialog), and `WhiteSur` (classic), plus optional plate shape
(`Auto`, `Squircle`, `Circle`).

`scripts/render_icon_theme.py` compiles the active icon theme atomically into
`~/.local/state/kanso/icons/kanso-custom/` (exposed via
`~/.local/share/icons/kanso-custom` for GTK4, Qt6ct, KDE/Dolphin, and launchers):

- When `/usr/share/icons/WhiteSur` is installed locally and shape is not
  `circle`, it dynamically recolors all installed WhiteSur SVGs in their native
  BigSur squircle geometry at runtime (never vendoring WhiteSur files into Git)
  and overlays our original BigSur-proportioned `system-file-manager` (`dolphin`)
  and `document-viewer` (`books`) icons plus our 28 custom shell bar glyphs from
  `assets/icons/kanso-dot-src/`.
- When WhiteSur is absent or `Circle` shape is explicitly selected, it compiles
  directly from the self-contained canonical SVGs under
  `assets/icons/kanso-dot-src/`.
