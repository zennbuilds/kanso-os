# Recovery notes

The pre-overhaul Git checkpoint is `db373b1`. Machine-specific state captured
before system work is kept locally (and ignored by Git) at:

`~/dotfiles/.local-state/2026-08-23-pre-ux/`

It contains package lists, enabled units, disk/mount state, boot configuration,
the former `win11` domain XML and checksums. Keep this directory until the new
setup has survived several reboots and one successful hibernate/resume cycle.

## Notifications

`kanso-shell` currently owns notifications and Dunst is masked. Restore Dunst with:

```bash
systemctl --user stop kanso-shell.service
systemctl --user unmask dunst.service
systemctl --user start dunst.service
```

Move back to `kanso-shell` with:

```bash
systemctl --user mask --now dunst.service
systemctl --user start kanso-shell.service
```

The curated Dunst config is preserved in `backups/dunst/`, and the live Dunst
symlink points to that archive.

## Memory and sleep

For a recorded hibernate attempt, save work and run:

```bash
sudo ~/dotfiles/scripts/hibernate_debug.py hibernate
```

The collector runs in a temporary system service outside `user.slice`, captures
the baseline, then requests hibernation with the normal logind path. It records
raw kernel messages, the journal, blocked task stacks and the user cgroup freezer
state under `~/dotfiles/.local-state/hibernate-debug/`. Each log write is flushed
to disk. Kernel PM verbosity, timing, console output and SysRq debug/sync keys
are enabled for this attempt. Runtime-only overrides enable hibernation even
with the suspend-only workaround installed, and enable systemd-sleep debug logs.
Original settings are restored when capture finishes; reboot clears the runtime
overrides and kernel settings if the machine hangs. No kernel, driver or boot
configuration changes are made.

If it stays frozen, allow 90 seconds for the collector's blocked-task dumps.
Try **Alt+SysRq+W** (blocked tasks), **Alt+SysRq+L** (CPU backtraces), then
**Alt+SysRq+S** (sync), allowing a few seconds between keys before forcing a
restart if necessary. These keys only help while the kernel still responds.
After resuming or rebooting, collect the journal for the recorded boot:

```bash
sudo ~/dotfiles/scripts/hibernate_debug.py report
```

The report selects the latest hibernate attempt, ignoring snapshot-only runs,
and uses its saved boot ID even if additional reboots occurred. Logs remain
local and readable by the user who invoked sudo. They may contain device names,
process names and network details. Nothing is uploaded.

