#!/usr/bin/env bash

set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
REPO_ROOT=$(cd -- "$SCRIPT_DIR/.." && pwd -P)
STATE_DIR="${HOME:?HOME is not set}/.local/state/kanso"
MARKER="$STATE_DIR/.managed-by-kanso"
WALLPAPER_TARGET="$STATE_DIR/current-wallpaper"
WALLPAPER_DIRECTORY_STATE="$STATE_DIR/wallpaper-directory"
COLOR_CLASSIFIER="$SCRIPT_DIR/wallpaper_colors.py"
WALLPAPER_BROWSER="$SCRIPT_DIR/wallpaper_picker.py"
COLOR_PICKER_THEME="$REPO_ROOT/rofi/.config/rofi/wallpaper_colors.rasi"
[[ -f "$COLOR_PICKER_THEME" ]] || COLOR_PICKER_THEME="${XDG_CONFIG_HOME:-$HOME/.config}/rofi/wallpaper_colors.rasi"
WALLPAPER_PICKER_THEME="$REPO_ROOT/rofi/.config/rofi/wallpaper_grid.rasi"
[[ -f "$WALLPAPER_PICKER_THEME" ]] || WALLPAPER_PICKER_THEME="${XDG_CONFIG_HOME:-$HOME/.config}/rofi/wallpaper_grid.rasi"
DIRECTORY_OVERRIDE=false
REFRESH_REFERENCE=false
REFERENCE="$STATE_DIR/shortcut-reference.png"
WALLPAPER=""
INDEX_DIRECTORY=""

warn() {
    printf 'Warning: %s\n' "$1" >&2
}

die() {
    printf 'Error: %s\n' "$1" >&2
    exit 1
}

ensure_state_dir() {
    if [[ -L "$STATE_DIR" || ( -e "$STATE_DIR" && ! -d "$STATE_DIR" ) ]]; then
        die "state path is not a real directory: $STATE_DIR"
    fi
    if [[ -d "$STATE_DIR" ]]; then
        [[ -f "$MARKER" && ! -L "$MARKER" ]] || die "refusing unmarked state directory: $STATE_DIR"
    else
        mkdir -p -- "$STATE_DIR"
        printf 'This directory is managed by kanso.\n' >"$MARKER"
    fi
}

save_directory_state() {
    local directory=$1
    ensure_state_dir
    local temporary
    temporary=$(mktemp "$STATE_DIR/.wallpaper-directory.XXXXXX")
    printf '%s\n' "$directory" >"$temporary"
    mv -f -- "$temporary" "$WALLPAPER_DIRECTORY_STATE"
}

