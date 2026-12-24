#!/usr/bin/env bash
# Top-level Kanso OS Offline Btrfs ISO builder.
# Zero sync drift: consumes [kanso] pacman packages (kanso-meta) inside a pinned Arch container.
set -euo pipefail
umask 0022

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ISO_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd -- "${ISO_DIR}/../.." && pwd)"

LOCAL_REPO=""
REPO_URL="https://raw.githubusercontent.com/zennbuilds/kanso-os/main/x86_64"
OUTPUT_DIR="${REPO_ROOT}/dist/iso"
STAGE_DIR="${REPO_ROOT}/dist/iso-stage"
ISO_VERSION=""
RUNTIME="auto"
NATIVE_MODE=0
SKIP_ROOT_IMAGE=0
SKIP_OFFLINE_MIRROR=0
DRY_RUN=0
BUILDER_IMAGE="kanso-iso-builder:latest"
# Peak footprint estimate:
# the container layer transiently holds the 8 GiB Btrfs staging image plus
# copies of its SquashFS payload and the unpacked archiso work tree, while
# the stage/output filesystems hold kanso-root.sfs, the offline mirror, and
# the final ISO. Refuse to start below this free-space reserve on either
# filesystem so a build stops cleanly instead of exhausting the disk midway.
MIN_FREE_GIB="${KANSO_ISO_MIN_FREE_GIB:-20}"
CONTAINER_NETWORK=""
ROOT_IMAGE_SIZE_MIB=""

if [[ -f "${REPO_ROOT}/VERSION" ]]; then
  ISO_VERSION="$(tr -d '[:space:]' < "${REPO_ROOT}/VERSION")"
else
  ISO_VERSION="$(date +%Y.%m.%d)"
fi

usage() {
  cat <<'EOF'
Usage: build-iso.sh [OPTIONS]

Build the Kanso OS Live & Offline Btrfs Installer ISO inside a pinned Arch container.

Options:
  --local-repo <dir>      Consume local [kanso] pacman repository (dev builds)
  --repo-url <url>        Consume public R2 [kanso] repository (default: https://raw.githubusercontent.com/zennbuilds/kanso-os/main/x86_64)
  --output-dir <dir>      Directory for final .iso and .sha256 (default: dist/iso)
  --stage-dir <dir>       Staging directory for kanso-root.sfs & offline-mirror
  --version <ver>         Override ISO version (default: VERSION file)
  --runtime <auto|docker|podman>  Container runtime (default: auto)
  --native                Run build steps directly (used inside the builder container)
  --skip-root-image       Reuse existing staged kanso-root.sfs & kanso-try.sfs
  --skip-offline-mirror   Reuse existing staged offline-mirror/
  --min-free-gib <int>    Refuse to start with less free space (GiB) on the container
                            storage or stage/output filesystem (default: 20, env: KANSO_ISO_MIN_FREE_GIB)
  --network <mode>        Container network mode (default: runtime bridge).
                            Use host where Docker bridge DNS cannot resolve mirrors.
  --root-image-size-mib <n>  Temporary Btrfs root-image staging size in MiB
                            (default: build-root-image.sh default, 12288).
  --dry-run               Validate profile & scripts and print build plan
  -h, --help              Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --local-repo)          LOCAL_REPO="$2"; shift 2 ;;
    --repo-url)            REPO_URL="$2"; shift 2 ;;
    --output-dir)          OUTPUT_DIR="$2"; shift 2 ;;
    --stage-dir)           STAGE_DIR="$2"; shift 2 ;;
    --version)             ISO_VERSION="$2"; shift 2 ;;
    --runtime)             RUNTIME="$2"; shift 2 ;;
    --native)              NATIVE_MODE=1; shift ;;
    --skip-root-image)     SKIP_ROOT_IMAGE=1; shift ;;
    --skip-offline-mirror) SKIP_OFFLINE_MIRROR=1; shift ;;
    --min-free-gib)        MIN_FREE_GIB="$2"; shift 2 ;;
    --network)             CONTAINER_NETWORK="$2"; shift 2 ;;
    --root-image-size-mib) ROOT_IMAGE_SIZE_MIB="$2"; shift 2 ;;
    --dry-run)             DRY_RUN=1; shift ;;
    -h|--help)             usage; exit 0 ;;
    *)                     echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

