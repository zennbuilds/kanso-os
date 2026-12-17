# Reusable desktop lab

This runs the real Arch installer, Hyprland, the native Kanso shell, GTK applications and native
login in a disposable KVM guest. UI checks use actual system services and
compositor calls. The lab is for feature development, visual review,
installation checks and debugging across the desktop.

For repository setup and headless checks, start with
[DEVELOPMENT.md](../../DEVELOPMENT.md). For the concise agent playbook, see
[`desktop-vm`](../../agent-skills/desktop-vm/SKILL.md). This guide owns the full
native lab reference; `make lab-doctor`, `make lab-ready`, `make lab-pages`,
`make lab-smoke` and `make lab-stop` are thin shortcuts to `scripts/vm/agent.py`.
Internal desktop versions accompany the source fingerprint in run evidence; a
matching version alone does not prove matching code.

## TL;DR quick reference

```sh
python scripts/vm/agent.py session claim --name FEATURE   # 1. Claim once for the whole session
make lab-doctor                                           # 2. Verify host prerequisites & VM state
python scripts/vm/agent.py check pages --reset --deploy   # 3a. First run / checkout switch (resets baseline)
make lab-ready                                            # 3b. Same-checkout resume (syncs changed files only)
python scripts/vm/agent.py deploy scripts                 # 4. Scoped deploy (preserves guest preferences)
python scripts/vm/agent.py --json ui --wait '{"action":"page","page":"appearance"}'  # 5. Inspect UI
python scripts/vm/agent.py --json capture                 # 6. Capture guest compositor pixels
make lab-stop && python scripts/vm/agent.py session release  # 7. Stop VM & release ownership
```

| Need | Command |
| --- | --- |
| JSON mode / evidence path | Prefix `--json` before any subcommand (`agent.py --json ...`) |
| Reload Settings / Hyprland | `agent.py ui --restart` / `agent.py exec 'hyprctl reload'` |
| Run guest shell command | `agent.py --json exec 'COMMAND'` (Wayland/Hyprland/D-Bus env) |
| Record 1–15s motion clip | `agent.py --json visual SCENARIO.json` (`--mode observe` for CPU) |
| Recover broken guest | `agent.py collect && agent.py recover` |
| Hard rules | Never run `provision.sh` on host; never remove `agent.lock`; keep evidence in `~/.cache/dotfiles-vm/runs/` |

## Daily agent workflow

Start here from the repository root:

```sh
python scripts/vm/agent.py session claim --name my-feature
python scripts/vm/agent.py doctor
python scripts/vm/agent.py check pages --reset --deploy
```

`doctor` checks prerequisites and, if running, the guest desktop. `ready` starts
and logs into the existing guest without resetting its disk or deploying code.
It unlocks an idle test session, wakes its display, and checks SSH identity,
compositor errors, core services and a
fresh compositor screenshot. It does not count a surviving process as a
working desktop. `doctor` observes state; `ready` uses the disposable account password and
restores its keyboard layout after unlocking. Neither installs packages or
upgrades Arch.

`make lab-ready` (`agent.py ready --deploy`) starts the existing installed guest,
compares real guest source contents/modes with the current checkout,
and transfers only verified changed files (including deletions). This includes
uncommitted, non-ignored work. It activates ordinary desktop changes
through the shared desktop activation policy, renders saved preferences/theme,
and verifies health. Unchanged source skips archive transfer and service
restarts. Comparison runs only on request; no watcher, poller or extra snapshot
is created. JSON results include `source_sync` and total startup milliseconds.

Claim ownership first. On a checkout switch, establish provenance with the
reset/full-deploy page command above; `ready --deploy` refuses foreign or unknown
provenance rather than discarding another feature's state. Guest edits to managed
code are replaced when syncing. Runtime-generated files and guest preference
choices are retained while their host inputs are unchanged; editing those tracked
host inputs reapplies them. This avoids a render/copy loop. Full explicit `deploy`
still replaces tracked guest preferences. Use plain `ready` to examine installed
or guest-edited state. Installation, native renderer builds,
new/removed Stow paths and managed login/boot changes are reported before copying:
follow the activation table, then retry. This shortcut does not install packages,
upgrade Arch, publish root assets, or promise source-only changes can replace a
required reboot. Failed activation remains pending and is retried on next sync.

```sh
make lab-ready
python scripts/vm/agent.py --json ready --deploy
```

