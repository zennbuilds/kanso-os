"""Geometric minimalist kmscon TUI for Kanso OS (Welcome + 5-step install flow)."""
from __future__ import annotations

import getpass
import math
import os
from pathlib import Path
import re
import shutil
import sys
import termios
import threading
import time
import tty
from typing import Callable

from . import EXIT_OK, EXIT_POWEROFF, EXIT_RELOAD_KEYMAP, EXIT_TRY_LIVE
from .brand import (
    CLEAR_SCREEN,
    PALETTE,
    render_banner,
    render_progress_bar,
    style,
)
from .disks import (
    DiskInfo,
    FreeRegion,
    PartitionPlan,
    build_partition_plan,
    discover_disks,
    disk_fingerprint,
    format_mib,
    validate_disk_identity,
)
from .engine import InstallEngine, StepProgress
from .firmware import SUPPORTED_FIRMWARES, detect_firmware
from .state import (
    COMMON_TIMEZONES,
    KEYBOARD_LAYOUTS,
    WizardState,
    load_wizard_state,
    save_wizard_state,
    validate_password_pair,
    validate_timezone,
    write_keymap_reload_env,
)

WIZARD_STEPS: tuple[str, ...] = (
    "1 Locale",
    "2 Account",
    "3 Disk",
    "4 Security",
    "5 Install",
)

SPINNER_FRAMES: tuple[str, ...] = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
CURSOR_HOME = "\x1b[H"
CLEAR_EOL = "\x1b[K"
CLEAR_EOS = "\x1b[J"
HIDE_CURSOR = "\x1b[?25l"
SHOW_CURSOR = "\x1b[?25h"
ALT_SCREEN_ON = "\x1b[?1049h"
ALT_SCREEN_OFF = "\x1b[?1049l"
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

# Weighted progress bands (start_frac, end_frac, expected_seconds) for each of the 8 stages.
STAGE_PROGRESS_BANDS: tuple[tuple[float, float, float], ...] = (
    (0.00, 0.12, 8.0),   # 1: Verify offline media & SHA-256 checksums
    (0.12, 0.16, 2.0),   # 2: Apply disk partition layout
    (0.16, 0.22, 3.0),   # 3: Format storage & configure encryption
    (0.22, 0.68, 28.0),  # 4: Write kanso-root.sfs & Btrfs subvolumes
    (0.68, 0.80, 10.0),  # 5: Configure system identity, user & fstab
    (0.80, 0.90, 6.0),   # 6: Install offline hardware-delta packages
    (0.90, 0.98, 8.0),   # 7: Install Limine bootloader & scan dual-boot OSes
    (0.98, 1.00, 2.0),   # 8: Finalize & unmount target filesystems
)


def friendly_install_error(error: BaseException) -> tuple[str, str]:
    """Map a raw engine failure to a plain-language title + next step (no traceback)."""
    text = f"{type(error).__name__}: {error}".lower()
    if "cleanup incomplete" in text:
        return (
            "The installer could not finish cleanup.",
            "Review the drive layout and mounted volumes before retrying. Some changes may remain.",
        )
    if any(token in text for token in ("firmware", "bios boot", "mbr boot code", "partition table", "requires a gpt")):
        return (
            "This firmware and disk layout combination is not supported.",
            "The drive was not changed. Boot the installer with the other firmware "
            "(UEFI or legacy BIOS), or choose Full Disk mode, then try again.",
        )
    if any(token in text for token in ("too small", "no unallocated", "overlaps", "free space", "live usb", "busy")):
        return (
            "The chosen disk layout is not safe to use.",
            "Pick a larger internal drive, free up unallocated space, or unmount the "
            "drive's partitions in a rescue shell, then try again.",
        )
    if any(token in text for token in ("target not found", "failed to commit", "pacman", "offline mirror")):
        return (
            "A package is missing from the offline installer media.",
            "Your disk was not necessarily harmed. Check the error log below, then "
            "retry — or rebuild the ISO so the offline mirror includes every driver.",
        )
    if any(token in text for token in ("sgdisk", "parted", "mkfs", "mount", "btrfs", "cryptsetup")):
        return (
            "The disk could not be prepared.",
            "The drive may be busy or failing. Unplug other storage, check the error "
            "log below, and retry with a different drive if the problem repeats.",
        )
    if any(token in text for token in ("no such file", "missing root image", "checksums", "sha-256")):
        return (
            "The installer media looks incomplete or damaged.",
            "Re-create the USB stick from the ISO, verify its checksum if you can, and retry.",
        )
    return (
        "Installation stopped with an error.",
        "Changes may remain on the drive. Check the error log and review the disk layout before retrying.",
    )


def render_install_error(error: BaseException, *, log_path: Path | None = None, color: bool = True) -> str:
    title, hint = friendly_install_error(error)
    summary = " ".join(str(error).split())[:200]
    lines = [
        style(title, color=PALETTE.danger, bold=True) if color else title,
        "",
        f"  {hint}",
        "",
        f"  What happened: {summary}",
    ]
    if log_path is not None:
        lines.append(f"  Full details were saved to: {log_path}")
    lines.append("  No Python traceback was shown deliberately — the log has the technical detail.")
    return "\n".join(lines)


