# Contributing to Kanso OS

Thank you for contributing to Kanso OS!

## Quick start

1. Create a descriptive branch from `main` (e.g., `fix/live-iso-icons`, `feat/kanso-cli-doctor`).
2. Follow `.editorconfig` and `ruff.toml`. AI coding agents should read [AGENTS.md](AGENTS.md) and `.agents/skills/`.

### Running checks

```bash
# Run a focused test module (capture full output to a log file)
make test TEST=test_<area>.py > /tmp/kanso-test.log 2>&1

# Validate VERSION, CHANGELOG.md, and settings schema migrations
make release-check

# Build & test the Rust GTK4 shell (requires Rust + GTK4 dev libs)
make shell-check

# Run the full isolated Arch validation gate (Docker)
make check

# Or run directly on an Arch Linux host
make check-local
```

Every pull request automatically runs the full isolated Arch gate in `.github/workflows/checks.yml`.

## Standards

- **One PR per issue**: Keep each pull request scoped to a single bug fix or feature — do not combine multiple unrelated issues into one PR. Use clear, plain UI copy for both technical and non-technical users.
- **High-signal tests**:
  - A bug-fix test must fail before your fix and pass with it.
  - Avoid brittle change-detectors (snapshotting file lists, exact counts, or grepping lines you just added).
  - Extend the existing `tests/test_<area>.py` module rather than adding redundant test files.
- **Path portability**: Use `scripts/kanso_paths.py` — never hardcode `/home/<user>` paths.
- **No personal state or build outputs**: Never commit `settings/preferences.json`, secrets, `dist/`, `*.iso`, `*.pkg.tar.zst`, or uncredited artwork.

### Settings schema changes
If you add, rename, or change keys in `settings/defaults.json`:
1. Increment `CURRENT_SCHEMA` and add an ordered, lossless migration in `scripts/settings_schema.py`.
2. Add regression tests importing `settings_schema.CURRENT_SCHEMA` (never hardcode schema integers).
3. Verify with `make release-check`.

### Theme contributions
- Follow [.agents/skills/theme/SKILL.md](.agents/skills/theme/SKILL.md).
- Include clear open licensing (e.g., SIL OFL for fonts, cleared artwork for wallpapers) for every asset.

### Changelog
- Append one concise bullet under `CHANGELOG.md` → `## [Unreleased]` for user-visible behavior changes or upgrade effects.

## Pull request checklist

- [ ] Linked to any related issue (`Fixes #<number>`).
- [ ] Focused regression tests added/updated and passing.
- [ ] `make release-check` passes.
- [ ] Docs and `CHANGELOG.md` (`## [Unreleased]`) updated where behavior changed.
- [ ] Confirmed no personal paths, secrets, or uncredited assets were introduced.