`check pages --reset --deploy` restores the registered healthy baseline,
deploys the current checkout and visits every Settings page. Use this when you
want a clean starting point. **Reset discards guest edits.** Current evidence
is collected before resetting; the host checkout is untouched.

After editing, test the affected paths and then broader integration:

```sh
python scripts/vm/agent.py check pages --deploy scripts
python scripts/vm/agent.py check smoke
make check
python scripts/vm/agent.py stop
python scripts/vm/agent.py session release
```

The existing lab's registered baseline is recorded in `profile.json`; run
`doctor` to find its name. A stopped lab is normal, not a failure. A missing
baseline means first installation is required. Do not rerun provisioning on
an already working lab just to test an application change.

## Multi-agent CoW VM pool and baseline freshness

When multiple agents work on separate worktrees concurrently, convert an existing stopped lab (with a registered baseline) into a read-only golden CoW pool with zero extra disk copy:

```sh
python scripts/vm/agent.py pool init
make lab-pool                                              # inspect golden image, slots, RAM headroom, queue, freshness
python scripts/vm/agent.py session claim --name feat --wait
python scripts/vm/agent.py ready --deploy                  # fast live checkout switch when clean (~3-5s)
python scripts/vm/agent.py session release                 # stops & deletes ephemeral overlay immediately
```

- **Read-only golden image + thin CoW overlays:** `golden/<name>.qcow2` is `chmod 444` and mounted `/golden:ro` inside QEMU. Each slot boots a thin CoW overlay (`discard=unmap`) with `virtio-balloon,free-page-reporting=on` and 2560 MiB RAM by default (`--heavy` requests 4096 MiB / 4 vCPUs).
- **RAM/disk admission gate & queue:** `session claim` reuses a free warm slot first, spawns an ephemeral CoW slot only if host `MemAvailable - slot_mb >= 3584 MiB` and free disk `>= 2 GiB` (up to `max_slots = 3`), yields unpinned slots that have been idle (`active: null`) for `>= 180s`, or waits in FIFO order when `--wait` is passed. Pass `--pin` to opt out of auto-yield, and tune defaults via `agent.py pool configure`.
- **Fast live checkout switching:** `ready --deploy --switch` (enabled automatically for warm pool slots) delta-syncs a new checkout without rebooting when the warm guest has no `system_dirty` mutations (`check smoke`/`cua`/`preview`, `idle native`) and no `activation_requirements` (`packages/`, `greeter/`, `plymouth/`, `transitions/`, new Stow paths).
- **Keeping the VM baseline up to date:** `agent.py baseline status` classifies drift across `packages`, `stow_layout`, `rust_shell`, `system_assets`, `provision`, `VERSION`, commits behind `HEAD`, and Arch package age. `make lab-refresh` (`agent.py baseline refresh [--sysupgrade]`) runs only the needed delta steps inside a 4 GiB maintenance slot, verifies health, and promotes the updated golden image via disk-safe offline `qemu-img commit` when disk space is tight (or flattened copy with `--keep-previous` when space allows). `make integrate` also reports `vm_baseline_refresh_needed` whenever an integrated branch touches VM-baseline assets.

## Shared VM ownership

One VM serves all feature worktrees. Reserve it once for the whole testing
session, including the gaps between commands:

```sh
python scripts/vm/agent.py --json session status
python scripts/vm/agent.py --json session claim --name my-feature
python scripts/vm/agent.py check pages --reset --deploy
# Edit, deploy affected directories and run further checks under the same owner.
python scripts/vm/agent.py deploy scripts
python scripts/vm/agent.py check pages
python scripts/vm/agent.py session release
```

Commands automatically use the session belonging to their canonical checkout;
there is no token to repeat or heartbeat to maintain. Separate features must use
separate worktrees. A tiny local guardian keeps the existing `agent.lock` OS lock
held until release, even when no command is running. Older controllers therefore
also refuse entry while the reservation exists. It sleeps without periodic
polling and never runs guest commands itself. Each operation uses a local Unix
socket to check ownership and serialize execution. No extra VM or snapshot is
created per feature. Merely claiming/releasing does not boot, stop or reset it.

`session status` reports the live owner, checkout, identity and active command.
Competing owners fail clearly; wait for release instead of retrying deployments
between another agent's commands. Read-only `doctor`, `collect` and `capture` may
observe an idle owned VM but still serialize with its active operation. They do
not acquire ownership. Direct low-level boot/provisioning tools share the same
reservation; importing `lab.lease` also requires claiming first.

