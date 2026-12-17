---
name: desktop-settings-ui
description: Implement or modify Kanso OS Settings controls, tracked preferences, schema migrations, GTK UI layout, reduced-motion transitions, and regression tests.
---

Follow the existing Settings stack: service adapter -> page controls ->
tracked defaults & schema migration -> restore behavior -> error/absent-hardware
handling -> regression tests.

## 1. Backend & Tracked Persistence (`scripts/settings_backend.py`)

- Run system commands via `settings_backend.run(*argv)` with explicit argument arrays (no shell strings, no secrets in arguments or logs) and write JSON atomically with `atomic_write()`.
- Apply/validate live changes **before** persisting `settings/preferences.json` so a failed live write leaves tracked configuration intact.
- Keep reads/writes off GTK's main loop (use `self.executor` / background workers in `scripts/settings_app.py`).
- Support clean per-section reset back to `settings/defaults.json` without clobbering unrelated sections.
- Handle absent hardware (missing battery, Wi-Fi, Bluetooth, or optional binaries) with explicit, non-crashing empty states and clear errors.

## 2. Schema & Defaults (`settings/defaults.json`, `scripts/settings_schema.py`)

- Add new tracked keys to `settings/defaults.json` and update `schema_version` to match `CURRENT_SCHEMA`.
- When adding or restructuring persisted fields:
  1. Bump `CURRENT_SCHEMA` in `scripts/settings_schema.py`.
  2. Add an ordered, idempotent `if schema <= N:` branch in `migrate()` that fills missing defaults with `setdefault` / `deepcopy`, preserves all existing user choices and unknown extension fields, and bumps `data['schema_version']`.
  3. Never edit `Preferences` backup logic away — first migration backs up exact original bytes under `settings-migrations/`.

## 3. Settings UI & Motion Design (`scripts/settings_app.py`, `scripts/settings_*.py`)

- Register or extend pages in `PAGES` and `build_<page>` (extract a helper module like `scripts/settings_shell.py` or `scripts/settings_speech.py` when a page warrants it; do not rewrite the framework).
- **Concise controls**: avoid unnecessary secondary labels and descriptions. Let layout, concise names, grouped controls, and visible current values with units do the explaining.
- **Keep meaningful copy**: keep permission consequences, safety/recovery notices, errors, and real device state visible. Omit generic page introductions and sentences that repeat a control's label.
- **Active palette**: native popovers and custom dialogs must read from the active palette (`gtk_menu.load_palette`), not hardcoded light/dark colors.
- **Motion & reduced motion**: use `scripts/shell_motion.py` (`bind_transition`, `transition_duration`); respect `gtk-enable-animations` / reduced motion, stop custom frame callbacks when animations settle, and keep a single owner per transition.

## 4. Verification

- In tests, import `CURRENT_SCHEMA` from `settings_schema` rather than hardcoding integers so parallel branches merge cleanly.
- Add or update unit tests covering valid writes, failed live-write rollback, config-injection rejection, absent hardware, reset, and lossless migration:
  ```sh
  make test TEST=test_settings_backend.py
  make test TEST=test_settings_migrations.py
  make test TEST=test_settings_polish.py
  python3 scripts/project_metadata.py --check
  ```
- For visual/widget verification in the VM (`desktop-vm` skill): deploy `scripts settings/defaults.json`, restart Settings with `agent.py ui --restart`, verify with `ui --wait`, `reveal`, and `capture`.
