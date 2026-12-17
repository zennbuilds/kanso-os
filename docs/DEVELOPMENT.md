# Develop this desktop

Private development reference for contributors, CI, and agents. There is no harness-specific runtime and no automatic publishing or host deployment.

## Commands and CI

Prerequisites: Git, GNU Make, Python 3.11+, and Docker with daemon access. Neither an installed desktop nor a specific checkout directory name is required ([install guide](../README.md)).

| Command | Purpose |
| :--- | :--- |
| `make help` | List Make targets |
| `make version` | Print `VERSION`, Git revision, and dirty state |
| `make check` | Run full isolated Docker check suite (`scripts/ci/check.sh`) |
| `make check-local` | Run `scripts/check_install.sh --strict` with host dev deps |
| `make test TEST=test_<area>.py` | Run targeted or full `unittest` suite (`scripts/run_tests.py`) |
| `make material-check` | Build opt-in native material plugin/client/previews in cache and run checks |
| `make release-check` | Validate `VERSION`, `CHANGELOG.md`, and schema (`scripts/project_metadata.py --check`) |
| `make cleanup` | Dry-run list of regenerable Kanso build caches (`APPLY=1` removes; see below) |

### Isolated check container and CI notes
- `make check` exports the active checkout (including uncommitted edits and non-ignored new files via a private index; excludes deleted files and ignored personal state; fails if edited mid-export) and runs static, regression, theme, `material-check`, packaging (`build_repo.py --validate`), and catalog (`kanso_catalog.py --validate`) checks on a read-only source tree with a virtual display, offline runtime, and no Docker socket/devices/host services.
- Refresh rolling Arch development packages in the `dotfiles-dev-checks` image explicitly:
  ```sh
  docker build --no-cache --network=host -f scripts/ci/Dockerfile -t dotfiles-dev-checks .
  ```
  `scripts/ci/check.sh` stages only the Dockerfile and manifest inputs (`packages/dev-arch.txt`, `native/shell/Cargo.toml`, `native/shell/Cargo.lock`), skips rebuilds when the image's `io.kanso.dev-checks.inputs` label already matches, and defaults to `--network=host` for image builds (`KANSO_DOCKER_BUILD_NETWORK` overrides) while keeping the check container strictly `--network=none`. Never alter host Docker/network configuration to make a check pass.
- Base image is digest-pinned while Arch packages roll ([packages/dev-arch.txt](../packages/dev-arch.txt), separate from runtime packages). CI ([.github/workflows/checks.yml](../.github/workflows/checks.yml)) runs headless checks only and has no publish or deploy job.
- `make test` requires the Python/GTK dev dependencies, with no running display, VM, or services. Empty selection, import errors, missing dependencies, and skipped tests fail the gate. `make release-check` validates metadata only, not release certification.

## Build storage and cleanup

Builds keep their bulk outside Git, in the user cache and in `dist/`:

| Location | Contents | Retention |
| :--- | :--- | :--- |
| `~/.cache/desktop-development/kanso-shell-bin/<digest>/` | Release `kanso-shell` per source hash | `make cleanup` keeps the current digest plus the newest stale copies (`KEEP_SHELL_BINS=n`, default 2) |
| `~/.cache/desktop-development/shell-release/`, `shell-check/`, `material-check/` | Shared Cargo targets (release, test, native material) | Kept by default; `make cleanup ARGS='--include-cargo-check'` / `--include-shell-release` opts in |
| `~/.cache/kanso-build/repo/` | Locally built `[kanso]` pacman repo (ISO build input) | Reported only; regenerate with the packaging build |
| `~/.cache/kanso-build/{tmp,iso-out}/` | ISO staging leftovers | Removed by `make cleanup` |
| `dist/iso-stage/` | `kanso-root.sfs` + offline mirror staging | Removed by `make cleanup`; final ISOs in `dist/iso/` are kept |
| System temp (`$TMPDIR`) | `make check` source snapshots (`tmp.*/source`), `kanso-*-check.*`, baseline copies, package staging trees | Leaked snapshots whose process/container is gone are removed by `make cleanup` |

`make cleanup` is dry-run by default: it lists every candidate with its reason and allocated size, then re-runs to no effect. `make cleanup APPLY=1` removes the listed paths, and `MANIFEST=path.json` records paths, reasons, sizes, and outcomes. Every candidate must resolve inside an allowed root (cache dir, temp dir, or the checkout), must not be a symlink or another user's path, and must not be in use by a live process (cwd/executable/open file), bind-mounted into a running container, or backed by a still-running check container. The cleanup script never touches the VM lab (`~/.cache/dotfiles-vm`: golden images, backing chains, slots, locks, run evidence), Git worktrees, `dist/iso` final ISOs, or `kanso-build/repo` — those are reported with sizes so a human can decide.

### ISO build peak storage

An ISO build is the storage peak, not the steady state. `iso/builder/build-iso.sh` now refuses to start unless both the container-storage filesystem and the stage/output filesystem report at least `--min-free-gib` GiB free (default 20, `KANSO_ISO_MIN_FREE_GIB` overrides; `--dry-run` prints the estimates and current free space):

