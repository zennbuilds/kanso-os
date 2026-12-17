# Shared entry points for people, CI and agents. No harness-specific runtime.
PYTHON ?= python3
TEST ?= test_*.py

.PHONY: help check check-local test material-check shell-build shell-check version release-check cleanup lab-doctor lab-ready lab-pages lab-smoke lab-stop lab-pool lab-refresh branches try try-stop integrate rollback
help:
	@printf '%s\n' \
	  'Checks & metadata:' \
	  '  make check           Isolated Arch checks (Docker required, no desktop changes)' \
	  '  make check-local     Same checks using already-installed Arch dev dependencies' \
	  '  make test            Regression tests (TEST=test_<area>.py narrows the suite)' \
	  '  make material-check  Build native material probe and run headless checks' \
	  '  make shell-build     Build native kanso-shell release binary into user cache' \
	  '  make shell-check     Run native kanso-shell Rust unit and target checks' \
	  '  make version         Show development version and source revision' \
	  '  make release-check   Validate version, CHANGELOG.md and settings schema' \
	  '  make cleanup         List regenerable build caches (APPLY=1 removes; KEEP_SHELL_BINS=n)' \
	  'Worktrees & live desktop:' \
	  '  make branches        List primary checkout and active agent task worktrees' \
	  '  make try             Preview a worktree on the live desktop (BRANCH=... PAGE=...)' \
	  '  make try-stop        End active worktree preview and restore primary checkout' \
	  '  make integrate       Integrate a task branch into the live desktop (BRANCH=...)' \
	  '  make rollback        Restore live desktop to pre-task integration receipt' \
	  'Reusable VM lab (claim: agent.py session claim --name FEATURE; release: session release):' \
	  '  make lab-doctor      Inspect VM prerequisites and live guest state' \
	  '  make lab-ready       Start VM, sync changed source and activate updates' \
	  '  make lab-pages       Deploy scripts/defaults and inspect Settings pages' \
	  '  make lab-smoke       Exercise desktop controls in VM (mutates guest settings)' \
	  '  make lab-stop        Cleanly shut down the VM' \
	  '  make lab-pool        Inspect VM CoW pool slots, RAM headroom and baseline freshness' \
	  '  make lab-refresh     Incrementally update the VM golden baseline for drifted assets' \
	  'Docs: AGENTS.md | docs/ARCHITECTURE.md | agent-skills/ | docs/DEVELOPMENT.md'

check:
	bash scripts/ci/check.sh

check-local:
	bash scripts/check_install.sh --strict

test:
	$(PYTHON) scripts/run_tests.py --pattern '$(TEST)'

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

version:
	$(PYTHON) scripts/project_metadata.py

release-check:
	$(PYTHON) scripts/project_metadata.py --check

cleanup:
	$(PYTHON) scripts/build_cleanup.py $(if $(filter 1 true yes,$(APPLY)),--apply) $(if $(KEEP_SHELL_BINS),--keep-shell-bins '$(KEEP_SHELL_BINS)') $(if $(MANIFEST),--manifest '$(MANIFEST)') $(ARGS)

lab-doctor:
	$(PYTHON) scripts/vm/agent.py doctor

lab-ready:
	$(PYTHON) scripts/vm/agent.py ready --deploy

lab-pages:
	$(PYTHON) scripts/vm/agent.py check pages --deploy scripts VERSION settings/defaults.json

lab-smoke:
	$(PYTHON) scripts/vm/agent.py check smoke

lab-stop:
	$(PYTHON) scripts/vm/agent.py stop

lab-pool:
	$(PYTHON) scripts/vm/agent.py pool status

lab-refresh:
	$(PYTHON) scripts/vm/agent.py baseline refresh

branches:
	$(PYTHON) scripts/desktop_branch.py status

try:
	$(PYTHON) scripts/desktop_branch.py try $(if $(BRANCH),--branch '$(BRANCH)') $(if $(PAGE),--page '$(PAGE)')

try-stop:
	$(PYTHON) scripts/desktop_branch.py try --stop

integrate:
	$(PYTHON) scripts/desktop_branch.py integrate $(BRANCH)

rollback:
	$(PYTHON) scripts/desktop_branch.py rollback $(if $(STEP),--step) $(RECEIPT)
