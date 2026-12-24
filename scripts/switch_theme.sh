#!/usr/bin/env bash

set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
REPO_ROOT=$(cd -- "$SCRIPT_DIR/.." && pwd -P)
if [[ -d "$REPO_ROOT/themes/sea_glass" || -d "$REPO_ROOT/settings" || -d "$REPO_ROOT/assets" ]]; then
    SHARE_ROOT=$REPO_ROOT
else
    SHARE_ROOT=/usr/share/kanso
fi
STATE_DIR="${HOME:?HOME is not set}/.local/state/kanso"
MARKER="$STATE_DIR/.managed-by-kanso"
APPEARANCE_MODE_FILE="$STATE_DIR/appearance-mode"
LOCK_RENDERER="$SCRIPT_DIR/render_hyprlock.py"
OMP_RENDERER="$SCRIPT_DIR/render_oh_my_posh.py"
FASTFETCH_RENDERER="$SCRIPT_DIR/render_fastfetch.py"
QT_RENDERER="$SCRIPT_DIR/render_qt6ct.py"
QT_CONFIG_RENDERER="$SCRIPT_DIR/render_qt6ct_config.py"
QT_STYLESHEET_RENDERER="$SCRIPT_DIR/render_qt6ct_stylesheet.py"
KDE_RENDERER="$SCRIPT_DIR/render_kdeglobals.py"
HYPRSHELL_RENDERER="$SCRIPT_DIR/render_hyprshell.py"
ICON_RENDERER="$SCRIPT_DIR/render_icon_theme.py"
QT_CONFIG_DIR="${XDG_CONFIG_HOME:-${HOME:?HOME is not set}/.config}/qt6ct"
QT_CONFIG_LINK="$QT_CONFIG_DIR/qt6ct.conf"
KDE_CONFIG_LINK="${XDG_CONFIG_HOME:-${HOME:?HOME is not set}/.config}/kdeglobals"
DOLPHIN_CONFIG_LINK="${XDG_CONFIG_HOME:-${HOME:?HOME is not set}/.config}/dolphinrc"
COLOR_SCHEME_DIR="${XDG_DATA_HOME:-${HOME:?HOME is not set}/.local/share}/color-schemes"
KWRITE_CONFIG_BIN=${KWRITE_CONFIG_BIN:-kwriteconfig6}
KREAD_CONFIG_BIN=${KREAD_CONFIG_BIN:-kreadconfig6}

DRY_RUN=false
NO_RELOAD=false
RESET_WALLPAPER=false
PRESERVE_WALLPAPER=false
RENDER_REFERENCE=false
MODE=""
TOGGLE_MODE=false
THEME=""

usage() {
    printf 'Usage: %s [--dry-run] [--no-reload] [--reset-wallpaper] [--mode dark|light|--toggle-mode] [theme]\n' "$0"
}

die() {
    printf 'Error: %s\n' "$1" >&2
    exit 1
}

warn() {
    printf 'Warning: %s\n' "$1" >&2
}

reassert_hyprshell_layer_rule() {
    command -v hyprctl >/dev/null 2>&1 || return 0
    (
        # Hyprshell reapplies its own dynamic layerrules when it reloads its
        # config/CSS. Reassert the user-owned brightness rule after that work
        # settles, without keeping a monitor process alive.
        for delay in 0.1 0.3 0.7; do
            sleep "$delay"
            hyprctl eval \
                'hl.layer_rule({ name = "kanso-hyprshell-switch-dim", dim_around = false, match = { namespace = "^hyprshell_switch$" } })' \
                >/dev/null 2>&1 || true
        done
    ) </dev/null >/dev/null 2>&1 &
}

sync_greeter_appearance() {
    local helper="/usr/lib/kanso/libexec/greeter_appearance_sync.sh"
    local renderer="$SCRIPT_DIR/render_greeter_assets.py"
    [[ -x "$helper" && -f "$renderer" ]] || return 0
    command -v pkcheck >/dev/null 2>&1 || return 0
    command -v pkexec >/dev/null 2>&1 || return 0
    pkcheck --action-id org.kanso_os.settings.greeter-appearance --process "$$" >/dev/null 2>&1 || return 0
    (
        exec {sync_lock}>"$STATE_DIR/.greeter-sync.lock"
        flock -x "$sync_lock"
        staged=$(mktemp -d "${TMPDIR:-/tmp}/kanso-greeter-sync.XXXXXX") || exit 0
        trap 'rm -rf -- "$staged"' EXIT
        python "$renderer" \
            --palette "$STATE_DIR/gtk-apps-theme.json" \
            --output-dir "$staged" >/dev/null 2>&1 || exit 0
        pkexec "$helper" --appearance-dir "$staged" >/dev/null 2>&1 || exit 0
    ) </dev/null >/dev/null 2>&1 &
}

while (($#)); do
    case "$1" in
        --dry-run) DRY_RUN=true ;;
        --no-reload) NO_RELOAD=true ;;
        --reset-wallpaper) RESET_WALLPAPER=true ;;
        --mode)
            (($# >= 2)) || die "--mode requires dark or light"
            [[ -z "$MODE" && "$TOGGLE_MODE" == false ]] || die "--mode cannot be combined with --toggle-mode"
            MODE=$2
            shift
            ;;
        --mode=dark|--mode=light)
            [[ -z "$MODE" && "$TOGGLE_MODE" == false ]] || die "--mode cannot be repeated or combined with --toggle-mode"
            MODE=${1#*=}
            ;;
        --toggle-mode)
            [[ -z "$MODE" ]] || die "--toggle-mode cannot be combined with --mode"
            TOGGLE_MODE=true
            ;;
        -h|--help) usage; exit 0 ;;
        --*) die "unknown option: $1" ;;
        *)
            [[ -z "$THEME" ]] || die "only one theme may be supplied"
            THEME=$1
            ;;
    esac
    shift
