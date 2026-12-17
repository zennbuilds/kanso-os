---
name: settings-ui
description: Implement or modify Kanso OS Settings controls, defaults, schema migrations, GTK4 layout, and tests.
---

# Kanso OS Settings

Follow the existing stack: backend adapter → GTK4 page controls → `settings/defaults.json` & `scripts/settings_schema.py` migration → restore defaults → absent-hardware handling → regression tests.

## Backend & Persistence (`scripts/settings_backend.py`)

- Execute system commands via `settings_backend.run(*argv)` with explicit argument lists (no shell strings, no secrets in argv/logs) and persist JSON atomically with `atomic_write()`.
- Validate and apply live changes **before** saving preferences so a failed live change leaves saved preferences untouched.
- Keep blocking I/O off the GTK main loop (`self.executor` in `scripts/settings_app.py`).
- Handle absent hardware (no battery, Wi-Fi, Bluetooth, or optional binaries) with clear empty states rather than crashes.

## Schema & Migrations (`settings/defaults.json`, `scripts/settings_schema.py`)

1. Add new default keys to `settings/defaults.json` matching `CURRENT_SCHEMA`.
2. Increment `CURRENT_SCHEMA` and add an ordered, idempotent `if schema <= N:` branch in `migrate()` using `setdefault` / `deepcopy` so existing user choices and unknown fields are preserved.
3. Never remove or bypass the pre-migration backup in `~/.local/state/kanso/settings-migrations/`.

## GTK4 UI (`scripts/settings_app.py`, `scripts/settings_*.py`)

- Register pages in `PAGES` and `build_<page>`; extract a page module only when size warrants it.
- Keep labels concise — avoid redundant helper paragraphs that repeat a control's title. Keep real device state, safety notices, and errors visible.
- Read colors from the active palette (`gtk_menu.load_palette`), never hardcoded light/dark values.
- Use `scripts/shell_motion.py` (`bind_transition`, `transition_duration`) and respect reduced motion.

## Verification

- Always import `CURRENT_SCHEMA` from `settings_schema` in tests rather than hardcoding integers.
- Run:
  ```bash
  make test TEST=test_settings_backend.py
  make test TEST=test_settings_migrations.py
  make test TEST=test_settings_polish.py
  make release-check
  ```