A feature switch requires an explicit healthy-baseline reset and one full source
deploy. This preserves previous diagnostics before discarding guest edits.
Scoped deploys are then allowed for the same checkout and retain guest settings.
On upgrade, an existing lab without provenance needs this reset/full deploy once.
Source provenance records the actual merged inventory, checkout and interrupted
publication state. UI/exec checks refuse foreign or incomplete source. Failed
deployment blocks tests and scoped retries until a complete deploy succeeds.
Old-controller access after release invalidates provenance for the next session.

A crashed command releases its operation automatically when its socket closes;
the feature keeps ownership. A running operation also holds a shared copy of
the original OS lock, so guardian loss cannot expose it to older clients midway.
It reports loss of coordination as a failed operation. A lost guardian is **not** an idle timeout. Status
checks the real OS lock before declaring it stale. Keep failed evidence, then
acknowledge its exact identity and reason:

```sh
python scripts/vm/agent.py session claim --name my-feature --recover SESSION_ID --reason 'Previous owner crashed; evidence retained'
```

An abandoned active operation requires reset before deployment. To hand off an
idle live session whose owner cannot release it, explicitly name the observed
identity and explain the handoff:

```sh
python scripts/vm/agent.py session release --id SESSION_ID --reason 'Owner finished and requested handoff'
```

A stale identity or active operation is refused; there is no automatic takeover
or force-kill option. Never delete the lock file, replace the container or claim
another agent's testing session without coordinating. All harnesses use the same
CLI and protocol. Old tools remain blocked during an owned session, but should
be updated to use session ownership before starting their next testing session.

## Idle behavior during debugging

Normal development uses `debug` idle mode: a guest-only runtime logind idle
inhibitor pauses automatic lock, display-off and sleep timers. The tracked
product settings remain intact, and manually requested power actions still
work. This prevents an unattended lab from suspending between agent turns.
The mode is recorded in every run and persists in `idle-policy.json` outside
the guest. `ready` reapplies it after boot; it also wakes a suspended guest.

```sh
python scripts/vm/agent.py idle native  # enable real timers for idle behavior tests
python scripts/vm/agent.py idle debug   # return to the stable development session
```

Restore debug mode when an idle test finishes. The mode affects only this VM;
it does not change the maintainer's power policy. If virtual graphics fail after
an actual sleep cycle, `ready` fails and retains evidence; use `recover` rather
than assuming SSH alone proves that the desktop recovered.

## Choose the appropriate check

### Repeatable visual scenarios

`python scripts/vm/agent.py --json visual SCENARIO.json` runs a trusted,
developer-authored sequence in the owned guest. Claim and deploy first, as above.
It refuses changed source or pending activation. The JSON result links a short
MP4, eight timestamped keyframes, a contact sheet, event times, recorder logs and
source/scenario fingerprints in the ordinary run directory. No watcher or
production instrumentation is installed. Host `ffmpeg`/`ffprobe`, Pillow and guest
`wf-recorder` are required; missing capture dependencies fail explicitly.

Use `scripts/vm/scenarios/desktop-feedback.json` as a small example. Scenario
schema 1 requires `name`, `duration` (1–15 seconds), and ordered `steps` with
`at` (seconds), `label`, and `command` (guest shell). Optional `setup`/`cleanup`
arrays run before/after, including cleanup after ordinary failures. Each command
has a five-second process-group deadline. Optional `fps` is 10–60 (default 30);
`region: [x,y,width,height]` crops the capture. Include surrounding space when
checking glow, shadows or clipping. `expect_change: true` rejects unchanged
sampled frames; leave it false for static/reduced-motion cases. Do not feed
unreviewed downloaded scenarios to this command: their shell is executable code.

`--mode observe` repeats the same inputs **without recording** and reports
kanso-shell main-process CPU if that service survives the run. It does not measure
child-process cost, frame presentation, input latency or physical-GPU cadence.
Recording itself consumes CPU; do not benchmark using the capture run. A valid
clip is evidence, not a design-quality pass: review motion, bounds and final
state. Keyframes alone cannot establish smoothness. Pixel changes can include
unrelated activity, so crop appropriately and inspect the intended feature.

