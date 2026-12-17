---
name: desktop-vm
description: Operate the disposable KVM desktop VM for native UI, compositor, installer, login, and system-integration checks using scripts/vm/agent.py.
---

Use `python3 scripts/vm/agent.py` from the repository root for native desktop
verification. See [the full lab guide](../../scripts/vm/README.md) only for
first-time provisioning, checkpoint management, hibernation, or toolkit matrices.

## Hard Boundaries

- **Never** run guest provisioning (`scripts/vm/provision.sh`) on the host.
- **Never** delete `agent.lock`, replace the container, or modify host services/power.
- Keep screenshots, logs, and traces in `~/.cache/dotfiles-vm/runs/` — never in Git.
- Do not claim physical Wi-Fi, Bluetooth, battery firmware, or multi-vendor GPU paths passed because a Settings page opened.

## 1. Claim a VM Slot

Claim a VM (or CoW pool slot) for your test burst, and release it promptly once verification finishes so other agents can reuse RAM/slots:

```sh
python3 scripts/vm/agent.py --json session status
python3 scripts/vm/agent.py session claim --name FEATURE --wait
```

- **Parallel CoW pool** (once enabled with `agent.py pool init`): when host `MemAvailable` allows (≥ 3.5 GiB headroom after a 2.5 GiB worker slot, up to `max_slots`), `session claim` spawns an isolated thin CoW overlay slot automatically and stops/deletes it on `session release`.
- **When RAM is tight**: `--wait` queues in FIFO order, and unpinned slots that have been idle (`active: null`) past `idle_yield_seconds` (default 180s) automatically yield to waiting agents. Pass `--pin` to opt out during delicate state, or `--heavy` for a 4 GiB / 4 vCPU guest build slot.
- If a previous owner crashed, retain evidence and recover explicitly with `--recover SESSION_ID --reason '...'`.

## 2. Boot, Sync, and Deploy

```sh
make lab-doctor
```

- **Warm pool / fast checkout switch** (reuses a clean warm slot without rebooting when only scripts/UI/themes changed):
  ```sh
  make lab-ready
  ```
  (Pass `python3 scripts/vm/agent.py ready --deploy --switch` on a single-VM lab to switch checkouts live when no system mutations exist.)
- **Clean baseline reset** (required after `check smoke`/`cua`/`preview`, `idle native`, or system/Stow/package changes; in pool mode recreates the thin CoW overlay in ~50ms):
  ```sh
  python3 scripts/vm/agent.py check pages --reset --deploy
  ```
- **Scoped deploy** (preserves guest preferences; deploy only affected paths):
  ```sh
  python3 scripts/vm/agent.py deploy scripts
  python3 scripts/vm/agent.py deploy scripts settings/defaults.json
  ```
- **Keep the golden baseline current**:
  ```sh
  python3 scripts/vm/agent.py baseline status
  make lab-refresh                       # incremental delta update (packages/stow/rust_shell/greeter)
  python3 scripts/vm/agent.py baseline refresh --sysupgrade  # periodic Arch pacman -Syu
  ```

## 3. Activate Changes Inside the Guest

`deploy` copies files; activate affected components before inspecting:

| Changed area | Guest activation |
| --- | --- |
| Settings / GTK Python | `python3 scripts/vm/agent.py ui --restart` (or reopen app) |
| On-demand scripts | Re-invoke the action |
| Existing Hyprland / Stow configs | `agent.py exec 'hyprctl reload'` then `agent.py exec 'hyprctl configerrors'` |
| New Stow files, desktop entries, themes | `agent.py exec 'cd ~/.local/share/kanso/source && stow -t "$HOME" kanso hypr'` (or affected Stow package) |
| Cua Driver | Ensure `kanso` is stowed / `kanso-settings` installed, run `desktop-cua install`, then `agent.py check cua` |
| Login (`greeter`) or boot/sleep (`transitions`) | `sudo bash .../scripts/system/greeter_setup.sh refresh` or `transition_setup.sh refresh` (`--timeout 300`), then reboot via `lab.py ssh 'sudo systemctl reboot --no-block'` + `agent.py ready` |

## 4. Inspect, Drive UI, and Capture Evidence

Add `--json` **before** the subcommand for structured output and run-directory evidence paths.

- **Settings UI**:
  ```sh
  python3 scripts/vm/agent.py --json ui --wait '{"action":"page","page":"appearance"}'
  python3 scripts/vm/agent.py --json ui '{"action":"dump"}'
  python3 scripts/vm/agent.py --json ui --wait '{"action":"reveal","target":{"type":"Button","row":"Terminal"}}'
  python3 scripts/vm/agent.py --json capture
  ```
  `--wait` settles after two idle ticks (it does not prove the action succeeded—inspect widget/service state). Use `reveal` before `capture` for offscreen controls.
- **Guest shell / compositor**:
  ```sh
  python3 scripts/vm/agent.py --json exec 'hyprctl configerrors'
  ```
  Redirect background GUI launches (`stdin`/`stdout`/`stderr`) to `/dev/null` so SSH does not hang.
- **Visual clips & suites**:
  - `agent.py --json visual SCENARIO.json` (1–15s MP4, 8 keyframes, contact sheet; `--mode observe` for recorder-free shell CPU)
  - `agent.py check pages` (all 17 Settings pages, non-mutating)
  - `agent.py check smoke` (mutates guest settings, ends with US layout / 100% scale)
  - `agent.py check cua` / `agent.py check preview`
- **Idle timers**: Default `debug` mode inhibits automatic lock/sleep. Run `agent.py idle native` to test real idle timers and restore `agent.py idle debug` afterward.

## 5. Recover, Stop, and Release

- If the guest breaks: `python3 scripts/vm/agent.py collect` then `python3 scripts/vm/agent.py recover`.
- When finished testing:
  ```sh
  make check
  make lab-stop
  python3 scripts/vm/agent.py session release
  ```
- Report exact commands run, observed behavior, run-directory evidence paths, and any untested hardware paths.