For a baseline without sleeping: `~/dotfiles/scripts/hibernate_debug.py snapshot`.
The collector cannot capture messages after all userspace has been frozen or
the kernel has completely locked up. If the last stage remains ambiguous, use
the kernel's staged PM tests next; do not assume a final disk log always identifies
the exact driver. References: [kernel PM debugging](https://docs.kernel.org/power/basic-pm-debugging.html)
and [SysRq commands](https://docs.kernel.org/admin-guide/sysrq.html).

On 2026-10-02, manual Hibernate froze before power-off. The journal for the
11:07 attempt stops at `PM: hibernation: hibernation entry`. Lid close at 12:48
successfully suspended, woke after the configured 45 minutes, and stopped at
the same hibernation entry at 13:33. Short suspend/resume cycles have completed.
The same pattern appears on kernels 7.2.7 and 7.2.8; a short hibernation cycle
also completed on 7.2.7 on September 28, so this is intermittent, and a kernel
regression is not yet established. The 18 GiB disk swapfile is active and the
systemd initramfs supports automatic UEFI resume discovery. The failing stage
cannot be narrowed to a particular driver from the persisted journal alone.

The diagnostic attempt at 15:20 on October 2 completed hibernate/resume on
7.2.8, and the user confirmed normal power-off and wake. The image restored,
all 406 recorded device callback completions returned zero, and `user.slice`
thawed. The original entry freeze was not reproduced. WirePlumber separately
crashed in the Bluetooth audio plugin immediately after resume and restarted;
this does not establish the cause of the earlier freeze. The local capture and
analysis are in `.local-state/hibernate-debug/20261002T132028Z-101087/`.
The report's dashed boot-ID parsing bug was corrected and its journal files
regenerated; the live capture was unaffected.

Temporarily use suspend only, including for lid close and idle sleep:

```bash
sudo ~/dotfiles/scripts/system/sleep_workaround.sh apply
~/dotfiles/scripts/system/sleep_workaround.sh status
```

This adds two separate systemd drop-ins and reloads logind without restarting
the session. The existing sleep helper falls back to suspend, and the Hibernate
menu action is rejected by systemd's capability check. Suspend consumes battery;
shut down for long storage. With hibernation unavailable, UPower's critical
battery action can fall back to power-off, so save work before leaving the laptop.
The workaround does not fix the underlying hibernation hang.

The installed `linux-lts` 6.18.54 kernel is the next comparison to make. Save
work, reboot manually, press Esc to reveal GRUB, and choose **Advanced options
for Arch Linux → Arch Linux, with Linux linux-lts**. Check `uname -r` afterward.
To test hibernation on LTS, save all work first, remove the workaround with
the command below, and run `systemctl hibernate`. Confirm it powers off and
restores the session when powered on; repeat after normal use, because a short
cycle has previously succeeded while later attempts froze. If it freezes again,
reapply the workaround after restarting and collect `journalctl -b -1 -k`.
Avoid unattended hibernation until repeated tests succeed.

```bash
sudo ~/dotfiles/scripts/system/sleep_workaround.sh rollback
```

Inspect or reverse the zram, swapfile and sleep-policy migration with:

```bash
sudo ~/dotfiles/scripts/system/memory_migration.sh status
sudo ~/dotfiles/scripts/system/memory_migration.sh rollback
```

The rollback restores the pre-migration `/etc/fstab` and any prior zram/sleep
drop-ins, turns off the generated swap devices and removes only the generated
`/swapfile`. Reboot afterward.

## Hibernation console mitigation

The October 2 evening failure stops at `PM: hibernation: hibernation entry`,
without subsequent process-freeze or image-write messages. The earlier successful
cycle remains a useful reference; it did not establish reliable overnight sleep.
A console handoff is a hypothesis, not a confirmed diagnosis. Kernel console
preparation happens before process freezing; systemd’s early user-session cgroup
freeze can leave a compositor unable to acknowledge a console switch.

The opt-in mitigation keeps the compositor running until the kernel’s own freezer:

```bash
sudo ~/dotfiles/scripts/system/hibernate_console_setup.sh apply
sudo ~/dotfiles/scripts/system/hibernate_console_setup.sh rollback
```

It sets `SYSTEMD_SLEEP_FREEZE_USER_SESSIONS=false` for hibernate and
suspend-then-hibernate. It does not disable automatic hibernation, change swap,
or alter screen-lock authentication. It is a machine-level diagnostic mitigation,
not a default required by every installation. The Plymouth helper also refuses
console handoff when user.slice is already frozen.

This follows the failure mechanism discussed in
[systemd’s compositor/freezer report](https://github.com/systemd/systemd/issues/33626).
No real hibernation was requested while implementing it. Save work and use the
collector above for the next attempt; verify that the laptop powers off and that
the kernel reports the image restored after wake. An animated screen alone does
not establish successful hibernation.

## Transition screens and graphical login

Inspect or reverse the optional Plymouth screens with:

```bash
sudo ~/dotfiles/scripts/system/transition_setup.sh status
sudo ~/dotfiles/scripts/system/transition_setup.sh rollback
```

Rollback restores the backed-up boot configuration, theme files, GRUB output
and original initramfs images. It refuses to overwrite files changed since
activation, including images rebuilt by a later kernel update. The Plymouth
package remains installed.

Inspect or restore the previous Ly login configuration with:

```bash
sudo ~/dotfiles/scripts/system/greeter_setup.sh status
sudo ~/dotfiles/scripts/system/greeter_setup.sh rollback
```

Login service changes take effect on the next boot; neither action stops the
running desktop. If the graphical login fails, use **Ctrl+Alt+F3** to reach an
independent tty3 login, sign in, and run the greeter rollback command. Reboot
manually afterward. The graphical login packages remain installed.

Appearance refresh does not change the idle/lid hibernation policy. It adds a
five-second visual preparation to direct hibernation, followed by a fade to
black. Graphics are prepared before systemd-sleep freezes the session, and the
VT is restored afterward, including failed attempts. The new handoff still
needs a real cycle on each machine. The optional console mitigation above is
separate; the journal records a successful hibernation/resume on October 3,
but that does not prove the earlier intermittent hang is permanently resolved.
Keep using the diagnostic collector above if the intermittent entry freeze
returns. Test the native splash and login on a deliberate reboot and sleep
cycle after saving work; syntax and fixture checks cannot validate GPU takeover.

## Services

Inspect or reverse service enablement with:

```bash
sudo ~/dotfiles/scripts/system/service_migration.sh status
sudo ~/dotfiles/scripts/system/service_migration.sh rollback
```

If libvirt, QEMU or Thermald packages have already been removed, reinstall the
desired package first; systemd cannot re-enable a unit whose package is absent.

## Critical battery policy

Inspect or reverse the explicit UPower hibernation thresholds with:

```bash
sudo ~/dotfiles/scripts/system/battery_safety_migration.sh status
sudo ~/dotfiles/scripts/system/battery_safety_migration.sh rollback
```

The apply action backs up `/etc/UPower/UPower.conf` before setting low/critical/
action thresholds to 15%, 8%, and 5%, with hibernation as the critical action.

## Removed packages

HyprPanel can be restored with `yay -S ags-hyprpanel-git`; its curated files are
in `backups/hyprpanel/`. The former virtualization stack consisted of
`virt-manager`, `qemu-full`, `libvirt`, `dnsmasq` and `swtpm`.

## Irreversible cleanup

The Windows VM disk and three installer ISOs were intentionally deleted. The
ISOs can be downloaded again. The VM's guest data cannot be recovered from Git;
only its XML and storage metadata remain in the local state snapshot.
