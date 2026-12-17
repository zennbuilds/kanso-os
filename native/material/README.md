# Native Material (`kanso-material`)

Opt-in Hyprland compositor plugin and GTK4 client library providing real-time GPU backdrop refraction, diffusion, highlights, and glass frames over live composed scenes via the `native_material_v1` Wayland protocol (`protocol/native-material-v1.xml`).

## Build & test

Requires GCC (C++23), Make, `pkg-config`, Python 3.11+, Wayland protocols, GTK 4, `gtk4-layer-shell`, GLES/EGL, and matching Hyprland headers.

```bash
# Build plugin, client library, and run headless C/C++ checks (from repo root)
make material-check

# Or directly from this directory
python3 control.py build
make check
```

## Components

- `plugin.cpp`, `glass.hpp`, `layer-motion.hpp`, `damage.hpp` — Hyprland compositor plugin (`native-material.so`)
- `gtk-client.c`, `descriptor.hpp` — GTK4 client library (`libnative-material-client.so`)
- `protocol/native-material-v1.xml` — Wayland protocol definition
- `control.py` — build/enable/disable helper
- `tests/` — protocol, damage region, descriptor, and GTK motion tests
