#!/usr/bin/env bash
# Kanso OS Live ISO tty1 entrypoint running inside kmscon.
# Handles:
#   1. Unattended NoCloud cidata autoinstall (for KVM / .qcow2 builds)
#   2. Interactive kmscon TUI installer with exit code 75 live keyboard reload
#   3. Exit code 76 "Try Kanso Live" tmpfs soft-reboot
set -euo pipefail

# Only run automatically on tty1 / kmscon seat0 unless explicitly forced.
if [[ "${KANSO_FORCE_LAUNCH:-0}" != "1" ]]; then
  current_tty="$(tty 2>/dev/null || true)"
  if [[ "${current_tty}" != "/dev/tty1" && "${current_tty}" != /dev/pts/* ]]; then
    exit 0
  fi
fi

STATE_DIR="${KANSO_STATE_DIR:-/run/kanso-installer}"
STATE_FILE="${STATE_DIR}/state.json"
XKB_OVERRIDE_FILE="/etc/kmscon/xkb-override.conf"
INSTALLER_BIN="${KANSO_INSTALLER_BIN:-/usr/local/bin/kanso-installer}"
TRY_LIVE_BIN="${KANSO_TRY_LIVE_BIN:-/usr/local/bin/kanso-try-live}"
EXIT_RELOAD_KEYMAP=75
EXIT_TRY_LIVE=76
EXIT_POWEROFF=77

mkdir -p "${STATE_DIR}"

apply_saved_keymap() {
  local xkb_layout=""
  local xkb_variant=""
  local vconsole_keymap=""
  if [[ -f "${STATE_DIR}/keymap.env" ]]; then
    # shellcheck disable=SC1091
    source "${STATE_DIR}/keymap.env"
    xkb_layout="${KANSO_XKB_LAYOUT:-us}"
    xkb_variant="${KANSO_XKB_VARIANT:-}"
    vconsole_keymap="${KANSO_VCONSOLE_KEYMAP:-us}"
  fi
  if [[ -n "${vconsole_keymap}" ]] && command -v loadkeys >/dev/null 2>&1; then
    loadkeys "${vconsole_keymap}" 2>/dev/null || true
  fi
  if [[ -n "${xkb_layout}" ]]; then
    mkdir -p "$(dirname -- "${XKB_OVERRIDE_FILE}")"
    {
      echo "xkb-layout=${xkb_layout}"
      echo "xkb-variant=${xkb_variant}"
    } > "${XKB_OVERRIDE_FILE}"
    # Update base kmscon.conf layout lines so kmscon picks it up immediately on restart.
    if [[ -f /etc/kmscon/kmscon.conf ]]; then
      sed -i "s/^xkb-layout=.*/xkb-layout=${xkb_layout}/" /etc/kmscon/kmscon.conf
      sed -i "s/^xkb-variant=.*/xkb-variant=${xkb_variant}/" /etc/kmscon/kmscon.conf
    fi
  fi
}

# 1. Check for unattended cidata directive (Try Live marker or autoinstall config).
cidata_mode="$("${INSTALLER_BIN}" --discover-cidata-mode --state-file "${STATE_FILE}" 2>/dev/null || true)"
if [[ "${cidata_mode}" == "try_live" ]]; then
  if [[ -f "${STATE_DIR}/keymap.env" ]]; then
    apply_saved_keymap
  fi
  exec "${TRY_LIVE_BIN}" --ephemeral
elif [[ "${cidata_mode}" == "install" ]]; then
  set +e
  "${INSTALLER_BIN}" --autoinstall-discovered
  rc=$?
  set -e
  if [[ "${rc}" -eq "${EXIT_POWEROFF}" ]]; then
    systemctl poweroff --no-wall
    exit 0
  elif [[ "${rc}" -eq 0 ]]; then
    systemctl reboot --no-wall
    exit 0
  else
    echo "Unattended Kanso OS install exited with code ${rc}. Dropping to rescue shell." >&2
    exec /bin/bash
  fi
fi

# 2. Interactive kmscon TUI loop with live keyboard reload (exit code 75) and Try Live (76).
while true; do
  set +e
  "${INSTALLER_BIN}" --state-file "${STATE_FILE}"
  rc=$?
  set -e

  if [[ "${rc}" -eq "${EXIT_RELOAD_KEYMAP}" ]]; then
    apply_saved_keymap
    # Restart kmsconvt@tty1 so kmscon reloads the new XKB layout cleanly while state.json persists.
    if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet kmsconvt@tty1.service 2>/dev/null; then
      systemctl restart kmsconvt@tty1.service
      exit 0
    fi
    continue
  elif [[ "${rc}" -eq "${EXIT_TRY_LIVE}" ]]; then
    exec "${TRY_LIVE_BIN}"
  elif [[ "${rc}" -eq "${EXIT_POWEROFF}" ]]; then
    systemctl poweroff --no-wall
    exit 0
  elif [[ "${rc}" -eq 0 ]]; then
    if [[ -f "${STATE_DIR}/reboot-requested" ]]; then
      systemctl reboot --no-wall
      exit 0
    fi
    # User exited cleanly to shell.
    exec /bin/bash
  else
    echo "Kanso OS installer exited with status ${rc}. Press Enter for shell or 'r' to restart."
    read -r -n 1 reply || true
    echo ""
    if [[ "${reply}" == "r" || "${reply}" == "R" ]]; then
      continue
    fi
    exec /bin/bash
  fi
done
