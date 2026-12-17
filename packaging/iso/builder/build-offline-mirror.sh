#!/usr/bin/env bash
# Stage hardware-delta packages not already inside kanso-root.sfs into an offline pacman mirror.
# Produces offline-mirror/ + offline.db.tar.gz + verified SHA256SUMS.
set -euo pipefail
umask 0022

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ISO_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd -- "${ISO_DIR}/../.." && pwd)"

OUTPUT_DIR="${REPO_ROOT}/dist/iso-stage/offline-mirror"
ROOT_PKGLIST=""
LOCAL_REPO=""
REPO_URL="https://raw.githubusercontent.com/zennbuilds/kanso-os/main/x86_64"
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: build-offline-mirror.sh [OPTIONS]

Stage hardware-delta packages not already installed in kanso-root.sfs into a
verified offline pacman repository (offline.db.tar.gz + SHA256SUMS).

Options:
  --output-dir <dir>      Output directory for offline mirror packages & DB
  --root-pkglist <file>   Path to kanso-root.pkglist to filter out already-installed packages
  --local-repo <dir>      Optional local [kanso] repository directory
  --repo-url <url>        Public [kanso] repository URL
  --dry-run               Compute delta package list and print plan without downloading
  -h, --help              Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --output-dir)   OUTPUT_DIR="$2"; shift 2 ;;
    --root-pkglist) ROOT_PKGLIST="$2"; shift 2 ;;
    --local-repo)   LOCAL_REPO="$2"; shift 2 ;;
    --repo-url)     REPO_URL="$2"; shift 2 ;;
    --dry-run)      DRY_RUN=1; shift ;;
    -h|--help)      usage; exit 0 ;;
    *)              echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

# Curated hardware-delta package groups staged offline for zero-internet installation.
HARDWARE_DELTA_CANDIDATES=(
  # CPU microcode & thermal management
  amd-ucode
  intel-ucode
  thermald

  # GPU drivers — NVIDIA (open kernel modules)
  dkms
  egl-wayland
  libva-nvidia-driver
  linux-headers
  nvidia-open-dkms
  nvidia-utils

  # GPU drivers — AMD
  mesa
  vulkan-radeon
  xf86-video-amdgpu

  # GPU drivers — Intel
  intel-media-driver
  vulkan-intel
  vpl-gpu-rt

  # GPU & Guest tools — QEMU / KVM / VMware
  qemu-guest-agent
  spice-vdagent
  vulkan-virtio

  # Audio & Wi-Fi / NIC firmware deltas
  alsa-ucm-conf
  linux-firmware-broadcom
  linux-firmware-liquidio
  linux-firmware-mellanox
  linux-firmware-nfp
  linux-firmware-qlogic
  sof-firmware

  # Alternative LTS kernel for older / bleeding-edge hardware fallback
  linux-lts
  linux-lts-headers

  # Snapshot & dual-boot helpers
  snapper
)

compute_delta_packages() {
  local -a delta=()
  local pkg
  for pkg in "${HARDWARE_DELTA_CANDIDATES[@]}"; do
    if [[ -n "${ROOT_PKGLIST}" && -f "${ROOT_PKGLIST}" ]]; then
      if grep -Fxq "${pkg}" "${ROOT_PKGLIST}"; then
        continue
      fi
    fi
    delta+=("${pkg}")
  done
  printf '%s\n' "${delta[@]}"
}

mapfile -t DELTA_PACKAGES < <(compute_delta_packages)

if [[ "${DRY_RUN}" -eq 1 ]]; then
  echo "[dry-run] build-offline-mirror.sh plan:"
  echo "  output_dir: ${OUTPUT_DIR}"
  echo "  root_pkglist: ${ROOT_PKGLIST:-<none>}"
  echo "  repo_db: ${OUTPUT_DIR}/offline.db.tar.gz"
  echo "  checksum_manifest: ${OUTPUT_DIR}/SHA256SUMS"
  echo "  delta_package_count: ${#DELTA_PACKAGES[@]}"
  printf '  delta_packages: %s\n' "${DELTA_PACKAGES[*]}"
  exit 0
fi

for cmd in pacman repo-add sha256sum; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "ERROR: required command not found: ${cmd}" >&2
    exit 1
  fi
done

mkdir -p "${OUTPUT_DIR}"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/kanso-offline-mirror.XXXXXX")"
trap 'rm -rf -- "${WORK_DIR}"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

PACMAN_CONF="${WORK_DIR}/pacman.conf"
# Every hardware delta comes from Arch. Do not query Kanso or inherit
# a development package source when refreshing this separate database.
awk '/^\[/{skip=($0=="[kanso]")} !skip' "${ISO_DIR}/pacman.conf" > "${PACMAN_CONF}"

DB_DIR="${WORK_DIR}/db"
mkdir -p "${DB_DIR}"

if [[ "${#DELTA_PACKAGES[@]}" -gt 0 ]]; then
  pacman --config "${PACMAN_CONF}" \
    --dbpath "${DB_DIR}" \
    --cachedir "${OUTPUT_DIR}" \
    -Syw --noconfirm --needed "${DELTA_PACKAGES[@]}"
fi

shopt -s nullglob
PKG_FILES=("${OUTPUT_DIR}"/*.pkg.tar.*)
shopt -u nullglob

# Filter out detached signatures from package list passed to repo-add.
REPO_PKGS=()
for f in "${PKG_FILES[@]}"; do
  [[ "${f}" == *.sig ]] && continue
  REPO_PKGS+=("${f}")
done

if [[ "${#REPO_PKGS[@]}" -eq 0 ]]; then
  echo "ERROR: no hardware-delta packages were staged in ${OUTPUT_DIR}" >&2
  exit 1
fi

repo-add "${OUTPUT_DIR}/offline.db.tar.gz" "${REPO_PKGS[@]}"

(
  cd -- "${OUTPUT_DIR}"
  LC_ALL=C sha256sum offline.db.tar.gz ./*.pkg.tar.* > SHA256SUMS
  sha256sum -c SHA256SUMS >/dev/null
)

echo "Staged ${#REPO_PKGS[@]} offline hardware-delta packages in ${OUTPUT_DIR} (verified SHA256SUMS)"
