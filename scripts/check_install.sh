#!/usr/bin/env bash

set -Eeuo pipefail
IFS=$'\n\t'

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
REPO_ROOT=$(cd -- "$SCRIPT_DIR/.." && pwd -P)
ERRORS=0
STRICT=false
case ${1:-} in
    --strict) STRICT=true ;;
    '') ;;
    --help) printf 'Usage: %s [--strict]\nStrict mode requires every development dependency and rejects skipped tests.\n' "$0"; exit 0 ;;
    *) printf 'Unknown argument: %s\n' "$1" >&2; exit 2 ;;
esac
(( $# <= 1 )) || { printf 'Too many arguments.\n' >&2; exit 2; }
# Tests and parsers must not leave bytecode in the source or dry-run copy.
export PYTHONDONTWRITEBYTECODE=1

if [[ $STRICT == true ]]; then
    [[ -f /etc/arch-release ]] || { printf 'Strict checks require Arch; use make check for the isolated environment.\n' >&2; exit 1; }
    for dependency in git python rg pacman stow desktop-file-validate ruff shellcheck actionlint cargo; do
        command -v "$dependency" >/dev/null || { printf 'Missing required dependency: %s. See packages/dev-arch.txt or use make check.\n' "$dependency" >&2; exit 1; }
    done
    python - <<'PY'
import cairo
import gi
import PIL
gi.require_version('Gtk', '4.0')
gi.require_version('Gtk4LayerShell', '1.0')
from gi.repository import Gtk, Gtk4LayerShell
PY
fi

fail() {
    printf 'FAIL: %s\n' "$1" >&2
    ERRORS=$((ERRORS + 1))
}

pass() {
    printf 'PASS: %s\n' "$1"
}

trim() {
    local value=$1
    value=${value#"${value%%[![:space:]]*}"}
    value=${value%"${value##*[![:space:]]}"}
    printf '%s' "$value"
}

if command -v rg >/dev/null 2>&1; then
    HOME_PATH_CHECKER=rg
    pass 'ripgrep is available for portability scanning'
elif command -v grep >/dev/null 2>&1; then
    HOME_PATH_CHECKER=grep
    printf 'WARN: ripgrep is unavailable; using grep for portability scanning.\n' >&2
else
    HOME_PATH_CHECKER=none
    fail 'neither ripgrep nor grep is available for portability scanning'
fi

read_manifest() {
    local manifest=$1 output_name=$2 line value
    local -n output=$output_name
    output=()
    if [[ ! -f "$manifest" ]]; then
        fail "missing manifest: ${manifest#"$REPO_ROOT/"}"
        return
    fi
    while IFS= read -r line || [[ -n "$line" ]]; do
        line=${line%%#*}
        value=$(trim "$line")
        [[ -n "$value" ]] || continue
        if [[ ! "$value" =~ ^[[:alnum:]@._+:-]+$ ]]; then
            fail "invalid manifest entry '$value' in ${manifest#"$REPO_ROOT/"}"
            continue
        fi
        output+=("$value")
    done <"$manifest"
}

PACMAN_PACKAGES=()
AUR_PACKAGES=()
STOW_PACKAGES=()
if [[ $STRICT == true ]]; then
    DEVELOPMENT_PACKAGES=()
    read_manifest "$REPO_ROOT/packages/dev-arch.txt" DEVELOPMENT_PACKAGES
    printf 'Development tool/package versions:\n'
    pacman -Q "${DEVELOPMENT_PACKAGES[@]}" || { printf 'The development package manifest is not installed completely.\n' >&2; exit 1; }
    if make -C "$REPO_ROOT" material-check; then pass 'native material build and headless checks'; else fail 'native material build or headless checks'; fi
    if make -C "$REPO_ROOT" shell-check; then pass 'native Rust shell build and unit checks'; else fail 'native Rust shell build or unit checks'; fi
fi
read_manifest "$REPO_ROOT/packages/pacman.txt" PACMAN_PACKAGES
read_manifest "$REPO_ROOT/packages/aur.txt" AUR_PACKAGES
read_manifest "$REPO_ROOT/packages/stow.txt" STOW_PACKAGES

if rg -n '^(hyprshell|hyprshell-bin|hyprswitch)([[:space:]]|$)' \
    "$REPO_ROOT/packages/pacman.txt" "$REPO_ROOT/packages/aur.txt" >/dev/null 2>&1; then
    fail 'package manifests must not install a separate switcher'
else
    pass 'package manifests use the native shell switcher'
fi

declare -A PACKAGES=()
for package in "${PACMAN_PACKAGES[@]}" "${AUR_PACKAGES[@]}"; do
    if [[ -n "${PACKAGES[$package]+x}" ]]; then
        fail "duplicate package in pacman/aur manifests: $package"
    fi
    PACKAGES[$package]=1
done
if ((${#PACKAGES[@]} > 0)); then
    pass 'package manifests contain unique valid entries'
fi
if [[ -n "${PACKAGES[kitty]+x}" ]]; then
    pass 'Kitty is installed for terminal desktop entries'
else
    fail 'package manifests omit Kitty required by the application launcher'
fi

declare -A STOW_SEEN=()
for package in "${STOW_PACKAGES[@]}"; do
    if [[ ! "$package" =~ ^[[:alnum:]][[:alnum:]_-]*$ ]]; then
        fail "invalid Stow package directory name: $package"
    fi
    if [[ -n "${STOW_SEEN[$package]+x}" ]]; then
        fail "duplicate Stow package: $package"
    fi
    STOW_SEEN[$package]=1
done

if [[ -f "$REPO_ROOT/packages/stow.txt" ]]; then
    pass 'packages/stow.txt is present and parses'
fi

if [[ -x "$REPO_ROOT/scripts/install_hyprshell_alpha.sh" ]]; then
    pass 'Hyprshell alpha installer is executable'
else
    fail 'Hyprshell alpha installer is missing or not executable'
fi
shell_scripts=("$REPO_ROOT/configs/kanso/.local/bin/kanso" "$REPO_ROOT/configs/kanso/.local/bin/kanso-store" "$REPO_ROOT/configs/kanso/.local/bin/kanso-welcome" "$REPO_ROOT/configs/kanso/.local/bin/kanso-settings" "$REPO_ROOT/configs/kanso/.local/bin/kanso-task-manager" "$REPO_ROOT/configs/kanso/.local/bin/desktop-cua" "$REPO_ROOT/configs/kanso/.local/bin/kanso-openclaw")
script_search_dirs=("$REPO_ROOT/scripts" "$REPO_ROOT/system/greeter")
[[ -d "$REPO_ROOT/transitions" ]] && script_search_dirs+=("$REPO_ROOT/transitions")
while IFS= read -r -d '' script; do shell_scripts+=("$script"); done < <(find "${script_search_dirs[@]}" -type f -name '*.sh' -print0)
for script in "${shell_scripts[@]}"; do
    if [[ "$script" == "$REPO_ROOT/transitions/"* ]]; then
        pass "system template syntax is checked; installer owns its target mode: ${script#"$REPO_ROOT/"}"
    elif [[ -x "$script" ]]; then
        pass "script is executable: ${script#"$REPO_ROOT/"}"
    else
        fail "script is not executable: ${script#"$REPO_ROOT/"}"
    fi
    if bash -n "$script"; then
        pass "bash syntax: ${script#"$REPO_ROOT/"}"
    else
        fail "bash syntax: ${script#"$REPO_ROOT/"}"
    fi
done

if [[ $STRICT == true ]]; then
    if shellcheck --severity=error "${shell_scripts[@]}"; then pass 'ShellCheck correctness'; else fail 'ShellCheck correctness'; fi
    ruff_targets=("$REPO_ROOT/scripts" "$REPO_ROOT/tests" "$REPO_ROOT/system/greeter")
    [[ -d "$REPO_ROOT/transitions" ]] && ruff_targets+=("$REPO_ROOT/transitions")
    if ruff check --no-cache --config "$REPO_ROOT/ruff.toml" "${ruff_targets[@]}"; then pass 'Ruff correctness'; else fail 'Ruff correctness'; fi
    if (cd "$REPO_ROOT" && actionlint); then pass 'GitHub Actions workflow'; else fail 'GitHub Actions workflow'; fi
    if python "$REPO_ROOT/scripts/project_metadata.py" --check; then pass 'development release metadata'; else fail 'development release metadata'; fi
fi

for required in \
    "$REPO_ROOT/README.md" \
    "$REPO_ROOT/packages/pacman.txt" \
    "$REPO_ROOT/packages/aur.txt" \
    "$REPO_ROOT/packages/stow.txt" \
    "$REPO_ROOT/packaging/kanso/kanso-meta/PKGBUILD" \
    "$REPO_ROOT/catalog/kanso-catalog.json" \
    "$REPO_ROOT/system/plymouth/kanso/kanso.plymouth" \
    "$REPO_ROOT/themes/dot_mono/palette.toml" \
    "$REPO_ROOT/themes/dot_spectrum/palette.toml" \
    "$REPO_ROOT/themes/catpuccin_mocha/palette.toml" \
    "$REPO_ROOT/themes/cloud/palette.toml" \
    "$REPO_ROOT/themes/cloud_ink/palette.toml" \
    "$REPO_ROOT/themes/sea_glass/palette.toml" \
    "$REPO_ROOT/themes/liquid_glass/palette.toml" \
    "$REPO_ROOT/themes/y2k/palette.toml" \
    "$REPO_ROOT/docs/ROADMAP.md"; do
    [[ -f "$required" ]] || fail "required project file is missing: ${required#"$REPO_ROOT/"}"
done

for package in "${STOW_PACKAGES[@]}"; do
    tracked_count=$(git -C "$REPO_ROOT" ls-files --cached -- "configs/$package" | wc -l)
    if ((tracked_count > 0)); then
        pass "default Stow package has tracked files: $package"
    else
        fail "default Stow package has no tracked files: $package"
    fi
done

pkgbuild_count=0
for pkgbuild in "$REPO_ROOT"/packaging/kanso/*/PKGBUILD; do
    [[ -f "$pkgbuild" ]] || continue
    pkgbuild_count=$((pkgbuild_count + 1))
    if bash -n "$pkgbuild"; then
        pass "PKGBUILD bash syntax: ${pkgbuild#"$REPO_ROOT/"}"
    else
        fail "PKGBUILD bash syntax: ${pkgbuild#"$REPO_ROOT/"}"
    fi
done
if ((pkgbuild_count > 0)); then
    pass "Kanso packaging PKGBUILDs validated ($pkgbuild_count)"
else
    fail 'no Kanso PKGBUILDs found under packaging/kanso/'
fi

if command -v desktop-file-validate >/dev/null 2>&1; then
    if desktop-file-validate "$REPO_ROOT/configs/kanso/.local/share/applications/org.kanso_os.DesktopMenu.desktop"; then
        pass 'Settings launcher entry validates'
    else
        fail 'Settings launcher entry is invalid'
    fi
    if desktop-file-validate "$REPO_ROOT/configs/kanso/.local/share/applications/org.kanso_os.Backup.desktop"; then
        pass 'Backup launcher entry validates'
    else
        fail 'Backup launcher entry is invalid'
    fi
    if desktop-file-validate "$REPO_ROOT/configs/kanso/.local/share/applications/org.kanso_os.TaskManager.desktop"; then
        pass 'Task Manager launcher entry validates'
    else
        fail 'Task Manager launcher entry is invalid'
    fi
    if desktop-file-validate "$REPO_ROOT/configs/kanso/.local/share/applications/org.kanso_os.Store.desktop"; then
        pass 'Kanso Store launcher entry validates'
    else
        fail 'Kanso Store launcher entry is invalid'
    fi
fi

if command -v python >/dev/null 2>&1; then
    test_command=(python -m unittest discover -s "$REPO_ROOT/tests")
    [[ $STRICT == false ]] || test_command=(python "$REPO_ROOT/scripts/run_tests.py")
    if "${test_command[@]}"; then
        pass 'Settings backend and shortcut discovery'
    else
        fail 'Settings backend and shortcut discovery'
    fi
    py_search_dirs=("$REPO_ROOT/scripts" "$REPO_ROOT/tests" "$REPO_ROOT/system/greeter")
    [[ -d "$REPO_ROOT/transitions" ]] && py_search_dirs+=("$REPO_ROOT/transitions")
    while IFS= read -r -d '' python_script; do
        if python - "$python_script" <<'PY'
import ast
import sys
from pathlib import Path
ast.parse(Path(sys.argv[1]).read_text(encoding="utf-8"), filename=sys.argv[1])
PY
        then
            pass "Python syntax: ${python_script#"$REPO_ROOT/"}"
        else
            fail "Python syntax: ${python_script#"$REPO_ROOT/"}"
        fi
    done < <(find "${py_search_dirs[@]}" -type f -name '*.py' -print0)

    while IFS= read -r -d '' toml_file; do
        if python - "$toml_file" <<'PY'
import sys
import tomllib
with open(sys.argv[1], "rb") as handle:
    tomllib.load(handle)
PY
        then
            pass "TOML parses: ${toml_file#"$REPO_ROOT/"}"
        else
            fail "TOML parses: ${toml_file#"$REPO_ROOT/"}"
        fi
    done < <(find "$REPO_ROOT" -type f -name '*.toml' -not -path '*/.git/*' -print0)

    while IFS= read -r -d '' json_file; do
        if python - "$json_file" <<'PY'
import json
import sys
with open(sys.argv[1], encoding="utf-8") as handle:
    json.load(handle)
PY
        then
            pass "JSON parses: ${json_file#"$REPO_ROOT/"}"
        else
            fail "JSON parses: ${json_file#"$REPO_ROOT/"}"
        fi
    done < <(find "$REPO_ROOT" -type f -name '*.json' -not -path '*/.git/*' -not -path '*/.agents/*' -print0)

    for theme in catppuccin_frappe catppuccin_macchiato catpuccin_mocha cloud cloud_ink dot_mono dot_spectrum liquid_glass sea_glass y2k y2k_light y2k_air; do
        for mode in dark light; do
            palette_asset="$REPO_ROOT/themes/$theme/palette.toml"
            [[ "$mode" == light ]] && palette_asset="$REPO_ROOT/themes/$theme/palette-light.toml"
            if python "$REPO_ROOT/scripts/render_hyprlock.py" "$palette_asset" "$mode" >/dev/null && \
                python "$REPO_ROOT/scripts/render_oh_my_posh.py" "$palette_asset" >/dev/null && \
                python "$REPO_ROOT/scripts/render_qt6ct.py" "$palette_asset" >/dev/null && \
                python "$REPO_ROOT/scripts/render_qt6ct_stylesheet.py" "$mode" >/dev/null && \
                python "$REPO_ROOT/scripts/render_qt6ct_config.py" "/tmp/kanso-state" "$mode" >/dev/null && \
                python "$REPO_ROOT/scripts/render_kdeglobals.py" "$palette_asset" "$mode" >/dev/null && \
                python "$REPO_ROOT/scripts/render_kdeglobals.py" "$palette_asset" "$mode" --colorscheme >/dev/null && \
                python "$REPO_ROOT/scripts/render_hyprshell.py" "$palette_asset" >/dev/null; then
                pass "generated desktop assets: $theme/$mode"
            else
                fail "generated desktop assets: $theme/$mode"
            fi
        done
    done

    dark_qt6ct_stylesheet=$(python "$REPO_ROOT/scripts/render_qt6ct_stylesheet.py" dark)
    light_qt6ct_stylesheet=$(python "$REPO_ROOT/scripts/render_qt6ct_stylesheet.py" light)
    if [[ "$dark_qt6ct_stylesheet" == *'QMainWindow::separator'* && \
        "$dark_qt6ct_stylesheet" == *'QDockWidget::separator'* && \
        "$dark_qt6ct_stylesheet" == *'QSplitter::handle'* && \
        "$dark_qt6ct_stylesheet" == *'QSplitterHandle'* && \
        "$dark_qt6ct_stylesheet" == *'background: transparent'* && \
        "$light_qt6ct_stylesheet" != *'QSplitter::handle'* ]]; then
        pass 'dark Qt splitter grip is suppressed without changing light mode'
    else
        fail 'Qt splitter grip stylesheet mode selection'
    fi

    dot_qt=$(python "$REPO_ROOT/scripts/render_qt6ct.py" "$REPO_ROOT/themes/dot_mono/palette.toml")
    dot_qt_window=$(printf '%s\n' "$dot_qt" | sed -n 's/^active_colors=//p' | awk -F', ' '{print $11}')
    dot_kde=$(python "$REPO_ROOT/scripts/render_kdeglobals.py" "$REPO_ROOT/themes/dot_mono/palette.toml" dark --colorscheme)
    dot_kde_window=$(printf '%s\n' "$dot_kde" | awk -F= '/^\[Colors:Window\]/{section=1; next} /^\[/{section=0} section && /^BackgroundNormal=/{print $2; exit}')
    if [[ "$dot_qt_window" == '#ff0a0a0c' && "$dot_kde_window" == '10,10,12' ]]; then
        pass 'dot_mono dark Dolphin sidebar matches obsidian window surface'
    else
        fail 'dot_mono dark Dolphin sidebar mismatch'
    fi

    if dolphin_dry_run=$(HOME="/tmp/kanso-check-home" XDG_CONFIG_HOME="/tmp/kanso-check-home/.config" \
        "$REPO_ROOT/scripts/switch_theme.sh" --dry-run --no-reload --mode dark sea_glass 2>&1); then
        if [[ "$dolphin_dry_run" == *'KDE color scheme:'*'.colors'* && \
            "$dolphin_dry_run" == *'Dolphin color source:'*'ColorScheme=KansoSeaGlassDark'* ]]; then
            pass 'Dolphin follows the generated Qt6ct palette'
        else
            fail 'Dolphin dry-run omitted the generated KDE color scheme'
        fi
    else
        fail 'Dolphin theme dry-run'
    fi

    if python "$REPO_ROOT/scripts/packaging/build_repo.py" --validate; then
        pass 'Kanso packaging repo validation (build_repo.py --validate)'
    else
        fail 'Kanso packaging repo validation (build_repo.py --validate)'
    fi
    if python "$REPO_ROOT/scripts/kanso_catalog.py" --validate; then
        pass 'Kanso Store catalog validation (kanso_catalog.py --validate)'
    else
        fail 'Kanso Store catalog validation (kanso_catalog.py --validate)'
    fi
    if python "$REPO_ROOT/scripts/iso/build_vm_image.py" --validate; then
        pass 'Kanso OS ISO & VM image pipeline validation (build_vm_image.py --validate)'
    else
        fail 'Kanso OS ISO & VM image pipeline validation (build_vm_image.py --validate)'
    fi
    if python - "$REPO_ROOT" <<'PYLINKS'
import re, sys
from pathlib import Path

root = Path(sys.argv[1])
md_files = [
    p for p in (
        root / "README.md",
        root / "AGENTS.md",
        root / "CONTRIBUTING.md",
        root / "SECURITY.md",
        root / "LICENSING.md",
        root / "CODE_OF_CONDUCT.md",
        *sorted((root / "docs").glob("*.md")),
    ) if p.is_file()
]
link_re = re.compile(r'\[[^\]]+\]\(([^)]+)\)')
broken = []
for md in md_files:
    text = re.sub(r'```.*?```', '', md.read_text(encoding="utf-8"), flags=re.S)
    for match in link_re.finditer(text):
        target = match.group(1).strip().split()[0]
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        rel = target.split("#", 1)[0]
        if rel and not (md.parent / rel).resolve().exists():
            broken.append(f"{md.relative_to(root)} -> {target}")
if broken:
    print("Broken relative markdown links:\n  " + "\n  ".join(broken), file=sys.stderr)
    sys.exit(1)
PYLINKS
    then
        pass 'Markdown documentation links resolve cleanly'
    else
        fail 'Markdown documentation links resolve cleanly'
    fi
else
    printf 'WARN: python is unavailable; TOML/JSON parsing was skipped.\n' >&2
fi

# Active tracked and untracked non-ignored files are checked. The tracked
# HyprPanel archive is an intentional historical snapshot, and
# settings/preferences.json holds live per-machine paths (wallpapers, backups)
# while settings/defaults.json is checked as the portable template.
hardcoded_files=()
while IFS= read -r -d '' candidate_file; do
    case "$candidate_file" in
        backups/*|TODO.txt|*.bac|settings/preferences.json) continue ;;
    esac
    if [[ "$HOME_PATH_CHECKER" == rg ]]; then
        has_home_path=false
        rg -n --text '/home/[[:alnum:]._+-]+' "$REPO_ROOT/$candidate_file" >/dev/null 2>&1 && has_home_path=true
    elif [[ "$HOME_PATH_CHECKER" == grep ]]; then
        has_home_path=false
        grep -nE '/home/[[:alnum:]._+-]+' "$REPO_ROOT/$candidate_file" >/dev/null 2>&1 && has_home_path=true
    else
        has_home_path=false
    fi
    if [[ -f "$REPO_ROOT/$candidate_file" && "$has_home_path" == true ]]; then
        hardcoded_files+=("$candidate_file")
    fi
done < <(git -C "$REPO_ROOT" ls-files --cached --others --exclude-standard -z)
if ((${#hardcoded_files[@]} == 0)); then
    pass 'active tracked files contain no hardcoded /home/<user> references'
else
    fail "active tracked files contain hardcoded home paths: ${hardcoded_files[*]}"
fi

if ((ERRORS)); then
    printf '%s\n' "$ERRORS development validation error(s)." >&2
    exit 1
fi
printf '%s\n' 'Development validation passed.'