Keep baseline/candidate resolution, theme, layout, input sequence and motion
settings equal. Store scenarios with the feature and maintain only its relevant
cases. The existing spring tests remain the fast place to check numerical
settlement and retargeting; this runner verifies real rendered sequences.

| Command | Purpose and state changes |
| --- | --- |
| `check pages` | Open all seventeen Settings pages, capture each and verify real service/empty-hardware states. Does not change preferences. |
| `check smoke` | Also change shortcuts, pointer speed, audio, power mode, notifications, appearance and display scale; verify persisted and live values. Restores most values, but ends with US keyboard layout, default idle policy and 100% display scale. |
| `check cua` | Requires an installed pinned Driver. Enable through native Settings, exercise genuine CLI/MCP calls and GTK/Qt accessibility with fresh captures/readback, verify raw-input refusals and client revocation, reboot the guest to verify consent resumes, then revoke through Settings. Temporarily changes handedness and restores it; creates bounded test files under the guest lab cache. |
| `check preview` | Rehearse the native sleep splash and console restoration without putting the guest to sleep. Requires published transition assets. |
| `exec 'COMMAND'` | Run a bounded command using the actual guest Wayland/Hyprland/D-Bus environment; useful for any desktop application or feature. |
| `ui '[JSON]'` | Launch Settings if needed and inspect/operate its real widgets. `--restart` reloads application code. |
| `capture` | Capture fresh desktop pixels with guest `grim`. |
| `capture --display` | Capture boot/login through QMP/VNC. This surface may be stale after virtual GPU handoffs. |
| `key 'ctrl+alt+t'`, `click X Y` | Send real virtual keyboard/mouse input. Click uses pixels from a fresh guest screenshot and captures the result. |
| `collect` | Gather bounded guest journals, package versions, services, compositor state, screenshots and QEMU logs. |
| `stop` | ACPI shutdown; retain disk changes and refuse a forced stop if shutdown fails. |
| `recover` | Collect evidence, forcibly stop only the owned VM if needed, save a diagnostic disk/UEFI checkpoint and restore the healthy baseline. |

No suite replaces visual inspection or a feature-specific check. For example:

```sh
python scripts/vm/agent.py exec 'hyprctl configerrors'
python scripts/vm/agent.py exec 'hyprctl hyprpaper listactive'
python scripts/vm/agent.py exec "hyprctl dispatch 'hl.dsp.exec_cmd(\"bash \$HOME/.local/share/kanso/source/scripts/desktop_menu.sh\")'"
python scripts/vm/agent.py capture
```

`exec` defaults to a 60-second guest deadline; `--timeout 600` allows a longer
command and must be positive. The guest process group receives TERM at its
deadline and KILL five seconds later if needed. SSH has ten seconds of transport
slack to return partial stdout/stderr and the exit status (normally 124 on
timeout, 137 if forced). Transport timeouts also retain available partial output.
Failures trigger diagnostic collection. This bounds commands and their ordinary
children; deliberately detached applications/services need explicit cleanup.
For background GUI launches, redirect stdin/stdout/stderr to files or `/dev/null`
so persistent clipboard owners or applications do not keep the SSH pipes open.
The guest includes `gdb`, `strace`, `lsof`, `rg` and `jq` for process/debugging
work. Inspect a guest core with `exec 'sudo coredumpctl info --no-pager'` or
trace a reproducer with `exec 'strace -f -o ~/reproducer.trace COMMAND'`.
Use an explicit timeout for long tools, and keep full traces in guest/run
artifacts. Debug symbols may require separate packages or an upstream debug build.

The low-level `lab.py ssh` command runs without the desktop environment; use it
for boot/provisioning commands. It also has a 60-second default deadline.

## Structured results and UI inspection

Add `--json` **before the subcommand** to get one JSON object on stdout.
Progress and diagnostic output go to stderr. A parsed operation returns schema
`1`, `operation`, `result` (`passed`, `failed` or `interrupted`), `evidence`
(run directory or null) and operation-specific `data`. Failures add `error` and
still exit nonzero. Invalid command-line syntax uses the usual argparse error.
Source provenance is a compact `source` summary: version, original revision,
dirty state, exact SHA-256 and file count. Full inventories remain in `run.json`;
read them only when individual file provenance is relevant.

```sh
python scripts/vm/agent.py --json doctor
python scripts/vm/agent.py --json ui --wait '{"action":"page","page":"input"}'
python scripts/vm/agent.py --json capture
```

