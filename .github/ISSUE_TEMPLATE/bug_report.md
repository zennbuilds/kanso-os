---
name: Bug report
about: Report a problem with Kanso OS (include version and hardware so we can reproduce it)
title: "[Bug]: "
labels: bug
assignees: ""
---

## Kanso version and build

- Exact version (e.g. `0.1.1` — Settings → About, `kanso status`, or `VERSION_ID` in `/etc/os-release`):
- ISO checksum verified with `sha256sum -c`? (yes/no)

## Installation method

- [ ] Live USB → installed to disk
- [ ] Virtual machine (hypervisor: ______, firmware: UEFI / BIOS)
- [ ] Other:

Firmware used for install and boot: UEFI (Secure Boot on/off) / legacy BIOS

## Hardware

- Computer model (laptop/desktop):
- CPU:
- GPU (including hybrid/internal + discrete, if both):
- RAM / disk size:
- Relevant peripherals (docks, multiple displays, Wi-Fi/Bluetooth adapter):

## Steps to reproduce

1.
2.
3.

## Expected behaviour



## Actual behaviour

(Exact error messages are very helpful — quote them verbatim.)

## Diagnostics

Attach sanitised output only. **Never include passwords, API keys, Wi-Fi
passwords, SSH keys, or personal files.** Remove usernames, hostnames and
home-directory paths if they appear.

```text
$ cat /etc/os-release
$ uname -a
$ systemctl --failed --no-pager
$ journalctl -b -p err --no-pager | tail -n 100   # only if relevant
```

Screenshots: attach if they show the problem (check for personal data first).
