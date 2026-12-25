#!/usr/bin/env bash
# Build Kanso OS offline Btrfs root image (kanso-root.sfs) and Try-Live overlay (kanso-try.sfs).
# Zero sync drift: consumes [kanso] pacman packages (kanso-meta) via --local-repo or --repo-url.
set -euo pipefail
umask 0022

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ISO_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd -- "${ISO_DIR}/../.." && pwd)"

OUTPUT_DIR="${REPO_ROOT}/dist/iso-stage"
INSTALLER_BIN_DIR=""
LOCAL_REPO=""
REPO_URL="https://raw.githubusercontent.com/zennbuilds/kanso-os/main/x86_64"
IMAGE_SIZE_MIB=12288
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: build-root-image.sh [OPTIONS]

Build the pre-installed Kanso OS Btrfs root SquashFS (kanso-root.sfs) and
Try-Live RAM overlay (kanso-try.sfs) directly from [kanso] pacman packages.

Options:
  --output-dir <dir>         Directory for kanso-root.sfs, kanso-try.sfs, and manifests
  --installer-bin-dir <dir>  Prebuilt Rust installer binaries (kanso-installer, kanso-installer-gui)
  --local-repo <dir>         Use a local [kanso] repository directory (dev builds)
  --repo-url <url>      Public [kanso] repository URL (default: https://raw.githubusercontent.com/zennbuilds/kanso-os/main/x86_64)
  --size-mib <int>      Temporary Btrfs staging image size in MiB (default: 12288)
  --dry-run             Validate inputs and print build plan without modifying disks
  -h, --help            Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --output-dir)        OUTPUT_DIR="$2"; shift 2 ;;
    --installer-bin-dir) INSTALLER_BIN_DIR="$2"; shift 2 ;;
    --local-repo)        LOCAL_REPO="$2"; shift 2 ;;
    --repo-url)   REPO_URL="$2"; shift 2 ;;
    --size-mib)   IMAGE_SIZE_MIB="$2"; shift 2 ;;
    --dry-run)    DRY_RUN=1; shift ;;
    -h|--help)    usage; exit 0 ;;
    *)            echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

BASE_PACKAGES=(
  base
  linux
  linux-firmware
  btrfs-progs
  cryptsetup
  dosfstools
  efibootmgr
  limine
  mkinitcpio
  plymouth
  sudo
  systemd-ukify
  zram-generator
  kanso-meta
  firefox   # Removable default web browser (and PDF viewer) — not locked by kanso-meta
  fakeroot  # pacman-contrib checkupdates requires this for non-root Store checks
)

ENABLE_SERVICES=(
  greetd.service
  NetworkManager.service
  bluetooth.service
  tuned.service
  tuned-ppd.service
  systemd-timesyncd.service
  systemd-resolved.service
  fstrim.timer
)