- **Container storage (Docker root): ~16–20 GiB transient.** The builder image (~0.8 GiB) plus, inside the build container's writable layer, the 8 GiB Btrfs staging image, the SquashFS payload copies staged into the archiso profile, and mkarchiso's unpacked work tree — all alive simultaneously until the exit trap removes the work dir.
- **Stage/output filesystem: ~10 GiB.** `kanso-root.sfs`, `kanso-try.sfs`, the offline-mirror packages, and the final ISO (plus its `.sha256`).
- **VM lab growth (separate flow):** a slot overlay grows from its golden baseline (7.5 GiB actual for a 24 GiB virtual disk) by whatever the guest writes; a baseline refresh transiently holds old and new goldens side by side.

Point `--stage-dir`/`--output-dir` at an external build directory on a filesystem with room, and run `make cleanup` (dry-run first) when a build fails for space. Image sizes reported by Docker count shared layers once per image — use `docker system df -v` *unique* sizes before judging reclaimable space, and never prune Docker globally for Kanso work.

## Branches and isolation

Inspect `git status --short`, `git branch --show-current`, and recent commits first; start from checked-out `HEAD` unless another ref is specified (a remote default branch may be older).

- Create a descriptive task branch in a separate worktree from that ref (the primary checkout may back `~/.local/share/kanso/source`). Use owning app worktree tools with an explicit starting ref, or Git directly:
  ```sh
  git worktree add -b task/short-description /path/outside/checkout HEAD
  ```
- Clean up worktrees using the tool that created them (do not add compatibility symlinks for renamed checkouts). Preserve unrelated edits; never stash, discard, rebase, or merge unrelated work.
- **Live preview and integration (`scripts/desktop_branch.py`)**:
  - `make branches` — list active checkout and task worktrees.
  - `make try [BRANCH=...] [PAGE=...]` / `make try-stop` — preview a task branch on the live desktop and restore primary checkout.
  - `make integrate BRANCH=...` / `make rollback [STEP=1] [RECEIPT=...]` — integrate or roll back a task branch.
  - Contracts: transactionally preserves runtime-generated files (greeter, Plymouth, transition artwork), auto-resolves additive conflicts (`CHANGELOG.md`, `defaults.json`, `CURRENT_SCHEMA` assertions) while refusing overlapping edits, migrates preferences losslessly, restarts affected active services (`kanso-shell`, `kanso-launcher`, `kanso-speech`, `kanso-live-wallpaper`), checks `hyprctl configerrors`, skips service resets on docs/test-only commits, and reports `timings_ms`. Hand off to the user immediately when `ready_to_test` is true rather than blocking on a second full `make check`.
  - In preference tests, assert `settings_schema.CURRENT_SCHEMA` rather than literal integers so parallel branches merge cleanly.

## Locating changes and Settings design

Use [docs/ARCHITECTURE.md](ARCHITECTURE.md) and `rg --files scripts tests` to locate files. Edit the source of truth, add a focused regression test, append a brief bullet to `CHANGELOG.md` → `## [Unreleased]`, run targeted `make test`, and run `make check` before finishing.

- **Settings feature path** (see `agent-skills/desktop-settings-ui/SKILL.md`): service adapter → page controls → tracked defaults/persistence → restore behavior → error/absent-hardware behavior → tests.
- **Settings UI rules**: avoid unnecessary secondary labels and generic page introductions; keep names concise with grouped controls and visible values/units; always keep permission consequences, safety/recovery info, errors, and meaningful device state visible; native popovers use the active palette; respect reduced motion, stop frame callbacks once settled, and keep one owner per transition.

## Native, Agent Access, and VM lab verification

- **Native material** ([native/material/README.md](../native/material/README.md)): opt-in and not built/loaded by the installer. Validate in the VM by deploying `native` and `scripts`, running `python scripts/native_material.py build` and `enable`, exercising scene/window/shell probes and commit-ordering/invalid-client checks, inspecting pixels, measuring render vs. presentation separately, then `disable` or `remove`. See optical validation report.
- **Agent access** ([docs/AGENT_ACCESS.md](AGENT_ACCESS.md)): `make test TEST=test_cua_access.py`, then `python scripts/vm/agent.py check cua` after installing the pinned Driver in the guest (window discovery is not input proof).
- **Reusable VM lab** (`agent-skills/desktop-vm/SKILL.md` and [scripts/vm/README.md](../scripts/vm/README.md)): requires Linux KVM, Docker, and render access (a local healthy baseline is a cache, not a machine assumption). Claim once per testing session across commands:
  ```sh
  python scripts/vm/agent.py session claim --name my-feature
  make lab-doctor
  make lab-ready   # or: python scripts/vm/agent.py check pages --reset --deploy (after switching checkouts)
  make lab-pages   # deploys scripts, VERSION, settings/defaults.json; preserves guest prefs
  make lab-smoke   # broader settings/service mutations
  make lab-stop
  python scripts/vm/agent.py session release
  ```
  See [shared VM ownership](../scripts/vm/README.md#shared-vm-ownership) for lock/recovery rules. Changes outside Settings (installer, greeter, boot, root helpers) require deploying their actual paths, explicit activation, and feature-specific checks (`exec`, `capture`, logs) — Settings screenshots do not verify them. Native desktop checks remain a local lab step; never attach a maintainer laptop as a persistent CI runner.

## Handoff

Record what changed and why, commands/results, external run-directory evidence paths (keep screenshots, logs, and disk artifacts out of Git), upgrade effects, and remaining limits/untested paths. Use [CHANGELOG.md](../CHANGELOG.md) for enduring behavior changes and dated files in `docs/validation/` for substantial validation. A cold-start check means a separate checkout, `make check`, and the documented first-install lab path when native integration is affected.
