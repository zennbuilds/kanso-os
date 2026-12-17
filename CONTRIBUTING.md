# Contributing to Kanso OS

Thank you for contributing to Kanso OS! This repository is built to be fast and clean to work on from both **cloud coding workspaces** (Codex, Antigravity, etc.) and local Arch Linux machines.

## Quick start

1. Create a descriptive branch from `main` (e.g., `fix/live-iso-icons`, `feat/kanso-cli-doctor`).
2. Locate the owning subsystem in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (and if using an AI coding agent, have it read [AGENTS.md](AGENTS.md) first).
3. Follow `.editorconfig` and `ruff.toml`.

### Running checks

```bash
# Run a focused Python test file (capture full output to a log file)
make test TEST=test_<area>.py > /tmp/kanso-test.log 2>&1

# Validate VERSION, CHANGELOG.md, and settings schema migrations
make release-check

# Build & test the Rust GTK4 shell (requires Rust + GTK4 dev libs)
make shell-check

# Run the complete isolated Arch validation gate (Docker)
make check

# Or run directly on an Arch Linux host
make check-local
```

> **Cloud workspaces without Docker/KVM**: `make test` and `make release-check` run anywhere with Python 3. Every pull request automatically runs the full isolated Arch gate in `.github/workflows/checks.yml`.

## Engineering & test standards

- **Cohesive, user-first changes**: One bug fix or feature per PR, with plain, jargon-free UI copy for both technical and non-technical users.
- **High-signal tests**:
  - A bug-fix test must fail before your fix and pass with it.
  - Avoid brittle change-detectors (snapshotting file lists, exact counts, or grepping lines you just added).
  - Extend the existing `tests/test_<area>.py` module rather than adding redundant test files.
- **Path portability**: Use `scripts/kanso_paths.py` (`configs/`, `system/`, packaged `/usr/share/kanso`) — never hardcode `/home/<user>` paths.
- **Keep personal state out of Git**: Never commit `settings/preferences.json`, secrets, build artifacts (`dist/`, `*.iso`, `*.pkg.tar.zst`), or uncredited artwork.

### Settings schema changes
If you add, rename, or change keys in `settings/defaults.json`:
1. Increment `CURRENT_SCHEMA` and add an ordered, lossless migration in `scripts/settings_schema.py`.
2. Add the transition row to [docs/RELEASES.md](docs/RELEASES.md).
3. Add regression tests importing `settings_schema.CURRENT_SCHEMA` (never hardcode schema integers).
4. Verify with `make release-check`.

### Theme contributions
- Follow [docs/THEMES.md](docs/THEMES.md) and [agent-skills/desktop-theme/SKILL.md](agent-skills/desktop-theme/SKILL.md).
- Include clear provenance and open licensing (e.g., SIL OFL for fonts, cleared artwork for wallpapers) for every asset.

### Changelog
- Append one concise bullet under `CHANGELOG.md` → `## [Unreleased]` for user-visible behavior changes or upgrade effects.

## Pull request checklist

- [ ] Linked to any related issue (`Fixes #<number>`).
- [ ] Focused regression tests added/updated and passing.
- [ ] `make release-check` passes.
- [ ] Docs and `CHANGELOG.md` (`## [Unreleased]`) updated where behavior changed.
- [ ] Confirmed no personal paths, secrets, or uncredited assets were introduced.
