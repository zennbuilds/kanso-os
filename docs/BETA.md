# Kanso OS 0.1.0 Public Beta 1 — getting started

Kanso OS is a desktop built on Arch Linux and the Hyprland window manager,
with its own shell, settings app, login screen, and installer. You do not
need Arch experience to try it: the ISO boots into a live session where you
can look around before changing anything, and the installer works fully
offline.

**This is a beta.** It is intended for people who are comfortable with a
spare computer or a virtual machine and want to help shake out bugs before
a stable release. Expect rough edges, read the known-issues list below,
and back up anything you care about before installing.

## What's interesting in this beta

- A complete desktop in one ISO: live session, guided offline installer
  (UEFI and legacy BIOS), and an installed system that boots to a graphical
  login and a first-run Welcome walkthrough.
- Native Settings for network, displays, sound, power, appearance, and
  shortcuts — no config files required for everyday adjustments.
- Coordinated light/dark themes (Dot, Cloud, Catppuccin, Sea Glass, Y2K)
  that also restyle the login screen and boot splash.
- Optional extras — encrypted installation (LUKS2), offline hardware driver
  packages selected automatically for your graphics hardware, a curated
  app Store, and snapshot-based boot entries.

## Before you install

**Requirements**

- A 64-bit PC (x86_64) with UEFI or legacy BIOS firmware.
- At least 20 GB of disk for a fresh installation (more is comfortable).
- A USB stick of 8 GB or more (it will be erased), or a VM with a spare
  virtual disk of 32 GB or more.
- **Secure Boot must be off.** Kanso OS does not yet ship a signed
  bootloader chain, so firmware with Secure Boot enabled will refuse to
  start the ISO. Turn Secure Boot off in your firmware settings first.
- A laptop should be plugged into mains power for the whole installation.

**Check your download**

Every release ISO is published with a SHA-256 checksum file
(`kanso-os-0.1.0-beta.1-x86_64.iso.sha256`). Verify before writing it to USB:

```bash
sha256sum -c kanso-os-0.1.0-beta.1-x86_64.iso.sha256
```

On Windows or macOS, use your operating system's checksum utility (for
example `shasum -a 256 kanso-os-0.1.0-beta.1-x86_64.iso` on macOS) and
compare the result with the value in the `.sha256` file.

## Try it safely first

1. Write the ISO to a USB stick with your usual tool (Ventoy, BalenaEtcher,
   `dd`, Rufus…), or attach it to a virtual machine as a DVD drive.
2. Boot from it. The boot menu offers the live session ("Try Kanso OS")
   and a safe-graphics variant for awkward graphics hardware.
3. In the live session you can open Settings, browse themes, and start the
   installer from the desktop or the boot-time menu. Nothing is changed on
   your disks until you confirm an installation plan.

## Installation warnings

Read these before confirming anything in the installer:

- **Full Disk erases the entire target drive.** The confirmation screen
  names the drive and lists existing partitions that will be lost.
- **Free Space** installs alongside an existing GPT layout and keeps your
  other partitions, but it still writes a bootloader — dual-boot carefully,
  and only with the firmware your other system uses (see
  [INSTALLER.md](INSTALLER.md) for the full compatibility matrix).
- The installer refuses to touch the USB drive you booted from, mounted or
  busy disks, and layout/firmware combinations it cannot install safely.
  A refusal is the safety system working, not a broken ISO.
- **Back up first.** Beta software plus disk partitioning is a combination
  that deserves a backup of anything irreplaceable, even though the
  installer is deliberately conservative.

In a virtual machine (recommended for a first look): create a *new*
virtual disk, attach the ISO as a virtual DVD, and leave your host disks
unexposed. The installer inside the VM can only erase the VM's own disk.

## Known issues in Beta 1

- **Secure Boot:** not supported yet — turn it off (above).
- **NVIDIA graphics:** Turing-or-newer cards are the supported target and
  their driver is installed offline from the ISO; this path has not yet
  been exercised on physical NVIDIA hardware for Beta 1, so expect to fall
  back to the basic display if driver setup fails. Pre-Turing cards
  (e.g. GTX 10-series and older) are not supported by the offline driver
  package.
