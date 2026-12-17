#!/usr/bin/env bash

set -Eeuo pipefail

VERSION="4.11.0-alpha.1"
SCRIPT_DIR=$(cd -- "$(dirname -- "$0")" && pwd)
REPO_ROOT=$(cd -- "$SCRIPT_DIR/.." && pwd)
INSTALL_ROOT="${CARGO_INSTALL_ROOT:-${HOME:?HOME is not set}/.local}"
HYPRSHELL_BIN="$INSTALL_ROOT/bin/hyprshell"
PATCH_SOURCE="$REPO_ROOT/vendor/hyprshell-windows-lib"
PATCH_MARKER="$INSTALL_ROOT/share/kanso-hyprshell-alpha-origin"

PATCH_FILES=(
    "$PATCH_SOURCE/Cargo.toml"
    "$PATCH_SOURCE/src/switch/clients.rs"
    "$PATCH_SOURCE/src/switch/root.rs"
)

die() {
    printf 'Hyprshell alpha install failed: %s\n' "$1" >&2
    exit 1
}

command -v rustup >/dev/null 2>&1 || die 'rustup is required; install the rustup package first'
for patch_file in "${PATCH_FILES[@]}"; do
    [[ -f "$patch_file" ]] || die "patched Hyprshell source is missing: $patch_file"
done
mkdir -p -- "$INSTALL_ROOT/bin"

PATCH_FINGERPRINT=$(sha256sum "${PATCH_FILES[@]}" | sha256sum | awk '{print $1}')

if [[ -x "$HYPRSHELL_BIN" ]] \
    && "$HYPRSHELL_BIN" --version 2>/dev/null | grep -Fq "hyprshell $VERSION" \
    && [[ -f "$PATCH_MARKER" ]] \
    && grep -Fqx "$PATCH_FINGERPRINT" "$PATCH_MARKER"; then
    printf 'Hyprshell %s is already installed at %s\n' "$VERSION" "$HYPRSHELL_BIN"
    exit 0
fi

if ! rustup toolchain list 2>/dev/null | grep -q '^stable'; then
    printf 'Installing the minimal stable Rust toolchain for Hyprshell...\n'
    rustup toolchain install stable --profile minimal
fi

printf 'Installing Hyprshell %s into %s...\n' "$VERSION" "$INSTALL_ROOT/bin"
PATCH_CONFIG=$(mktemp)
trap 'rm -f -- "$PATCH_CONFIG"' EXIT
printf '[patch.crates-io]\nhyprshell-windows-lib = { path = "%s" }\n' \
    "$PATCH_SOURCE" >"$PATCH_CONFIG"
rustup run stable cargo install \
    --config "$PATCH_CONFIG" \
    --force \
    --root "$INSTALL_ROOT" \
    "hyprshell@$VERSION"

"$HYPRSHELL_BIN" --version 2>/dev/null | grep -Fq "hyprshell $VERSION" \
    || die "installed binary did not report version $VERSION"
mkdir -p -- "$(dirname -- "$PATCH_MARKER")"
printf '%s\n' "$PATCH_FINGERPRINT" >"$PATCH_MARKER"
printf 'Hyprshell %s is ready at %s\n' "$VERSION" "$HYPRSHELL_BIN"