render_pacman_conf() {
  local target_conf="$1"
  local server_line
  if [[ -n "${LOCAL_REPO}" ]]; then
    local abs_repo
    abs_repo="$(cd -- "${LOCAL_REPO}" && pwd)"
    server_line="Server = file://${abs_repo}"
  else
    server_line="Server = ${REPO_URL}"
  fi

  local unsigned_local=0
  if [[ -n "${LOCAL_REPO}" && ! -f "${LOCAL_REPO}/kanso.db.sig" ]]; then
    unsigned_local=1
  fi
  awk -v srv="${server_line}" -v local_repo="${LOCAL_REPO}" -v unsigned="${unsigned_local}" '
    /^\[kanso\]/ { in_kanso=1; print; next }
    in_kanso && local_repo && /^CacheServer/ { next }
    in_kanso && unsigned && /^SigLevel/ { print "SigLevel = Never"; next }
    in_kanso && /^Server[[:space:]]*=/ { print srv; in_kanso=0; next }
    /^\[/ { in_kanso=0 }
    { print }
  ' "${ISO_DIR}/pacman.conf" > "${target_conf}"
}

if [[ "${DRY_RUN}" -eq 1 ]]; then
  if [[ -n "${LOCAL_REPO}" && ! -d "${LOCAL_REPO}" ]]; then
    echo "ERROR: --local-repo directory does not exist: ${LOCAL_REPO}" >&2
    exit 1
  fi
  echo "[dry-run] build-root-image.sh plan:"
  echo "  source_repo: ${LOCAL_REPO:-${REPO_URL}}"
  echo "  btrfs_mount_opts: compress-force=zstd:15,noatime,ssd,space_cache=v2"
  echo "  subvolumes: @, @home, @var_log, @var_cache_pacman, @snapshots, @factory (read-only)"
  echo "  packages: ${BASE_PACKAGES[*]}"
  echo "  fallback_uki: /boot/kanso-fallback.efi"
  echo "  sanitized: empty /etc/machine-id, cleared /etc/pacman.d/gnupg and pacman cache"
  echo "  outputs:"
  echo "    - ${OUTPUT_DIR}/kanso-root.sfs (+ .sha256)"
  echo "    - ${OUTPUT_DIR}/kanso-root.pkglist"
  echo "    - ${OUTPUT_DIR}/kanso-try.sfs (+ .sha256)"
  exit 0
fi

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: build-root-image.sh must run as root inside the isolated build container." >&2
  exit 1
fi

for cmd in truncate mkfs.btrfs btrfs pacstrap arch-chroot mksquashfs sha256sum losetup; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "ERROR: required command not found: ${cmd}" >&2
    exit 1
  fi
done

mkdir -p "${OUTPUT_DIR}"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/kanso-root-build.XXXXXX")"
LOOP_DEV=""
MNT_TOP="${WORK_DIR}/mnt-top"
MNT_ROOT="${WORK_DIR}/mnt-root"
TRY_STAGE="${WORK_DIR}/try-stage"
TRY_ROOT="${TRY_STAGE}/upper"
TRY_WORK="${TRY_STAGE}/work"
TRY_MNT="${WORK_DIR}/try-mnt"

cleanup() {
  set +e
  if mountpoint -q "${TRY_MNT}" 2>/dev/null; then umount -R "${TRY_MNT}" 2>/dev/null || umount -Rl "${TRY_MNT}"; fi
  if mountpoint -q "${TRY_STAGE}" 2>/dev/null; then umount "${TRY_STAGE}" 2>/dev/null || umount -l "${TRY_STAGE}"; fi
  if mountpoint -q "${MNT_ROOT}/var/cache/pacman/pkg" 2>/dev/null; then umount "${MNT_ROOT}/var/cache/pacman/pkg" 2>/dev/null || umount -l "${MNT_ROOT}/var/cache/pacman/pkg"; fi
  if mountpoint -q "${MNT_ROOT}/var/log" 2>/dev/null; then umount "${MNT_ROOT}/var/log" 2>/dev/null || umount -l "${MNT_ROOT}/var/log"; fi
  if mountpoint -q "${MNT_ROOT}/home" 2>/dev/null; then umount "${MNT_ROOT}/home" 2>/dev/null || umount -l "${MNT_ROOT}/home"; fi
  if mountpoint -q "${MNT_ROOT}" 2>/dev/null; then umount -R "${MNT_ROOT}" 2>/dev/null || umount -Rl "${MNT_ROOT}"; fi
  if mountpoint -q "${MNT_TOP}" 2>/dev/null; then umount "${MNT_TOP}" 2>/dev/null || umount -l "${MNT_TOP}"; fi
  if [[ -n "${LOOP_DEV}" ]]; then losetup -d "${LOOP_DEV}" 2>/dev/null || true; fi
  rm -rf -- "${WORK_DIR}"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

PACMAN_CONF="${WORK_DIR}/pacman.conf"
render_pacman_conf "${PACMAN_CONF}"

IMG_FILE="${WORK_DIR}/kanso-root.btrfs.img"
# The staging image and pacstrap payload live in WORK_DIR for the whole build;
# refuse to start when that filesystem cannot hold them plus working headroom.
avail_mib="$(df --output=avail -BM -- "${WORK_DIR}" 2>/dev/null | tail -n 1 | tr -dc '0-9')"
if [[ -n "${avail_mib}" && "${avail_mib}" -lt $((IMAGE_SIZE_MIB + 4096)) ]]; then
  echo "ERROR: ${WORK_DIR} filesystem has ${avail_mib} MiB free; root image build needs at least $((IMAGE_SIZE_MIB + 4096)) MiB." >&2
  exit 1
fi
truncate -s "${IMAGE_SIZE_MIB}M" "${IMG_FILE}"
LOOP_DEV="$(losetup --find --show "${IMG_FILE}")"
mkfs.btrfs -f -L KANSO "${LOOP_DEV}"

mkdir -p "${MNT_TOP}" "${MNT_ROOT}"
BTRFS_OPTS="compress-force=zstd:15,noatime,ssd,space_cache=v2"
mount -o "${BTRFS_OPTS}" "${LOOP_DEV}" "${MNT_TOP}"

btrfs subvolume create "${MNT_TOP}/@"
btrfs subvolume create "${MNT_TOP}/@home"
btrfs subvolume create "${MNT_TOP}/@var_log"
btrfs subvolume create "${MNT_TOP}/@var_cache_pacman"
btrfs subvolume create "${MNT_TOP}/@snapshots"

mount -o "${BTRFS_OPTS},subvol=@" "${LOOP_DEV}" "${MNT_ROOT}"
mkdir -p "${MNT_ROOT}/home" "${MNT_ROOT}/var/log" "${MNT_ROOT}/var/cache/pacman/pkg" "${MNT_ROOT}/.snapshots"
mount -o "${BTRFS_OPTS},subvol=@home" "${LOOP_DEV}" "${MNT_ROOT}/home"
mount -o "${BTRFS_OPTS},subvol=@var_log" "${LOOP_DEV}" "${MNT_ROOT}/var/log"
mount -o "${BTRFS_OPTS},subvol=@var_cache_pacman" "${LOOP_DEV}" "${MNT_ROOT}/var/cache/pacman/pkg"

# Provision only the public key in the isolated builder and the installed
# keyring. The target generates its own pacman trust database at install.
install -Dm644 "${SCRIPT_DIR}/kanso-trusted" /usr/share/pacman/keyrings/kanso-trusted
gpg --batch --yes --dearmor -o /usr/share/pacman/keyrings/kanso.gpg "${SCRIPT_DIR}/kanso.asc"
pacman-key --init
pacman-key --populate kanso

# An optional stage cache speeds up repeated ISO builds. Only copy regular
# Arch archives and signatures. Pacman still checks the synchronized metadata
# and package signatures, and the cache is excluded from the root image.
if [[ -d "${OUTPUT_DIR}/arch-cache" ]]; then
  find "${OUTPUT_DIR}/arch-cache" -maxdepth 1 -type f ! -name 'kanso-*' \
    \( -name '*.pkg.tar.zst' -o -name '*.pkg.tar.zst.sig' \) \
    -exec cp -t "${MNT_ROOT}/var/cache/pacman/pkg/" -- {} +
fi

# Install Kanso OS from [kanso] + Arch repos with zero repo file duplication.
# Reset TMPDIR=/tmp for chroot tools (pacstrap/mkinitcpio) so host TMPDIR paths
# that do not exist inside the chroot cannot break initramfs generation.
# Retry up to 3 times on transient Arch mirror stalls (cached packages are reused).
pacstrap_ok=0
for attempt in 1 2 3; do
  if env TMPDIR=/tmp pacstrap -K -C "${PACMAN_CONF}" "${MNT_ROOT}" "${BASE_PACKAGES[@]}"; then
    pacstrap_ok=1
    break
  fi
  if (( attempt < 3 )); then
    echo "WARN: pacstrap attempt ${attempt}/3 failed (likely transient mirror error); retrying in 5s..." >&2
    sleep 5
  fi
done
if (( pacstrap_ok == 0 )); then
  echo "ERROR: pacstrap failed after 3 attempts." >&2
  exit 1
fi

# Always install the signed public channel, never the temporary local source.
install -Dm644 -t "${MNT_ROOT}/usr/share/pacman/keyrings" /usr/share/pacman/keyrings/kanso.gpg /usr/share/pacman/keyrings/kanso-trusted
cp "${ISO_DIR}/pacman.conf" "${MNT_ROOT}/etc/pacman.conf"

# Configure greetd from kanso-greeter packaged template when present.
if [[ -f "${MNT_ROOT}/usr/share/kanso/greeter/greetd.toml" ]]; then
  install -Dm644 "${MNT_ROOT}/usr/share/kanso/greeter/greetd.toml" "${MNT_ROOT}/etc/greetd/config.toml"
fi

# Configure TuneD <-> PPD mapping with Kanso dynamic power profiles when present.
if [[ -f "${MNT_ROOT}/usr/share/kanso/tuned/ppd.conf" ]]; then
  install -Dm644 "${MNT_ROOT}/usr/share/kanso/tuned/ppd.conf" "${MNT_ROOT}/etc/tuned/ppd.conf"
fi

# Configure mkinitcpio hooks for Btrfs + zero-delay Plymouth + optional LUKS2 + fallback UKI.
cat > "${MNT_ROOT}/etc/mkinitcpio.conf.d/10-kanso.conf" <<'EOF'
MODULES=(btrfs)
BINARIES=(/usr/bin/btrfs)
HOOKS=(base systemd autodetect microcode modconf kms keyboard sd-vconsole plymouth block sd-encrypt filesystems fsck)
EOF

cat > "${MNT_ROOT}/etc/mkinitcpio.d/linux-kanso-fallback.preset" <<'EOF'
ALL_kver="/boot/vmlinuz-linux"
PRESETS=('fallback')
fallback_image="/boot/initramfs-linux-fallback.img"
fallback_uki="/boot/kanso-fallback.efi"
fallback_options="-S autodetect"
EOF

cat > "${MNT_ROOT}/etc/kernel/cmdline" <<'EOF'
rootflags=subvol=@ rw quiet splash loglevel=3 rd.udev.log_level=3
EOF

# Enable core desktop & system services inside the root image.
for svc in "${ENABLE_SERVICES[@]}"; do
  env TMPDIR=/tmp arch-chroot "${MNT_ROOT}" systemctl enable "${svc}" 2>/dev/null || true
done

# Ensure Plymouth uses the zero-delay Kanso OS splash in /etc/plymouth/plymouthd.conf
# (mkinitcpio's plymouth hook reads plymouthd.conf directly, not plymouthd.conf.d/).
install -dm755 "${MNT_ROOT}/etc/plymouth"
cat > "${MNT_ROOT}/etc/plymouth/plymouthd.conf" <<'EOF'
[Daemon]
Theme=kanso
ShowDelay=0
EOF
chmod 0644 "${MNT_ROOT}/etc/plymouth/plymouthd.conf"
env TMPDIR=/tmp arch-chroot "${MNT_ROOT}" plymouth-set-default-theme kanso 2>/dev/null || true

# Ensure systemd sysusers has populated `greeter` and rebuild ALL initramfs presets
# (both initramfs-linux.img and kanso-fallback.efi UKI) with 10-kanso.conf + Plymouth.
env TMPDIR=/tmp arch-chroot "${MNT_ROOT}" systemd-sysusers
if ! env TMPDIR=/tmp arch-chroot "${MNT_ROOT}" getent passwd greeter >/dev/null 2>&1; then
  echo "ERROR: greetd system user 'greeter' missing inside kanso-root image" >&2
  exit 1
fi
if [[ ! -x "${MNT_ROOT}/usr/bin/dbus-run-session" ]]; then
  echo "ERROR: /usr/bin/dbus-run-session missing inside kanso-root image (required by greetd)" >&2
  exit 1
fi
env TMPDIR=/tmp arch-chroot "${MNT_ROOT}" mkinitcpio -P

# Normalize directory and file permissions so non-root users (`greeter` UID 966,
# live session, and installed user) can traverse `/etc`, `/etc/skel`, and `/usr/lib/kanso`.
chmod 0755 \
  "${MNT_ROOT}" \
  "${MNT_ROOT}/etc" \
  "${MNT_ROOT}/etc/greetd" \
  "${MNT_ROOT}/etc/plymouth" \
  "${MNT_ROOT}/etc/skel" \
  "${MNT_ROOT}/home" \
  "${MNT_ROOT}/usr" \
  "${MNT_ROOT}/usr/bin" \
  "${MNT_ROOT}/usr/lib" \
  "${MNT_ROOT}/usr/lib/kanso" \
  "${MNT_ROOT}/usr/share" \
  "${MNT_ROOT}/usr/share/kanso" 2>/dev/null || true
chmod 0644 \
  "${MNT_ROOT}/etc/passwd" \
  "${MNT_ROOT}/etc/group" \
  "${MNT_ROOT}/etc/nsswitch.conf" \
  "${MNT_ROOT}/etc/ld.so.cache" \
  "${MNT_ROOT}/etc/greetd/config.toml" \
  "${MNT_ROOT}/etc/plymouth/plymouthd.conf" 2>/dev/null || true
chmod -R u+rwX,go+rX,go-w \
  "${MNT_ROOT}/etc/skel" \
  "${MNT_ROOT}/usr/lib/kanso" \
  "${MNT_ROOT}/usr/share/kanso" \
  "${MNT_ROOT}/usr/lib/systemd/user" 2>/dev/null || true

# Export exact installed package list for delta calculation by build-offline-mirror.sh.
# Use --config /dev/null so querying the local DB never loads unsigned sync DBs in dry-run builds.
env TMPDIR=/tmp arch-chroot "${MNT_ROOT}" pacman --config /dev/null -Qq | LC_ALL=C sort -u > "${OUTPUT_DIR}/kanso-root.pkglist"

# Seal root image: empty machine-id, fresh gnupg on target, zero pacman cache/temp noise.
: > "${MNT_ROOT}/etc/machine-id"
chmod 0444 "${MNT_ROOT}/etc/machine-id"
rm -rf "${MNT_ROOT}/etc/pacman.d/gnupg"
rm -rf "${MNT_ROOT}/var/cache/pacman/pkg"/*
rm -rf "${MNT_ROOT}/var/tmp"/* "${MNT_ROOT}/tmp"/*

# Flush and unmount subvolume mounts before creating the read-only @factory snapshot.
sync
umount "${MNT_ROOT}/var/cache/pacman/pkg"
umount "${MNT_ROOT}/var/log"
umount "${MNT_ROOT}/home"
umount "${MNT_ROOT}"

btrfs subvolume snapshot -r "${MNT_TOP}/@" "${MNT_TOP}/@factory"
btrfs filesystem sync "${MNT_TOP}"

# Pack kanso-root.sfs from the sealed @ subvolume (installer recreates subvolumes + @factory on target).
mksquashfs "${MNT_TOP}/@" "${OUTPUT_DIR}/kanso-root.sfs" \
  -comp zstd -Xcompression-level 15 -b 1M -noappend -xattrs
(cd -- "${OUTPUT_DIR}" && sha256sum kanso-root.sfs > kanso-root.sfs.sha256)

# Build kanso-try.sfs live RAM overlay for "Try Kanso Live" (tmpfs soft-reboot without touching drives).
# Install live-desktop installer runtime tools strictly into the overlay layer so kanso-root.sfs
# (and installed systems) stay completely free of installer binaries and tools.
TRY_INSTALLER_PACKAGES=(
  arch-install-scripts
  gptfdisk
  parted
  pciutils
  squashfs-tools
)
# Stage upperdir/workdir on tmpfs rather than WORK_DIR (/tmp), which sits on
# Docker's overlay2 and cannot be used as an overlayfs upperdir.
mkdir -p "${TRY_STAGE}" "${TRY_MNT}"
mount -t tmpfs -o mode=0755,size=2G tmpfs "${TRY_STAGE}"
mkdir -p "${TRY_ROOT}" "${TRY_WORK}"
mount -t overlay overlay \
  -o "lowerdir=${MNT_TOP}/@factory,upperdir=${TRY_ROOT},workdir=${TRY_WORK}" \
  "${TRY_MNT}"
try_pacman_ok=0
for attempt in 1 2 3; do
  if env TMPDIR=/tmp pacman \
    --root "${TRY_MNT}" \
    --config "${PACMAN_CONF}" \
    --gpgdir /etc/pacman.d/gnupg \
    -Sy --noconfirm --needed "${TRY_INSTALLER_PACKAGES[@]}"; then
    try_pacman_ok=1
    break
  fi
  if (( attempt < 3 )); then
    echo "WARN: try-overlay pacman attempt ${attempt}/3 failed; retrying in 5s..." >&2
    sleep 5
  fi
done
if (( try_pacman_ok == 0 )); then
  echo "ERROR: failed to install live-desktop installer dependencies into kanso-try.sfs." >&2
  exit 1
fi
umount "${TRY_MNT}"
rm -rf \
  "${TRY_ROOT}/var/cache/pacman" \
  "${TRY_ROOT}/var/lib/pacman" \
  "${TRY_ROOT}/var/log" \
  "${TRY_ROOT}/etc/pacman.d" \
  "${TRY_ROOT}/tmp" \
  "${TRY_ROOT}/var/tmp"
find "${TRY_ROOT}" -type c -delete 2>/dev/null || true
find "${TRY_ROOT}" -depth -type d -empty -delete 2>/dev/null || true

mkdir -p \
  "${TRY_ROOT}/etc/greetd" \
  "${TRY_ROOT}/etc/sudoers.d" \
  "${TRY_ROOT}/etc/kanso" \
  "${TRY_ROOT}/usr/local/bin" \
  "${TRY_ROOT}/usr/local/share/applications" \
  "${TRY_ROOT}/usr/share"
chmod 0755 \
  "${TRY_ROOT}" \
  "${TRY_ROOT}/etc" \
  "${TRY_ROOT}/etc/greetd" \
  "${TRY_ROOT}/etc/kanso" \
  "${TRY_ROOT}/usr" \
  "${TRY_ROOT}/usr/local" \
  "${TRY_ROOT}/usr/local/bin" \
  "${TRY_ROOT}/usr/local/share" \
  "${TRY_ROOT}/usr/local/share/applications" \
  "${TRY_ROOT}/usr/share"

# Stage compiled Rust installer binaries (CLI/TUI + native GTK4 GUI) so
# "Install Kanso OS" runs natively inside the soft-rebooted live desktop with zero TUI remnants.
if [[ -z "${INSTALLER_BIN_DIR}" ]]; then
  INSTALLER_CARGO_TARGET="${WORK_DIR}/installer-target"
  INSTALLER_BIN_DIR="${WORK_DIR}/installer-bin"
  mkdir -p "${INSTALLER_BIN_DIR}"
  cargo build --release --locked \
    --manifest-path "${REPO_ROOT}/native/installer/Cargo.toml" \
    --target-dir "${INSTALLER_CARGO_TARGET}" \
    --bins
  install -Dm755 "${INSTALLER_CARGO_TARGET}/release/kanso-installer" "${INSTALLER_BIN_DIR}/kanso-installer"
  install -Dm755 "${INSTALLER_CARGO_TARGET}/release/kanso-installer-gui" "${INSTALLER_BIN_DIR}/kanso-installer-gui"
fi
for bin_name in kanso-installer kanso-installer-gui; do
  if [[ ! -f "${INSTALLER_BIN_DIR}/${bin_name}" ]]; then
    echo "ERROR: Missing compiled installer binary: ${INSTALLER_BIN_DIR}/${bin_name}" >&2
    exit 1
  fi
  install -Dm755 "${INSTALLER_BIN_DIR}/${bin_name}" "${TRY_ROOT}/usr/local/bin/${bin_name}"
done
for bin_name in kanso-hardware-detect kanso-limine-snapshots; do
  install -Dm755 "${ISO_DIR}/airootfs/usr/local/bin/${bin_name}" "${TRY_ROOT}/usr/local/bin/${bin_name}"
done

cat > "${TRY_ROOT}/etc/kanso/live-session" <<'EOF'
KANSO_LIVE_SESSION=1
KANSO_LIVE_MODE=tmpfs-soft-reboot
EOF

cat > "${TRY_ROOT}/etc/greetd/config.toml" <<'EOF'
[terminal]
vt = 1

[initial_session]
command = "/usr/lib/kanso/libexec/kanso-start-hyprland"
user = "kanso-live"

[default_session]
command = "env GTK_USE_PORTAL=0 GDK_DEBUG=no-portals dbus-run-session cage -s -mlast -d -- /usr/lib/kanso/libexec/kanso-greeter"
user = "greeter"
EOF

cat > "${TRY_ROOT}/etc/sudoers.d/10-kanso-live" <<'EOF'
kanso-live ALL=(ALL:ALL) NOPASSWD: ALL
EOF
chmod 0440 "${TRY_ROOT}/etc/sudoers.d/10-kanso-live"

# Stage for normal USB live boots; kanso-try-live removes this in ephemeral CIDATA try_live mode.
cat > "${TRY_ROOT}/usr/local/share/applications/org.kanso_os.LiveInstall.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Install Kanso OS
GenericName=OS Installer
Comment=Install Kanso OS to your drive
Exec=/usr/local/bin/kanso-installer-gui
Icon=kanso
Terminal=false
Categories=System;Settings;
StartupWMClass=org.kanso_os.Installer
EOF

mksquashfs "${TRY_ROOT}" "${OUTPUT_DIR}/kanso-try.sfs" \
  -comp zstd -Xcompression-level 15 -b 1M -noappend
(cd -- "${OUTPUT_DIR}" && sha256sum kanso-try.sfs > kanso-try.sfs.sha256)

echo "Built kanso-root.sfs and kanso-try.sfs cleanly in ${OUTPUT_DIR}"
