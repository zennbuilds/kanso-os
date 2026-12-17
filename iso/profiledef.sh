#!/usr/bin/env bash
# shellcheck disable=SC2034
# Archiso profile definition for Kanso OS Live & Offline Btrfs Installer ISO.

iso_name="kanso-os"
iso_label="KANSO_$(date --date="@${SOURCE_DATE_EPOCH:-$(date +%s)}" +%Y%m)"
iso_publisher="Kanso OS <https://kanso-os.org>"
iso_application="Kanso OS Live & Offline Installer"
# Canonical builds go through builder/build-iso.sh, which exports
# KANSO_ISO_VERSION from the repo VERSION file. Running mkarchiso directly
# on this profile falls back to a date stamp and is not a release build.
iso_version="${KANSO_ISO_VERSION:-$(date --date="@${SOURCE_DATE_EPOCH:-$(date +%s)}" +%Y.%m.%d)}"
install_dir="kanso"
buildmodes=('iso')
bootmodes=(
  'bios.syslinux'
  'uefi.systemd-boot'
)
arch="x86_64"
pacman_conf="pacman.conf"
airootfs_image_type="squashfs"
airootfs_image_tool_options=(
  '-comp' 'zstd'
  '-Xcompression-level' '15'
  '-b' '1M'
)
bootstrap_tarball_compression=(
  'zstd' '-c' '-T0' '--auto-threads=logical' '--long' '-19'
)

file_permissions=(
  ["/etc/shadow"]="0:0:400"
  ["/root"]="0:0:750"
  ["/root/.automated_script.sh"]="0:0:755"
  ["/usr/local/bin/kanso-installer"]="0:0:755"
  ["/usr/local/bin/kanso-try-live"]="0:0:755"
  ["/usr/local/bin/kanso-hardware-detect"]="0:0:755"
  ["/usr/local/bin/kanso-limine-snapshots"]="0:0:755"
)
