# Kanso OS installer: firmware and disk-layout compatibility

The offline ISO boots under both UEFI and legacy BIOS (the live media uses
`uefi.systemd-boot` and `bios.syslinux` boot modes, with Syslinux files from
the `syslinux` package). Booting the ISO is not the same as installing: the
installer detects which firmware launched the live session **before**
presenting a disk plan, and then only offers layouts that firmware can
actually boot.

**Secure Boot must be turned off** in firmware settings before booting the
ISO or installing. Kanso OS does not yet ship a signed bootloader chain
(no shim/MOK enrolment), so a machine with Secure Boot enabled will refuse
to start the live media and the installed system. This is a known beta
limitation, not a silent failure: see `docs/BETA.md`.

Detection follows Linux convention: a UEFI-booted kernel exposes
`/sys/firmware/efi`; a legacy-BIOS-booted kernel does not. The detected
value (`uefi` or `bios`) is stored in the installer config, shown in the
disk preview, and cross-checked against the plan in the engine. An explicit
`firmware` key in unattended cidata (`"uefi"` or `"bios"`) is honoured and
must match the firmware that booted; omitting it auto-detects. A mismatch
between the configured firmware and the planned firmware is refused before
any disk command runs.

## Compatibility matrix

`Full Disk` always erases the target drive (the preview says so explicitly,
including when an MBR partition table is replaced by GPT). `Free Space`
never formats or converts existing partitions.

| Firmware | Mode | Existing table | Encryption | Status |
| :--- | :--- | :--- | :--- | :--- |
| UEFI | Full Disk | any (erased, GPT created) | none or LUKS2 | Supported (unchanged pre-BIOS behaviour) |
| UEFI | Free Space | GPT, shared ESP | none or LUKS2 | Supported (unchanged) |
| UEFI | Free Space | GPT, new ESP in free space | none or LUKS2 | Supported (unchanged) |
| UEFI | Free Space | MBR (`msdos`) | any | **Blocked** — needs GPT ESP; converting would destroy the layout |
| BIOS | Full Disk | any (erased, GPT created) | none or LUKS2 | Supported: EF02 BIOS boot + FAT32 `/boot` + Btrfs root |
| BIOS | Free Space | GPT, no ESP, no EF02, empty MBR boot code | none or LUKS2 | Supported: new EF02 + FAT32 `/boot` + root in the free region; existing partitions preserved |
| BIOS | Free Space | MBR (`msdos`) | any | **Blocked** — Limine BIOS would have to overwrite the shared MBR bootloader and/or convert the table |
| BIOS | Free Space | GPT with an ESP (UEFI-installed OS) | any | **Blocked** — BIOS Limine cannot start UEFI entries; boot via UEFI or use Full Disk |
| BIOS | Free Space | GPT with an EF02 partition | any | **Blocked** — that belongs to an existing BIOS bootloader setup |
| BIOS | Free Space | GPT with MBR boot code present, or boot code unverifiable | any | **Blocked** — installing Limine BIOS would overwrite an existing bootloader (or the installer cannot prove it would not) |

For a shared EFI system partition (ESP), allow at least 900 MiB free for
the kernel, initramfs images, fallback UKI and microcode. After mounting
the ESP, Kanso checks available space and conflicting boot files before
writing to it. An early refusal rolls back the new free-space partitions.

UEFI uses `EFI/Kanso/BOOTX64.EFI` with its own adjacent configuration.
Kanso installs a fallback only if both `EFI/BOOT/BOOTX64.EFI` and
`EFI/BOOT/limine.conf` are absent. When firmware registration fails, the
installer tells you whether a fallback exists. Without a Kanso fallback it
keeps the installed system, unmounts the filesystems and requests repair.
Use the firmware menu to select or register `EFI/Kanso/BOOTX64.EFI` on
the target ESP. Unattended mode exits unsuccessfully in this case.

Blocked combinations raise an actionable error **before any write**: the
message names the combination, what would be destroyed, and the supported
alternative (the other firmware, or Full Disk). The installer never silently
converts a partition table and never overwrites an existing bootloader.
Bootloader data on *other* disks is never touched: Limine and `efibootmgr`
commands only ever name the confirmed target disk.

## Layouts

UEFI (unchanged):