`data` contains the doctor report, desktop health, deployment summary, UI state,
check groups/capture paths, or guest `exec` output (`stdout`, `stderr`,
`exit_code`). Capture/click results contain a `capture` path. Operations with no
additional payload return null. Parse stdout as a whole JSON document; no log
scraping or full-manifest output is needed. Evidence is retained on failure too.

Settings selectors are resolved against a fresh widget tree, and ambiguous
matches fail instead of clicking an arbitrary control:

```sh
python scripts/vm/agent.py ui --wait '{"action":"page","page":"input"}'
python scripts/vm/agent.py ui '{"action":"dump"}'
python scripts/vm/agent.py ui '{"action":"scale","target":{"row":"Pointer speed","type":"Scale"},"value":120}'
python scripts/vm/agent.py ui --wait '{"action":"click","target":{"type":"Button","text":"Refresh"}}'
python scripts/vm/agent.py ui --wait '{"action":"reveal","target":{"type":"Button","row":"Terminal"}}'
python scripts/vm/lab.py key 'ctrl+alt+t'
```

Mutations may be asynchronous. `ui --wait` returns after two idle observations
with no pending debounced edits; `--timeout 45` sets its bounded settling deadline
(maximum 300 seconds). It preserves `notice`, including expected validation
errors: settled means the work finished, not that it succeeded. Inspect the
resulting widget/service state before asserting success. `reveal` scrolls a
semantic target into view without resizing the window or activating the control;
follow it with a fresh capture for visual review. Driver actions operate GTK
controls directly; the shortcut test also uses actual virtual keyboard input.
The driver is test tooling, launched on demand, and refuses other machines/users.

## Deployment and activation

`deploy` exports tracked and non-ignored files, including uncommitted changes,
without Git history or ignored personal files. It records SHA-256 hashes, modes
and links. It removes only files owned by a previous export in the selected
scope. Guest-generated files outside the export registry are preserved.
The first scoped deploy to an older lab seeds that registry from the guest's
initial Git snapshot. Export paths, symlinks and archive contents are validated.

```sh
python scripts/vm/agent.py deploy scripts
python scripts/vm/agent.py deploy scripts settings
python scripts/vm/agent.py deploy
```

No paths means the whole source. A full export replaces tracked preferences and
other tracked/generated configuration with host source values. Deploying only
`scripts` preserves guest preferences. Do not export mid-edit or while a guest
installer is writing the checkout. The tool detects source edits during export.
The guest uses its registered runtime source link, so deploying after a checkout
move updates the moved directory. Older checkpoints without registration still
use their existing `~/dotfiles`; fresh provisioning starts at `~/desktop`.
Deploy bootstraps a missing guest runtime source link before the new portable
configs are activated. A broken registration fails rather than creating a
second checkout. It does not register the host checkout.

Deployment copies source; it does **not** automatically publish root assets,
restart every application or install new dependencies.

| Changed area | Activation inside the guest |
| --- | --- |
| Settings/GTK Python | `agent.py ui --restart` for Settings; reopen the affected app for other menus. |
| Scripts called on demand | Invoke the affected action again. |
| Existing Hyprland/Stow config files | `agent.py exec 'hyprctl reload'`; verify config errors. |
| New Stow files, desktop entries, theme generation | `agent.py exec 'cd ~/.local/share/kanso/source && stow -t "$HOME" kanso hypr'` (or affected Stow package); inspect output. |
| New dependencies/installer behavior | Run the installer in the guest with an explicit longer timeout; test first installation separately. |
| Cua Driver | Install new Stow files, then run the installer with `--skip-packages --setup-agent-access` (declared dependencies must already exist). Enable explicitly through Settings; `check cua` covers the real login hook. Never activate an incompatible experimental plugin. |
| Managed login assets | `agent.py exec 'sudo bash ~/.local/share/kanso/source/scripts/system/greeter_setup.sh refresh' --timeout 300`; restart/reboot the guest and test real login. |
| Managed boot/sleep assets | `agent.py exec 'sudo bash ~/.local/share/kanso/source/scripts/system/transition_setup.sh refresh' --timeout 300`; rebuild finishes before testing; reboot guest for boot assets. |

A guest reboot can disconnect SSH. Use `lab.py ssh 'sudo systemctl reboot --no-block'`,
then `agent.py ready`. Check the guest boot ID when testing restart behavior.

## Evidence and ownership