detect_runtime() {
  if [[ "${RUNTIME}" != "auto" ]]; then
    echo "${RUNTIME}"
    return 0
  fi
  if command -v docker >/dev/null 2>&1; then
    echo "docker"
  elif command -v podman >/dev/null 2>&1; then
    echo "podman"
  else
    echo "docker"
  fi
}

if [[ -n "${LOCAL_REPO}" && ! -d "${LOCAL_REPO}" ]]; then
  echo "ERROR: --local-repo directory does not exist: ${LOCAL_REPO}" >&2
  exit 1
fi

case "${MIN_FREE_GIB}" in
  *[!0-9]*|'') echo "ERROR: --min-free-gib must be a non-negative integer: ${MIN_FREE_GIB}" >&2; exit 2 ;;
esac

existing_ancestor() {
  local p="$1"
  while [[ ! -e "${p}" ]]; do p="$(dirname -- "${p}")"; done
  printf '%s\n' "${p}"
}

avail_bytes_for() {
  df --output=avail -B1 -- "$(existing_ancestor "$1")" 2>/dev/null | tail -n 1 | tr -d '[:space:]'
}

container_storage_dir() {
  local runtime="$1"
  case "${runtime}" in
    docker) "${runtime}" info --format '{{.DockerRootDir}}' 2>/dev/null || true ;;
    podman) "${runtime}" info --format '{{.Store.GraphRoot}}' 2>/dev/null || true ;;
  esac
}

require_free_space() {
  local dir="$1" label="$2" avail need
  avail="$(avail_bytes_for "${dir}")"
  need=$((MIN_FREE_GIB * 1024 * 1024 * 1024))
  if [[ -z "${avail}" ]]; then
    echo "WARN: cannot determine free space for ${label} (${dir}); skipping preflight check." >&2
    return 0
  fi
  if (( avail < need )); then
    echo "ERROR: ${label} filesystem (${dir}) has $((avail / 1024 / 1024 / 1024)) GiB free; this ISO build needs at least ${MIN_FREE_GIB} GiB." >&2
    echo "Free space first (make cleanup lists regenerable Kanso build caches), or pass a lower --min-free-gib if you accept the risk." >&2
    exit 1
  fi
  echo "Free-space preflight OK: ${label} (${dir}) has $((avail / 1024 / 1024 / 1024)) GiB free (>= ${MIN_FREE_GIB} GiB)."
}

local_repo_args=()
if [[ -n "${LOCAL_REPO}" ]]; then
  local_repo_args=(--local-repo "${LOCAL_REPO}")
fi

if [[ "${DRY_RUN}" -eq 1 ]]; then
  chosen_runtime="$(detect_runtime)"
  echo "[dry-run] build-iso.sh plan:"
  echo "  iso_version: ${ISO_VERSION}"
  echo "  mode: $([[ "${NATIVE_MODE}" -eq 1 ]] && echo native || echo "container (${chosen_runtime})")"
  echo "  dockerfile: ${SCRIPT_DIR}/Dockerfile"
  echo "  kanso_repo: ${LOCAL_REPO:-${REPO_URL}}"
  echo "  stage_dir: ${STAGE_DIR}"
  echo "  output_iso: ${OUTPUT_DIR}/kanso-os-${ISO_VERSION}-x86_64.iso"
  echo "  min_free_gib: ${MIN_FREE_GIB} (required on container storage and stage/output filesystems)"
  storage_dir="$(container_storage_dir "${chosen_runtime}")"
  if [[ -n "${storage_dir}" ]]; then
    storage_free="$(avail_bytes_for "${storage_dir}")B"
  else
    storage_free="unknown"
  fi
  echo "  free_now: stage=$(avail_bytes_for "${STAGE_DIR}")B output=$(avail_bytes_for "${OUTPUT_DIR}")B container_storage=${storage_free}"
  echo "  peak_estimate: ~16-20 GiB transient container layer (8 GiB root image + payload copies + archiso work) plus stage/output payloads and the final ISO"
  bash "${SCRIPT_DIR}/build-root-image.sh" \
    --output-dir "${STAGE_DIR}" \
    "${local_repo_args[@]}" \
    --repo-url "${REPO_URL}" \
    --dry-run
  bash "${SCRIPT_DIR}/build-offline-mirror.sh" \
    --output-dir "${STAGE_DIR}/offline-mirror" \
    "${local_repo_args[@]}" \
    --repo-url "${REPO_URL}" \
    --dry-run
  exit 0