done

if [[ -n "$MODE" ]]; then
    [[ "$MODE" == dark || "$MODE" == light ]] || die "invalid mode: $MODE (expected dark or light)"
fi

if [[ -e "$STATE_DIR" || -L "$STATE_DIR" ]]; then
    [[ -d "$STATE_DIR" && ! -L "$STATE_DIR" ]] || die "state path is not a real directory: $STATE_DIR"
    [[ -f "$MARKER" && ! -L "$MARKER" ]] || die "refusing unmarked state directory: $STATE_DIR"
    if [[ "$DRY_RUN" == false ]]; then
        exec {wallpaper_lock}<"$STATE_DIR"
        flock -x "$wallpaper_lock"
    fi
fi

read_state_value() {
    local path=$1
    if [[ -e "$path" || -L "$path" ]]; then
        [[ -f "$path" && ! -L "$path" ]] || die "state target is not a regular file: $path"
        head -n 1 -- "$path"
    fi
}

PREVIOUS_THEME=$(read_state_value "$STATE_DIR/active-theme")
case "$PREVIOUS_THEME" in
    monochrome|golden|ice|violet) PREVIOUS_THEME=dot_mono ;;
esac
CURRENT_THEME=""
if [[ -n "$THEME" ]]; then
    CURRENT_THEME=$THEME
else
    CURRENT_THEME=$(read_state_value "$STATE_DIR/active-theme")
    [[ -n "$CURRENT_THEME" ]] || die "no active theme is recorded; supply a theme name"
fi
case "$CURRENT_THEME" in
    monochrome|golden|ice|violet)
        printf 'Note: theme "%s" has been replaced by "dot_mono"; activating dot_mono.\n' "$CURRENT_THEME" >&2
        CURRENT_THEME=dot_mono
        ;;
esac

CURRENT_MODE="dark"
[[ "$CURRENT_THEME" != sea_glass ]] || CURRENT_MODE="light"
if [[ -n "$APPEARANCE_MODE_FILE" && ( -e "$APPEARANCE_MODE_FILE" || -L "$APPEARANCE_MODE_FILE" ) ]]; then
    CURRENT_MODE=$(read_state_value "$APPEARANCE_MODE_FILE")
    [[ "$CURRENT_MODE" == dark || "$CURRENT_MODE" == light ]] || die "invalid appearance mode in $APPEARANCE_MODE_FILE"
fi

if [[ "$TOGGLE_MODE" == true ]]; then
    if [[ "$CURRENT_MODE" == dark ]]; then
        MODE=light
    else
        MODE=dark
    fi
elif [[ -z "$MODE" ]]; then
    MODE=$CURRENT_MODE
fi