display_label() {
    local path=$1
    if [[ "$path" == "$REPO_ROOT"/* ]]; then
        printf 'repo/%s' "${path#"$REPO_ROOT"/}"
    elif [[ "$path" == "$HOME"/* ]]; then
        printf 'home/%s' "${path#"$HOME"/}"
    else
        printf '%s' "$path"
    fi
}

if (($#)); then
    case "$1" in
        --shortcut-reference|--refresh-reference)
            # A running wallpaper service may still pass the old explicit path.
            if [[ "$1" == --refresh-reference && $# == 2 ]]; then
                [[ "$2" == "$REFERENCE" ]] || die "unexpected reference path: $2"
            else
                (($# == 1)) || die "unexpected argument for $1"
            fi
            [[ "$1" != --refresh-reference ]] || REFRESH_REFERENCE=true
            WALLPAPER=$REFERENCE
            ;;
        --directory)
            (($# == 2)) || die "expected --directory PATH"
            [[ -d "$2" ]] || die "wallpaper directory does not exist: $2"
            INDEX_DIRECTORY=$(cd -- "$2" && pwd -P)
            DIRECTORY_OVERRIDE=true
            ;;
        --*)
            die "unknown argument: $1"
            ;;
        *)
            (($# == 1)) || die "expected a wallpaper path or --directory PATH"
            WALLPAPER=$1
            ;;
    esac
fi

if [[ -z "$WALLPAPER" && "$DIRECTORY_OVERRIDE" == false ]] \
    && command -v gdbus >/dev/null 2>&1; then
    if gdbus call --session \
        --dest org.kanso_os.WallpaperPicker \
        --object-path /org/kanso_os/WallpaperPicker \
        --method org.gtk.Application.Activate '{}' >/dev/null 2>&1; then
        exit 0
    fi
fi

if [[ -z "$WALLPAPER" ]]; then
    if [[ -z "$INDEX_DIRECTORY" && -f "$WALLPAPER_DIRECTORY_STATE" && ! -L "$WALLPAPER_DIRECTORY_STATE" ]]; then
        candidate=$(<"$WALLPAPER_DIRECTORY_STATE")
        if [[ -d "$candidate" ]]; then
            INDEX_DIRECTORY=$(cd -- "$candidate" && pwd -P)
        else
            warn "saved wallpaper directory is unavailable; using the curated repository assets"
        fi
    fi
    default_directory="$REPO_ROOT/assets/wallpapers"
    [[ -d "$default_directory" ]] || default_directory="/usr/share/kanso/wallpapers"
    [[ -d "$default_directory" ]] || default_directory="$REPO_ROOT/assets"
    INDEX_DIRECTORY=${INDEX_DIRECTORY:-$default_directory}

    wallpaper_cache="${XDG_CACHE_HOME:-$HOME/.cache}/kanso"
    if [[ -f "$WALLPAPER_BROWSER" ]] \
        && python -c 'import gi; gi.require_version("Gtk", "4.0")' >/dev/null 2>&1; then
        picker_args=(
            --theme "$STATE_DIR/gtk-apps-theme.json"
            --cache-dir "$wallpaper_cache/wallpaper-thumbnails"
            --switcher "$SCRIPT_DIR/switch_wallpaper.sh"
            --directory "$INDEX_DIRECTORY"
        )
        [[ "$DIRECTORY_OVERRIDE" == true ]] && picker_args+=(--explicit-directory)
        exec python "$WALLPAPER_BROWSER" "${picker_args[@]}"
    fi

    # Portable fallback for systems without GTK/PyGObject.
    declare -a ALL_IMAGES=()
    declare -a FILTERED_IMAGES=()
    picker_dir=$(mktemp -d)
    cleanup_picker() { rm -rf -- "$picker_dir"; }
    trap cleanup_picker EXIT

    scan_images() {
        local image
        while IFS= read -r -d '' image; do
            if [[ -L "$image" ]]; then
                image=$(realpath -- "$image") || continue
            fi
            [[ "$image" == */Screenshots/* ]] && continue
            ALL_IMAGES+=("$image")
        done < <(find "$INDEX_DIRECTORY" -maxdepth 1 -xtype f \
            \( -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.png' -o -iname '*.webp' -o -iname '*.gif' \) -print0 2>/dev/null)
    }
    scan_images
    if ((${#ALL_IMAGES[@]} == 0)) && [[ "$DIRECTORY_OVERRIDE" == false && "$INDEX_DIRECTORY" != "$default_directory" ]]; then
        warn "saved wallpaper directory has no images; using the curated repository assets"
        INDEX_DIRECTORY=$default_directory
        scan_images
    fi

    ((${#ALL_IMAGES[@]} > 0)) || die "no wallpapers found"
    [[ "$DIRECTORY_OVERRIDE" == true ]] && save_directory_state "$INDEX_DIRECTORY"
    classification=""
    color_cache="$wallpaper_cache/wallpaper-colors.json"

    if command -v python >/dev/null 2>&1 && command -v magick >/dev/null 2>&1 \
        && [[ -f "$COLOR_CLASSIFIER" ]]; then
        image_manifest="$picker_dir/images.nul"
        classification_candidate="$picker_dir/classification.json"
        printf '%s\0' "${ALL_IMAGES[@]}" >"$image_manifest"
        if python "$COLOR_CLASSIFIER" scan "$color_cache" <"$image_manifest" >"$classification_candidate"; then
            mkdir -p -- "$wallpaper_cache"
            classification="$wallpaper_cache/wallpaper-classification.json"
            mv -f -- "$classification_candidate" "$classification"
        else
            warn "wallpaper color analysis failed; showing all wallpapers"
            classification=""
        fi
    fi

    FILTERED_IMAGES=("${ALL_IMAGES[@]}")
    FILTER_LABEL="All"
    if [[ -n "$classification" && -f "$COLOR_PICKER_THEME" ]]; then
        color_input="$picker_dir/colors.input"
        swatch_dir="${XDG_CACHE_HOME:-$HOME/.cache}/kanso/wallpaper-swatches"
        if python "$COLOR_CLASSIFIER" swatches "$swatch_dir"; then
            declare -a COLOR_SLUGS=()
            declare -a COLOR_LABELS=()
            while IFS=$'\t' read -r slug label _fill count; do
                [[ -n "$slug" ]] || continue
                COLOR_SLUGS+=("$slug")
                COLOR_LABELS+=("$label")
                printf '%s · %s\0icon\x1f%s/%s.svg\n' "$label" "$count" "$swatch_dir" "$slug" >>"$color_input"
            done < <(python "$COLOR_CLASSIFIER" choices "$classification")

            if ((${#COLOR_SLUGS[@]} > 0)); then
                selected_color_index=$(rofi -dmenu -i -no-custom -show-icons \
                    -format i -selected-row 0 -p 'Wallpaper · Color' \
                    -theme "$COLOR_PICKER_THEME" <"$color_input") || selected_color_index=0
                if [[ "$selected_color_index" =~ ^[0-9]+$ ]] \
                    && ((selected_color_index < ${#COLOR_SLUGS[@]})); then
                    selected_color=${COLOR_SLUGS[selected_color_index]}
                    FILTER_LABEL=${COLOR_LABELS[selected_color_index]}
                    if [[ "$selected_color" != all ]]; then
                        FILTERED_IMAGES=()
                        while IFS= read -r -d '' image; do
                            FILTERED_IMAGES+=("$image")
                        done < <(python "$COLOR_CLASSIFIER" filter "$selected_color" "$classification")
                    fi
                fi
            fi
        fi
    fi

    ((${#FILTERED_IMAGES[@]} > 0)) || die "no wallpapers matched the selected color"
    picker_input="$picker_dir/wallpapers.input"
    declare -A PATH_MAP=()
    for image in "${FILTERED_IMAGES[@]}"; do
        label=$(display_label "$image")
        PATH_MAP["$label"]=$image
        printf '%s\0icon\x1f%s\n' "$label" "$image" >>"$picker_input"
    done

    selected=$(rofi -dmenu -i -no-custom -show-icons -p "Wallpapers · $FILTER_LABEL" \
        -theme "$WALLPAPER_PICKER_THEME" <"$picker_input") || exit 0
    trap - EXIT
    cleanup_picker
    [[ -n "$selected" ]] || exit 0
    [[ -n "${PATH_MAP[$selected]:-}" ]] || die "selected wallpaper is not in the picker set"
    WALLPAPER=${PATH_MAP[$selected]}
fi

if [[ "$WALLPAPER" != "$REFERENCE" ]]; then
    [[ -f "$WALLPAPER" ]] || die "wallpaper not found: $WALLPAPER"
    WALLPAPER=$(realpath "$WALLPAPER")
fi
# Video selection uses the same still fallback and never feeds video to Hyprlock.
case "${WALLPAPER,,}" in
    *.mp4|*.webm|*.mkv|*.mov)
        exec python "$SCRIPT_DIR/live_wallpaper.py" set "$WALLPAPER"
        ;;
esac
# Flex follows each still image through the ordinary transactional theme pipeline.
if [[ "$WALLPAPER" != "$REFERENCE" && -f "$STATE_DIR/active-theme" && "$(<"$STATE_DIR/active-theme")" == flex ]]; then
    engine=builtin
    if [[ -f "$STATE_DIR/themes/flex/theme.json" ]]; then
        engine=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["source"].get("engine", "builtin"))' "$STATE_DIR/themes/flex/theme.json")
    fi
    python "$SCRIPT_DIR/theme_engine.py" flex "$WALLPAPER" --engine "$engine"
    "$SCRIPT_DIR/switch_theme.sh" --reset-wallpaper flex
    printf '%s\n' "$WALLPAPER" >"$STATE_DIR/wallpaper-source"
    exit 0
fi
ensure_state_dir
exec {wallpaper_lock}<"$STATE_DIR"
flock -x "$wallpaper_lock"
trap 'flock -u "$wallpaper_lock"' EXIT
if [[ "$REFRESH_REFERENCE" == true ]]; then
    # The user can pick another wallpaper before the refresh acquires the lock.
    [[ -f "$STATE_DIR/wallpaper-source" && "$(<"$STATE_DIR/wallpaper-source")" == "$REFERENCE" ]] || exit 0
fi
if [[ "$WALLPAPER" == "$REFERENCE" ]]; then
    python "$SCRIPT_DIR/shortcut_wallpaper.py" "$STATE_DIR" "$REFERENCE"
fi
if [[ "$REFRESH_REFERENCE" == false ]]; then
    # Explicit still selection retires only the supervised video player.
    python "$SCRIPT_DIR/live_wallpaper.py" stop >/dev/null 2>&1 || true
fi

if [[ -e "$WALLPAPER_TARGET" && ! -L "$WALLPAPER_TARGET" && ! -f "$WALLPAPER_TARGET" ]]; then
    die "current-wallpaper exists but is not a regular file: $WALLPAPER_TARGET"
fi

if [[ -f "$WALLPAPER_TARGET" && ! -L "$WALLPAPER_TARGET" ]] && cmp -s -- "$WALLPAPER" "$WALLPAPER_TARGET"; then
    # Selection intent matters even when pixels match a theme's mode image.
    printf '%s\n' "$WALLPAPER" >"$STATE_DIR/wallpaper-source"
    printf 'Wallpaper is already active: %s\n' "$WALLPAPER"
    exit 0
fi

temporary=$(mktemp "$STATE_DIR/.wallpaper.XXXXXX")
cleanup() { rm -f -- "$temporary"; flock -u "$wallpaper_lock"; }
trap cleanup EXIT
cp -- "$WALLPAPER" "$temporary"
mv -f -- "$temporary" "$WALLPAPER_TARGET"

if [[ "${KANSO_WALLPAPER_BACKEND:-auto}" != hyprpaper ]] && command -v awww >/dev/null 2>&1; then
    if ! awww query >/dev/null 2>&1 && command -v awww-daemon >/dev/null 2>&1; then
        awww-daemon >/dev/null 2>&1 &
        disown 2>/dev/null || true
        sleep 0.2
    fi
    awww_transition="grow"
    if [[ -f "$STATE_DIR/wallpaper-transition" ]]; then
        awww_transition=$(<"$STATE_DIR/wallpaper-transition")
        awww_transition=${awww_transition//$'\n'/}
    fi
    if [[ "$REFRESH_REFERENCE" == true ]]; then
        awww_transition=none
    elif [[ "$awww_transition" == random ]]; then
        awww_pool=(wipe-right wipe-up wipe-left wipe-down fade grow outer wave)
        awww_transition=${awww_pool[$((RANDOM % ${#awww_pool[@]}))]}
    fi
    awww_args=(img "$WALLPAPER_TARGET" --transition-duration 0.65 --transition-fps 60 --transition-bezier '.22,1,.36,1')
    case "$awww_transition" in
        wipe-right) awww_args+=(--transition-type wipe --transition-angle 0) ;;
        wipe-up)    awww_args+=(--transition-type wipe --transition-angle 90) ;;
        wipe-left)  awww_args+=(--transition-type wipe --transition-angle 180) ;;
        wipe-down)  awww_args+=(--transition-type wipe --transition-angle 270) ;;
        fade)       awww_args+=(--transition-type fade) ;;
        grow)       awww_args+=(--transition-type grow --transition-pos center) ;;
        outer)      awww_args+=(--transition-type outer --transition-pos center) ;;
        wave)       awww_args+=(--transition-type wave --transition-angle 30 --transition-wave '20,20') ;;
        none)       awww_args+=(--transition-type none) ;;
        *)          awww_args+=(--transition-type grow --transition-pos center) ;;
    esac
    awww "${awww_args[@]}" >/dev/null 2>&1 || warn "awww could not apply wallpaper"
elif command -v hyprctl >/dev/null 2>&1; then
    mapfile -t monitors < <(if command -v jq >/dev/null 2>&1; then
        hyprctl monitors -j 2>/dev/null | jq -r '.[].name' 2>/dev/null || true
    else
        hyprctl monitors 2>/dev/null | awk '/^Monitor / {print $2}' || true
    fi)
    if ((${#monitors[@]} == 0)); then
        monitors=("")
    fi
    for monitor in "${monitors[@]}"; do
        hyprctl hyprpaper wallpaper "$monitor,$WALLPAPER_TARGET" >/dev/null 2>&1 || true
    done
else
    warn "awww and hyprctl are unavailable; wallpaper was staged but not applied live"
fi

printf '%s\n' "$WALLPAPER" >"$STATE_DIR/wallpaper-source"
printf 'Wallpaper activated: %s\n' "$WALLPAPER"