```text
GPT: [ ESP (FAT32, /boot) ][ Btrfs root (@, @home, @snapshots, @factory) ]
```

Legacy BIOS, Full Disk:

```text
GPT: [ EF02 BIOS boot 1 MiB ][ FAT32 /boot 1 GiB ][ Btrfs root ]
     Limine stage 2 lives here; `limine bios-install <disk> 1` writes the
     protective-MBR boot code and stage 2. Kernel, initramfs, limine.conf
     and limine-bios.sys live on the FAT32 /boot partition.
```

Legacy BIOS, Free Space (GPT only, conditions in the table above):

```text
GPT: [ existing partitions preserved ][ EF02 ][ FAT32 /boot ][ Btrfs root ]
                                          newly created inside the free region
```

Limine BIOS (Arch `limine` 12.11.3-1 at the time of writing) requirements
from upstream `USAGE.md`: on GPT, a "BIOS boot" partition of at least 32 KiB
plus `limine bios-install <device> <1-based stage-2 partition number>`; the
boot device must contain `limine-bios.sys` (older Limine shipped
`limine-bios.bin`; both names are accepted) and `limine.conf` in a `boot`,
`boot/limine`, `limine`, or root directory of a partition. Kanso uses
`/boot/limine/` on the FAT32 partition (partition path `/limine/...`). No
`BOOTX64.EFI` is copied and `efibootmgr` never runs under BIOS; conversely
`limine bios-install` never runs under UEFI.

Because Limine BIOS cannot read Btrfs and cannot chainload EFI entries, a
BIOS `limine.conf` contains only `linux`-protocol entries (Kanso OS and
Btrfs snapshots, including `@factory`). The EFI fallback-UKI entry and any
detected Windows/EFI entries are omitted under BIOS. LUKS2 is unchanged:
`sd-encrypt` in the initramfs unlocks `cryptroot` before Plymouth, with the
same early-keyboard warning as UEFI installs.

Note for older legacy BIOS mainboards: Kanso leaves the protective MBR
bootable flag (`pmbr_boot`) unset by default (matching Arch/Limine upstream),
because some CSM firmwares (notably older ThinkPads) refuse to boot GPT if the
`0xEE` protective MBR entry is marked active. If a specific older BIOS board
reports "No bootable device" after a clean BIOS install, boot the live ISO into
the rescue shell and toggle it on for that drive with
`parted /dev/<disk> disk_set pmbr_boot on`.

## Offline assets and maintenance

* `iso/packages.x86_64` (live media) and the root image (`kanso-meta` build
  list in `iso/builder/build-root-image.sh`) both ship the `limine` package;
  the live media additionally ships `syslinux` for `bios.syslinux` booting.
  Stage 1 of the installer refuses to touch the disk when the live media is
  missing the assets for the detected firmware (`BOOTX64.EFI` for UEFI,
  `limine-bios.sys`/`.bin` for BIOS).
* Kernel updates: `/boot` is a mounted FAT32 partition under both firmwares,
  so the usual pacman/mkinitcpio hooks regenerate `initramfs-linux.img`
  there. Limine loads `limine-bios.sys` + `limine.conf` from `/boot/limine/`
  on every boot, so a kernel update needs no `bios-install` rerun — exactly
  like UEFI, where the loader reads its adjacent configuration.
* Snapshots: `kanso-limine-snapshots` regenerates the snapshot section of
  `/boot/limine/limine.conf` for BIOS or `/boot/EFI/Kanso/limine.conf` for UEFI.
* If the `limine` package itself is updated on an installed BIOS system,
  rerun `sudo limine bios-install /dev/<disk> <EF02 partition number>` (and
  refresh `/boot/limine/limine-bios.sys`) from the installed system —
  the UEFI equivalent is re-copying `BOOTX64.EFI` to the ESP.

## Unattended (cidata) firmware

```json
{ "kanso": { "firmware": "bios", "disk": { "target": "/dev/vda", "mode": "full_disk" } } }
```

Omit `firmware` to auto-detect from the booting firmware. Invalid values are
rejected during config validation, before planning.

## Verification status

See the BIOS validation report for
exactly which combinations were booted for real (SeaBIOS and OVMF, disk-only
boot after removing the ISO), which were blocked as designed, and where the
evidence lives. Fixture/unit coverage alone is never claimed as support.
