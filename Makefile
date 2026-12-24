# Shared entry points for people, CI and agents. No harness-specific runtime.
PYTHON ?= python3
TEST ?= test_*.py

.PHONY: help check check-local test wallpapers material-check shell-build shell-check installer-build installer-check version release-check cleanup
help:
	@printf '%s\n' \
	  'Checks & metadata:' \
	  '  make check           Isolated Arch checks (Docker required, no desktop changes)' \
	  '  make check-local     Same checks using already-installed Arch dev dependencies' \
	  '  make test            Regression tests (TEST=test_<area>.py narrows the suite)' \
	  '  make wallpapers      Fetch & SHA-256 verify curated 4K wallpapers into assets/wallpapers/' \
	  '  make material-check  Build native material probe and run headless checks' \
	  '  make shell-build     Build native kanso-shell release binary into user cache' \
	  '  make shell-check     Run native kanso-shell Rust unit and target checks' \
	  '  make installer-build Build native Rust installer binaries (CLI/TUI + GTK4 GUI)' \
	  '  make installer-check Run native Rust installer tests, clippy, and binary builds' \
	  '  make version         Show development version and source revision' \
	  '  make release-check   Validate version, CHANGELOG.md and settings schema' \
	  '  make cleanup         List regenerable build caches (APPLY=1 removes; KEEP_SHELL_BINS=n)' \
	  'Guides: README.md | CONTRIBUTING.md | AGENTS.md | .agents/skills/'

check:
	bash scripts/ci/check.sh

check-local:
	bash scripts/check_install.sh --strict

test:
	$(PYTHON) scripts/run_tests.py --pattern '$(TEST)'

wallpapers:
	$(PYTHON) scripts/fetch_wallpapers.py

material-check:
	@input_hash=$$({ find native/material -type f -print0 | sort -z | xargs -0 sha256sum; g++ --version 2>/dev/null; pkg-config --modversion hyprland gtk4 gtk4-layer-shell-0 wayland-client wayland-protocols hyprutils pixman-1 2>/dev/null; } | sha256sum | cut -d' ' -f1); \
	cache_base="$${XDG_CACHE_HOME:-$$HOME/.cache}/desktop-development/material-check"; \
	material_build="$$cache_base/$$input_hash"; \
	mkdir -p "$$material_build"; \
	if ! $(MAKE) -C native/material BUILD="$$material_build" all check; then \
		rm -rf -- "$$material_build"; \
		exit 1; \
	fi

shell-build:
	$(PYTHON) scripts/kanso_shell_bin.py --build

shell-check:
	@cache_dir="$${XDG_CACHE_HOME:-$$HOME/.cache}/desktop-development/shell-check"; \
	mkdir -p "$$cache_dir"; \
	offline_flag=""; \
	if [ -n "$${CARGO_NET_OFFLINE:-}" ] || [ -d /opt/kanso-shell-vendor ]; then offline_flag="--offline"; fi; \
	CARGO_TARGET_DIR="$$cache_dir/target" cargo test --manifest-path native/shell/Cargo.toml --locked $$offline_flag && \
	CARGO_TARGET_DIR="$$cache_dir/target" cargo build --manifest-path native/shell/Cargo.toml --bin kanso-shell --locked $$offline_flag

installer-build:
	@cache_dir="$${XDG_CACHE_HOME:-$$HOME/.cache}/desktop-development/installer-release"; \
	mkdir -p "$$cache_dir"; \
	offline_flag=""; \
	if [ -n "$${CARGO_NET_OFFLINE:-}" ] || [ -d /opt/kanso-shell-vendor ]; then offline_flag="--offline"; fi; \
	CARGO_TARGET_DIR="$$cache_dir/target" cargo build --manifest-path native/installer/Cargo.toml --release --bins --locked $$offline_flag

installer-check:
	@cache_dir="$${XDG_CACHE_HOME:-$$HOME/.cache}/desktop-development/installer-check"; \
	mkdir -p "$$cache_dir"; \
	offline_flag=""; \
	if [ -n "$${CARGO_NET_OFFLINE:-}" ] || [ -d /opt/kanso-shell-vendor ]; then offline_flag="--offline"; fi; \
	CARGO_TARGET_DIR="$$cache_dir/target" cargo test --manifest-path native/installer/Cargo.toml --locked $$offline_flag && \
	CARGO_TARGET_DIR="$$cache_dir/target" cargo clippy --manifest-path native/installer/Cargo.toml --all-targets --locked $$offline_flag -- -D warnings && \
	CARGO_TARGET_DIR="$$cache_dir/target" cargo build --manifest-path native/installer/Cargo.toml --bins --locked $$offline_flag

version:
	$(PYTHON) scripts/project_metadata.py

release-check:
	$(PYTHON) scripts/project_metadata.py --check

cleanup:
	$(PYTHON) scripts/build_cleanup.py $(if $(filter 1 true yes,$(APPLY)),--apply) $(if $(KEEP_SHELL_BINS),--keep-shell-bins '$(KEEP_SHELL_BINS)') $(if $(MANIFEST),--manifest '$(MANIFEST)') $(ARGS)