Each workflow creates `~/.cache/dotfiles-vm/runs/<UTC>-<operation>-<id>/` with:

- `run.json`: result, timestamps, exact virtual hardware/tools image, source
  fingerprint and file manifest, invocation, and any deployed export.
- `console.log`, `checks.json`, `doctor.json` or `ui.json`, when relevant.
- `captures/*.png` plus metadata identifying guest compositor versus QMP/VNC.
- `collection.json` and available diagnostic logs. Missing diagnostics are
  explicitly recorded, including when the guest is unreachable.

`latest-run.json` points to the most recent operation. Retain current-session
evidence and evidence referenced by a retained checkpoint. Older completed runs
can be pruned deliberately after recording a compact result/source index; Git
preserves source, not deleted screenshots, journals or traces. Preserve active,
incomplete and unclassified runs until reviewed. Retention does not require
accumulating every historical capture indefinitely.
Reports from the original investigation remain at the lab root and are historical.
Diagnostic collection uses an explicit allowlist: it does not copy SSH keys,
cloud-init credentials, the GPG keyring, disk images or the host home directory.
Journals and application logs may still contain test-session content; inspect
before sharing. Screenshots belong in evidence, not the repository.

A Linux advisory lock spans the whole workflow. A second agent fails promptly
with the current owner's PID and operation. Wait for that owner; **never remove
`agent.lock`** (removing it can create two independent locks). A crashed process
releases the lock automatically. Raw QMP/VNC clients do not participate in this
protocol; use the controller rather than operating them concurrently.

The VM profile persists its graphics mode, CPU/RAM, SSH port and the exact Docker
image ID. Restart/restore uses the same profile. Container control verifies the
lab ownership label and mount. Separate lab directories have distinct container
names and default ports; set `DOTFILES_VM_PORT` when first preparing one if a
port is already occupied. A saved profile rejects conflicting port/graphics
environment overrides. It is not a VM pool: agents should share one lab serially
unless a task needs a separate installation.

## Checkpoints and recovery

Create a new baseline only after installing/publishing the intended assets and
confirming the desktop is appropriate for future tests:

```sh
python scripts/vm/agent.py baseline my-working-desktop
```

This verifies desktop health, shuts down cleanly, saves disk plus matching UEFI
variables, and records provenance and the verified baseline role. It does not
replace existing checkpoints. The baseline name is saved in the lab profile.
`check --reset` restores it; checkouts and run evidence stay outside the guest.
Do not promote a failing experiment or change the virtual hardware under an
existing checkpoint. Profile mismatches prevent restoring modern checkpoints.

For a broken guest:

```sh
python scripts/vm/agent.py collect
python scripts/vm/agent.py recover
```

Recovery preserves a `failure-*` diagnostic checkpoint and its evidence path
before restoring the healthy baseline. It may force-stop this VM; never use a
power test's broken disk as a daily baseline.

Keep the current verified baseline and one useful previous healthy rollback for
ordinary development. Diagnostic checkpoints preserve package versions, guest-local
state and firmware variables that a Git commit cannot reproduce; keep additional
ones while an investigation needs them, then deliberately retire them. Historical
`installed`, `validated` and `resume-failure` checkpoints are no longer present in
the shared lab. On 8 November 2026 the user authorized retaining only
`current-desktop-20261108` and `portable-source`. Deletion of the other 13 internal
snapshots reclaimed 9.69 GiB without converting the image. Never remove the current
baseline, active backing files or checkpoint metadata independently of its snapshot.
Use offline `qemu-img check` before/after approved snapshot maintenance and keep a
compact inventory. Do not infer reclaimable space by summing internal snapshot sizes;
they share clusters. Use the registered modern baseline for routine resets. To recover
an older retained snapshot, read its metadata and use low-level `lab.py restore NAME`
only with a stopped VM.

## First installation / independent lab

Requirements: Docker, writable `/dev/kvm`, Python 3.11+, Pillow, curl, GnuPG and
OpenSSH. Allow 4 GB guest RAM and at least 12 GB disk for tools/install/swap,
with additional room for retained snapshots. The default VirGL profile needs
read/write access to `/dev/dri/renderD128`. Set `DOTFILES_VM_GRAPHICS=software`
when first preparing a separate lab to use software rendering; current
Hyprtoolkit applications have crashed under llvmpipe, so prefer VirGL.

