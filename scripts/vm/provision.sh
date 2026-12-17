#!/usr/bin/env bash
# Run inside the disposable guest, as its test user. Never source on the host.
set -Eeuo pipefail
[[ $(cat /etc/hostname) == desktop-lab && $USER == tester && -e /dev/vda ]] || {
    printf 'This script only runs in the desktop-lab VM as tester.\n' >&2; exit 1;
}
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
sudo pacman -Syu --needed --noconfirm stow git base-devel go gdb strace lsof ripgrep jq wf-recorder
if ! command -v yay >/dev/null; then
    git clone --depth=1 https://aur.archlinux.org/yay.git "$HOME/yay-build"
    (cd "$HOME/yay-build" && makepkg -si --noconfirm)
fi
git init -q
git add .
if ! git diff --cached --quiet; then
    git -c user.name='Desktop lab' -c user.email='lab@localhost' commit -qm 'Test input snapshot'
fi
# Install Kanso OS runtime packages and stow development configs inside this
# disposable guest (production systems install via the Kanso OS ISO / [kanso] packages).
mapfile -t pacman_pkgs < <(sed '/^[[:space:]]*#/d; /^[[:space:]]*$/d' packages/pacman.txt)
mapfile -t aur_pkgs < <(sed '/^[[:space:]]*#/d; /^[[:space:]]*$/d' packages/aur.txt)
mapfile -t stow_pkgs < <(sed '/^[[:space:]]*#/d; /^[[:space:]]*$/d' packages/stow.txt)
sudo pacman -S --needed --noconfirm "${pacman_pkgs[@]}"
if ((${#aur_pkgs[@]} > 0)); then
    yay -S --needed --noconfirm "${aur_pkgs[@]}"
fi
python scripts/desktop_paths.py register
stow_dir="$PWD/configs"
[[ -d "$stow_dir" ]] || stow_dir="$PWD"
stow -d "$stow_dir" -t "$HOME" "${stow_pkgs[@]}"
if command -v rustup >/dev/null && ! rustup show active-toolchain >/dev/null 2>&1; then
    rustup default stable
fi
python scripts/kanso_shell_bin.py --home "$HOME" --build
bash scripts/switch_theme.sh --no-reload sea_glass
sudo pacman -S --needed --noconfirm greetd greetd-regreet cage
sudo systemctl enable --now sshd NetworkManager bluetooth tuned tuned-ppd
sudo systemctl disable systemd-networkd
# Cloud-init has finished creating the disposable account, key and initial
# filesystem. Subsequent desktop boots do not need cloud provisioning or
# its console output.
sudo touch /etc/cloud/cloud-init.disabled
if sudo test -f /var/lib/kanso-greeter-setup/state.json; then
    sudo bash scripts/system/greeter_setup.sh refresh
else
    sudo bash scripts/system/greeter_setup.sh apply --skip-packages
fi
printf '\nGuest desktop provisioned.\n'