- **Hybrid Intel+NVIDIA laptops:** both driver sets are installed; how
  well graphics switching behaves depends on your specific hardware and
  is untested on physical machines for Beta 1.
- **VMware / VirtualBox / Hyper-V guests:** basic display works; the
  guest-integration tools shipped are tuned for QEMU/KVM.
- **Display toggle shortcut:** on laptops whose internal display is not
  named `eDP-1`, the monitor on/off toggle may do nothing. Use Settings →
  Displays instead.
- **Cursor theme:** the configured Rose Pine cursor theme is not bundled
  in Beta 1, so the system falls back to the default cursor. Cosmetic
  only; tracked for a later beta.
- **Updates** require internet access. If a repository is unavailable, wait
  and try again. Keep signature verification on. A network error does not
  mean your system is up to date.
- **Dual boot** requires enough space for boot files. A shared EFI partition
  needs 900 MiB free. If firmware registration fails and another system owns
  the fallback, follow the repair instructions before restarting. The Kanso
  loader is `EFI/Kanso/BOOTX64.EFI`.

## Hardware support at a glance

| Hardware | Beta 1 status |
| --- | --- |
| UEFI PC, Intel or AMD graphics | Expected to work (VM-tested installer paths; physical-hardware testing is ongoing) |
| Legacy BIOS (CSM) PC | VM-tested installer paths |
| NVIDIA Turing or newer | Expected; offline driver install unverified on physical hardware |
| NVIDIA pre-Turing | Not supported offline |
| QEMU/KVM virtual machines | Tested (installer + installed-system boot) |
| Other hypervisors (VMware, VirtualBox…) | Basic display expected; guest tools limited |
| Secure Boot enabled | Not supported — disable it |
| ARM / Apple Silicon | Not supported (x86_64 only) |

"Expected" means the code path exists and is covered by automated tests,
but Beta 1 was not run on that physical hardware. Please tell us what
happens on yours.

## If something goes wrong

- **Won't boot the ISO:** try the Safe Graphics boot entry; confirm Secure
  Boot is off and the USB was written correctly (re-verify the checksum).
- **Install fails or refuses:** note the exact message, and whether AC
  power was connected. Cancel-safe: nothing is written until you confirm a
  plan, and the rescue shell is there if a late stage fails.
- **Installed system won't boot:** boot the USB again and choose *Try* —
  your installed system is untouched by the live session — then collect
  the diagnostics below.
- **Display settings revert:** unconfirmed display changes roll back after
  20 seconds by design.

## Reporting problems

[Report a bug on GitHub](https://github.com/zennbuilds/kanso-os/issues/new?template=bug_report.md).
Reports are public. A useful report includes:

- Your exact version: `0.1.0-beta.1` (Settings → System shows the version;
  `/etc/os-release` has `VERSION_ID` too).
- How you installed: live USB install, VM, firmware type (UEFI/BIOS).
- Your hardware: CPU, GPU, and whether it's a laptop or desktop.
- Steps to reproduce, what you expected, and what happened instead.
- Sanitised diagnostics (below) and a screenshot if it helps.

Collect diagnostics without exposing secrets — never include passwords,
API keys, Wi-Fi network passwords, or personal files:

```bash
cat /etc/os-release
uname -a
systemctl --failed --no-pager
journalctl -b -p err --no-pager | tail -n 100
```

Check the output for usernames, hostnames, and home-directory paths before
attaching it, and remove anything you would not want published.

## Updating during the beta

Open **Kanso Store → Updates**, refresh and choose **Update Now**.
The official update checks Arch and Kanso packages together. Authenticate
when prompted. Kanso package and repository signatures are verified using
the public key installed with the OS. You do not need a GitHub account or
the developer's passphrase to update.

The Kanso channel starts empty. New Kanso packages appear here when the
maintainer publishes a newer signed version. Keep backups before major
updates. Fixes to installation media may still require a newer ISO.