THEME=$CURRENT_THEME
[[ "$THEME" =~ ^[A-Za-z0-9_-]+$ ]] || die "invalid theme name: $THEME"
[[ "$THEME" != *..* && "$THEME" != */* ]] || die "invalid theme name: $THEME"

# Refuse damaged/newer preferences before publishing generated theme assets.
python - "$SCRIPT_DIR" <<'PY_PREFERENCES'
import sys
sys.path.insert(0, sys.argv[1])
from settings_backend import Preferences, STATE, REPO, SettingsError
try:
    preferences = Preferences(STATE, REPO)
    preferences.validate(preferences.read())
except SettingsError as error:
    raise SystemExit(str(error))
PY_PREFERENCES

THEME_DIR=$(python "$SCRIPT_DIR/theme_engine.py" locate "$THEME")
if [[ "$MODE" == light ]]; then
    HYPR_SOURCE="$THEME_DIR/hyprland-light.lua"
    KITTY_SOURCE="$THEME_DIR/kittycolors-light.conf"
    PALETTE_SOURCE="$THEME_DIR/palette-light.toml"
else
    HYPR_SOURCE="$THEME_DIR/hyprland.lua"
    KITTY_SOURCE="$THEME_DIR/kittycolors.conf"
    PALETTE_SOURCE="$THEME_DIR/palette.toml"
fi

# Existing locally authored themes may still have legacy fragments. Convert
# them in the transaction without changing the user's original theme files.
if [[ ! -f "$HYPR_SOURCE" && -f "${HYPR_SOURCE%.lua}.conf" ]]; then
    HYPR_SOURCE="${HYPR_SOURCE%.lua}.conf"
fi

for required in "$HYPR_SOURCE" "$KITTY_SOURCE" "$PALETTE_SOURCE"; do
    [[ -f "$required" && ! -d "$required" ]] || die "required theme asset is missing: $required"
done
[[ -f "$LOCK_RENDERER" ]] || die "Hyprlock renderer is missing: $LOCK_RENDERER"
[[ -f "$OMP_RENDERER" ]] || die "Oh My Posh renderer is missing: $OMP_RENDERER"
[[ -f "$QT_RENDERER" ]] || die "qt6ct renderer is missing: $QT_RENDERER"
[[ -f "$QT_CONFIG_RENDERER" ]] || die "qt6ct config renderer is missing: $QT_CONFIG_RENDERER"
[[ -f "$KDE_RENDERER" ]] || die "KDE renderer is missing: $KDE_RENDERER"
[[ -f "$HYPRSHELL_RENDERER" ]] || die "Hyprshell renderer is missing: $HYPRSHELL_RENDERER"

WALLPAPER_SOURCE=""
for candidate in "wp-$MODE.png" "wp-$MODE.jpg" wp.jpg wp.png; do
    if [[ -f "$THEME_DIR/$candidate" ]]; then
        WALLPAPER_SOURCE="$THEME_DIR/$candidate"
        break
    fi
done
[[ -n "$WALLPAPER_SOURCE" ]] || die "no wallpaper asset found for theme: $THEME"
WALLPAPER_IDENTITY="$WALLPAPER_SOURCE"
PREVIOUS_WALLPAPER=""
if [[ "$RESET_WALLPAPER" == false && -f "$STATE_DIR/current-wallpaper" && ! -L "$STATE_DIR/current-wallpaper" ]]; then
    PREVIOUS_WALLPAPER=$(read_state_value "$STATE_DIR/wallpaper-source")
fi
if [[ "$RESET_WALLPAPER" == false && "$PREVIOUS_WALLPAPER" == "$STATE_DIR/shortcut-reference.png" && -f "$STATE_DIR/current-wallpaper" && ! -L "$STATE_DIR/current-wallpaper" ]]; then
    RENDER_REFERENCE=true
    WALLPAPER_SOURCE="$PREVIOUS_WALLPAPER"
    WALLPAPER_IDENTITY="$PREVIOUS_WALLPAPER"
elif [[ "$RESET_WALLPAPER" == false && "$PREVIOUS_THEME" == "$THEME" && -f "$STATE_DIR/current-wallpaper" && ! -L "$STATE_DIR/current-wallpaper" ]]; then
    MODE_WALLPAPER=false
    # Only a theme's own mode pair follows appearance. Personal stills and video
    # posters keep the existing preservation contract, including unknown origins.
    if [[ -f "$THEME_DIR/wp-light.png" || -f "$THEME_DIR/wp-light.jpg" || -f "$THEME_DIR/wp-dark.png" || -f "$THEME_DIR/wp-dark.jpg" ]]; then
        for candidate in wp-light.png wp-light.jpg wp-dark.png wp-dark.jpg wp.jpg wp.png; do
            if [[ "$PREVIOUS_WALLPAPER" == "$THEME_DIR/$candidate" ]]; then
                MODE_WALLPAPER=true
                break
            fi
        done
    fi
    if [[ "$MODE_WALLPAPER" == false ]]; then
        WALLPAPER_SOURCE="$STATE_DIR/current-wallpaper"
        PRESERVE_WALLPAPER=true
        WALLPAPER_IDENTITY="$PREVIOUS_WALLPAPER"
    fi
fi

PALETTE_JSON=$(python - "$PALETTE_SOURCE" <<'PY'
import json
import re
import sys
import tomllib

path = sys.argv[1]
with open(path, "rb") as handle:
    document = tomllib.load(handle)

expected = ["bg", "surface", "elevated", "fg", "fg-muted", "primary", "red", "yellow", "green", "blue"]
palette = document.get("styling", {}).get("palette")
if not isinstance(palette, dict) or list(palette) != expected:
    raise SystemExit(f"{path}: palette keys must be exactly {expected}")
for key, value in palette.items():
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6,8}", value):
        raise SystemExit(f"{path}: palette value {key!r} is not a hex color")
print(json.dumps(palette, separators=(",", ":")))
PY
)

KDE_COLORSCHEME_CONTENT=$(python "$KDE_RENDERER" "$PALETTE_SOURCE" "$MODE" --colorscheme)
SCHEME_NAME=$(awk -F= '$1 == "ColorScheme" {print $2; exit}' <<<"$KDE_COLORSCHEME_CONTENT")
[[ "$SCHEME_NAME" =~ ^[A-Za-z0-9_-]+$ ]] || die "invalid generated KDE color scheme name: $SCHEME_NAME"
DOLPHIN_COLOR_SCHEME="$SCHEME_NAME"
DOLPHIN_SCHEME_PATH="$COLOR_SCHEME_DIR/$SCHEME_NAME.colors"

ICON_PREFS_LINE=$(python - "$SCRIPT_DIR" "$STATE_DIR" "$THEME" "$MODE" <<'PY_ICON_PREFS'
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from settings_backend import Preferences, REPO
from render_icon_theme import DEFAULTS, validate_icon_style, active_icon_theme_name, should_use_custom_shell_icons

state_dir = Path(sys.argv[2])
theme_id = sys.argv[3]
mode = sys.argv[4]
raw = Preferences(state_dir, REPO).read().get('appearance', {}).get('icon_style', {})
style = validate_icon_style({**DEFAULTS, **(raw if isinstance(raw, dict) else {})})
active_theme = active_icon_theme_name(style['mode'], mode, theme_id)
qt_theme = 'WhiteSur' if active_theme != 'kanso-custom' else active_theme
shell_dir = str(state_dir / 'icons/kanso-custom/shell') if should_use_custom_shell_icons(style['mode'], theme_id) else ''
print(f"{style['mode']}\t{style['tint_color']}\t{style['shape']}\t{active_theme}\t{qt_theme}\t{shell_dir}")
PY_ICON_PREFS
)
IFS=$'\t' read -r ICON_MODE ICON_TINT ICON_SHAPE ACTIVE_ICON_THEME QT_ICON_THEME ICON_SHELL_DIR <<<"$ICON_PREFS_LINE"

if [[ "$DRY_RUN" == true ]]; then
    printf 'Dry run: would activate %s (%s mode)\n' "$THEME" "$MODE"
    printf '  state directory: %s\n' "$STATE_DIR"
    printf '  wallpaper: %s\n' "$WALLPAPER_SOURCE"
    printf '  Theme palette: %s\n' "$PALETTE_JSON"
    printf '  GTK application palette: %s\n' "$STATE_DIR/gtk-apps-theme.json"
    printf '  Icon theme: %s (mode=%s, shape=%s)\n' "$ACTIVE_ICON_THEME" "$ICON_MODE" "$ICON_SHAPE"
    printf '  Neovim palette: %s\n' "$STATE_DIR/nvim-palette.json"
    printf '  Hyprshell CSS: %s\n' "$STATE_DIR/hyprshell.css"
    printf '  Oh My Posh config: %s\n' "$STATE_DIR/oh-my-posh.json"
    printf '  Fastfetch config: %s\n' "$STATE_DIR/fastfetch.jsonc"
    printf '  Qt6ct config: %s -> %s\n' "$QT_CONFIG_LINK" "$STATE_DIR/qt6ct.conf"
    printf '  KDE config: %s -> %s\n' "$KDE_CONFIG_LINK" "$STATE_DIR/kdeglobals"
    printf '  KDE color scheme: %s\n' "$DOLPHIN_SCHEME_PATH"
    printf '  Dolphin color source: %s -> ColorScheme=%s\n' "$DOLPHIN_CONFIG_LINK" "$DOLPHIN_COLOR_SCHEME"
    exit 0
fi

command -v "$KWRITE_CONFIG_BIN" >/dev/null 2>&1 || die "KDE config writer not found: $KWRITE_CONFIG_BIN"
command -v "$KREAD_CONFIG_BIN" >/dev/null 2>&1 || die "KDE config reader not found: $KREAD_CONFIG_BIN"

if [[ ! -e "$STATE_DIR" && ! -L "$STATE_DIR" ]]; then
    mkdir -p -- "$STATE_DIR"
    printf 'This directory is managed by kanso.\n' >"$MARKER"
fi

TXN_DIR=$(mktemp -d "$STATE_DIR/.theme-transaction.XXXXXX")
cleanup() {
    kill $(jobs -p) 2>/dev/null || true
    rm -rf -- "$TXN_DIR"
    if [[ -v wallpaper_lock ]]; then flock -u "$wallpaper_lock"; fi
}
trap cleanup EXIT

if [[ "$HYPR_SOURCE" == *.lua ]]; then
    cp -- "$HYPR_SOURCE" "$TXN_DIR/hyprland-theme.lua"
else
    python - "$SCRIPT_DIR" "$HYPR_SOURCE" "$TXN_DIR/hyprland-theme.lua" <<'PY_HYPR_THEME'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hyprland_theme_migration import convert_file
Path(sys.argv[3]).write_text(convert_file(Path(sys.argv[2])), encoding='utf-8')
PY_HYPR_THEME
fi
cp -- "$KITTY_SOURCE" "$TXN_DIR/kitty-theme.conf"
printf '%s\n' "$WALLPAPER_IDENTITY" >"$TXN_DIR/wallpaper-source"
python - "$TXN_DIR/gtk-apps-theme.json" "$THEME" "$PALETTE_JSON" "$SCRIPT_DIR" "$ICON_SHELL_DIR" <<'PYGTK'
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[4])
from shell_preferences import read
from surface_effects import shell_opacity
palette = json.loads(sys.argv[3])
palette['surface_opacity'] = shell_opacity(read(), sys.argv[2])
palette['theme'] = sys.argv[2]
material = {
    'sea_glass': 'sea_glass',
    'cloud': 'cloud',
    'y2k': 'y2k_v2',
    'y2k_light': 'y2k_light',
    'y2k_air': 'y2k_air',
    'dot_mono': 'dot_mono',
    'dot_spectrum': 'dot_spectrum',
}.get(sys.argv[2])
if material:
    palette['material'] = material
if sys.argv[5]:
    palette['icon_shell_dir'] = sys.argv[5]
Path(sys.argv[1]).write_text(json.dumps(palette) + '\n')
PYGTK
if [[ "$RENDER_REFERENCE" == true ]]; then
    python "$SCRIPT_DIR/shortcut_wallpaper.py" "$TXN_DIR" "$TXN_DIR/shortcut-reference.png"
    WALLPAPER_SOURCE="$TXN_DIR/shortcut-reference.png"
fi
cp -- "$WALLPAPER_SOURCE" "$TXN_DIR/current-wallpaper"
python "$HYPRSHELL_RENDERER" "$PALETTE_SOURCE" >"$TXN_DIR/hyprshell.css" &
pid_hyprshell=$!
python "$LOCK_RENDERER" "$PALETTE_SOURCE" "$MODE" --state-dir "$STATE_DIR" >"$TXN_DIR/hyprlock.conf" &
pid_lock=$!
python "$OMP_RENDERER" "$PALETTE_SOURCE" >"$TXN_DIR/oh-my-posh.json" &
pid_omp=$!
python "$FASTFETCH_RENDERER" "$PALETTE_SOURCE" "$MODE" --theme "$THEME" --logo >"$TXN_DIR/fastfetch-logo.txt" &
pid_ff_logo=$!
python "$FASTFETCH_RENDERER" "$PALETTE_SOURCE" "$MODE" --theme "$THEME" --config >"$TXN_DIR/fastfetch.jsonc" &
pid_ff_cfg=$!
python "$QT_RENDERER" "$PALETTE_SOURCE" >"$TXN_DIR/qt6ct-colors.conf" &
pid_qt=$!
python "$QT_STYLESHEET_RENDERER" "$MODE" >"$TXN_DIR/qt6ct.css" &
pid_qtcss=$!
python "$QT_CONFIG_RENDERER" "$STATE_DIR" "$MODE" --icon-theme "$QT_ICON_THEME" >"$TXN_DIR/qt6ct.conf" &
pid_qtcfg=$!
python "$KDE_RENDERER" "$PALETTE_SOURCE" "$MODE" --icon-theme "$ACTIVE_ICON_THEME" >"$TXN_DIR/kdeglobals" &
pid_kde=$!
pid_icons=""
if [[ "$ICON_MODE" != whitesur && -f "$ICON_RENDERER" ]] && [[ -f "$SHARE_ROOT/assets/icons/kanso-dot-src/manifest.json" || -f "$SHARE_ROOT/icons/kanso-dot-src/manifest.json" ]]; then
    python "$ICON_RENDERER" \
        --theme "$THEME" \
        --mode "$MODE" \
        --palette-toml "$PALETTE_SOURCE" \
        --icon-mode "$ICON_MODE" \
        --tint-color "$ICON_TINT" \
        --shape "$ICON_SHAPE" \
        --state-dir "$STATE_DIR" \
        --update-cache >/dev/null &
    pid_icons=$!
fi
printf '%s\n' "$KDE_COLORSCHEME_CONTENT" >"$TXN_DIR/kde-colorscheme.colors"
printf '%s\n' "$THEME" >"$TXN_DIR/active-theme"
printf '%s\n' "$MODE" >"$TXN_DIR/appearance-mode"
wait "$pid_hyprshell"
wait "$pid_lock"
wait "$pid_omp"
wait "$pid_ff_logo"
wait "$pid_ff_cfg"
wait "$pid_qt"
wait "$pid_qtcss"
wait "$pid_qtcfg"
wait "$pid_kde"
if [[ -n "$pid_icons" ]]; then
    wait "$pid_icons"
fi
python - "$TXN_DIR/nvim-palette.json" "$PALETTE_JSON" "$THEME" "$MODE" <<'PYNVIM'
import json
import sys
from pathlib import Path
path, colors, theme, mode = sys.argv[1:]
palette = {key: value[:7] for key, value in json.loads(colors).items()}
Path(path).write_text(json.dumps({**palette, 'theme': theme, 'mode': mode}) + '\n')
PYNVIM
if [[ -f "$THEME_DIR/theme.json" ]]; then
    printf 'kanso-generated\n' >"$TXN_DIR/nvim-theme"
else
    printf 'catppuccin\n' >"$TXN_DIR/nvim-theme"
fi
printf 'This directory is managed by kanso.\n' >"$TXN_DIR/.managed-by-kanso"

[[ -f "$TXN_DIR/current-wallpaper" && ! -L "$TXN_DIR/current-wallpaper" ]] || die "failed to stage a regular wallpaper file"
[[ -s "$TXN_DIR/hyprlock.conf" && ! -L "$TXN_DIR/hyprlock.conf" ]] || die "failed to render Hyprlock theme"
[[ -s "$TXN_DIR/oh-my-posh.json" && ! -L "$TXN_DIR/oh-my-posh.json" ]] || die "failed to render Oh My Posh theme"
[[ -s "$TXN_DIR/fastfetch-logo.txt" && ! -L "$TXN_DIR/fastfetch-logo.txt" ]] || die "failed to render Fastfetch logo"
[[ -s "$TXN_DIR/fastfetch.jsonc" && ! -L "$TXN_DIR/fastfetch.jsonc" ]] || die "failed to render Fastfetch config"
[[ -s "$TXN_DIR/qt6ct-colors.conf" && ! -L "$TXN_DIR/qt6ct-colors.conf" ]] || die "failed to render qt6ct palette"
[[ -s "$TXN_DIR/qt6ct.css" && ! -L "$TXN_DIR/qt6ct.css" ]] || die "failed to render qt6ct stylesheet"
[[ -s "$TXN_DIR/qt6ct.conf" && ! -L "$TXN_DIR/qt6ct.conf" ]] || die "failed to render qt6ct config"
[[ -s "$TXN_DIR/kdeglobals" && ! -L "$TXN_DIR/kdeglobals" ]] || die "failed to render KDE theme"
[[ -s "$TXN_DIR/kde-colorscheme.colors" && ! -L "$TXN_DIR/kde-colorscheme.colors" ]] || die "failed to render KDE color scheme"
[[ -s "$TXN_DIR/gtk-apps-theme.json" && ! -L "$TXN_DIR/gtk-apps-theme.json" ]] || die "failed to render GTK application palette"
[[ -s "$TXN_DIR/hyprshell.css" && ! -L "$TXN_DIR/hyprshell.css" ]] || die "failed to render Hyprshell stylesheet"

STATE_FILES=(.managed-by-kanso active-theme appearance-mode current-wallpaper wallpaper-source gtk-apps-theme.json hyprland-theme.lua hyprlock.conf hyprshell.css kde-colorscheme.colors kdeglobals kitty-theme.conf nvim-palette.json nvim-theme oh-my-posh.json fastfetch-logo.txt fastfetch.jsonc qt6ct-colors.conf qt6ct.css qt6ct.conf)
if [[ "$RENDER_REFERENCE" == true ]]; then STATE_FILES+=(shortcut-reference.png); fi
BACKUP_DIR="$TXN_DIR/previous"
mkdir -p -- "$BACKUP_DIR"
COMMIT_STARTED=false
COMMIT_COMPLETE=false
INSTALLED_FILES=()
rollback_state() {
    local filename target backup installed
    for filename in "${STATE_FILES[@]}"; do
        target="$STATE_DIR/$filename"
        backup="$BACKUP_DIR/$filename"
        if [[ -e "$backup" || -L "$backup" ]]; then
            if [[ -e "$target" || -L "$target" ]]; then
                rm -f -- "$target"
            fi
            mv -- "$backup" "$target"
            continue
        fi
        installed=false
        for committed in "${INSTALLED_FILES[@]}"; do
            if [[ "$committed" == "$filename" ]]; then
                installed=true
                break
            fi
        done
        if [[ "$installed" == true && ( -e "$target" || -L "$target" ) ]]; then
            rm -f -- "$target"
        fi
    done
}
cleanup() {
    if [[ "$COMMIT_STARTED" == true && "$COMMIT_COMPLETE" == false ]]; then
        rollback_state || true
    fi
    rm -rf -- "$TXN_DIR"
    if [[ -v wallpaper_lock ]]; then
        flock -u "$wallpaper_lock" 2>/dev/null || true
        exec {wallpaper_lock}<&- 2>/dev/null || true
        unset wallpaper_lock
    fi
}
trap cleanup EXIT

COMMIT_STARTED=true
for filename in "${STATE_FILES[@]}"; do
    target="$STATE_DIR/$filename"
    if [[ -L "$target" ]]; then
        mv -- "$target" "$BACKUP_DIR/$filename"
    elif [[ -e "$target" ]]; then
        [[ -f "$target" ]] || die "state target is not a regular file: $target"
        mv -- "$target" "$BACKUP_DIR/$filename"
    fi
    if [[ -e "$target" || -L "$target" ]]; then
        die "state target is not a regular file: $target"
    fi
    mv -f -- "$TXN_DIR/$filename" "$target"
    INSTALLED_FILES+=("$filename")
done
COMMIT_COMPLETE=true

is_legacy_theme_link() {
    local target=$1 filename=$2
    local legacy_state="$HOME/.local/state/zen-dotfiles"
    local legacy_marker="$legacy_state/.managed-by-zen-dotfiles"
    [[ "$target" == "$legacy_state/$filename" &&
        -d "$legacy_state" && ! -L "$legacy_state" &&
        -f "$legacy_marker" && ! -L "$legacy_marker" ]]
}

publish_qt6ct_config() {
    local old_target
    if [[ -L "$QT_CONFIG_DIR" ]]; then
        old_target=$(readlink -- "$QT_CONFIG_DIR")
        case "$old_target" in
            "$REPO_ROOT/qt6ct/.config/qt6ct"|*dotfiles/qt6ct/.config/qt6ct)
                rm -- "$QT_CONFIG_DIR"
                ;;
            *)
                warn "refusing to replace unmanaged Qt6ct directory symlink: $QT_CONFIG_DIR -> $old_target"
                return
                ;;
        esac
    elif [[ -e "$QT_CONFIG_DIR" && ! -d "$QT_CONFIG_DIR" ]]; then
        warn "refusing to replace non-directory Qt6ct path: $QT_CONFIG_DIR"
        return
    fi

    mkdir -p -- "$QT_CONFIG_DIR"
    if [[ -L "$QT_CONFIG_LINK" ]]; then
        old_target=$(readlink -- "$QT_CONFIG_LINK")
        case "$old_target" in
            "$STATE_DIR/qt6ct.conf"|"$REPO_ROOT/qt6ct/.config/qt6ct/qt6ct.conf"|*dotfiles/qt6ct/.config/qt6ct/qt6ct.conf)
                ;;
            *)
                if ! is_legacy_theme_link "$old_target" qt6ct.conf; then
                    warn "refusing to replace unmanaged Qt6ct config symlink: $QT_CONFIG_LINK -> $old_target"
                    return
                fi
                ;;
        esac
    elif [[ -e "$QT_CONFIG_LINK" ]]; then
        warn "refusing to replace unmanaged Qt6ct config: $QT_CONFIG_LINK"
        return
    fi

    ln -sfn -- "$STATE_DIR/qt6ct.conf" "$QT_CONFIG_LINK"
}

publish_qt6ct_config

publish_kde_config() {
    local old_target
    if [[ -L "$KDE_CONFIG_LINK" ]]; then
        old_target=$(readlink -- "$KDE_CONFIG_LINK")
        case "$old_target" in
            "$STATE_DIR/kdeglobals"|"$REPO_ROOT/dolphin/.config/kdeglobals"|*dotfiles/dolphin/.config/kdeglobals)
                ;;
            *)
                if ! is_legacy_theme_link "$old_target" kdeglobals; then
                    warn "refusing to replace unmanaged KDE config symlink: $KDE_CONFIG_LINK -> $old_target"
                    return
                fi
                ;;
        esac
    elif [[ -e "$KDE_CONFIG_LINK" ]]; then
        warn "refusing to replace unmanaged KDE config: $KDE_CONFIG_LINK"
        return
    fi

    ln -sfn -- "$STATE_DIR/kdeglobals" "$KDE_CONFIG_LINK"
}

publish_kde_config

publish_kde_color_scheme() {
    local existing_marker='# Generated by kanso/scripts/render_kdeglobals.py --colorscheme.'

    if [[ -L "$COLOR_SCHEME_DIR" ]]; then
        die "refusing to edit color-scheme directory symlink: $COLOR_SCHEME_DIR -> $(readlink -- "$COLOR_SCHEME_DIR")"
    fi
    mkdir -p -- "$COLOR_SCHEME_DIR"

    if [[ -L "$DOLPHIN_SCHEME_PATH" ]]; then
        die "refusing to replace color scheme symlink: $DOLPHIN_SCHEME_PATH -> $(readlink -- "$DOLPHIN_SCHEME_PATH")"
    elif [[ -e "$DOLPHIN_SCHEME_PATH" ]]; then
        [[ -f "$DOLPHIN_SCHEME_PATH" ]] || die "refusing to replace non-file color scheme: $DOLPHIN_SCHEME_PATH"
        grep -Fqx "$existing_marker" "$DOLPHIN_SCHEME_PATH" \
            || die "refusing to replace unmanaged color scheme: $DOLPHIN_SCHEME_PATH"
    fi

    cp -- "$STATE_DIR/kde-colorscheme.colors" "$DOLPHIN_SCHEME_PATH"
}

publish_kde_color_scheme

publish_dolphin_config() {
    if [[ -L "$DOLPHIN_CONFIG_LINK" ]]; then
        die "refusing to edit Dolphin config symlink: $DOLPHIN_CONFIG_LINK -> $(readlink -- "$DOLPHIN_CONFIG_LINK")"
    elif [[ -e "$DOLPHIN_CONFIG_LINK" && ! -f "$DOLPHIN_CONFIG_LINK" ]]; then
        die "refusing to edit non-file Dolphin config: $DOLPHIN_CONFIG_LINK"
    fi

    # Dolphin stores an application-specific KColorScheme override. Keep the
    # rest of dolphinrc user-owned and only make its color source follow the
    # palette rendered by qt6ct above. '*' is the KDE-supported value for
    # following the active platform theme instead of a named Kvantum scheme.
    "$KWRITE_CONFIG_BIN" \
        --file "$DOLPHIN_CONFIG_LINK" \
        --group UiSettings \
        --key ColorScheme \
        "$DOLPHIN_COLOR_SCHEME" \
        || die "could not set Dolphin color scheme"

    local actual_color_scheme
    actual_color_scheme=$("$KREAD_CONFIG_BIN" \
        --file "$DOLPHIN_CONFIG_LINK" \
        --group UiSettings \
        --key ColorScheme 2>/dev/null || true)
    [[ "$actual_color_scheme" == "$DOLPHIN_COLOR_SCHEME" ]] \
        || die "Dolphin color scheme verification failed"
}

publish_dolphin_config

publish_nvim_colorscheme() {
    local src="$REPO_ROOT/configs/nvim/.config/nvim/colors/kanso-generated.lua"
    [[ -f "$src" ]] || src="$REPO_ROOT/nvim/.config/nvim/colors/kanso-generated.lua"
    local nvim_dir="${XDG_CONFIG_HOME:-${HOME:?HOME is not set}/.config}/nvim"
    local colors_dir="$nvim_dir/colors"
    local dest="$colors_dir/kanso-generated.lua"
    [[ -f "$src" && -d "$nvim_dir" ]] || return 0
    if [[ -e "$dest" && ! -L "$dest" ]]; then
        return 0
    fi
    mkdir -p "$colors_dir"
    ln -sfn -- "$src" "$dest"
}

publish_nvim_colorscheme

# Publish the mode through the standard settings consumed by GTK,
# xdg-desktop-portal and browsers using "Automatic/System" appearance.
if command -v gsettings >/dev/null 2>&1; then
    if [[ "$MODE" == dark ]]; then
        gsettings set org.gnome.desktop.interface color-scheme prefer-dark 2>/dev/null || warn "could not set GTK color scheme"
        gsettings set org.gnome.desktop.interface gtk-theme Adwaita-dark 2>/dev/null || warn "could not set GTK theme"
    else
        gsettings set org.gnome.desktop.interface color-scheme prefer-light 2>/dev/null || warn "could not set GTK color scheme"
        gsettings set org.gnome.desktop.interface gtk-theme Adwaita 2>/dev/null || warn "could not set GTK theme"
    fi
    if [[ "$ACTIVE_ICON_THEME" == kanso-custom ]]; then
        # Brief toggle forces running GTK4 apps to invalidate cached SVG textures on tint updates.
        gsettings set org.gnome.desktop.interface icon-theme Adwaita 2>/dev/null || true
    fi
    gsettings set org.gnome.desktop.interface icon-theme "$ACTIVE_ICON_THEME" 2>/dev/null || warn "could not set GTK icon theme"
    gsettings set org.gnome.desktop.sound event-sounds false 2>/dev/null || true
    gsettings set org.gnome.desktop.sound input-feedback-sounds false 2>/dev/null || true
    gsettings set org.gnome.desktop.wm.preferences audible-bell false 2>/dev/null || true
fi

python - "${XDG_CONFIG_HOME:-${HOME:?HOME is not set}/.config}" <<'PY_GTK_BELL' 2>/dev/null || true
import configparser, pathlib, sys
cfg_root = pathlib.Path(sys.argv[1])
for version in ('gtk-3.0', 'gtk-4.0'):
    path = cfg_root / version / 'settings.ini'
    path.parent.mkdir(parents=True, exist_ok=True)
    cp = configparser.ConfigParser(interpolation=None)
    if path.is_file():
        cp.read(path, encoding='utf-8')
    if not cp.has_section('Settings'):
        cp.add_section('Settings')
    cp.set('Settings', 'gtk-error-bell', '0')
    with path.open('w', encoding='utf-8') as handle:
        cp.write(handle, space_around_delimiters=False)
PY_GTK_BELL

if [[ "$NO_RELOAD" == false ]]; then
    PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" python -c \
        'from render_icon_theme import refresh_kde_icons; refresh_kde_icons()'
fi

python - "$SCRIPT_DIR" "$PRESERVE_WALLPAPER" <<'PY_VIDEO'
import sys
sys.path.insert(0, sys.argv[1])
from settings_backend import Preferences
preferences = Preferences()
with preferences.transaction():
    data = preferences.read()
    if sys.argv[2] != 'true' and data.get('wallpaper', {}).get('enabled'):
        data['wallpaper']['enabled'] = False
        preferences.save(data)
PY_VIDEO
python "$SCRIPT_DIR/shell_preferences.py" --theme "$THEME" --mode "$MODE" >/dev/null
if [[ -v wallpaper_lock ]]; then
    flock -u "$wallpaper_lock"
    exec {wallpaper_lock}<&-
    unset wallpaper_lock
fi

if [[ "$NO_RELOAD" == false ]]; then
    if command -v hyprctl >/dev/null 2>&1; then
        hyprctl reload >/dev/null 2>&1 || warn "Hyprland reload failed; restart or reload it manually"
        reassert_hyprshell_layer_rule
        if command -v awww >/dev/null 2>&1; then
            if ! awww query >/dev/null 2>&1 && command -v awww-daemon >/dev/null 2>&1; then
                awww-daemon </dev/null >/dev/null 2>&1 &
                disown 2>/dev/null || true
                sleep 0.2
            fi
            awww_transition="grow"
            if [[ -f "$STATE_DIR/wallpaper-transition" ]]; then
                awww_transition=$(<"$STATE_DIR/wallpaper-transition")
                awww_transition=${awww_transition//$'\n'/}
            fi
            if [[ "$awww_transition" == random ]]; then
                awww_pool=(wipe-right wipe-up wipe-left wipe-down fade grow outer wave)
                awww_transition=${awww_pool[$((RANDOM % ${#awww_pool[@]}))]}
            fi
            awww_args=(img "$STATE_DIR/current-wallpaper" --transition-duration 0.65 --transition-fps 60 --transition-bezier .22,1,.36,1)
            case "$awww_transition" in
                wipe-right) awww_args+=(--transition-type wipe --transition-angle 0) ;;
                wipe-up)    awww_args+=(--transition-type wipe --transition-angle 90) ;;
                wipe-left)  awww_args+=(--transition-type wipe --transition-angle 180) ;;
                wipe-down)  awww_args+=(--transition-type wipe --transition-angle 270) ;;
                fade)       awww_args+=(--transition-type fade) ;;
                grow)       awww_args+=(--transition-type grow --transition-pos center) ;;
                outer)      awww_args+=(--transition-type outer --transition-pos center) ;;
                wave)       awww_args+=(--transition-type wave --transition-angle 30 --transition-wave 20,20) ;;
                none)       awww_args+=(--transition-type none) ;;
                *)          awww_args+=(--transition-type grow --transition-pos center) ;;
            esac
            awww "${awww_args[@]}" >/dev/null 2>&1 \
                || warn "Could not update wallpaper via awww"
        else
            mapfile -t monitors < <(if command -v jq >/dev/null 2>&1; then
                hyprctl monitors -j 2>/dev/null | jq -r '.[].name' 2>/dev/null || true
            else
                hyprctl monitors 2>/dev/null | awk '/^Monitor / {print $2}' || true
            fi)
            if ((${#monitors[@]} == 0)); then
                monitors=("")
            fi
            for monitor in "${monitors[@]}"; do
                hyprctl hyprpaper wallpaper "$monitor,$STATE_DIR/current-wallpaper,cover" >/dev/null 2>&1 \
                    || warn "Could not update wallpaper on ${monitor:-the default display}"
            done
        fi
    else
        warn "hyprctl is unavailable; live Hyprland reload skipped"
    fi
    if [[ "$PRESERVE_WALLPAPER" == false ]] && command -v systemctl >/dev/null 2>&1; then
        systemctl --user stop kanso-live-wallpaper.service >/dev/null 2>&1 || true
    fi
    pkill -USR1 kitty >/dev/null 2>&1 || true
    if command -v gapplication >/dev/null 2>&1 && gapplication action org.kanso_os.Shell refresh-theme >/dev/null 2>&1; then
        : # Theme and bar material changes apply live without restarting the shell unit.
    elif command -v systemctl >/dev/null 2>&1 && systemctl --user is-active --quiet kanso-desktop-session.target; then
        # Explicit appearance changes are not automatic crash-restart attempts.
        systemctl --user reset-failed kanso-shell.service >/dev/null 2>&1 || true
        systemctl --user restart kanso-shell.service >/dev/null 2>&1 || warn "Could not refresh the selected bar"
    fi
    sync_greeter_appearance
fi

printf 'Theme activated: %s (%s mode)\n' "$THEME" "$MODE"