def write_install_error_log(error: BaseException, commands: list[list[str]], log_path: Path) -> Path:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{type(error).__name__}: {error}", "", "Commands attempted (secrets are never logged):"]
    lines.extend("  " + " ".join(cmd) for cmd in commands)
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return log_path


def smooth_stage_fraction(stage_index: int, status: str, stage_elapsed: float) -> float:
    """Compute a smooth, monotonic progress fraction without polling overhead."""
    idx = max(1, min(len(STAGE_PROGRESS_BANDS), stage_index)) - 1
    lo, hi, expected = STAGE_PROGRESS_BANDS[idx]
    if status == "done":
        return hi
    span = max(0.01, (hi - lo) - 0.01)
    ease = 1.0 - math.exp(-max(0.0, stage_elapsed) / max(1.0, expected * 0.65))
    return min(hi - 0.01, lo + span * ease)


def _format_centered_frame(content: str) -> str:
    """Center a multi-line TUI frame horizontally & vertically with zero-flicker line overwrites."""
    cols, rows = shutil.get_terminal_size(fallback=(100, 30))
    raw_lines = content.splitlines()
    # Trim leading/trailing blank lines so vertical centering is symmetric.
    while raw_lines and not raw_lines[0].strip():
        raw_lines.pop(0)
    while raw_lines and not raw_lines[-1].strip():
        raw_lines.pop()

    visible_widths = [len(ANSI_RE.sub("", line)) for line in raw_lines]
    block_w = max(visible_widths) if visible_widths else 0
    left_pad = " " * max(0, (cols - block_w) // 2)
    top_pad = max(0, (rows - len(raw_lines)) // 2)

    out: list[str] = [CURSOR_HOME]
    for _ in range(top_pad):
        out.append(f"{CLEAR_EOL}\n")
    for line in raw_lines:
        out.append(f"{left_pad}{line}{CLEAR_EOL}\n")
    out.append(CLEAR_EOS)
    return "".join(out)


def render_step_rail(active_step: int, *, color: bool = True) -> str:
    parts: list[str] = []
    for idx, label in enumerate(WIZARD_STEPS, start=1):
        if idx == active_step:
            parts.append(style(f"[ {label} ]", color=PALETTE.accent, bold=True) if color else f"[ {label} ]")
        elif idx < active_step:
            parts.append(style(f"✓ {label}", color=PALETTE.success) if color else f"✓ {label}")
        else:
            parts.append(style(f"  {label}", color=PALETTE.ink_muted) if color else f"  {label}")
    sep = style(" · ", color=PALETTE.border) if color else " · "
    return sep.join(parts)


def render_welcome_screen(*, color: bool = True, compact: bool = False, selected: int = 0) -> str:
    lines: list[str] = [""]
    lines.extend(f"  {row}" for row in render_banner(compact=compact, color=color))
    lines.append("")
    title = "K A N S O   O S"
    subtitle = "Pure geometric Arch & Hyprland desktop — offline Btrfs installer"
    lines.append("  " + (style(title, color=PALETTE.ink_primary, bold=True) if color else title))
    lines.append("  " + (style(subtitle, color=PALETTE.ink_muted) if color else subtitle))
    lines.append("")
    options = (
        ("Install Kanso OS", "Fast offline Btrfs install (Full Disk or Dual-Boot)"),
        ("Try Kanso Live", "Boot full desktop in RAM without touching your drive"),
        ("Drop to Rescue Shell", "Exit installer to root bash shell"),
    )
    for idx, (label, desc) in enumerate(options):
        is_sel = idx == selected
        if is_sel:
            ptr = style("▸", color=PALETTE.accent, bold=True) if color else ">"
            lbl = style(f"{label:<22}", color=PALETTE.accent, bold=True) if color else f"{label:<22}"
            dsc = style(desc, color=PALETTE.ink_primary) if color else desc
        else:
            ptr = " "
            lbl = style(f"{label:<22}", color=PALETTE.ink_primary) if color else f"{label:<22}"
            dsc = style(desc, color=PALETTE.ink_muted) if color else desc
        lines.append(f"  {ptr} {lbl} — {dsc}")
    lines.append("")
    hint = "↑/↓ or j/k to move · Enter to select"
    lines.append("  " + (style(hint, color=PALETTE.ink_muted) if color else hint))
    lines.append("")
    return "\n".join(lines)


def render_security_screen(state: WizardState, *, color: bool = True) -> str:
    cfg = state.config
    status = "ENABLED (LUKS2 Argon2id)" if cfg.luks_enabled else "DISABLED (Standard Btrfs)"
    lines = [
        "",
        "  " + render_step_rail(4, color=color),
        "",
        "  " + (style("Step 4 of 5 — Disk Encryption (Optional LUKS2)", color=PALETTE.ink_primary, bold=True) if color else "Step 4 of 5 — Disk Encryption (Optional LUKS2)"),
        "",
        f"  Current setting: {style(status, color=PALETTE.accent if cfg.luks_enabled else PALETTE.ink_muted, bold=True) if color else status}",
        "",
        "  Full-disk encryption protects your drive with LUKS2 before Kanso OS boots.",
        "  You can enable it now or leave it off for passwordless boot to the login screen.",
        "",
    ]
    if cfg.luks_enabled:
        note = (
            "NOTE: Early-boot LUKS2 passphrase entry runs before Bluetooth initializes. "
            "Use a built-in laptop keyboard, wired USB keyboard, or 2.4GHz USB dongle keyboard."
        )
        lines.append("  " + (style(note, color=PALETTE.warning, bold=True) if color else note))
        lines.append("")
    return "\n".join(lines)


def render_progress_dashboard(
    progress: StepProgress,
    completed: list[str],
    *,
    elapsed_seconds: float = 0.0,
    color: bool = True,
    spinner_frame: str | None = None,
    display_fraction: float | None = None,
) -> str:
    active_glyph = spinner_frame or "▸"
    bar_fraction = progress.fraction if display_fraction is None else display_fraction
    lines = [
        "",
        "  " + render_step_rail(5, color=color),
        "",
        "  " + (style("Installing Kanso OS", color=PALETTE.ink_primary, bold=True) if color else "Installing Kanso OS"),
        "  " + render_progress_bar(bar_fraction, width=56, color=color),
        f"  {style(active_glyph, color=PALETTE.accent, bold=True) if color else active_glyph} "
        f"{style(progress.detail or progress.name, color=PALETTE.ink_muted) if color else (progress.detail or progress.name)}"
        f"  ({elapsed_seconds:.0f}s)",
        "",
    ]
    for idx, stage_name in enumerate(InstallEngine.STAGE_NAMES, start=1):
        if stage_name in completed:
            mark = style("✓", color=PALETTE.success, bold=True) if color else "✓"
            label = style(stage_name, color=PALETTE.ink_primary) if color else stage_name
        elif idx == progress.index:
            mark = style(active_glyph, color=PALETTE.accent, bold=True) if color else ">"
            label = style(stage_name, color=PALETTE.accent, bold=True) if color else stage_name
        else:
            mark = style("·", color=PALETTE.border) if color else "."
            label = style(stage_name, color=PALETTE.ink_muted) if color else stage_name
        lines.append(f"    {mark} {label}")
    lines.append("")
    return "\n".join(lines)


def _read_key() -> str:
    """Read a single keypress in raw terminal mode (arrows, j/k, Enter, Esc, digits)."""
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = os.read(fd, 1)
        if not ch:
            return "enter"
        if ch in (b"\r", b"\n"):
            return "enter"
        if ch == b"\x03":
            raise KeyboardInterrupt
        if ch == b"\x1b":
            # Read escape sequence if present (arrow keys: ESC [ A / ESC [ B).
            import select

            if select.select([fd], [], [], 0.05)[0]:
                seq1 = os.read(fd, 1)
                if seq1 in (b"[", b"O") and select.select([fd], [], [], 0.05)[0]:
                    seq2 = os.read(fd, 1)
                    if seq2 == b"A":
                        return "up"
                    if seq2 == b"B":
                        return "down"
            return "esc"
        decoded = ch.decode("utf-8", errors="ignore")
        if decoded in ("k", "K"):
            return "up"
        if decoded in ("j", "J"):
            return "down"
        return decoded
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


class KansoTUI:
    """Interactive kmscon TUI wizard implementing Welcome + 5-step install flow."""

    def __init__(
        self,
        *,
        state_file: Path,
        dry_run: bool = False,
        disks_provider=discover_disks,
        firmware_provider=detect_firmware,
    ) -> None:
        self.state_file = state_file
        self.state_dir = state_file.parent
        self.dry_run = dry_run
        self.disks_provider = disks_provider
        self.firmware_provider = firmware_provider
        self.state = load_wizard_state(state_file)

    def _ensure_firmware(self) -> str:
        """Detect boot firmware once, before any install plan is presented.

        The detected value is stored in the wizard config (and persisted
        with the next state save) so the disk preview, the engine, and any
        resume after an exit-75 keymap reload all agree on UEFI vs BIOS.
        """
        if self.state.config.firmware in SUPPORTED_FIRMWARES:
            return self.state.config.firmware
        detected = self.firmware_provider()
        if detected in SUPPORTED_FIRMWARES:
            self.state.config.firmware = detected
        return self.state.config.firmware

    def _clear(self) -> None:
        sys.stdout.write(CLEAR_SCREEN)
        sys.stdout.flush()

    def _prompt(self, label: str, default: str = "") -> str:
        suffix = f" [{default}]" if default else ""
        try:
            raw = input(f"  {style(label, color=PALETTE.accent)}{suffix}: ").strip()
        except EOFError:
            return default
        return raw if raw else default

    def _pause(self, prompt: str = "") -> None:
        try:
            input(prompt)
        except EOFError:
            pass

    def _prompt_secret(self, label: str) -> str:
        try:
            return getpass.getpass(f"  {label}: ")
        except EOFError:
            return ""

    def _select_menu(
        self,
        options: list[tuple[str, str]],
        *,
        default_index: int = 0,
        render_header: Callable[[int], str] | None = None,
        allow_back: bool = False,
    ) -> int | None:
        """Interactive menu with ↑/↓, j/k (nvim), Enter, and 1-9 quick-select.

        Returns the selected index, or None if the user pressed Esc/b when allow_back=True.
        Falls back cleanly to numbered input() when stdin is not a TTY.
        """
        idx = max(0, min(len(options) - 1, default_index))
        is_tty = sys.stdin.isatty() and sys.stdout.isatty()

        if not is_tty:
            self._clear()
            if render_header is not None:
                print(render_header(idx))
            for i, (label, desc) in enumerate(options, start=1):
                suffix = f" — {desc}" if desc else ""
                print(f"    {i}) {label}{suffix}")
            raw = self._prompt("Select option", default=str(idx + 1)).lower()
            if allow_back and raw in ("b", "back"):
                return None
            if raw.isdigit():
                chosen = int(raw) - 1
                if 0 <= chosen < len(options):
                    return chosen
            return idx

        sys.stdout.write(HIDE_CURSOR)
        sys.stdout.flush()
        try:
            while True:
                buf: list[str] = []
                if render_header is not None:
                    header_text = render_header(idx)
                    if header_text:
                        buf.append(header_text)
                        if not header_text.endswith("\n"):
                            buf.append("\n")

                if options:
                    for i, (label, desc) in enumerate(options):
                        is_sel = i == idx
                        if is_sel:
                            ptr = style("▸", color=PALETTE.accent, bold=True)
                            lbl = style(label, color=PALETTE.accent, bold=True)
                            dsc = style(f" — {desc}", color=PALETTE.ink_primary) if desc else ""
                        else:
                            ptr = " "
                            lbl = style(label, color=PALETTE.ink_primary)
                            dsc = style(f" — {desc}", color=PALETTE.ink_muted) if desc else ""
                        buf.append(f"  {ptr} {lbl}{dsc}\n")
                    hint = "↑/↓ or j/k to move · Enter to select" + (" · Esc to go back" if allow_back else "")
                    buf.append(f"\n  {style(hint, color=PALETTE.ink_muted)}\n")

                sys.stdout.write(_format_centered_frame("".join(buf)))
                sys.stdout.flush()

                key = _read_key()
                if key == "up":
                    idx = (idx - 1) % max(1, len(options))
                elif key == "down":
                    idx = (idx + 1) % max(1, len(options))
                elif key == "enter":
                    return idx
                elif allow_back and key in ("esc", "b", "B"):
                    return None
                elif key.isdigit() and key != "0":
                    num = int(key) - 1
                    if 0 <= num < len(options):
                        return num
        finally:
            sys.stdout.write(SHOW_CURSOR)
            sys.stdout.flush()

    def run(self) -> int:
        use_alt = sys.stdin.isatty() and sys.stdout.isatty()
        if use_alt:
            sys.stdout.write(ALT_SCREEN_ON)
            sys.stdout.flush()
        try:
            while True:
                if self.state.step == 0:
                    rc = self._screen_welcome()
                    if rc is not None:
                        return rc
                elif self.state.step == 1:
                    rc = self._step_locale()
                    if rc is not None:
                        return rc
                elif self.state.step == 2:
                    self._step_account()
                elif self.state.step == 3:
                    self._step_disk()
                elif self.state.step == 4:
                    self._step_security()
                elif self.state.step == 5:
                    rc = self._step_install()
                    if rc is not None:
                        return rc
        finally:
            if use_alt:
                sys.stdout.write(SHOW_CURSOR + ALT_SCREEN_OFF)
                sys.stdout.flush()

    def _screen_welcome(self) -> int | None:
        idx = 0
        is_tty = sys.stdin.isatty() and sys.stdout.isatty()
        if not is_tty:
            self._clear()
            print(render_welcome_screen(color=True, selected=0))
            choice = self._prompt("Select option (1, 2, or q)", default="1").lower()
            if choice == "2":
                return EXIT_TRY_LIVE
            if choice == "q":
                return EXIT_OK
            self.state.step = 1
            save_wizard_state(self.state, self.state_file)
            return None

        sys.stdout.write(HIDE_CURSOR)
        sys.stdout.flush()
        try:
            while True:
                sys.stdout.write(_format_centered_frame(render_welcome_screen(color=True, selected=idx)))
                sys.stdout.flush()
                key = _read_key()
                if key == "up":
                    idx = (idx - 1) % 3
                elif key == "down":
                    idx = (idx + 1) % 3
                elif key in ("1",):
                    idx = 0
                    break
                elif key in ("2",):
                    idx = 1
                    break
                elif key in ("3", "q", "Q"):
                    idx = 2
                    break
                elif key == "enter":
                    break
        finally:
            sys.stdout.write(SHOW_CURSOR)
            sys.stdout.flush()

        if idx == 0:
            self.state.step = 1
            save_wizard_state(self.state, self.state_file)
            return None
        if idx == 1:
            return EXIT_TRY_LIVE
        return EXIT_OK

    def _step_locale(self) -> int | None:
        reloaded_banner = ""
        if self.state.keymap_reloaded:
            reloaded_banner = (
                "  "
                + style(
                    f"✓ Active keyboard layout reloaded: {self.state.config.keyboard.label}",
                    color=PALETTE.success,
                )
                + "\n"
            )
            self.state.keymap_reloaded = False

        kb_options = [(f"{kb.code:<11}", kb.label) for kb in KEYBOARD_LAYOUTS]
        default_kb_idx = next(
            (i for i, kb in enumerate(KEYBOARD_LAYOUTS) if kb.code == self.state.config.keyboard_code),
            0,
        )

        def _kb_header(_sel: int) -> str:
            return (
                f"\n  {render_step_rail(1)}\n\n"
                f"  {style('Step 1 of 5 — Keyboard Layout', color=PALETTE.ink_primary, bold=True)}\n"
                f"{reloaded_banner}"
                f"  {style('Select your keyboard layout (live reload supported):', color=PALETTE.ink_muted)}\n"
            )

        chosen_kb_idx = self._select_menu(
            kb_options,
            default_index=default_kb_idx,
            render_header=_kb_header,
            allow_back=True,
        )
        if chosen_kb_idx is None:
            self.state.step = 0
            save_wizard_state(self.state, self.state_file)
            return None

        chosen_code = KEYBOARD_LAYOUTS[chosen_kb_idx].code
        if chosen_code != self.state.config.keyboard_code:
            self.state.config.keyboard_code = chosen_code
            self.state.keymap_reloaded = True
            self.state.step = 1
            save_wizard_state(self.state, self.state_file)
            write_keymap_reload_env(self.state.config.keyboard, self.state_dir)
            if sys.stdout.isatty():
                msg = (
                    f"  {render_step_rail(1)}\n\n"
                    f"  {style(f'Applying keyboard layout: {self.state.config.keyboard.label}…', color=PALETTE.accent, bold=True)}\n"
                )
                sys.stdout.write(_format_centered_frame(msg))
                sys.stdout.flush()
                time.sleep(0.15)
            return EXIT_RELOAD_KEYMAP

        # Timezone selection with arrow/jk menu + Custom option.
        tz_list = list(COMMON_TIMEZONES[:12])
        tz_options = [(tz, "") for tz in tz_list] + [("Custom timezone…", "Type any Area/City (e.g. Asia/Tokyo)")]
        default_tz_idx = next((i for i, tz in enumerate(tz_list) if tz == self.state.config.timezone), 0)

        def _tz_header(_sel: int) -> str:
            return (
                f"\n  {render_step_rail(1)}\n\n"
                f"  {style('Step 1 of 5 — Timezone', color=PALETTE.ink_primary, bold=True)}\n"
                f"  {style(f'Keyboard: {self.state.config.keyboard.label}', color=PALETTE.success)}\n"
            )

        chosen_tz_idx = self._select_menu(
            tz_options,
            default_index=default_tz_idx,
            render_header=_tz_header,
            allow_back=True,
        )
        if chosen_tz_idx is None:
            return None

        if chosen_tz_idx == len(tz_list):
            while True:
                self._clear()
                print(f"\n  {render_step_rail(1)}\n")
                print("  " + style("Step 1 of 5 — Custom Timezone", color=PALETTE.ink_primary, bold=True))
                print("  " + style("Use UTC or an Area/City name, for example Asia/Tokyo.", color=PALETTE.ink_muted))
                print("")
                candidate = self._prompt("Timezone (Area/City)", default=self.state.config.timezone)
                if validate_timezone(candidate):
                    self.state.config.timezone = candidate
                    break
                print("\n  " + style(f"Invalid timezone: {candidate!r}. Press Enter to try again.", color=PALETTE.danger))
                self._pause()
        else:
            self.state.config.timezone = tz_list[chosen_tz_idx]

        self.state.step = 2
        save_wizard_state(self.state, self.state_file)
        return None

    def _step_account(self) -> None:
        while True:
            self._clear()
            print("\n  " + render_step_rail(2))
            print("\n  " + style("Step 2 of 5 — User Account & Device Name", color=PALETTE.ink_primary, bold=True))
            print("  " + style("Press Enter on any field to accept the [default] value.", color=PALETTE.ink_muted))
            print("")
            cfg = self.state.config
            cfg.full_name = self._prompt(
                "Display Name (shown on login screen & Settings)",
                default=cfg.full_name or "Kanso User",
            )
            cfg.username = self._prompt(
                "Login Username (lowercase, creates /home/<name>)",
                default=cfg.username or "kanso",
            ).lower()
            cfg.hostname = self._prompt(
                "Device Name / Hostname (e.g. kanso-laptop)",
                default=cfg.hostname or "kanso",
            ).lower()

            pw1 = self._prompt_secret("Password (min 4 chars; spaces/symbols allowed)")
            pw2 = self._prompt_secret("Confirm Password")
            password_errors = validate_password_pair(pw1, pw2, label="Password")
            if password_errors:
                for err in password_errors:
                    print("\n  " + style(f"! {err} Press Enter to try again.", color=PALETTE.danger))
                self._pause()
                continue
            cfg.password = pw1
            account_errors = [
                e
                for e in cfg.validate(require_password=True)
                if any(k in e for k in ("Display name", "Username", "Password", "Hostname"))
            ]
            if account_errors:
                for err in account_errors:
                    print("  " + style(f"! {err}", color=PALETTE.danger))
                self._pause("  Press Enter to retry...")
                continue
            self.state.step = 3
            save_wizard_state(self.state, self.state_file)
            return

    def _step_disk(self) -> None:
        firmware = self._ensure_firmware()
        disks = self.disks_provider()
        boot_media = [d for d in disks if d.is_boot_media]
        disks = [d for d in disks if not d.is_boot_media]
        if not disks:
            self._clear()
            print("\n  " + render_step_rail(3))
            print(
                "\n  "
                + style(
                    "No installable internal drive (at least 21 GiB) was found. "
                    "The live USB boot drive is never offered as a target. "
                    "Connect another drive, then restart the installer to rescan.",
                    color=PALETTE.danger,
                )
            )
            self._pause("\n  Press Enter to go back...")
            self.state.step = 2
            save_wizard_state(self.state, self.state_file)
            return

        while True:
            disk_options: list[tuple[str, str]] = []
            for d in disks:
                oses = f" [Detected: {', '.join(d.detected_oses)}]" if d.detected_oses else ""
                free_note = (
                    f"Free: {format_mib(d.largest_free_region.size_mib)}"
                    if d.largest_free_region
                    else "No unallocated space"
                )
                mounted_note = " · Mounted — unmount before installing" if d.mounted_partitions else ""
                disk_options.append(
                    (
                        f"{d.path:<12} ({d.size_gib:5.1f} GiB)",
                        f"{d.model or 'Disk'}{oses} · {free_note}{mounted_note}",
                    )
                )

            def _disk_header(_sel: int) -> str:
                note = ""
                if boot_media:
                    paths = ", ".join(d.path for d in boot_media)
                    note = f"\n  {style(f'Live boot drive excluded: {paths}', color=PALETTE.warning)}\n"
                return (
                    f"\n  {render_step_rail(3)}\n\n"
                    f"  {style('Step 3 of 5 — Select Target Drive', color=PALETTE.ink_primary, bold=True)}\n{note}"
                )

            disk_idx = self._select_menu(disk_options, default_index=0, render_header=_disk_header, allow_back=True)
            if disk_idx is None:
                self.state.step = 2
                save_wizard_state(self.state, self.state_file)
                return
            disk: DiskInfo = disks[disk_idx]

            mode_options = [
                ("Full Disk (Erase Drive)", f"Clean install using all of {disk.path}"),
                ("Free Space (Dual-Boot)", "Install alongside Windows or existing OS"),
            ]
            default_mode_idx = 1 if (disk.largest_free_region and disk.detected_oses) else 0

            def _mode_header(_sel: int) -> str:
                fw_label = "Legacy BIOS" if firmware == "bios" else "UEFI"
                return (
                    f"\n  {render_step_rail(3)}\n\n"
                    f"  {style('Step 3 of 5 — Install Mode', color=PALETTE.ink_primary, bold=True)}\n"
                    f"  {style(f'Target drive: {disk.path} ({disk.size_gib:.1f} GiB) · Boot firmware: {fw_label}', color=PALETTE.ink_muted)}\n"
                )

            mode_idx = self._select_menu(mode_options, default_index=default_mode_idx, render_header=_mode_header, allow_back=True)
            if mode_idx is None:
                continue
            mode = "free_space" if mode_idx == 1 else "full_disk"

            try:
                plan: PartitionPlan = build_partition_plan(
                    disk,
                    mode=mode,
                    luks_enabled=self.state.config.luks_enabled,
                    firmware=firmware,
                )
            except ValueError as exc:
                self._clear()
                print(f"\n  {render_step_rail(3)}\n")
                print("  " + style(f"! {exc}", color=PALETTE.danger))
                self._pause("\n  Press Enter to choose again...")
                continue

            confirm_options = [
                ("Confirm & Continue", f"Apply {mode} layout to {disk.path}"),
                ("Go Back", "Choose a different drive or install mode"),
            ]

            def _preview_header(_sel: int) -> str:
                return (
                    f"\n  {render_step_rail(3)}\n\n"
                    f"  {style('Step 3 of 5 — Review Partition Layout', color=PALETTE.ink_primary, bold=True)}\n\n"
                    f"{plan.render_preview()}\n"
                )

            confirm_idx = self._select_menu(confirm_options, default_index=0, render_header=_preview_header, allow_back=True)
            if confirm_idx != 0:
                continue

            cfg = self.state.config
            cfg.target_disk = disk.path
            cfg.target_disk_fingerprint = disk_fingerprint(disk)
            cfg.disk_mode = mode
            if mode == "free_space" and disk.largest_free_region is not None:
                cfg.free_space_start_mib = disk.largest_free_region.start_mib
                cfg.free_space_end_mib = disk.largest_free_region.end_mib
                cfg.reuse_esp_path = disk.existing_esp.path if (firmware == "uefi" and disk.existing_esp) else None
            else:
                cfg.free_space_start_mib = None
                cfg.free_space_end_mib = None
                cfg.reuse_esp_path = None
            self.state.confirmed_destructive = True
            self.state.step = 4
            save_wizard_state(self.state, self.state_file)
            return

    def _step_security(self) -> None:
        while True:
            sec_options = [
                ("Standard Btrfs (Recommended for VMs / home PCs)", "Passwordless boot straight to login screen"),
                ("Enable LUKS2 Full-Disk Encryption", "Requires encryption passphrase on every boot"),
            ]
            default_idx = 1 if self.state.config.luks_enabled else 0
            choice = self._select_menu(
                sec_options,
                default_index=default_idx,
                render_header=lambda _sel: render_security_screen(self.state, color=True),
                allow_back=True,
            )
            if choice is None:
                self.state.step = 3
                save_wizard_state(self.state, self.state_file)
                return

            enabled = choice == 1
            self.state.config.luks_enabled = enabled
            if enabled:
                self._clear()
                print(render_security_screen(self.state, color=True))
                p1 = self._prompt_secret("LUKS2 Encryption Passphrase (min 8 chars)")
                p2 = self._prompt_secret("Confirm LUKS2 Passphrase")
                luks_errors = validate_password_pair(
                    p1, p2, min_length=8, label="LUKS2 encryption passphrase"
                )
                if luks_errors:
                    for err in luks_errors:
                        print("\n  " + style(f"! {err}", color=PALETTE.danger))
                    self._pause("  Press Enter to retry...")
                    continue
                self.state.config.luks_passphrase = p1
            else:
                self.state.config.luks_passphrase = ""
            self.state.step = 5
            save_wizard_state(self.state, self.state_file)
            return

    def _step_install(self) -> int | None:
        if not self.state.confirmed_destructive or not self.state.config.target_disk_fingerprint:
            self.state.step = 3
            self.state.confirmed_destructive = False
            save_wizard_state(self.state, self.state_file)
            return None
        disks = self.disks_provider()
        disk = next((d for d in disks if d.path == self.state.config.target_disk), None)
        if disk is None:
            self._clear()
            print("\n  " + render_step_rail(5))
            print(
                "\n  "
                + style(
                    "The target drive selected earlier is no longer available. "
                    "Returning to disk selection so you can choose again.",
                    color=PALETTE.danger,
                )
            )
            self._pause("\n  Press Enter to continue...")
            self.state.step = 3
            save_wizard_state(self.state, self.state_file)
            return None
        try:
            validate_disk_identity(disk, self.state.config.target_disk_fingerprint)
        except ValueError as exc:
            self._clear()
            print("\n  " + render_step_rail(5))
            print("\n  " + style(f"! {exc}", color=PALETTE.danger))
            self._pause("\n  Press Enter to choose a different drive...")
            self.state.step = 3
            self.state.confirmed_destructive = False
            save_wizard_state(self.state, self.state_file)
            return None
        free_region = (
            FreeRegion(self.state.config.free_space_start_mib, self.state.config.free_space_end_mib)
            if self.state.config.disk_mode == "free_space"
            and self.state.config.free_space_start_mib is not None
            and self.state.config.free_space_end_mib is not None
            else None
        )
        firmware = self._ensure_firmware()
        try:
            plan = build_partition_plan(
                disk,
                mode=self.state.config.disk_mode,
                luks_enabled=self.state.config.luks_enabled,
                free_region=free_region,
                reuse_esp_path=self.state.config.reuse_esp_path,
                firmware=firmware,
            )
        except ValueError as exc:
            self._clear()
            print("\n  " + render_step_rail(5))
            print("\n  " + style(f"! {exc}", color=PALETTE.danger))
            self._pause("\n  Press Enter to choose a different drive...")
            self.state.step = 3
            self.state.confirmed_destructive = False
            save_wizard_state(self.state, self.state_file)
            return None

        started = time.monotonic()
        lock = threading.Lock()
        completed: list[str] = []
        stage_started: list[float] = [started]
        last_stage_idx: list[int] = [1]
        max_fraction: list[float] = [0.0]
        latest_progress: list[StepProgress] = [
            StepProgress(1, len(InstallEngine.STAGE_NAMES), InstallEngine.STAGE_NAMES[0], "running", "Preparing installation…")
        ]
        worker_error: list[BaseException] = []
        done_event = threading.Event()

        def on_progress(prog: StepProgress) -> None:
            with lock:
                if prog.index != last_stage_idx[0]:
                    last_stage_idx[0] = prog.index
                    stage_started[0] = time.monotonic()
                if prog.status == "done" and prog.name not in completed:
                    completed.append(prog.name)
                latest_progress[0] = prog

        engine = InstallEngine(
            self.state.config,
            plan,
            dry_run=self.dry_run,
            on_progress=on_progress,
        )

        def _worker() -> None:
            try:
                engine.run()
            except BaseException as exc:  # noqa: BLE001
                worker_error.append(exc)
            finally:
                done_event.set()

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()

        frame_idx = 0
        sys.stdout.write(HIDE_CURSOR)
        sys.stdout.flush()
        try:
            while not done_event.is_set():
                now = time.monotonic()
                with lock:
                    prog_snapshot = latest_progress[0]
                    comp_snapshot = list(completed)
                    st_elapsed = now - stage_started[0]
                frac = smooth_stage_fraction(prog_snapshot.index, prog_snapshot.status, st_elapsed)
                if frac > max_fraction[0]:
                    max_fraction[0] = frac
                spinner = SPINNER_FRAMES[frame_idx % len(SPINNER_FRAMES)]
                frame_idx += 1
                sys.stdout.write(
                    _format_centered_frame(
                        render_progress_dashboard(
                            prog_snapshot,
                            comp_snapshot,
                            elapsed_seconds=now - started,
                            color=True,
                            spinner_frame=spinner,
                            display_fraction=max_fraction[0],
                        )
                    )
                )
                sys.stdout.flush()
                done_event.wait(0.1)

            # Final settled frame after worker finishes.
            with lock:
                prog_snapshot = latest_progress[0]
                comp_snapshot = list(completed)
            final_frac = 1.0 if not worker_error else max_fraction[0]
            sys.stdout.write(
                _format_centered_frame(
                    render_progress_dashboard(
                        prog_snapshot,
                        comp_snapshot,
                        elapsed_seconds=time.monotonic() - started,
                        color=True,
                        spinner_frame="✓" if not worker_error else "!",
                        display_fraction=final_frac,
                    )
                )
            )
            sys.stdout.flush()
        finally:
            sys.stdout.write(SHOW_CURSOR)
            sys.stdout.flush()

        thread.join()
        if worker_error:
            err = worker_error[0]
            log_path = write_install_error_log(err, engine.report.commands, self.state_dir / "install-error.log")
            while True:
                err_lines = [
                    render_progress_dashboard(
                        prog_snapshot,
                        comp_snapshot,
                        elapsed_seconds=time.monotonic() - started,
                        color=True,
                        spinner_frame="!",
                        display_fraction=max_fraction[0],
                    ),
                    "",
                    "  " + render_install_error(err, log_path=log_path),
                ]
                error_options = [
                    ("Back to Disk Selection", "Re-scan drives and choose again"),
                    ("Inspect Error Log", f"Show {log_path} on screen"),
                    ("Drop to Rescue Shell", "Exit to a root shell to investigate"),
                ]

                def _error_header(_sel: int, _lines: list[str] = err_lines) -> str:
                    return "\n".join(_lines) + "\n"

                choice = self._select_menu(error_options, default_index=0, render_header=_error_header)
                if choice == 1:
                    self._clear()
                    try:
                        print(log_path.read_text(encoding="utf-8", errors="ignore"))
                    except OSError:
                        print("  The error log could not be read.")
                    try:
                        input("\n  Press Enter to return...")
                    except EOFError:
                        pass
                    continue
                if choice == 2:
                    return EXIT_OK
                self.state.step = 3
                self.state.confirmed_destructive = False
                save_wizard_state(self.state, self.state_file)
                return None

        if not engine.report.ok:
            self._clear()
            print(engine.report.boot_warning)
            try:
                input("\nPress Enter to open the rescue shell...")
            except EOFError:
                pass
            return EXIT_OK

        post_options = [
            ("Reboot into Kanso OS", "Remove your USB drive when prompted"),
            ("Drop to Rescue Shell", "Stay in the live environment shell"),
        ]
        if self.state.config.post_install_action == "poweroff" and not engine.report.boot_warning:
            return EXIT_POWEROFF

        final_elapsed = time.monotonic() - started

        def _done_header(_sel: int) -> str:
            return (
                render_progress_dashboard(
                    prog_snapshot,
                    comp_snapshot,
                    elapsed_seconds=final_elapsed,
                    color=True,
                    spinner_frame="✓",
                )
                + "\n  "
                + style(engine.report.boot_warning or "✓ Kanso OS is installed and ready.", bold=True)
                + "\n"
            )

        choice = self._select_menu(post_options, default_index=0, render_header=_done_header)
        if choice == 1:
            return EXIT_OK
        reboot_flag = self.state_dir / "reboot-requested"
        reboot_flag.parent.mkdir(parents=True, exist_ok=True)
        reboot_flag.write_text("1\n", encoding="utf-8")
        return EXIT_OK