fi

# Re-dispatch inside the pinned Arch container unless --native is set.
if [[ "${NATIVE_MODE}" -eq 0 ]]; then
  chosen_runtime="$(detect_runtime)"
  if ! command -v "${chosen_runtime}" >/dev/null 2>&1; then
    echo "ERROR: container runtime '${chosen_runtime}' not found." >&2
    exit 1
  fi

  storage_dir="$(container_storage_dir "${chosen_runtime}")"
  [[ -n "${storage_dir}" ]] && require_free_space "${storage_dir}" "container storage"
  require_free_space "${STAGE_DIR}" "ISO stage"
  if [[ "${OUTPUT_DIR}" != "${STAGE_DIR}" ]]; then
    require_free_space "${OUTPUT_DIR}" "ISO output"
  fi

  build_network_args=()
  if [[ -n "${CONTAINER_NETWORK}" ]]; then
    build_network_args=(--network "${CONTAINER_NETWORK}")
  fi
  "${chosen_runtime}" build "${build_network_args[@]}" -t "${BUILDER_IMAGE}" -f "${SCRIPT_DIR}/Dockerfile" "${SCRIPT_DIR}"

  mkdir -p "${OUTPUT_DIR}" "${STAGE_DIR}"
  abs_output_dir="$(cd -- "${OUTPUT_DIR}" && pwd)"
  abs_stage_dir="$(cd -- "${STAGE_DIR}" && pwd)"

  container_args=(
    run --rm --privileged
    -v "${REPO_ROOT}:/workspace"
    -v "${abs_output_dir}:/kanso-iso-output"
    -v "${abs_stage_dir}:/kanso-iso-stage"
    -e "KANSO_ISO_VERSION=${ISO_VERSION}"
  )
  if [[ -n "${CONTAINER_NETWORK}" ]]; then
    container_args+=(--network="${CONTAINER_NETWORK}")
  fi
  inner_args=(
    --native
    --version "${ISO_VERSION}"
    --repo-url "${REPO_URL}"
    --output-dir "/kanso-iso-output"
    --stage-dir "/kanso-iso-stage"
  )
  if [[ -n "${LOCAL_REPO}" ]]; then
    abs_local_repo="$(cd -- "${LOCAL_REPO}" && pwd)"
    container_args+=(-v "${abs_local_repo}:/kanso-local-repo:ro")
    inner_args+=(--local-repo "/kanso-local-repo")
  fi
  [[ "${SKIP_ROOT_IMAGE}" -eq 1 ]] && inner_args+=(--skip-root-image)
  [[ "${SKIP_OFFLINE_MIRROR}" -eq 1 ]] && inner_args+=(--skip-offline-mirror)
  if [[ -n "${ROOT_IMAGE_SIZE_MIB}" ]]; then
    inner_args+=(--root-image-size-mib "${ROOT_IMAGE_SIZE_MIB}")
  fi

  exec "${chosen_runtime}" "${container_args[@]}" "${BUILDER_IMAGE}" "${inner_args[@]}"
fi

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: --native ISO build must run as root inside the isolated build container." >&2
  exit 1
fi

for cmd in mkarchiso rsync sha256sum; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "ERROR: required command not found: ${cmd}" >&2
    exit 1
  fi
done

mkdir -p "${STAGE_DIR}" "${OUTPUT_DIR}"

root_image_args=()
if [[ -n "${ROOT_IMAGE_SIZE_MIB}" ]]; then
  root_image_args=(--size-mib "${ROOT_IMAGE_SIZE_MIB}")
fi