```sh
# Optional: use a new dedicated directory, outside the checkout.
export DOTFILES_VM_DIR="$HOME/.cache/dotfiles-vm-fresh"
python scripts/vm/agent.py session claim --name initial-install
python scripts/vm/lab.py prepare
python scripts/vm/lab.py start
python scripts/vm/lab.py wait
python scripts/vm/lab.py deploy
python scripts/vm/lab.py ssh 'bash ~/desktop/scripts/vm/provision.sh > ~/provision.log 2>&1' --timeout 1800
```

First provision downloads dependencies and compiles the native Rust shell,
which also provides the window switcher. It may take several minutes. Inspect
`~/provision.log` over guest SSH.
After provisioning:

```sh
python scripts/vm/lab.py ssh 'sudo systemctl reboot --no-block'
python scripts/vm/agent.py ready
python scripts/vm/agent.py check pages
python scripts/vm/agent.py baseline first-working-desktop
```

The base is pinned to Arch Boxes 20261001.604814, SHA-256 checked and verified
with the [official signing key](https://gitlab.archlinux.org/archlinux/arch-boxes),
fingerprint `1B9A16984A4E8CB448712D2AE0B78BF4326C6F8F`.
The tools image ID is pinned in the lab profile after building. Provisioning
uses Arch's live repositories; the package-version evidence records what was
installed. A fresh rebuild is not a bit-for-bit reproduction of old packages.

The guest is `desktop-lab`, user `tester`, disposable password `desktop-lab`,
with passwordless guest sudo. SSH is key-only on loopback (default port 22222).
The default directory is `~/.cache/dotfiles-vm`, mode 0700. Only that directory
is mounted into QEMU. Host checkout/home, disks, battery and USB devices are not
attached; QEMU runs as the ordinary host user. Network access uses guest NAT.
The lab still depends on the host's KVM and rendering drivers, not its desktop
configuration or installed desktop applications.

## Coverage limits and optional power experiments

The VM has no physical Wi-Fi, Bluetooth adapter, battery/charge controller,
laptop ACPI firmware or multi-vendor GPU coverage. Empty-device UX is tested;
real pairing, roaming, threshold writes and hardware compatibility need physical
coverage. Do not label those paths as passing because a page opened.

For optional hibernation experiments, `hibernate_setup.sh` creates measured
Btrfs resume swap inside the guest only. Read [REPORT.md](REPORT.md) for the
historical observation: kernel restoration was seen, but reliable graphical
resume is unverified. The [2026-10-13 boot/shell run](../../docs/validation/2026-10-13-boot-shell-experience.md)
powered off after hibernation and failed to regain SSH after restart; restoration
could not be confirmed in that run. Its obsolete diagnostic checkpoint was
retired under the approved retention policy; preserve new failures while they
are being investigated. This is
one lab limitation, not the basis of the general
workflow. Full power cycles remain separate from routine development checks:

```sh
python scripts/vm/agent.py exec 'sudo bash ~/.local/share/kanso/source/scripts/vm/hibernate_setup.sh' --timeout 300
python scripts/vm/lab.py ssh 'sudo systemctl reboot --no-block'
python scripts/vm/agent.py ready
python scripts/vm/power_checks.py
```

The full cycle captures evidence and can leave the guest hung. Use `recover`
after inspection. No command in this workflow sleeps or reboots the host.

## Toolkit compatibility for visual checks

Ready/doctor/check evidence records guest GTK, GLib and PyGObject package
versions. Match the relevant toolkit when diagnosing a host-only visual issue:
the old portable-source rollback has GTK 4.22.5. The current shared baseline was
refreshed on 8 November 2026 with Hyprland 0.56.2; inspect current toolkit versions
in evidence rather than assuming a historical baseline is still selected.
GTK 4.24 uses ext-background-effect and transparent clients must explicitly
request blur (our material CSS supplies a version-gated backdrop-filter). A
legacy-toolkit blur pass does not prove the modern protocol path works. Keep
the GTK blur hint above its region-extraction threshold even at low strength;
Hyprland owns the actual blur amount. The slider must not scale the hint below
that threshold.

For a modern GTK check, update the owned disposable guest consistently with
its synchronized repositories; upgrading gtk4 alone can leave incompatible
GLib symbols. Restart only the relevant guest apps to load the new libraries,
record the versions and compare real pixels. Keep the registered baseline
unchanged; reset restores it for the next feature. No host package update or
new VM is needed for this compatibility exercise.
