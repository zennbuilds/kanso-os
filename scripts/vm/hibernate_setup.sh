#!/usr/bin/env bash
# Give only the disposable VM enough disk-backed swap to test an actual resume.
set -Eeuo pipefail
[[ $EUID == 0 && $(cat /etc/hostname) == desktop-lab && -e /dev/vda ]] || {
    printf 'Run this only as root in the desktop-lab VM.\n' >&2; exit 1;
}
REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
SWAP=/swap/lab-swapfile
[[ -e $SWAP ]] || btrfs filesystem mkswapfile --size 6G "$SWAP"
if ! swapon --noheadings --show=NAME | grep -Fxq "$SWAP"; then
    swapon "$SWAP"
fi
grep -Fq "$SWAP none swap defaults 0 0" /etc/fstab || printf '%s none swap defaults 0 0\n' "$SWAP" >>/etc/fstab
OFFSET=$(btrfs inspect-internal map-swapfile -r "$SWAP")
UUID=$(findmnt -no UUID -T "$SWAP")
# Btrfs serializes swap activation. Systemd otherwise starts the cloud image's
# small swap and this larger swap concurrently, so one can fail with EBUSY.
if [[ -e /swap/swapfile ]]; then
    UNIT=$(systemd-escape --path --suffix=swap "$SWAP")
    mkdir -p "/etc/systemd/system/$UNIT.d"
    printf '[Unit]\nAfter=swap-swapfile.swap\n' > "/etc/systemd/system/$UNIT.d/10-lab-order.conf"
    systemctl daemon-reload
fi
[[ $OFFSET =~ ^[0-9]+$ && $UUID =~ ^[[:xdigit:]-]+$ ]]
python - "$UUID" "$OFFSET" <<'PY'
from pathlib import Path
import re,sys
path=Path('/etc/default/grub')
source=path.read_text()
def update(match):
    args=[arg for arg in match[1].split() if not arg.startswith(('resume=', 'resume_offset=', 'console=ttyS0'))]
    args += ['resume=UUID='+sys.argv[1], 'resume_offset='+sys.argv[2]]
    return 'GRUB_CMDLINE_LINUX_DEFAULT="'+' '.join(args)+'"'
source,count=re.subn(r'^GRUB_CMDLINE_LINUX_DEFAULT="([^"]*)"',update,source,flags=re.M)
if count!=1: raise SystemExit('Expected one GRUB default command line.')
path.write_text(source)
PY
grub-mkconfig -o /boot/grub/grub.cfg
printf '\nGuest hibernation configured. Reboot the VM before testing.\n'