if [[ "${SKIP_ROOT_IMAGE}" -eq 0 ]]; then
  INSTALLER_BIN_DIR="${STAGE_DIR}/installer-bin"
  mkdir -p "${INSTALLER_BIN_DIR}"
  cargo build --release --locked \
    --manifest-path "${REPO_ROOT}/native/installer/Cargo.toml" \
    --target-dir "${STAGE_DIR}/installer-target" \
    --bins
  install -Dm755 "${STAGE_DIR}/installer-target/release/kanso-installer" "${INSTALLER_BIN_DIR}/kanso-installer"
  install -Dm755 "${STAGE_DIR}/installer-target/release/kanso-installer-gui" "${INSTALLER_BIN_DIR}/kanso-installer-gui"

  bash "${SCRIPT_DIR}/build-root-image.sh" \
    --output-dir "${STAGE_DIR}" \
    --installer-bin-dir "${INSTALLER_BIN_DIR}" \
    "${local_repo_args[@]}" \
    "${root_image_args[@]}" \
    --repo-url "${REPO_URL}"
fi

if [[ "${SKIP_OFFLINE_MIRROR}" -eq 0 ]]; then
  bash "${SCRIPT_DIR}/build-offline-mirror.sh" \
    --output-dir "${STAGE_DIR}/offline-mirror" \
    --root-pkglist "${STAGE_DIR}/kanso-root.pkglist" \
    "${local_repo_args[@]}" \
    --repo-url "${REPO_URL}"
fi

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/kanso-archiso.XXXXXX")"
trap 'rm -rf -- "${WORK_DIR}"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

PROFILE_WORK="${WORK_DIR}/profile"
ARCHISO_WORK="${WORK_DIR}/archiso-work"
mkdir -p "${PROFILE_WORK}" "${ARCHISO_WORK}"

# Copy archiso profile (excluding builder/ helper scripts) into temporary work profile.
rsync -a --exclude='builder' "${ISO_DIR}/" "${PROFILE_WORK}/"

# Only the prebuilt root consumes Kanso packages. The live installer
# profile itself uses Arch packages and has no Kanso signing key yet.
awk '/^\[/{skip=($0=="[kanso]")} !skip' "${ISO_DIR}/pacman.conf" > "${PROFILE_WORK}/pacman.conf"

# Stage compiled Rust kanso-installer (CLI/TUI, zero GTK4 linkage) into airootfs.
if [[ -f "${STAGE_DIR}/installer-bin/kanso-installer" ]]; then
  install -Dm755 "${STAGE_DIR}/installer-bin/kanso-installer" "${PROFILE_WORK}/airootfs/usr/local/bin/kanso-installer"
else
  cargo build --release --locked \
    --manifest-path "${REPO_ROOT}/native/installer/Cargo.toml" \
    --target-dir "${STAGE_DIR}/installer-target" \
    -p kanso-installer-cli
  install -Dm755 "${STAGE_DIR}/installer-target/release/kanso-installer" "${PROFILE_WORK}/airootfs/usr/local/bin/kanso-installer"
fi

# Stage kanso-root.sfs, kanso-try.sfs, and offline-mirror inside airootfs/opt/kanso-iso/.
ISO_PAYLOAD="${PROFILE_WORK}/airootfs/opt/kanso-iso"
mkdir -p "${ISO_PAYLOAD}"
cp -a "${STAGE_DIR}/kanso-root.sfs" "${STAGE_DIR}/kanso-root.sfs.sha256" "${ISO_PAYLOAD}/"
cp -a "${STAGE_DIR}/kanso-try.sfs" "${STAGE_DIR}/kanso-try.sfs.sha256" "${ISO_PAYLOAD}/"
cp -a "${STAGE_DIR}/kanso-root.pkglist" "${ISO_PAYLOAD}/"
rsync -a "${STAGE_DIR}/offline-mirror/" "${ISO_PAYLOAD}/offline-mirror/"

export KANSO_ISO_VERSION="${ISO_VERSION}"
# Keep heavy archiso work in ARCHISO_WORK (-w) while resetting TMPDIR=/tmp so
# internal chroot calls (pacstrap/mkinitcpio) never fail on host-only TMPDIR paths.
env TMPDIR=/tmp mkarchiso -v -w "${ARCHISO_WORK}" -o "${OUTPUT_DIR}" "${PROFILE_WORK}"

ISO_FILE="${OUTPUT_DIR}/kanso-os-${ISO_VERSION}-x86_64.iso"
if [[ -f "${ISO_FILE}" ]]; then
  (cd -- "${OUTPUT_DIR}" && sha256sum "$(basename -- "${ISO_FILE}")" > "$(basename -- "${ISO_FILE}").sha256")
  echo "Built Kanso OS ISO: ${ISO_FILE}"
fi
