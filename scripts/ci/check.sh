#!/usr/bin/env bash
# The same isolated check environment locally and on hosted CI runners.
set -Eeuo pipefail
REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
command -v docker >/dev/null || { printf 'Docker is required for make check; see CONTRIBUTING.md.\n' >&2; exit 1; }
command -v python3 >/dev/null || { printf 'Python 3 is required to snapshot the checkout.\n' >&2; exit 1; }
check_dir=$(mktemp -d)
trap 'rm -rf -- "$check_dir"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
python3 "$REPO_ROOT/scripts/source_snapshot.py" "$check_dir/source"
python3 "$REPO_ROOT/scripts/fetch_wallpapers.py" --seed-test-stubs --dest "$check_dir/source/assets/wallpapers" >/dev/null
image=dotfiles-dev-checks
image_inputs=(
    scripts/ci/Dockerfile
    packages/dev-arch.txt
    native/shell/Cargo.toml
    native/shell/Cargo.lock
    native/installer/Cargo.toml
    native/installer/Cargo.lock
    native/installer/crates/kanso-installer-core/Cargo.toml
    native/installer/crates/kanso-installer-cli/Cargo.toml
    native/installer/crates/kanso-installer-gui/Cargo.toml
)
input_hash=$(
    cd -- "$check_dir/source"
    sha256sum "${image_inputs[@]}" | sha256sum | cut -d' ' -f1
)
cached_hash=$(docker image inspect --format '{{index .Config.Labels "io.kanso.dev-checks.inputs"}}' "$image" 2>/dev/null || true)
if [[ "$cached_hash" != "$input_hash" ]]; then
    docker_ctx="$check_dir/docker-context"
    for rel in "${image_inputs[@]}"; do
        mkdir -p "$docker_ctx/$(dirname -- "$rel")"
        cp -- "$check_dir/source/$rel" "$docker_ctx/$rel"
    done
    docker build \
        --network="${KANSO_DOCKER_BUILD_NETWORK:-host}" \
        --label "io.kanso.dev-checks.inputs=$input_hash" \
        --file "$docker_ctx/scripts/ci/Dockerfile" \
        --tag "$image" \
        "$docker_ctx"
fi
material_cache="${XDG_CACHE_HOME:-$HOME/.cache}/desktop-development/material-check"
shell_cache="${XDG_CACHE_HOME:-$HOME/.cache}/desktop-development/shell-check"
installer_cache="${XDG_CACHE_HOME:-$HOME/.cache}/desktop-development/installer-check"
mkdir -p "$material_cache" "$shell_cache" "$installer_cache"
docker run --rm --network=none --read-only --cap-drop=ALL \
    --security-opt=no-new-privileges \
    --tmpfs /tmp:exec,mode=1777,size=2g \
    --user "$(id -u):$(id -g)" \
    --mount "type=bind,source=$check_dir/source,target=/workspace,readonly" \
    --mount "type=bind,source=$material_cache,target=/tmp/material-cache" \
    --mount "type=bind,source=$shell_cache,target=/tmp/shell-cache" \
    --mount "type=bind,source=$installer_cache,target=/tmp/installer-cache" \
    --workdir /workspace \
    --env HOME=/tmp/developer --env XDG_CONFIG_HOME=/tmp/developer/.config \
    --env XDG_CACHE_HOME=/tmp/developer/.cache \
    --env GIT_CONFIG_COUNT=1 --env GIT_CONFIG_KEY_0=safe.directory --env GIT_CONFIG_VALUE_0='*' \
    "$image" bash -c 'mkdir -p "$HOME" "$XDG_CACHE_HOME/desktop-development"; ln -s /tmp/material-cache "$XDG_CACHE_HOME/desktop-development/material-check"; ln -s /tmp/shell-cache "$XDG_CACHE_HOME/desktop-development/shell-check"; ln -s /tmp/installer-cache "$XDG_CACHE_HOME/desktop-development/installer-check"; xvfb-run -a -s "-screen 0 1600x1000x24" make check-local'
