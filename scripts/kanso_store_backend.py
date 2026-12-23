#!/usr/bin/env python3
"""Unified 3-lane backend for Kanso Store (org.kanso_os.Store) and the `kanso` CLI.

Lanes:
  1. pacman-curated: Curated official Arch/[kanso] packages via Polkit allowlist
     helper (`kanso_pkg_helper.py`), plus strictly separated opt-in Community AUR.
  2. user-model: Local AI models synced directly with Kanso OS Speech-to-Text
     (`speech_to_text.py`) and Local Voice TTS (`companion_voice.py` /
     `companion_kokoro.py`), plus chunked SHA-256 verified downloads & cancellation.
  3. user-runtime: User-isolated agent CLI harnesses in
     ~/.local/share/kanso/runtimes/ with automatic ~/.agents/skills/ wiring.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from typing import Any, Callable, Sequence
import urllib.error
import urllib.request

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import kanso_paths  # noqa: E402

HELPER_DIR = kanso_paths.libexec_path("kanso_pkg_helper.py").parent
if str(HELPER_DIR) not in sys.path:
    sys.path.insert(0, str(HELPER_DIR))

import kanso_catalog  # noqa: E402
import kanso_pkg_helper  # noqa: E402

COMMUNITY_AUR_HONESTY_BANNER = "Community-maintained PKGBUILDs — review before updating"
DEFAULT_CHUNK_SIZE = 65536
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
UPDATE_LINE_RE = re.compile(r"^(\S+)\s+(\S+)\s+(?:->|→)\s+(\S+)(?:\s+.*)?$")

# Patterns indicating pacman/yay needs an interactive user decision (replacements,
# conflicts, provider selection, or dependency prompts) rather than blind --noconfirm.
INTERACTIVE_DECISION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Package replacement requires confirmation", re.compile(r"\breplace\b.+\bwith\b", re.IGNORECASE)),
    ("Package conflict detected", re.compile(r"are in conflict|unresolvable package conflicts", re.IGNORECASE)),
    ("Provider selection required", re.compile(r"providers available|enter a selection", re.IGNORECASE)),
    ("Dependency conflict requires review", re.compile(r"breaks dependency|could not satisfy dependencies", re.IGNORECASE)),
    ("Interactive confirmation prompt detected", re.compile(r"::\s+.*\[(?:Y/n|y/N)\]", re.IGNORECASE)),
)

# Curated npm packages for user-space Lane-3 agent CLI runtimes (never curl|bash).
HARNESS_CLI_SPECS: dict[str, dict[str, Any]] = {
    "antigravity": {
        "npm_package": "@antigravity/cli",
        "command": "agy",
    },
    "claude": {
        "npm_package": "@anthropic-ai/claude-code",
        "command": "claude",
    },
    "openai": {
        "npm_package": "@openai/codex",
        "command": "codex",
    },
    "opencode": {
        "npm_package": "opencode-ai",
        "command": "opencode",
    },
}

# Whisper file list for Hugging Face faster-whisper CTranslate2 repositories.
WHISPER_DEFAULT_FILES = (
    "config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.txt",
)

# Convenience CLI target aliases resolving to canonical harness slot IDs.
TARGET_ALIASES: dict[str, str] = {
    "agy": "antigravity:cli",
    "antigravity-cli": "antigravity:cli",
    "antigravity-desktop": "antigravity:desktop",
    "claude": "claude:cli",
    "claude-code": "claude:cli",
    "claude-desktop": "claude:desktop",
    "codex": "openai:cli",
    "chatgpt": "openai:desktop",
    "chatgpt-desktop": "openai:desktop",
    "opencode": "opencode:cli",
    "opencode-desktop": "opencode:desktop",
    "openclaw": "openclaw:cli",
    "openclaw-cli": "openclaw:cli",
    "openclaw-desktop": "openclaw:desktop",
}


class StoreError(RuntimeError):
    """Base error for Kanso Store backend operations."""


class AurOptInRequiredError(StoreError):
    """Raised when a Community AUR operation is attempted without explicit opt-in."""


class DownloadCancelledError(StoreError):
    """Raised when a streaming model or runtime download is cancelled by the user."""


class ChecksumMismatchError(StoreError):
    """Raised when a downloaded file fails SHA-256 verification."""

    def __init__(self, filename: str, expected: str, actual: str) -> None:
        self.filename = filename
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"SHA-256 verification failed for {filename}: expected {expected[:16]}..., got {actual[:16]}..."
        )


@dataclass(frozen=True)
class StorePaths:
    home: Path
    repo_root: Path
    catalog_path: Path
    models_dir: Path
    speech_models_dir: Path
    voice_dir: Path
    runtimes_dir: Path
    state_dir: Path
    skills_dir: Path
    bin_dir: Path
    pkg_helper_path: Path
    palette_path: Path

    @classmethod
    def default(cls, home: Path | None = None, repo_root: Path | None = None) -> "StorePaths":
        resolved_home = Path(home) if home is not None else Path.home()
        resolved_repo = Path(repo_root) if repo_root is not None else REPO_ROOT

        catalog_path = resolved_repo / "packages" / "kanso-catalog.json"
        if not catalog_path.is_file():
            system_catalog = Path("/usr/share/kanso/catalog/kanso-catalog.json")
            if system_catalog.is_file():
                catalog_path = system_catalog

        helper_path = resolved_repo / "scripts" / "system" / "kanso_pkg_helper.py"
        if not helper_path.is_file():
            system_helper = Path("/usr/lib/kanso/libexec/kanso_pkg_helper.py")
            if system_helper.is_file():
                helper_path = system_helper

        kanso_share = resolved_home / ".local" / "share" / "kanso"
        return cls(
            home=resolved_home,
            repo_root=resolved_repo,
            catalog_path=catalog_path,
            models_dir=kanso_share / "models",
            speech_models_dir=kanso_share / "speech" / "models",
            voice_dir=kanso_share / "voice",
            runtimes_dir=kanso_share / "runtimes",
            state_dir=resolved_home / ".local" / "state" / "kanso",
            skills_dir=resolved_home / ".agents" / "skills",
            bin_dir=resolved_home / ".local" / "bin",
            pkg_helper_path=helper_path,
            palette_path=resolved_home / ".local" / "state" / "kanso" / "gtk-apps-theme.json",
        )


@dataclass(frozen=True)
class DownloadProgress:
    item_id: str
    filename: str
    downloaded_bytes: int
    total_bytes: int | None
    fraction: float
    phase: str = "downloading"


@dataclass(frozen=True)
class FileDownloadSpec:
    relpath: str
    url: str
    size: int | None = None
    sha256: str | None = None


@dataclass(frozen=True)
class BtrfsSafetyStatus:
    is_btrfs_root: bool
    snapshot_tool: str | None
    ready: bool
    label: str


@dataclass(frozen=True)
class UpdateEntry:
    package: str
    old_version: str
    new_version: str
    channel: str
    is_kanso: bool = False


@dataclass(frozen=True)
class UpstreamUpdateEntry:
    target_id: str
    name: str
    old_version: str
    new_version: str
    download_url: str = ""
    build_version: str = ""
    etag: str = ""
    last_modified: str = ""
    content_length: int | None = None


@dataclass(frozen=True)
class InteractiveUpdateCheck:
    needs_interactive: bool
    channel: str
    reasons: list[str] = field(default_factory=list)
    summary: str = ""


@dataclass(frozen=True)
class OfficialUpdatesSnapshot:
    kanso_updates: list[UpdateEntry] = field(default_factory=list)
    system_updates: list[UpdateEntry] = field(default_factory=list)
    checked_at: str = ""
    btrfs_safety: BtrfsSafetyStatus = field(
        default_factory=lambda: BtrfsSafetyStatus(False, None, False, "Btrfs snapshots unavailable")
    )
    error: str = ""
    interactive_check: InteractiveUpdateCheck | None = None
    retired_defaults: list[dict[str, str]] = field(default_factory=list)
    total_download_bytes: int | None = None

    @property
    def total_count(self) -> int:
        return len(self.kanso_updates) + len(self.system_updates)


@dataclass(frozen=True)
class CommunityAurUpdatesSnapshot:
    aur_updates: list[UpdateEntry] = field(default_factory=list)
    checked_at: str = ""
    aur_helper: str | None = None
    opt_in_enabled: bool = False
    trust_notice: str = COMMUNITY_AUR_HONESTY_BANNER
    error: str = ""
    interactive_check: InteractiveUpdateCheck | None = None
    retired_defaults: list[dict[str, str]] = field(default_factory=list)

    @property
    def total_count(self) -> int:
        return len(self.aur_updates)


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    target_id: str
    action: str
    lane: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


def format_bytes(num_bytes: int | None) -> str:
    """Format a byte count into a concise human-readable disk size."""
    if num_bytes is None or num_bytes < 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(num_bytes)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} B"
            if value >= 100:
                return f"{value:.0f} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{num_bytes} B"


def format_size_progress(downloaded_bytes: int | None, total_bytes: int | None) -> str:
    """Format a compact downloaded/total byte readout (e.g. '62.4 MB / 245 MB')."""
    dl = int(downloaded_bytes) if downloaded_bytes is not None and downloaded_bytes >= 0 else 0
    tot = int(total_bytes) if total_bytes is not None and total_bytes > 0 else 0
    if tot > 0:
        return f"{format_bytes(min(dl, tot))} / {format_bytes(tot)}"
    if dl > 0:
        return format_bytes(dl)
    return ""


_SIZE_UNITS: dict[str, float] = {
    "b": 1.0,
    "kb": 1000.0,
    "mb": 1000.0**2,
    "gb": 1000.0**3,
    "tb": 1000.0**4,
    "kib": 1024.0,
    "mib": 1024.0**2,
    "gib": 1024.0**3,
    "tib": 1024.0**4,
}


def _parse_size_to_bytes(raw: str) -> int | None:
    """Parse a pacman size string like '142.30 MiB' into integer bytes."""
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?i?B)\b", str(raw), re.IGNORECASE)
    if not m:
        return None
    mult = _SIZE_UNITS.get(m.group(2).lower())
    if mult is None:
        return None
    return int(round(float(m.group(1)) * mult))


def directory_size_bytes(path: Path) -> int:
    """Compute exact total size in bytes of regular files inside a directory."""
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    total = 0
    for entry in path.rglob("*"):
        if entry.is_file() and not entry.is_symlink():
            try:
                total += entry.stat().st_size
            except OSError:
                continue
    return total


def atomic_write_json(path: Path, payload: dict[str, Any], mode: int = 0o644) -> None:
    """Atomically write JSON to disk without leaving partial files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_name, path)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def detect_gpu_vendor(sysfs_pci_root: Path = Path("/sys/bus/pci/devices")) -> str:
    """Detect primary GPU vendor from Linux PCI sysfs without spawning external commands."""
    vendors: set[str] = set()
    if sysfs_pci_root.is_dir():
        for dev_dir in sorted(sysfs_pci_root.iterdir()):
            class_file = dev_dir / "class"
            vendor_file = dev_dir / "vendor"
            try:
                pci_class = class_file.read_text(encoding="utf-8").strip().lower()
                pci_vendor = vendor_file.read_text(encoding="utf-8").strip().lower()
            except OSError:
                continue
            if not pci_class.startswith("0x03"):
                continue
            if pci_vendor == "0x10de":
                vendors.add("nvidia")
            elif pci_vendor == "0x1002":
                vendors.add("amd")
            elif pci_vendor == "0x8086":
                vendors.add("intel")
    for preferred in ("nvidia", "amd", "intel"):
        if preferred in vendors:
            return preferred
    return "cpu"


def detect_btrfs_snapshot_support(
    *,
    mounts_path: Path = Path("/proc/mounts"),
    snapper_root_config: Path = Path("/etc/snapper/configs/root"),
    which: Callable[[str], str | None] = shutil.which,
) -> BtrfsSafetyStatus:
    """Check whether root uses Btrfs and a pre-update snapshot tool is ready."""
    is_btrfs_root = False
    try:
        for line in mounts_path.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1] == "/" and parts[2] == "btrfs":
                is_btrfs_root = True
                break
    except OSError:
        is_btrfs_root = False

    if not is_btrfs_root:
        return BtrfsSafetyStatus(
            is_btrfs_root=False,
            snapshot_tool=None,
            ready=False,
            label="Standard filesystem (Btrfs snapshots unavailable)",
        )

    if which("snapper") and snapper_root_config.is_file():
        return BtrfsSafetyStatus(
            is_btrfs_root=True,
            snapshot_tool="snapper",
            ready=True,
            label="Btrfs pre-update snapshot protected (snapper)",
        )
    if which("snapper"):
        return BtrfsSafetyStatus(
            is_btrfs_root=True,
            snapshot_tool="snapper",
            ready=True,
            label="Btrfs root detected (snapper ready)",
        )
    if which("btrfs"):
        return BtrfsSafetyStatus(
            is_btrfs_root=True,
            snapshot_tool="btrfs",
            ready=False,
            label="Btrfs root detected (install snapper for automatic pre-update snapshots)",
        )
    return BtrfsSafetyStatus(
        is_btrfs_root=True,
        snapshot_tool=None,
        ready=False,
        label="Btrfs root detected (snapshot helper unavailable)",
    )


def _expand_user_path(raw: str, home: Path) -> Path:
    if raw.startswith("~/"):
        return home / raw[2:]
    if raw == "~":
        return home
    return Path(raw)


def _ensure_contained_path(path: Path, base_dir: Path, label: str, *, allow_equal: bool = False) -> Path:
    """Ensure target path stays strictly inside base_dir without crossing symlinks."""
    resolved_base = base_dir.resolve()
    cursor = path
    while cursor != base_dir and cursor != cursor.parent:
        if cursor.is_symlink():
            raise StoreError(f"Refusing symlink inside {label}: {cursor}")
        cursor = cursor.parent
    if path.is_symlink():
        raise StoreError(f"Refusing symlink inside {label}: {path}")
    resolved_target = path.resolve()
    if resolved_target == resolved_base:
        if allow_equal:
            return path
        raise StoreError(f"Refusing base directory itself inside {label}: {path}")
    if not resolved_target.is_relative_to(resolved_base):
        raise StoreError(f"Refusing path outside {label}: {path}")
    return path


def download_file_verified(
    url: str,
    dest_path: Path,
    expected_sha256: str | None = None,
    *,
    item_id: str = "",
    filename: str = "",
    total_size_hint: int | None = None,
    base_offset: int = 0,
    overall_total: int | None = None,
    progress_cb: Callable[[DownloadProgress], None] | None = None,
    cancel_event: threading.Event | None = None,
    opener: Callable[[str], Any] | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> tuple[str, int]:
    """Stream a file to a temporary .part file, verify SHA-256, then move atomically."""
    display_name = filename or dest_path.name
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelledError(f"Download cancelled for {display_name}.")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".kanso-dl-", suffix=".part", dir=dest_path.parent)
    tmp_path = Path(tmp_name)
    hasher = hashlib.sha256()
    downloaded = 0

    def _default_urlopen(u: str) -> Any:
        req = urllib.request.Request(
            u,
            headers={
                "User-Agent": "KansoStore/1.0 (Linux; x86_64) curl/8.12",
                "Accept": "*/*",
            },
        )
        return urllib.request.urlopen(req, timeout=30)

    open_fn = opener if opener is not None else _default_urlopen

    try:
        with os.fdopen(fd, "wb") as out_handle:
            with open_fn(url) as response:
                header_len: int | None = None
                headers = getattr(response, "headers", None)
                if headers is not None and hasattr(headers, "get"):
                    raw_len = headers.get("Content-Length")
                    if raw_len and str(raw_len).isdigit():
                        header_len = int(raw_len)
                file_total = header_len if header_len is not None else total_size_hint
                effective_total = overall_total if overall_total is not None else file_total

                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError(f"Download cancelled for {display_name}.")
                    chunk = response.read(chunk_size)
                    if not chunk:
                        break
                    out_handle.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        cumulative = base_offset + downloaded
                        if effective_total and effective_total > 0:
                            fraction = min(1.0, cumulative / effective_total)
                        else:
                            fraction = 0.0
                        progress_cb(
                            DownloadProgress(
                                item_id=item_id,
                                filename=display_name,
                                downloaded_bytes=cumulative,
                                total_bytes=effective_total,
                                fraction=fraction,
                                phase="downloading",
                            )
                        )
            out_handle.flush()

        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Download cancelled for {display_name}.")

        actual_sha256 = hasher.hexdigest()
        if expected_sha256 is not None:
            if progress_cb is not None:
                cumulative = base_offset + downloaded
                progress_cb(
                    DownloadProgress(
                        item_id=item_id,
                        filename=display_name,
                        downloaded_bytes=cumulative,
                        total_bytes=overall_total or downloaded,
                        fraction=1.0 if (overall_total is None or cumulative >= overall_total) else cumulative / overall_total,
                        phase="verifying",
                    )
                )
            if actual_sha256.lower() != expected_sha256.strip().lower():
                raise ChecksumMismatchError(display_name, expected_sha256.strip().lower(), actual_sha256)

        os.replace(tmp_path, dest_path)
        return actual_sha256, downloaded
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def safe_extract_tarball(archive_path: Path, dest_dir: Path) -> None:
    """Safely extract a tarball without allowing path traversal or symlink escapes."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    resolved_dest = dest_dir.resolve()
    with tarfile.open(archive_path, "r:*") as tar:
        members = tar.getmembers()
        for member in members:
            member_path = Path(member.name)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise StoreError(f"Refusing unsafe archive member path: {member.name!r}")
            target = (resolved_dest / member_path).resolve()
            if target != resolved_dest and not target.is_relative_to(resolved_dest):
                raise StoreError(f"Archive member escapes target directory: {member.name!r}")
            if member.issym() or member.islnk():
                link_target = Path(member.linkname)
                if link_target.is_absolute():
                    raise StoreError(f"Refusing absolute archive link: {member.name!r} -> {member.linkname!r}")
                resolved_link = (target.parent / link_target).resolve()
                if resolved_link != resolved_dest and not resolved_link.is_relative_to(resolved_dest):
                    raise StoreError(f"Refusing archive link escaping target directory: {member.name!r}")
        for member in members:
            tar.extract(member, path=resolved_dest)


def _default_runner(argv: Sequence[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
        env={**os.environ, "LC_ALL": "C"},
    )


def _default_launcher(argv: Sequence[str], cwd: Path | None = None) -> None:
    if not argv or any(not isinstance(part, str) or "\0" in part for part in argv):
        raise StoreError("Launch command must be a non-empty list of valid strings.")
    executable = shutil.which(argv[0])
    if not executable:
        raise StoreError(f"{argv[0]} is not installed.")
    work_dir = cwd if cwd is not None and cwd.is_dir() else Path.home()
    if shutil.which("systemd-run"):
        unit = f"app-kanso-{os.urandom(8).hex()}.service"
        cmd = [
            "systemd-run",
            "--user",
            "--quiet",
            "--collect",
            "--no-ask-password",
            f"--unit={unit}",
            "--slice=app.slice",
            "--property=Type=exec",
            "--property=ExitType=cgroup",
            "--expand-environment=no",
            f"--working-directory={work_dir}",
            "--",
            executable,
            *argv[1:],
        ]
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=4, check=False)
        if result.returncode == 0:
            return
    subprocess.Popen(
        [executable, *argv[1:]],
        cwd=str(work_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _scan_interactive_reasons(text: str) -> list[str]:
    reasons: list[str] = []
    for label, pattern in INTERACTIVE_DECISION_PATTERNS:
        if pattern.search(text) and label not in reasons:
            reasons.append(label)
    return reasons


def _parse_version_tuple(raw: str | None) -> tuple[int, ...]:
    """Parse a semantic version like '2.37.0' or '2.37.0-6712985' into a comparable int tuple."""
    if not raw:
        return ()
    core = str(raw).strip().lstrip("v").split("-", 1)[0]
    parts: list[int] = []
    for token in core.split("."):
        m = re.match(r"(\d+)", token)
        if not m:
            break
        parts.append(int(m.group(1)))
    return tuple(parts)


def _read_asar_package_version(asar_path: Path) -> str | None:
    """Read package.json version directly from an Electron app.asar archive without external tools."""
    if not asar_path.is_file():
        return None
    try:
        with asar_path.open("rb") as fh:
            prefix = fh.read(16)
            if len(prefix) < 16:
                return None
            header_pickled_size = struct.unpack("<I", prefix[4:8])[0]
            header_json_len = struct.unpack("<I", prefix[12:16])[0]
            if header_json_len <= 0 or header_json_len > 16 * 1024 * 1024:
                return None
            header = json.loads(fh.read(header_json_len).decode("utf-8"))
            pkg_meta = (header.get("files") or {}).get("package.json")
            if not isinstance(pkg_meta, dict):
                return None
            offset = int(pkg_meta["offset"])
            size = int(pkg_meta["size"])
            if size <= 0 or size > 2 * 1024 * 1024:
                return None
            fh.seek(8 + header_pickled_size + offset)
            pkg = json.loads(fh.read(size).decode("utf-8"))
            ver = pkg.get("version")
            return str(ver).strip() if ver else None
    except (OSError, ValueError, KeyError, struct.error, json.JSONDecodeError):
        return None


def _parse_antigravity_manifest(yaml_text: str) -> tuple[str, str, str]:
    """Parse Google's latest-x64-linux.yml manifest into (version, build_version, tarball_url)."""
    version = ""
    build_version = ""
    ver_match = re.search(r"^\s*version:\s*['\"]?([0-9]+\.[0-9]+\.[0-9]+)['\"]?", yaml_text, re.MULTILINE)
    if ver_match:
        version = ver_match.group(1)
    build_match = re.search(r"([0-9]+\.[0-9]+\.[0-9]+-[0-9]+)", yaml_text)
    if build_match:
        build_version = build_match.group(1)
        if not version:
            version = build_version.split("-", 1)[0]
    if not build_version:
        raise StoreError("Could not parse Antigravity release version from upstream manifest.")
    tarball_url = (
        f"https://storage.googleapis.com/antigravity-public/antigravity-hub/"
        f"{build_version}/linux-x64/Antigravity.tar.gz"
    )
    return version, build_version, tarball_url


class KansoStoreBackend:
    """Unified 3-lane backend powering Kanso Store GUI and `kanso` CLI."""

    def __init__(
        self,
        *,
        paths: StorePaths | None = None,
        runner: Callable[..., subprocess.CompletedProcess[str]] = _default_runner,
        which: Callable[[str], str | None] = shutil.which,
        opener: Callable[[str], Any] | None = None,
        launcher: Callable[[Sequence[str], Path | None], None] = _default_launcher,
        sysfs_pci_root: Path = Path("/sys/bus/pci/devices"),
        mounts_path: Path = Path("/proc/mounts"),
        snapper_root_config: Path = Path("/etc/snapper/configs/root"),
    ) -> None:
        self.paths = paths or StorePaths.default()
        self._runner = runner
        self._which = which
        self._opener = opener
        self._launcher = launcher
        self._sysfs_pci_root = sysfs_pci_root
        self._mounts_path = mounts_path
        self._snapper_root_config = snapper_root_config

        self.catalog = kanso_catalog.load_catalog(self.paths.catalog_path)
        errors = kanso_catalog.validate_catalog(self.catalog, repo_root=self.paths.repo_root)
        if errors:
            raise StoreError("Invalid Kanso Store catalog: " + "; ".join(errors))

        self._official_allowlist = kanso_pkg_helper.load_allowlist(self.paths.catalog_path)

    # ------------------------------------------------------------------
    # Environment detection
    # ------------------------------------------------------------------

    def cleanup_stale_downloads(self, *, max_age_seconds: float = 3600.0) -> int:
        """Sweep orphaned partial download files and staging dirs left after crashes or SIGKILL.

        Only removes entries strictly older than ``max_age_seconds`` (or unlocked OpenClaw
        ``.install-*`` staging dirs when ``install.lock`` is uncontended), never follows
        symlinks, and returns the count of removed items.
        """
        import fcntl

        removed = 0
        cutoff = time.time() - max(0.0, float(max_age_seconds))

        def _is_stale(path: Path) -> bool:
            try:
                return path.stat().st_mtime <= cutoff
            except OSError:
                return False

        # 1. OpenClaw .install-* dirs (only when exclusive lock is uncontended).
        openclaw_root = self.paths.home / ".local" / "share" / "kanso" / "openclaw"
        if openclaw_root.is_dir() and not openclaw_root.is_symlink():
            lock_path = openclaw_root / "install.lock"
            if not lock_path.is_symlink():
                try:
                    with lock_path.open("a") as lock_fh:
                        try:
                            fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            pass
                        else:
                            for entry in openclaw_root.iterdir():
                                if entry.name.startswith(".install-") and not entry.is_symlink() and entry.is_dir():
                                    shutil.rmtree(entry, ignore_errors=True)
                                    removed += 1
                except OSError:
                    pass

        # 2. Stale .kanso-dl-*.part files under ~/.local/share/kanso/.
        kanso_share = self.paths.home / ".local" / "share" / "kanso"
        if kanso_share.is_dir() and not kanso_share.is_symlink():
            for part in kanso_share.rglob(".kanso-dl-*.part"):
                if part.is_symlink() or not part.is_file():
                    continue
                if _is_stale(part):
                    try:
                        part.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        continue

        # 3. Stale Whisper blobs/*.incomplete files.
        if self.paths.speech_models_dir.is_dir() and not self.paths.speech_models_dir.is_symlink():
            for part in self.paths.speech_models_dir.rglob("*.incomplete"):
                if part.is_symlink() or not part.is_file():
                    continue
                if part.parent.name == "blobs" and _is_stale(part):
                    try:
                        part.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        continue

        # 4. Stale atomic-swap staging/backup dirs for direct upstream desktop apps.
        share_root = self.paths.home / ".local" / "share"
        if share_root.is_dir() and not share_root.is_symlink():
            prefixes = (
                ".Antigravity-x64.staging-",
                ".Antigravity-x64.backup-",
                ".chatgpt.staging-",
                ".chatgpt.backup-",
            )
            for entry in share_root.iterdir():
                if not entry.name.startswith(prefixes) or entry.is_symlink() or not entry.is_dir():
                    continue
                if _is_stale(entry):
                    shutil.rmtree(entry, ignore_errors=True)
                    removed += 1

        return removed

    def detected_gpu_vendor(self) -> str:
        return detect_gpu_vendor(self._sysfs_pci_root)

    def btrfs_safety_status(self) -> BtrfsSafetyStatus:
        return detect_btrfs_snapshot_support(
            mounts_path=self._mounts_path,
            snapper_root_config=self._snapper_root_config,
            which=self._which,
        )

    def detect_aur_helper(self) -> str | None:
        for helper in ("yay", "paru"):
            if self._which(helper):
                return helper
        return None

    def detect_terminal(self) -> str:
        for env_key in ("KANSO_TERMINAL", "TERMINAL"):
            candidate = (os.environ.get(env_key) or "").strip()
            if candidate and self._which(candidate):
                return candidate
        for candidate in ("kitty", "foot", "alacritty", "wezterm", "ghostty"):
            if self._which(candidate):
                return candidate
        return (os.environ.get("KANSO_TERMINAL") or os.environ.get("TERMINAL") or "kitty").strip()

    def installed_pacman_packages(self) -> set[str]:
        if not self._which("pacman"):
            return set()
        try:
            proc = self._runner(["pacman", "-Qq"], timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return set()
        if proc.returncode != 0:
            return set()
        return {line.strip() for line in proc.stdout.splitlines() if line.strip()}

    # ------------------------------------------------------------------
    # Catalog views & real shared state inspection
    # ------------------------------------------------------------------

    def _read_receipt(self, directory: Path) -> dict[str, Any] | None:
        receipt_path = directory / "receipt.json"
        if not receipt_path.is_file() or receipt_path.is_symlink():
            return None
        try:
            data = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _is_model_installed(self, item: dict[str, Any], install_dir: Path) -> tuple[bool, bool, int]:
        speech_id = item.get("speech_model_id")
        if speech_id:
            import speech_to_text

            if speech_to_text.is_model_installed(speech_id, home=self.paths.home):
                size_bytes = speech_to_text.installed_size_bytes(speech_id, home=self.paths.home)
                if size_bytes <= 0:
                    size_bytes = directory_size_bytes(speech_to_text.model_cache_dir(speech_id, home=self.paths.home))
                return True, True, size_bytes

        voice_id = item.get("voice_model_id")
        if voice_id:
            import companion_voice

            info = companion_voice.local_status(voice_id, root=self.paths.voice_dir)
            if info.get("installed"):
                model_dir = (self.paths.voice_dir / "kokoro" / "model") if voice_id == "kokoro" else (self.paths.voice_dir / "model")
                return True, True, directory_size_bytes(model_dir)

        # Fallback to direct verified receipt (used by chunked SHA-256 verification tests).
        if not install_dir.is_dir():
            return False, False, 0
        receipt = self._read_receipt(install_dir)
        size_bytes = directory_size_bytes(install_dir)
        if receipt is not None:
            verified = bool(receipt.get("verified"))
            files = receipt.get("files")
            if isinstance(files, dict) and files:
                all_present = all((install_dir / rel).is_file() for rel in files)
                return all_present, (verified and all_present), size_bytes
            return size_bytes > 0, verified, size_bytes
        return False, False, 0

    def _is_runtime_installed(self, install_dir: Path, command: str | None = None) -> tuple[bool, bool, int]:
        size_bytes = directory_size_bytes(install_dir) if install_dir.is_dir() else 0
        receipt = self._read_receipt(install_dir) if install_dir.is_dir() else None
        if receipt is not None:
            return True, bool(receipt.get("verified")), size_bytes
        if command:
            if (self.paths.bin_dir / command).is_file() or self._which(command):
                return True, False, size_bytes
        return False, False, size_bytes

    def _desktop_entry_executable(self, desktop_path: Path) -> str | None:
        """Return the executable path/command from a .desktop file if its target exists."""
        try:
            text = desktop_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return None
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("Exec="):
                continue
            raw_exec = stripped[5:].strip()
            if not raw_exec:
                return None
            try:
                tokens = shlex.split(raw_exec)
            except ValueError:
                tokens = raw_exec.split()
            for token in tokens:
                if token == "env" or ("=" in token and not token.startswith("/")):
                    continue
                candidate = Path(token)
                if candidate.is_absolute():
                    return str(candidate) if candidate.is_file() else None
                found = self._which(token)
                return found if found else None
        return None

    def _find_user_desktop_install(self, entry: dict[str, Any]) -> tuple[str | None, Path | None]:
        """Detect a manually/user-space installed desktop app via detect_paths or user .desktop entries."""
        user_apps_dir = self.paths.home / ".local" / "share" / "applications"
        desktop_candidates: list[str] = []
        for did in entry.get("detect_desktop_ids", ()):
            if did and did not in desktop_candidates:
                desktop_candidates.append(str(did))
        primary_did = entry.get("desktop_id")
        if primary_did and str(primary_did) not in desktop_candidates:
            desktop_candidates.append(str(primary_did))

        found_desktop: str | None = None
        for did in desktop_candidates:
            user_desktop = user_apps_dir / did
            if user_desktop.is_file() and self._desktop_entry_executable(user_desktop):
                found_desktop = did
                break

        found_binary: Path | None = None
        for raw_path in entry.get("detect_paths", ()):
            candidate = _expand_user_path(str(raw_path), self.paths.home)
            if candidate.is_file():
                found_binary = candidate
                break

        return found_desktop, found_binary

    def _is_pacman_entry_installed(self, entry: dict[str, Any], installed_pkgs: set[str]) -> tuple[bool, str]:
        pkg = str(entry.get("package", ""))
        if pkg and pkg in installed_pkgs:
            return True, pkg
        desktop_id, binary_path = self._find_user_desktop_install(entry)
        if desktop_id or binary_path is not None:
            return True, pkg
        return False, pkg

    def _skills_wired_list(self) -> list[str]:
        if not self.paths.skills_dir.is_dir():
            return []
        wired: list[str] = []
        for entry in sorted(self.paths.skills_dir.iterdir()):
            if entry.is_dir() and not entry.is_symlink() and (entry / "SKILL.md").is_file():
                wired.append(entry.name)
        return wired

    def _read_upstream_installed_version(self, slot: dict[str, Any], install_dir: Path | None) -> str:
        installer = slot.get("upstream_installer")
        if install_dir is not None and install_dir.is_dir():
            receipt = self._read_receipt(install_dir)
            if receipt and isinstance(receipt.get("version"), str) and receipt["version"].strip():
                return receipt["version"].strip()
            if installer == "antigravity_desktop":
                asar_ver = _read_asar_package_version(install_dir / "resources" / "app.asar")
                if asar_ver:
                    return asar_ver
            if installer == "chatgpt_desktop":
                ver_file = install_dir / "version"
                if ver_file.is_file():
                    try:
                        val = ver_file.read_text(encoding="utf-8", errors="ignore").strip()
                        if val:
                            return val
                    except OSError:
                        pass
        return ""

    def list_harnesses(self, installed_pkgs: set[str] | None = None) -> list[dict[str, Any]]:
        pkgs = installed_pkgs if installed_pkgs is not None else self.installed_pacman_packages()
        wired_skills = self._skills_wired_list()
        results: list[dict[str, Any]] = []
        for harness in self.catalog.get("agent_harnesses", []):
            pid = harness["id"]
            slots_out: dict[str, dict[str, Any]] = {}
            for slot_key in ("cli", "desktop"):
                slot = harness["slots"][slot_key]
                lane = slot["lane"]
                target_id = f"{pid}:{slot_key}"
                resolved_pkg = slot.get("package", "")
                is_upstream = bool(slot.get("upstream_installer"))
                installed_version = ""
                if lane == "pacman-curated":
                    is_inst, resolved_pkg = self._is_pacman_entry_installed(slot, pkgs)
                    verified = is_inst and slot.get("update_channel") == "official_pacman"
                    size_bytes = 0
                    install_dir = None
                elif is_upstream:
                    install_dir = _expand_user_path(slot["install_path"], self.paths.home)
                    desktop_found, bin_found = self._find_user_desktop_install(slot)
                    receipt = self._read_receipt(install_dir) if install_dir.is_dir() else None
                    is_inst = bool(desktop_found or bin_found is not None or receipt is not None)
                    verified = bool(receipt and receipt.get("verified"))
                    size_bytes = directory_size_bytes(install_dir) if is_inst and install_dir.is_dir() else 0
                    if is_inst:
                        installed_version = self._read_upstream_installed_version(slot, install_dir)
                elif slot.get("managed_runtime") == "openclaw":
                    install_dir = _expand_user_path(slot["install_path"], self.paths.home)
                    is_inst, verified, size_bytes, installed_version = self._openclaw_installed_info(install_dir)
                else:
                    install_dir = _expand_user_path(slot["install_path"], self.paths.home)
                    is_inst, verified, size_bytes = self._is_runtime_installed(
                        install_dir, command=slot.get("command")
                    )
                slots_out[slot_key] = {
                    **slot,
                    "target_id": target_id,
                    "provider_id": pid,
                    "slot_key": slot_key,
                    "installed": is_inst,
                    "installed_version": installed_version,
                    "verified": verified,
                    "resolved_package": resolved_pkg,
                    "disk_bytes": size_bytes,
                    "disk_label": format_bytes(size_bytes) if size_bytes else "",
                    "resolved_install_path": str(install_dir) if install_dir else "",
                    "is_aur": slot.get("update_channel") == "community_aur",
                    "is_upstream": is_upstream,
                }
            any_installed = slots_out["cli"]["installed"] or slots_out["desktop"]["installed"]
            results.append(
                {
                    "id": pid,
                    "provider": harness["provider"],
                    "name": harness["name"],
                    "summary": harness["summary"],
                    "homepage": harness.get("homepage", ""),
                    "skills_wired": bool(wired_skills) and any_installed,
                    "wired_skills": wired_skills,
                    "slots": slots_out,
                }
            )
        return results

    def list_items(
        self,
        lane: str | None = None,
        installed_pkgs: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        pkgs = installed_pkgs if installed_pkgs is not None else self.installed_pacman_packages()
        items = kanso_catalog.list_by_lane(self.catalog, lane) if lane else list(self.catalog.get("items", []))
        out: list[dict[str, Any]] = []
        for item in items:
            item_lane = item["lane"]
            resolved_pkg = item.get("package", "")
            install_dir: Path | None = None
            if item_lane == "pacman-curated":
                installed, resolved_pkg = self._is_pacman_entry_installed(item, pkgs)
                verified = installed and item.get("update_channel") == "official_pacman"
                disk_bytes = 0
            elif item_lane == "user-model":
                install_dir = _expand_user_path(item["install_path"], self.paths.home)
                installed, verified, disk_bytes = self._is_model_installed(item, install_dir)
            else:
                install_dir = _expand_user_path(item["install_path"], self.paths.home)
                installed, verified, disk_bytes = self._is_runtime_installed(install_dir)

            exact_size_label = format_bytes(disk_bytes) if installed and disk_bytes > 0 else item.get("size_label", "")
            out.append(
                {
                    **item,
                    "target_id": item["id"],
                    "installed": installed,
                    "sha256_verified": verified,
                    "resolved_package": resolved_pkg,
                    "disk_bytes": disk_bytes,
                    "disk_label": exact_size_label,
                    "resolved_install_path": str(install_dir) if install_dir else "",
                    "is_aur": item.get("update_channel") == "community_aur",
                }
            )
        return out

    def list_apps(self, installed_pkgs: set[str] | None = None) -> list[dict[str, Any]]:
        return self.list_items(lane="pacman-curated", installed_pkgs=installed_pkgs)

    def list_models(self) -> list[dict[str, Any]]:
        return self.list_items(lane="user-model", installed_pkgs=set())

    def list_runtimes(self) -> list[dict[str, Any]]:
        return self.list_items(lane="user-runtime", installed_pkgs=set())

    def resolve_target(self, target_id: str) -> dict[str, Any]:
        """Resolve an item ID, harness slot ID (<provider>:cli|desktop), or alias."""
        canonical = TARGET_ALIASES.get(target_id.strip().lower(), target_id.strip())
        if ":" in canonical:
            provider_id, slot_key = canonical.split(":", 1)
            if slot_key in ("cli", "desktop"):
                for harness in self.catalog.get("agent_harnesses", []):
                    if harness["id"] == provider_id:
                        slot = dict(harness["slots"][slot_key])
                        slot["id"] = f"{provider_id}:{slot_key}"
                        slot["target_id"] = f"{provider_id}:{slot_key}"
                        slot["provider_id"] = provider_id
                        slot["slot_key"] = slot_key
                        slot["is_harness"] = True
                        return slot
        for item in self.catalog.get("items", []):
            if item["id"] == canonical:
                resolved = dict(item)
                resolved["target_id"] = item["id"]
                resolved["is_harness"] = False
                return resolved
        raise StoreError(f"Unknown Kanso Store item or harness slot: {target_id!r}")

    # ------------------------------------------------------------------
    # Automatic post-install ~/.agents/skills/ wiring
    # ------------------------------------------------------------------

    def wire_agent_skills(self) -> list[str]:
        """Wire Kanso OS portable skills into ~/.agents/skills/ idempotently."""
        agents_root = self.paths.skills_dir.parent
        if agents_root.is_symlink() or self.paths.skills_dir.is_symlink():
            raise StoreError(f"Refusing to wire skills into symlinked directory: {self.paths.skills_dir}")
        self.paths.skills_dir.mkdir(parents=True, exist_ok=True)

        source_candidates = (
            self.paths.repo_root / ".agents/skills",
            Path("/usr/share/kanso/agent-skills"),
        )
        source_root = next((p for p in source_candidates if p.is_dir()), None)
        wired: list[str] = []

        if source_root is not None:
            for skill_dir in sorted(source_root.iterdir()):
                if not skill_dir.is_dir() or skill_dir.is_symlink():
                    continue
                if not (skill_dir / "SKILL.md").is_file():
                    continue
                dest = self.paths.skills_dir / skill_dir.name
                if dest.is_symlink():
                    continue
                if not dest.exists():
                    shutil.copytree(skill_dir, dest)
                wired.append(skill_dir.name)

        atomic_write_json(
            self.paths.state_dir / "wired-skills.json",
            {
                "skills_dir": str(self.paths.skills_dir),
                "skills": wired,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        return wired

    # ------------------------------------------------------------------
    # Lane 1: Curated pacman packages + opt-in Community AUR
    # ------------------------------------------------------------------

    def _resolve_package_name(self, entry: dict[str, Any]) -> str:
        pkg = entry.get("package", "")
        if not isinstance(pkg, str) or not pkg:
            raise StoreError(f"Catalog entry {entry.get('target_id')!r} is missing a package name.")
        return pkg

    def _run_pkg_helper(self, action: str, packages: Sequence[str] = (), *, extra_flags: Sequence[str] = ()) -> dict[str, Any]:
        if action in ("install", "remove"):
            kanso_pkg_helper.validate_packages(packages, self._official_allowlist, action=action)
        argv = [
            "pkexec",
            str(self.paths.pkg_helper_path),
            "--json",
            action,
            *extra_flags,
            *packages,
        ]
        proc = self._runner(argv, timeout=600)
        try:
            payload = json.loads(proc.stdout) if proc.stdout.strip() else {}
        except ValueError:
            payload = {}
        if proc.returncode != 0 or not payload.get("ok", proc.returncode == 0):
            err = payload.get("error") or (proc.stderr or proc.stdout or f"pkexec exited with code {proc.returncode}").strip()
            raise StoreError(err)
        return payload

    def _run_pkg_helper_streaming(
        self,
        action: str,
        packages: Sequence[str] = (),
        *,
        extra_flags: Sequence[str] = (),
        status_cb: Callable[[str, float | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Run kanso_pkg_helper.py in --stream mode, forwarding live progress lines."""
        argv = [
            "pkexec",
            str(self.paths.pkg_helper_path),
            "--stream",
            action,
            *extra_flags,
            *packages,
        ]
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=True,
            env={**os.environ, "LC_ALL": "C"},
        )
        final_payload: dict[str, Any] | None = None
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                if cancel_event is not None and cancel_event.is_set():
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    proc.wait(timeout=3)
                    raise DownloadCancelledError("System update cancelled.")
                line = raw.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("event") == "line" and status_cb is not None:
                    msg, frac = self._parse_pkg_progress_line(str(ev.get("line") or ""))
                    if msg:
                        status_cb(msg, frac)
                elif ev.get("event") == "result" and isinstance(ev.get("payload"), dict):
                    final_payload = ev["payload"]
            rc = proc.wait(timeout=30)
            stderr = proc.stderr.read() if proc.stderr is not None else ""
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        payload = final_payload or {}
        if rc != 0 or not payload.get("ok", rc == 0):
            err = payload.get("error") or (stderr or f"pkexec exited with code {rc}").strip()
            raise StoreError(err)
        return payload

    def _run_aur_helper(self, action: str, package: str, *, allow_aur: bool) -> dict[str, Any]:
        if not allow_aur:
            raise AurOptInRequiredError(
                f"{package!r} is a Community AUR package. {COMMUNITY_AUR_HONESTY_BANNER}. "
                "Enable opt-in Community AUR or pass --aur to proceed."
            )
        if not kanso_pkg_helper.VALID_PKG_RE.fullmatch(package) or package.startswith("-"):
            raise StoreError(f"Invalid AUR package name: {package!r}")
        helper = self.detect_aur_helper()
        if not helper:
            raise StoreError(
                "No Community AUR helper (yay or paru) is installed. Install yay or paru to manage opt-in AUR packages."
            )
        if action == "install":
            argv = [helper, "-S", "--needed", "--", package]
        elif action == "remove":
            argv = [helper, "-Rns", "--", package]
        else:
            raise StoreError(f"Unsupported AUR action: {action!r}")
        proc = self._runner(argv, timeout=600)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"{helper} exited with code {proc.returncode}").strip()
            raise StoreError(err)
        return {"helper": helper, "argv": argv, "package": package, "stdout": proc.stdout}

    # ------------------------------------------------------------------
    # Lane 2: Local AI Models (Real Sync with speech_to_text & companion_voice)
    # ------------------------------------------------------------------

    def _load_manifest_for_entry(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        manifest_rel = entry.get("manifest")
        if not manifest_rel:
            return None
        candidates = (
            self.paths.repo_root / manifest_rel,
            Path("/usr/share/kanso/manifests") / Path(manifest_rel).name,
        )
        for path in candidates:
            if path.is_file():
                return json.loads(path.read_text(encoding="utf-8"))
        raise StoreError(f"Referenced manifest not found: {manifest_rel}")

    def build_model_download_specs(self, entry: dict[str, Any]) -> list[FileDownloadSpec]:
        """Build deterministic download specs for a Lane-2 local AI model."""
        manifest = self._load_manifest_for_entry(entry)
        if manifest is not None and isinstance(manifest.get("files"), dict):
            repo = manifest.get("model") or entry.get("huggingface_repo", "")
            revision = manifest.get("revision") or entry.get("revision") or "main"
            specs: list[FileDownloadSpec] = []
            for relpath, meta in manifest["files"].items():
                if not isinstance(meta, dict):
                    continue
                url = f"https://huggingface.co/{repo}/resolve/{revision}/{relpath}"
                specs.append(
                    FileDownloadSpec(
                        relpath=relpath,
                        url=url,
                        size=meta.get("size"),
                        sha256=meta.get("sha256"),
                    )
                )
            return specs

        repo = entry.get("huggingface_repo", "")
        revision = entry.get("revision") or "main"
        if not repo:
            raise StoreError(f"Model entry {entry['id']!r} has neither manifest nor huggingface_repo.")
        return [
            FileDownloadSpec(
                relpath=fname,
                url=f"https://huggingface.co/{repo}/resolve/{revision}/{fname}",
                size=None,
                sha256=None,
            )
            for fname in WHISPER_DEFAULT_FILES
        ]

    def _install_whisper_model_synced(
        self,
        entry: dict[str, Any],
        *,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ActionResult:
        import speech_to_text

        speech_id = str(entry["speech_model_id"])
        expected_bytes = int(entry.get("size_bytes") or 0) or None

        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

        if progress_cb is not None:
            progress_cb(
                DownloadProgress(
                    item_id=entry["id"],
                    filename=entry["name"],
                    downloaded_bytes=0,
                    total_bytes=expected_bytes,
                    fraction=0.0,
                    phase="preparing",
                )
            )

        python = speech_to_text.ensure_runtime(home=self.paths.home)
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

        target_root = speech_to_text.models_root(home=self.paths.home)
        speech_to_text.private_directory(target_root)
        cache_dir = speech_to_text.model_cache_dir(speech_id, home=self.paths.home)
        blobs_dir = cache_dir / "blobs"

        dl_script = (
            "import sys, faster_whisper\n"
            "faster_whisper.download_model(sys.argv[1], cache_dir=sys.argv[2])\n"
        )
        proc = subprocess.Popen(
            [str(python), "-c", dl_script, speech_id, str(target_root)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )

        def _clean_incomplete() -> None:
            if blobs_dir.is_dir():
                for part in blobs_dir.glob("*.incomplete"):
                    if not part.is_symlink():
                        part.unlink(missing_ok=True)

        last_bytes = -1
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    _clean_incomplete()
                    raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

                current_bytes = directory_size_bytes(blobs_dir) if blobs_dir.is_dir() else 0
                if progress_cb is not None and current_bytes != last_bytes:
                    last_bytes = current_bytes
                    if expected_bytes and expected_bytes > 0:
                        frac = min(0.99, current_bytes / expected_bytes)
                    else:
                        frac = 0.0
                    progress_cb(
                        DownloadProgress(
                            item_id=entry["id"],
                            filename=entry["name"],
                            downloaded_bytes=current_bytes,
                            total_bytes=expected_bytes,
                            fraction=frac,
                            phase="downloading",
                        )
                    )
                time.sleep(0.15)
        finally:
            stdout, stderr = proc.communicate()

        if proc.returncode != 0 or not speech_to_text.is_model_installed(speech_id, home=self.paths.home):
            _clean_incomplete()
            detail = (stderr or stdout or "").strip()[:300]
            raise StoreError(detail or f"Could not download {entry['name']}.")

        speech_to_text.notify_daemon_reload()
        total_bytes = speech_to_text.installed_size_bytes(speech_id, home=self.paths.home) or directory_size_bytes(cache_dir)
        if progress_cb is not None:
            progress_cb(
                DownloadProgress(
                    item_id=entry["id"],
                    filename=entry["name"],
                    downloaded_bytes=total_bytes,
                    total_bytes=total_bytes,
                    fraction=1.0,
                    phase="complete",
                )
            )
        return ActionResult(
            ok=True,
            target_id=entry["id"],
            action="install",
            lane="user-model",
            message=f"Installed {entry['name']} ({format_bytes(total_bytes)}).",
            details={
                "install_path": str(cache_dir),
                "speech_model_id": speech_id,
                "total_bytes": total_bytes,
                "sha256_verified": True,
            },
        )

    def _install_voice_model_synced(
        self,
        entry: dict[str, Any],
        *,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ActionResult:
        import companion_voice

        voice_id = str(entry["voice_model_id"])
        expected_bytes = int(entry.get("size_bytes") or 0) or None

        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

        if progress_cb is not None:
            progress_cb(
                DownloadProgress(
                    item_id=entry["id"],
                    filename=entry["name"],
                    downloaded_bytes=0,
                    total_bytes=expected_bytes,
                    fraction=0.0,
                    phase="preparing",
                )
            )

        def _bridge(stage: str, completed: int | None = None, total: int | None = None) -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")
            if progress_cb is None:
                return
            dl = int(completed or 0)
            tot = int(total) if total and total > 0 else expected_bytes
            frac = min(0.99, dl / tot) if (completed is not None and tot and tot > 0) else 0.0
            progress_cb(
                DownloadProgress(
                    item_id=entry["id"],
                    filename=str(stage),
                    downloaded_bytes=dl,
                    total_bytes=tot,
                    fraction=frac,
                    phase="downloading" if completed is not None else "preparing",
                )
            )

        try:
            companion_voice.install_local(voice_id, root=self.paths.voice_dir, progress=_bridge)
        except DownloadCancelledError:
            raise
        except (ValueError, OSError) as exc:
            raise StoreError(str(exc)) from exc

        model_dir = (self.paths.voice_dir / "kokoro" / "model") if voice_id == "kokoro" else (self.paths.voice_dir / "model")
        total_bytes = directory_size_bytes(model_dir)
        if progress_cb is not None:
            progress_cb(
                DownloadProgress(
                    item_id=entry["id"],
                    filename=entry["name"],
                    downloaded_bytes=total_bytes,
                    total_bytes=total_bytes,
                    fraction=1.0,
                    phase="complete",
                )
            )
        return ActionResult(
            ok=True,
            target_id=entry["id"],
            action="install",
            lane="user-model",
            message=f"Installed {entry['name']} ({format_bytes(total_bytes)}, SHA-256 verified).",
            details={
                "install_path": str(model_dir),
                "voice_model_id": voice_id,
                "total_bytes": total_bytes,
                "sha256_verified": True,
            },
        )

    def install_user_model(
        self,
        entry: dict[str, Any],
        *,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
        file_specs: Sequence[FileDownloadSpec] | None = None,
    ) -> ActionResult:
        # When no custom test file_specs are supplied, sync directly with the real
        # Kanso OS Speech-to-Text and Local Voice managers shared with Settings!
        if file_specs is None:
            if entry.get("speech_model_id"):
                return self._install_whisper_model_synced(
                    entry,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                )
            if entry.get("voice_model_id"):
                return self._install_voice_model_synced(
                    entry,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                )

        install_dir = _expand_user_path(entry["install_path"], self.paths.home)
        kanso_share = self.paths.home / ".local" / "share" / "kanso"
        kanso_share.mkdir(parents=True, exist_ok=True)
        _ensure_contained_path(install_dir, kanso_share, "Kanso user storage")
        install_dir.mkdir(parents=True, exist_ok=True)

        specs = list(file_specs) if file_specs is not None else self.build_model_download_specs(entry)
        known_sizes = [spec.size for spec in specs if isinstance(spec.size, int) and spec.size > 0]
        overall_total = sum(known_sizes) if len(known_sizes) == len(specs) and known_sizes else None

        receipt_files: dict[str, dict[str, Any]] = {}
        cumulative_bytes = 0
        all_checksummed = True

        for spec in specs:
            rel = Path(spec.relpath)
            if rel.is_absolute() or ".." in rel.parts:
                raise StoreError(f"Invalid model relative path: {spec.relpath!r}")
            dest_file = install_dir / rel
            _ensure_contained_path(dest_file, install_dir, f"model directory {entry['id']}")
            if spec.sha256 is None:
                all_checksummed = False
            actual_sha256, nbytes = download_file_verified(
                spec.url,
                dest_file,
                expected_sha256=spec.sha256,
                item_id=entry["id"],
                filename=spec.relpath,
                total_size_hint=spec.size,
                base_offset=cumulative_bytes,
                overall_total=overall_total,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                opener=self._opener,
            )
            cumulative_bytes += nbytes
            receipt_files[spec.relpath] = {"sha256": actual_sha256, "size": nbytes}

        receipt = {
            "schema_version": 1,
            "item_id": entry["id"],
            "lane": "user-model",
            "verified": bool(receipt_files) and all_checksummed,
            "total_bytes": cumulative_bytes,
            "installed_at": datetime.now(timezone.utc).isoformat(),
            "files": receipt_files,
        }
        atomic_write_json(install_dir / "receipt.json", receipt)

        if progress_cb is not None:
            progress_cb(
                DownloadProgress(
                    item_id=entry["id"],
                    filename=entry["name"],
                    downloaded_bytes=cumulative_bytes,
                    total_bytes=cumulative_bytes,
                    fraction=1.0,
                    phase="complete",
                )
            )

        return ActionResult(
            ok=True,
            target_id=entry["id"],
            action="install",
            lane="user-model",
            message=f"Installed {entry['name']} ({format_bytes(cumulative_bytes)}, SHA-256 verified).",
            details={
                "install_path": str(install_dir),
                "total_bytes": cumulative_bytes,
                "sha256_verified": receipt["verified"],
                "files": receipt_files,
            },
        )

    def remove_user_model(self, entry: dict[str, Any]) -> ActionResult:
        speech_id = entry.get("speech_model_id")
        if speech_id:
            import speech_to_text

            cache_dir = speech_to_text.model_cache_dir(speech_id, home=self.paths.home)
            freed = directory_size_bytes(cache_dir)
            speech_to_text.remove_model(speech_id, home=self.paths.home)
            if cache_dir.exists() and not cache_dir.is_symlink():
                _ensure_contained_path(cache_dir, self.paths.speech_models_dir, "speech models directory")
                shutil.rmtree(cache_dir, ignore_errors=True)
            return ActionResult(
                ok=True,
                target_id=entry["id"],
                action="remove",
                lane="user-model",
                message=f"Removed {entry['name']} (freed {format_bytes(freed)}).",
                details={"install_path": str(cache_dir), "freed_bytes": freed},
            )

        voice_id = entry.get("voice_model_id")
        if voice_id == "kokoro":
            kokoro_dir = self.paths.voice_dir / "kokoro"
            self.paths.voice_dir.mkdir(parents=True, exist_ok=True)
            _ensure_contained_path(kokoro_dir, self.paths.voice_dir, "voice directory")
            freed = directory_size_bytes(kokoro_dir)
            if kokoro_dir.exists():
                shutil.rmtree(kokoro_dir)
            return ActionResult(
                ok=True,
                target_id=entry["id"],
                action="remove",
                lane="user-model",
                message=f"Removed {entry['name']} (freed {format_bytes(freed)}).",
                details={"install_path": str(kokoro_dir), "freed_bytes": freed},
            )

        if voice_id == "phonon":
            # Phonon lives directly in ~/.local/share/kanso/voice/{model,venv,installed.json}
            # while Kokoro lives in ~/.local/share/kanso/voice/kokoro — NEVER touch kokoro/!
            voice_dir = self.paths.voice_dir
            if voice_dir.is_symlink():
                raise StoreError(f"Refusing symlink inside voice directory: {voice_dir}")
            freed = 0
            for child_name in ("model", "venv", "installed.json", "install.lock", "receipt.json"):
                target = voice_dir / child_name
                if target.is_symlink():
                    raise StoreError(f"Refusing symlink inside voice directory: {target}")
                if target.is_dir():
                    freed += directory_size_bytes(target)
                    shutil.rmtree(target)
                elif target.is_file():
                    freed += target.stat().st_size
                    target.unlink(missing_ok=True)
            return ActionResult(
                ok=True,
                target_id=entry["id"],
                action="remove",
                lane="user-model",
                message=f"Removed {entry['name']} (freed {format_bytes(freed)}).",
                details={"install_path": str(voice_dir), "freed_bytes": freed},
            )

        install_dir = _expand_user_path(entry["install_path"], self.paths.home)
        self.paths.models_dir.mkdir(parents=True, exist_ok=True)
        _ensure_contained_path(install_dir, self.paths.models_dir, "models directory")
        freed = directory_size_bytes(install_dir)
        if install_dir.exists():
            shutil.rmtree(install_dir)
        return ActionResult(
            ok=True,
            target_id=entry["id"],
            action="remove",
            lane="user-model",
            message=f"Removed {entry['name']} (freed {format_bytes(freed)}).",
            details={"install_path": str(install_dir), "freed_bytes": freed},
        )

    # ------------------------------------------------------------------
    # Lane 3: User-space CLI harnesses
    # ------------------------------------------------------------------

    def _write_bin_wrapper(self, command: str, target_exec: Sequence[str]) -> Path:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", command):
            raise StoreError(f"Invalid CLI wrapper command name: {command!r}")
        self.paths.bin_dir.mkdir(parents=True, exist_ok=True)
        shim = self.paths.bin_dir / command
        quoted = " ".join(f"'{str(arg).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for arg in target_exec)
        script = f"#!/usr/bin/env bash\nset -Eeuo pipefail\nexec {quoted} \"$@\"\n"
        fd, tmp = tempfile.mkstemp(prefix=f".{command}.", dir=self.paths.bin_dir)
        try:
            os.fchmod(fd, 0o755)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(script)
            os.replace(tmp, shim)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return shim

    def install_user_runtime(
        self,
        entry: dict[str, Any],
        *,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ActionResult:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")
        install_dir = _expand_user_path(entry["install_path"], self.paths.home)
        self.paths.runtimes_dir.mkdir(parents=True, exist_ok=True)
        _ensure_contained_path(install_dir, self.paths.runtimes_dir, "runtimes directory")
        had_receipt = (install_dir / "receipt.json").is_file()
        existed_before = install_dir.exists()
        install_dir.mkdir(parents=True, exist_ok=True)

        target_id = entry["target_id"]
        provider_id = entry.get("provider_id", "")
        spec = HARNESS_CLI_SPECS.get(provider_id)
        if not spec:
            if not existed_before and not had_receipt:
                shutil.rmtree(install_dir, ignore_errors=True)
            raise StoreError(f"No user-runtime installer recipe defined for {target_id!r}.")
        if not self._which("npm"):
            if not existed_before and not had_receipt:
                shutil.rmtree(install_dir, ignore_errors=True)
            raise StoreError("Node.js (npm) is required to install user-space CLI runtimes into ~/.local/share/kanso/runtimes/.")

        argv = [
            "npm",
            "install",
            "--no-audit",
            "--no-fund",
            "--prefix",
            str(install_dir),
            spec["npm_package"],
        ]
        try:
            if cancel_event is not None and self._runner is _default_runner:
                proc = self._run_streaming_command(argv, cancel_event=cancel_event, timeout=300)
            else:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")
                proc = self._runner(argv, timeout=300)
            if proc.returncode != 0:
                raise StoreError((proc.stderr or proc.stdout or f"npm install failed ({proc.returncode})").strip())
        except BaseException:
            if not had_receipt and install_dir.is_dir() and not install_dir.is_symlink():
                shutil.rmtree(install_dir, ignore_errors=True)
            raise

        cmd_name = entry.get("command") or spec["command"]
        bin_target = install_dir / "node_modules" / ".bin" / cmd_name
        shim = self._write_bin_wrapper(cmd_name, [str(bin_target)])
        receipt = {
            "schema_version": 1,
            "item_id": target_id,
            "lane": "user-runtime",
            "package": spec["npm_package"],
            "verified": False,
            "shim": str(shim),
            "installed_at": datetime.now(timezone.utc).isoformat(),
        }
        atomic_write_json(install_dir / "receipt.json", receipt)
        wired = self.wire_agent_skills()
        return ActionResult(
            ok=True,
            target_id=target_id,
            action="install",
            lane="user-runtime",
            message=f"Installed {entry['name']} ({cmd_name}) and wired {len(wired)} skills in ~/.agents/skills/.",
            details={
                "install_path": str(install_dir),
                "shim": str(shim),
                "argv": argv,
                "wired_skills": wired,
            },
        )

    def remove_user_runtime(self, entry: dict[str, Any]) -> ActionResult:
        install_dir = _expand_user_path(entry["install_path"], self.paths.home)
        self.paths.runtimes_dir.mkdir(parents=True, exist_ok=True)
        _ensure_contained_path(install_dir, self.paths.runtimes_dir, "runtimes directory")

        receipt = self._read_receipt(install_dir)
        shim_removed = ""
        if receipt and isinstance(receipt.get("shim"), str):
            shim_path = Path(receipt["shim"])
            if shim_path.parent.resolve() == self.paths.bin_dir.resolve() and shim_path.is_file():
                shim_path.unlink(missing_ok=True)
                shim_removed = str(shim_path)
        elif entry.get("command"):
            candidate = self.paths.bin_dir / entry["command"]
            if candidate.is_file() and not candidate.is_symlink():
                candidate.unlink(missing_ok=True)
                shim_removed = str(candidate)

        freed = directory_size_bytes(install_dir)
        if install_dir.exists():
            shutil.rmtree(install_dir)
        return ActionResult(
            ok=True,
            target_id=entry["target_id"],
            action="remove",
            lane="user-runtime",
            message=f"Removed {entry['name']} (freed {format_bytes(freed)}).",
            details={"install_path": str(install_dir), "freed_bytes": freed, "shim_removed": shim_removed},
        )

    # ------------------------------------------------------------------
    # Lane 3c: Kanso-managed OpenClaw runtime (pinned, user-local override)
    # ------------------------------------------------------------------
    # OpenClaw is not a generic npm harness: Companion owns its lifecycle via
    # scripts/openclaw_install.py (SHA-256-pinned tarball + receipt) and
    # scripts/openclaw_runtime.py (gateway service, workspace, exec policy).
    # The Store slots delegate to that installer/remover so Settings, CLI and
    # Store can never diverge into two different installs.
    #
    # Update decoupling: fresh installs use the repo pin in
    # packages/openclaw.json. When the npm registry offers a newer release,
    # install/update downloads that exact tarball, verifies the registry
    # sha512 integrity, records a user-local pin override
    # (~/.local/share/kanso/openclaw/pin.json) and installs with it — so
    # OpenClaw updates do not have to wait for an OS release. Removal deletes
    # the override and falls back to the repo pin.

    OPENCLAW_REGISTRY_LATEST_URL = "https://registry.npmjs.org/openclaw/latest"

    def _openclaw_installed_info(self, install_dir: Path) -> tuple[bool, bool, int, str]:
        receipt = self._read_receipt(install_dir) if install_dir.is_dir() else None
        if not receipt:
            return False, False, 0, ""
        version = str(receipt.get("version") or "").strip()
        entrypoint = install_dir / version / "node_modules/openclaw/openclaw.mjs" if version else None
        installed = bool(version and entrypoint is not None and entrypoint.is_file())
        verified = bool(receipt.get("archive_sha256"))
        size_bytes = directory_size_bytes(install_dir) if installed else 0
        return installed, verified, size_bytes, (version if installed else "")

    def _openclaw_registry_latest(self, timeout: int = 10) -> dict[str, str]:
        payload = json.loads(self._http_fetch_text(self.OPENCLAW_REGISTRY_LATEST_URL, timeout=timeout))
        version = str(payload.get("version") or "").strip()
        dist = payload.get("dist") if isinstance(payload.get("dist"), dict) else {}
        tarball = str(dist.get("tarball") or "").strip()
        integrity = str(dist.get("integrity") or "").strip()
        if (
            not re.fullmatch(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?", version)
            or not tarball.startswith("https://")
            or not integrity.startswith("sha512-")
        ):
            raise StoreError("The npm registry returned an unexpected OpenClaw release record.")
        return {"version": version, "tarball": tarball, "integrity": integrity}

    def _openclaw_download_verified(
        self,
        url: str,
        integrity: str,
        dest: Path,
        *,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
        item_id: str = "openclaw:desktop",
    ) -> tuple[str, int]:
        """Download the OpenClaw tarball, verifying the registry sha512 integrity.

        Returns ``(sha256_hex, size_bytes)`` computed while streaming.
        """
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("Download cancelled for OpenClaw.")
        expected_b64 = integrity.split("-", 1)[1] if "-" in integrity else ""
        digest512 = hashlib.sha512()
        digest256 = hashlib.sha256()
        downloaded = 0
        req = urllib.request.Request(url, headers={"User-Agent": "KansoStore/1.0"})
        try:
            if self._opener is not None:
                resp_ctx = self._opener(url)
            else:
                resp_ctx = urllib.request.urlopen(req, timeout=180)
            with resp_ctx as resp, dest.open("wb") as out:
                total_len: int | None = None
                headers = getattr(resp, "headers", None)
                if headers is not None and hasattr(headers, "get"):
                    raw_len = headers.get("Content-Length")
                    if raw_len and str(raw_len).isdigit():
                        total_len = int(raw_len)
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled for OpenClaw.")
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    digest512.update(chunk)
                    digest256.update(chunk)
                    out.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        frac = min(1.0, downloaded / total_len) if (total_len and total_len > 0) else 0.0
                        progress_cb(
                            DownloadProgress(
                                item_id=item_id,
                                filename=dest.name,
                                downloaded_bytes=downloaded,
                                total_bytes=total_len,
                                fraction=frac,
                                phase="downloading",
                            )
                        )
        except DownloadCancelledError:
            dest.unlink(missing_ok=True)
            raise
        except (OSError, urllib.error.URLError) as error:
            dest.unlink(missing_ok=True)
            raise StoreError(f"Could not download OpenClaw from {url}: {error}") from error
        if cancel_event is not None and cancel_event.is_set():
            dest.unlink(missing_ok=True)
            raise DownloadCancelledError("Download cancelled for OpenClaw.")
        import base64

        actual_b64 = base64.b64encode(digest512.digest()).decode("ascii")
        if actual_b64 != expected_b64:
            dest.unlink(missing_ok=True)
            raise StoreError(
                "The OpenClaw download failed its registry integrity check (sha512). "
                "Nothing was installed. Retry; do not bypass verification."
            )
        return digest256.hexdigest(), dest.stat().st_size

    def _openclaw_dynamic_pin(
        self,
        latest: dict[str, str],
        *,
        archive_dest: Path | None = None,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
        item_id: str = "openclaw:desktop",
    ) -> dict[str, Any]:
        """Build a verified pin for a registry release (see class notes above)."""
        import openclaw_install

        base_pin = openclaw_install.manifest()
        if archive_dest is not None:
            sha256, size = self._openclaw_download_verified(
                latest["tarball"],
                latest["integrity"],
                archive_dest,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                item_id=item_id,
            )
        else:
            with tempfile.TemporaryDirectory(prefix="openclaw-update-") as temporary:
                archive_path = Path(temporary) / f"openclaw-{latest['version']}.tgz"
                sha256, size = self._openclaw_download_verified(
                    latest["tarball"],
                    latest["integrity"],
                    archive_path,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                    item_id=item_id,
                )
        return {
            "version": latest["version"],
            "tag": f"v{latest['version']}",
            "source": base_pin.get("source", "https://github.com/openclaw/openclaw"),
            "revision": "",
            "license": base_pin.get("license", "MIT"),
            "node_min_major": base_pin.get("node_min_major", 24),
            "archive": {"url": latest["tarball"], "sha256": sha256, "size": size},
            "notice": base_pin.get("notice"),
            "dependencies": list(base_pin.get("dependencies") or ["nodejs", "npm"]),
        }

    def _install_managed_openclaw(
        self,
        entry: dict[str, Any],
        *,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ActionResult:
        import openclaw_install
        import openclaw_runtime

        target_id = entry["target_id"]
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

        if progress_cb is not None:
            progress_cb(
                DownloadProgress(
                    item_id=target_id,
                    filename=entry["name"],
                    downloaded_bytes=0,
                    total_bytes=None,
                    fraction=0.0,
                    phase="preparing",
                )
            )

        install_dir = _expand_user_path(entry["install_path"], self.paths.home)
        installed, _verified, _size, installed_version = self._openclaw_installed_info(install_dir)

        pin: dict[str, Any] | None = None
        latest_version = ""
        try:
            latest = self._openclaw_registry_latest()
        except (StoreError, OSError, urllib.error.URLError, ValueError):
            latest = None

        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

        def _progress(message: str) -> None:
            if progress_cb is not None:
                progress_cb(
                    DownloadProgress(
                        item_id=target_id,
                        filename=message,
                        downloaded_bytes=0,
                        total_bytes=None,
                        fraction=0.0,
                        phase="preparing",
                    )
                )

        def _dl_progress(downloaded: int, total: int | None) -> None:
            if progress_cb is not None:
                frac = min(1.0, downloaded / total) if (total and total > 0) else 0.0
                progress_cb(
                    DownloadProgress(
                        item_id=target_id,
                        filename=entry["name"],
                        downloaded_bytes=downloaded,
                        total_bytes=total,
                        fraction=frac,
                        phase="downloading",
                    )
                )

        try:
            with tempfile.TemporaryDirectory(prefix="openclaw-dl-") as tmp_dir:
                archive_path: Path | None = None
                if latest is not None:
                    latest_version = latest["version"]
                    newer = installed and _parse_version_tuple(latest_version) > _parse_version_tuple(installed_version)
                    if not installed or newer:
                        candidate = Path(tmp_dir) / f"openclaw-{latest['version']}.tgz"
                        pin = self._openclaw_dynamic_pin(
                            latest,
                            archive_dest=candidate,
                            progress_cb=progress_cb,
                            cancel_event=cancel_event,
                            item_id=target_id,
                        )
                        archive_path = candidate

                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

                install_kwargs: dict[str, Any] = {
                    "root": install_dir,
                    "progress": _progress,
                    "pin": pin,
                    "cancel_event": cancel_event,
                    "progress_cb": _dl_progress,
                }
                if archive_path is not None:
                    install_kwargs["archive_path"] = archive_path
                result = openclaw_install.install(**install_kwargs)
        except openclaw_install.OpenClawCancelledError as exc:
            raise DownloadCancelledError(str(exc)) from exc

        if pin is not None:
            openclaw_install.write_user_pin(pin, root=install_dir)
        openclaw_runtime.ensure_user_service(home=self.paths.home)
        openclaw_runtime.sync_config()
        try:
            openclaw_runtime.ensure_cautious_exec_policy(home=self.paths.home)
        except Exception:
            pass
        version = str(result.get("version") or latest_version or installed_version)
        message = f"Installed {entry['name']} ({version})."
        if result.get("result") == "already-installed":
            message = f"{entry['name']} {version} is already installed."
        return ActionResult(
            ok=True,
            target_id=target_id,
            action="install",
            lane="user-runtime",
            message=message,
            details={
                "install_path": str(install_dir),
                "version": version,
                "result": str(result.get("result") or ""),
                "user_managed_pin": pin is not None,
            },
        )

    def _remove_managed_openclaw(self, entry: dict[str, Any]) -> ActionResult:
        import openclaw_install
        import openclaw_runtime

        install_dir = _expand_user_path(entry["install_path"], self.paths.home)
        _installed, _verified, freed, version = self._openclaw_installed_info(install_dir)
        openclaw_runtime.stop_gateway(ignore_missing=True)
        openclaw_runtime.remove_user_desktop_entry(home=self.paths.home)
        result = openclaw_install.remove(root=install_dir)
        return ActionResult(
            ok=True,
            target_id=entry["target_id"],
            action="remove",
            lane="user-runtime",
            message=(
                f"Removed {entry['name']} ({version}, freed {format_bytes(freed)}). "
                "Your companion workspace files were preserved."
                if version
                else f"Removed {entry['name']}."
            ),
            details={
                "install_path": str(install_dir),
                "freed_bytes": freed,
                "version": version,
                "result": str(result.get("result") or ""),
                "legacy_removed": result.get("legacy_removed") or [],
            },
        )

    # ------------------------------------------------------------------
    # Lane 3b: Direct Upstream User-Space Desktop Apps (Antigravity, ChatGPT)
    # ------------------------------------------------------------------

    def _http_fetch_text(self, url: str, timeout: int = 12) -> str:
        if self._opener is not None:
            with self._opener(url) as resp:
                return resp.read().decode("utf-8", errors="replace")
        req = urllib.request.Request(url, headers={"User-Agent": "KansoStore/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")

    def _http_head_metadata(self, url: str, timeout: int = 12) -> dict[str, str]:
        if self._opener is not None:
            with self._opener(url) as resp:
                hdrs = getattr(resp, "headers", {}) or {}
                return {str(k).lower(): str(v).strip() for k, v in dict(hdrs).items()}
        req = urllib.request.Request(
            url,
            method="HEAD",
            headers={
                "User-Agent": "KansoStore/1.0 (Linux; x86_64) curl/8.12",
                "Accept": "*/*",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {str(k).lower(): str(v).strip() for k, v in resp.headers.items()}

    def _replace_dir_contents_atomic(self, src_dir: Path, dest_dir: Path) -> None:
        """Swap extracted app tree into dest_dir atomically (safe rollback on error)."""
        dest_dir.parent.mkdir(parents=True, exist_ok=True)
        staging = dest_dir.parent / f".{dest_dir.name}.staging-{os.urandom(4).hex()}"
        backup = dest_dir.parent / f".{dest_dir.name}.backup-{os.urandom(4).hex()}"
        shutil.copytree(src_dir, staging, symlinks=True)
        try:
            if dest_dir.exists():
                dest_dir.rename(backup)
            staging.rename(dest_dir)
        except Exception:
            if not dest_dir.exists() and backup.exists():
                backup.rename(dest_dir)
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            raise
        else:
            if backup.exists():
                shutil.rmtree(backup, ignore_errors=True)

    def _install_antigravity_desktop(
        self,
        entry: dict[str, Any],
        *,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ActionResult:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")
        manifest_url = str(entry.get("manifest_url") or "")
        if not manifest_url:
            raise StoreError("Antigravity upstream manifest URL is missing from catalog.")
        try:
            yaml_text = self._http_fetch_text(manifest_url, timeout=15)
        except (OSError, urllib.error.URLError) as exc:
            raise StoreError(f"Could not reach Antigravity release manifest: {exc}") from exc
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

        version, build_version, tarball_url = _parse_antigravity_manifest(yaml_text)
        install_dir = _expand_user_path(entry["install_path"], self.paths.home)
        share_root = self.paths.home / ".local" / "share"
        share_root.mkdir(parents=True, exist_ok=True)
        _ensure_contained_path(install_dir, share_root, "user share directory")

        with tempfile.TemporaryDirectory(prefix="kanso-antigravity-") as tmp_str:
            tmp_dir = Path(tmp_str)
            archive_path = tmp_dir / "Antigravity.tar.gz"
            sha256, dl_bytes = download_file_verified(
                tarball_url,
                archive_path,
                None,
                item_id=entry["target_id"],
                filename="Antigravity.tar.gz",
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                opener=self._opener,
            )
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")
            extract_root = tmp_dir / "extracted"
            extract_root.mkdir(parents=True, exist_ok=True)
            safe_extract_tarball(archive_path, extract_root)
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

            # Locate extracted app root (Antigravity-x64/ or single top-level directory).
            # Google renamed the executable from 'antigravity' to 'antigravity-app' in 2.43+.
            app_src = extract_root / "Antigravity-x64"
            if not app_src.is_dir():
                subdirs = [p for p in extract_root.iterdir() if p.is_dir()]
                app_src = subdirs[0] if len(subdirs) == 1 else extract_root
            exe_name = next(
                (name for name in ("antigravity", "antigravity-app") if (app_src / name).is_file()),
                None,
            )
            if exe_name is None:
                raise StoreError(
                    "Downloaded Antigravity archive is missing the 'antigravity' / 'antigravity-app' executable."
                )
            os.chmod(app_src / exe_name, 0o755)
            self._replace_dir_contents_atomic(app_src, install_dir)

        apps_dir = self.paths.home / ".local" / "share" / "applications"
        apps_dir.mkdir(parents=True, exist_ok=True)
        desktop_file = apps_dir / "antigravity.desktop"
        desktop_file.write_text(
            "[Desktop Entry]\n"
            "Name=Antigravity 2.0\n"
            "Comment=Google Antigravity Launcher & Agent Manager\n"
            "GenericName=AI Agent Manager\n"
            f'Exec="{install_dir / exe_name}" %F\n'
            "Icon=antigravity\n"
            "Type=Application\n"
            "Terminal=false\n"
            "Categories=Development;IDE;\n"
            "StartupWMClass=antigravity\n",
            encoding="utf-8",
        )
        if self._which("update-desktop-database"):
            self._runner(["update-desktop-database", str(apps_dir)], timeout=15)

        receipt = {
            "schema_version": 1,
            "item_id": entry["target_id"],
            "lane": "user-runtime",
            "upstream_installer": "antigravity_desktop",
            "version": version,
            "build_version": build_version,
            "executable": exe_name,
            "url": tarball_url,
            "sha256": sha256,
            "verified": True,
            "size_bytes": dl_bytes,
            "installed_at": datetime.now(timezone.utc).isoformat(),
        }
        atomic_write_json(install_dir / "receipt.json", receipt)
        wired = self.wire_agent_skills()
        return ActionResult(
            ok=True,
            target_id=entry["target_id"],
            action="install",
            lane="user-runtime",
            message=f"Installed Antigravity 2.0 Desktop ({version}).",
            details={
                "install_path": str(install_dir),
                "version": version,
                "build_version": build_version,
                "sha256": sha256,
                "desktop_file": str(desktop_file),
                "wired_skills": wired,
            },
        )

    def _install_chatgpt_desktop(
        self,
        entry: dict[str, Any],
        *,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ActionResult:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")
        download_url = str(entry.get("download_url") or "")
        if not download_url:
            raise StoreError("ChatGPT upstream download URL is missing from catalog.")
        head_meta: dict[str, str] = {}
        try:
            head_meta = self._http_head_metadata(download_url, timeout=12)
        except (OSError, urllib.error.URLError):
            head_meta = {}
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

        install_dir = _expand_user_path(entry["install_path"], self.paths.home)
        share_root = self.paths.home / ".local" / "share"
        share_root.mkdir(parents=True, exist_ok=True)
        _ensure_contained_path(install_dir, share_root, "user share directory")

        with tempfile.TemporaryDirectory(prefix="kanso-chatgpt-") as tmp_str:
            tmp_dir = Path(tmp_str)
            deb_path = tmp_dir / "chatgpt_amd64.deb"
            hint = int(head_meta["content-length"]) if head_meta.get("content-length", "").isdigit() else None
            sha256, dl_bytes = download_file_verified(
                download_url,
                deb_path,
                None,
                item_id=entry["target_id"],
                filename="chatgpt_amd64.deb",
                total_size_hint=hint,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                opener=self._opener,
            )
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

            unpack_dir = tmp_dir / "deb"
            unpack_dir.mkdir(parents=True, exist_ok=True)
            if self._which("bsdtar"):
                proc = self._runner(["bsdtar", "-xf", str(deb_path), "-C", str(unpack_dir)], timeout=180)
            elif self._which("ar"):
                proc = self._runner(["ar", "x", "--output", str(unpack_dir), str(deb_path)], timeout=180)
            else:
                raise StoreError("Neither bsdtar nor ar is available to extract ChatGPT .deb package.")
            if proc.returncode != 0:
                raise StoreError(f"Failed to unpack ChatGPT .deb: {(proc.stderr or proc.stdout).strip()}")
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError(f"Download cancelled for {entry['name']}.")

            data_archives = sorted(unpack_dir.glob("data.tar.*"))
            if not data_archives:
                raise StoreError("ChatGPT .deb package did not contain a data.tar archive.")
            extract_root = tmp_dir / "extracted"
            extract_root.mkdir(parents=True, exist_ok=True)
            if self._which("bsdtar"):
                proc2 = self._runner(["bsdtar", "-xf", str(data_archives[0]), "-C", str(extract_root)], timeout=180)
                if proc2.returncode != 0:
                    raise StoreError(f"Failed to extract ChatGPT payload: {(proc2.stderr or proc2.stdout).strip()}")
            else:
                safe_extract_tarball(data_archives[0], extract_root)

            app_src: Path | None = None
            if (extract_root / "usr" / "lib" / "chatgpt").is_dir():
                app_src = extract_root / "usr" / "lib" / "chatgpt"
            elif (extract_root / "opt").is_dir():
                opt_dirs = [p for p in (extract_root / "opt").iterdir() if p.is_dir()]
                if opt_dirs:
                    app_src = opt_dirs[0]
            if app_src is None:
                raise StoreError("Could not locate ChatGPT application directory inside .deb package.")

            self._replace_dir_contents_atomic(app_src, install_dir)

            # Link binary into ~/.local/bin/chatgpt
            self.paths.bin_dir.mkdir(parents=True, exist_ok=True)
            bin_link = self.paths.bin_dir / "chatgpt"
            exe_path = install_dir / "ChatGPT" if (install_dir / "ChatGPT").is_file() else install_dir / "chatgpt"
            if exe_path.is_file():
                os.chmod(exe_path, 0o755)
                if bin_link.exists() or bin_link.is_symlink():
                    bin_link.unlink()
                bin_link.symlink_to(exe_path)

            # Copy icon if shipped in package
            for icon_candidate in extract_root.rglob("chatgpt.png"):
                if icon_candidate.is_file():
                    pix_dir = self.paths.home / ".local" / "share" / "pixmaps"
                    pix_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(icon_candidate, pix_dir / "chatgpt.png")
                    hicolor_dir = self.paths.home / ".local" / "share" / "icons" / "hicolor" / "256x256" / "apps"
                    hicolor_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(icon_candidate, hicolor_dir / "chatgpt.png")
                    break

            apps_dir = self.paths.home / ".local" / "share" / "applications"
            apps_dir.mkdir(parents=True, exist_ok=True)
            desktop_file = apps_dir / "chatgpt.desktop"
            src_desktop = extract_root / "usr" / "share" / "applications" / "chatgpt.desktop"
            if src_desktop.is_file():
                text = src_desktop.read_text(encoding="utf-8", errors="ignore")
                text = re.sub(r"^Exec=.*$", f"Exec={bin_link} %U", text, flags=re.MULTILINE)
                text = re.sub(r"^Icon=.*$", "Icon=chatgpt", text, flags=re.MULTILINE)
                desktop_file.write_text(text, encoding="utf-8")
            else:
                desktop_file.write_text(
                    "[Desktop Entry]\n"
                    "Name=ChatGPT\n"
                    f"Exec={bin_link} %U\n"
                    "Icon=chatgpt\n"
                    "Type=Application\n"
                    "Terminal=false\n"
                    "Categories=Utility;Network;\n",
                    encoding="utf-8",
                )
            if self._which("update-desktop-database"):
                self._runner(["update-desktop-database", str(apps_dir)], timeout=15)

        installed_ver = self._read_upstream_installed_version(entry, install_dir) or "latest"
        receipt = {
            "schema_version": 1,
            "item_id": entry["target_id"],
            "lane": "user-runtime",
            "upstream_installer": "chatgpt_desktop",
            "version": installed_ver,
            "etag": head_meta.get("etag", ""),
            "last_modified": head_meta.get("last-modified", ""),
            "content_length": dl_bytes,
            "url": download_url,
            "sha256": sha256,
            "verified": True,
            "installed_at": datetime.now(timezone.utc).isoformat(),
        }
        atomic_write_json(install_dir / "receipt.json", receipt)
        wired = self.wire_agent_skills()
        return ActionResult(
            ok=True,
            target_id=entry["target_id"],
            action="install",
            lane="user-runtime",
            message="Installed ChatGPT Desktop from official OpenAI release.",
            details={
                "install_path": str(install_dir),
                "version": installed_ver,
                "etag": head_meta.get("etag", ""),
                "sha256": sha256,
                "desktop_file": str(desktop_file),
                "wired_skills": wired,
            },
        )

    def install_upstream_desktop(
        self,
        entry: dict[str, Any],
        *,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ActionResult:
        kind = entry.get("upstream_installer")
        if kind == "antigravity_desktop":
            return self._install_antigravity_desktop(entry, progress_cb=progress_cb, cancel_event=cancel_event)
        if kind == "chatgpt_desktop":
            return self._install_chatgpt_desktop(entry, progress_cb=progress_cb, cancel_event=cancel_event)
        raise StoreError(f"Unsupported upstream desktop installer: {kind!r}")

    def remove_upstream_desktop(self, entry: dict[str, Any]) -> ActionResult:
        install_dir = _expand_user_path(entry["install_path"], self.paths.home)
        share_root = self.paths.home / ".local" / "share"
        share_root.mkdir(parents=True, exist_ok=True)
        _ensure_contained_path(install_dir, share_root, "user share directory")
        freed = directory_size_bytes(install_dir)
        if install_dir.exists():
            shutil.rmtree(install_dir)
        apps_dir = self.paths.home / ".local" / "share" / "applications"
        for did in entry.get("detect_desktop_ids", ()):
            p = apps_dir / str(did)
            if p.is_file() or p.is_symlink():
                p.unlink(missing_ok=True)
        if entry.get("upstream_installer") == "chatgpt_desktop":
            bin_link = self.paths.bin_dir / "chatgpt"
            if bin_link.is_symlink() or bin_link.is_file():
                bin_link.unlink(missing_ok=True)
        return ActionResult(
            ok=True,
            target_id=entry["target_id"],
            action="remove",
            lane="user-runtime",
            message=f"Removed {entry['name']} (freed {format_bytes(freed)}).",
            details={"install_path": str(install_dir), "freed_bytes": freed},
        )

    def check_upstream_updates(self) -> list[UpstreamUpdateEntry]:
        """Check official vendor releases for installed upstream desktop apps.

        Returns an entry ONLY when a genuinely newer version is available.
        Up-to-date apps and unreachable endpoints return no entry (never falsely showing Update).
        """
        updates: list[UpstreamUpdateEntry] = []
        for harness in self.list_harnesses(installed_pkgs=set()):
            slot = harness["slots"]["desktop"]
            if not slot.get("installed"):
                continue
            if slot.get("managed_runtime") == "openclaw":
                # User-local pin override: newer npm releases are offered
                # between OS releases (integrity-verified at install time).
                try:
                    latest = self._openclaw_registry_latest()
                except (StoreError, OSError, urllib.error.URLError, ValueError):
                    continue
                local_ver = slot.get("installed_version") or ""
                if _parse_version_tuple(latest["version"]) > _parse_version_tuple(local_ver):
                    updates.append(
                        UpstreamUpdateEntry(
                            target_id=slot["target_id"],
                            name=slot["name"],
                            old_version=local_ver,
                            new_version=latest["version"],
                            download_url=latest["tarball"],
                        )
                    )
                continue
            if not slot.get("is_upstream"):
                continue
            kind = slot.get("upstream_installer")
            install_dir = _expand_user_path(slot["install_path"], self.paths.home)
            receipt = self._read_receipt(install_dir) if install_dir.is_dir() else None

            if kind == "antigravity_desktop":
                manifest_url = str(slot.get("manifest_url") or "")
                if not manifest_url:
                    continue
                try:
                    yaml_text = self._http_fetch_text(manifest_url, timeout=10)
                    latest_ver, build_ver, tarball_url = _parse_antigravity_manifest(yaml_text)
                except (StoreError, OSError, urllib.error.URLError):
                    continue
                local_ver = slot.get("installed_version") or ""
                local_tuple = _parse_version_tuple(local_ver)
                latest_tuple = _parse_version_tuple(latest_ver)
                if local_tuple and latest_tuple and latest_tuple > local_tuple:
                    updates.append(
                        UpstreamUpdateEntry(
                            target_id=slot["target_id"],
                            name=slot["name"],
                            old_version=local_ver,
                            new_version=latest_ver,
                            download_url=tarball_url,
                            build_version=build_ver,
                        )
                    )
            elif kind == "chatgpt_desktop":
                download_url = str(slot.get("download_url") or "")
                if not download_url:
                    continue
                try:
                    meta = self._http_head_metadata(download_url, timeout=10)
                except (OSError, urllib.error.URLError):
                    continue
                remote_etag = meta.get("etag", "")
                remote_lm = meta.get("last-modified", "")
                remote_len = int(meta["content-length"]) if meta.get("content-length", "").isdigit() else None
                remote_dt = None
                if remote_lm:
                    try:
                        remote_dt = parsedate_to_datetime(remote_lm)
                        if remote_dt.tzinfo is None:
                            remote_dt = remote_dt.replace(tzinfo=timezone.utc)
                    except (TypeError, ValueError):
                        remote_dt = None
                new_label = remote_dt.strftime("%Y-%m-%d") if remote_dt else "Latest"

                has_newer = False
                old_label = slot.get("installed_version") or "Installed"
                if receipt and (receipt.get("etag") or receipt.get("last_modified")):
                    if remote_etag and receipt.get("etag"):
                        has_newer = remote_etag != receipt.get("etag")
                    elif remote_lm and receipt.get("last_modified"):
                        has_newer = remote_lm != receipt.get("last_modified")
                elif remote_dt is not None:
                    # Pre-existing manual install without receipt: compare binary mtime against Last-Modified (+60s grace).
                    exe_path = install_dir / "ChatGPT"
                    if not exe_path.is_file():
                        exe_path = install_dir / "chatgpt"
                    if exe_path.is_file():
                        try:
                            local_mtime = exe_path.stat().st_mtime
                            if remote_dt.timestamp() > local_mtime + 60:
                                has_newer = True
                                old_label = datetime.fromtimestamp(local_mtime, tz=timezone.utc).strftime("%Y-%m-%d")
                        except OSError:
                            pass

                if has_newer:
                    updates.append(
                        UpstreamUpdateEntry(
                            target_id=slot["target_id"],
                            name=slot["name"],
                            old_version=old_label,
                            new_version=new_label,
                            download_url=download_url,
                            etag=remote_etag,
                            last_modified=remote_lm,
                            content_length=remote_len,
                        )
                    )
        return updates

    # ------------------------------------------------------------------
    # Unified install / remove / launch dispatch
    # ------------------------------------------------------------------

    def install(
        self,
        target_id: str,
        *,
        allow_aur: bool = False,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
        file_specs: Sequence[FileDownloadSpec] | None = None,
    ) -> ActionResult:
        entry = self.resolve_target(target_id)
        lane = entry["lane"]

        if entry.get("upstream_installer"):
            return self.install_upstream_desktop(
                entry,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
            )

        if lane == "user-model":
            return self.install_user_model(
                entry,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                file_specs=file_specs,
            )

        if lane == "user-runtime":
            if entry.get("managed_runtime") == "openclaw":
                return self._install_managed_openclaw(
                    entry,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                )
            return self.install_user_runtime(
                entry,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
            )

        if lane == "pacman-curated":
            pkg = self._resolve_package_name(entry)
            if entry.get("update_channel") == "community_aur" or entry.get("repo") == "aur":
                details = self._run_aur_helper("install", pkg, allow_aur=allow_aur)
                wired = self.wire_agent_skills() if entry.get("is_harness") else []
                details["wired_skills"] = wired
                return ActionResult(
                    ok=True,
                    target_id=entry["target_id"],
                    action="install",
                    lane="pacman-curated",
                    message=f"Installed {entry['name']} ({pkg}) from Community AUR.",
                    details=details,
                )

            try:
                details = self._run_pkg_helper("install", [pkg])
            except StoreError as exc:
                err_lower = str(exc).lower()
                if entry.get("repo") == "multilib" and ("target not found" in err_lower or "multilib" in err_lower):
                    raise StoreError(
                        f"{exc} ({entry['name']} is in Arch's [multilib] repository: "
                        "uncomment the [multilib] section in /etc/pacman.conf, run "
                        "`sudo pacman -Sy`, then try again.)"
                    ) from exc
                raise
            wired = self.wire_agent_skills() if entry.get("is_harness") else []
            details["wired_skills"] = wired
            details["package"] = pkg
            msg = f"Installed {entry['name']} ({pkg})."
            if wired:
                msg += f" Wired {len(wired)} agent skills into ~/.agents/skills/."
            return ActionResult(
                ok=True,
                target_id=entry["target_id"],
                action="install",
                lane="pacman-curated",
                message=msg,
                details=details,
            )

        raise StoreError(f"Unsupported lane: {lane!r}")

    def remove(self, target_id: str, *, allow_aur: bool = False) -> ActionResult:
        entry = self.resolve_target(target_id)
        lane = entry["lane"]

        if entry.get("upstream_installer"):
            return self.remove_upstream_desktop(entry)

        if lane == "user-model":
            return self.remove_user_model(entry)

        if lane == "user-runtime":
            if entry.get("managed_runtime") == "openclaw":
                return self._remove_managed_openclaw(entry)
            return self.remove_user_runtime(entry)

        if lane == "pacman-curated":
            installed_pkgs = self.installed_pacman_packages()
            _, pkg = self._is_pacman_entry_installed(entry, installed_pkgs)
            if not pkg:
                pkg = self._resolve_package_name(entry)
            if entry.get("update_channel") == "community_aur" or entry.get("repo") == "aur":
                details = self._run_aur_helper("remove", pkg, allow_aur=allow_aur)
                return ActionResult(
                    ok=True,
                    target_id=entry["target_id"],
                    action="remove",
                    lane="pacman-curated",
                    message=f"Removed {entry['name']} ({pkg}) from Community AUR.",
                    details=details,
                )
            details = self._run_pkg_helper("remove", [pkg])
            details["package"] = pkg
            return ActionResult(
                ok=True,
                target_id=entry["target_id"],
                action="remove",
                lane="pacman-curated",
                message=f"Removed {entry['name']} ({pkg}).",
                details=details,
            )

        raise StoreError(f"Unsupported lane: {lane!r}")

    def launch(self, target_id: str) -> ActionResult:
        entry = self.resolve_target(target_id)
        desktop_id = entry.get("desktop_id")
        command = entry.get("command")

        # Prefer a verified user/system desktop entry matching detect_desktop_ids or desktop_id.
        resolved_desktop, user_binary = self._find_user_desktop_install(entry)
        if not resolved_desktop and desktop_id:
            system_desktop = Path("/usr/share/applications") / str(desktop_id)
            if system_desktop.is_file() or not user_binary:
                resolved_desktop = str(desktop_id)

        if resolved_desktop and self._which("gtk-launch"):
            self._launcher(["gtk-launch", resolved_desktop], self.paths.home)
            return ActionResult(
                ok=True,
                target_id=entry["target_id"],
                action="launch",
                lane=entry["lane"],
                message=f"Launched {entry['name']}.",
                details={"argv": ["gtk-launch", resolved_desktop]},
            )

        if user_binary is not None:
            self._launcher([str(user_binary)], self.paths.home)
            return ActionResult(
                ok=True,
                target_id=entry["target_id"],
                action="launch",
                lane=entry["lane"],
                message=f"Launched {entry['name']}.",
                details={"argv": [str(user_binary)]},
            )

        if command:
            is_cli_slot = entry.get("slot_key") == "cli"
            if is_cli_slot:
                terminal = self.detect_terminal()
                argv = [terminal, "--", str(command)]
                if entry.get("managed_runtime") == "openclaw":
                    # Bare `kanso-openclaw` only prints usage; the interactive
                    # CLI entry point is its TUI (same live session as the
                    # companion overlay's /openclaw command).
                    argv.append("tui")
            else:
                argv = [str(command)]
            self._launcher(argv, self.paths.home)
            return ActionResult(
                ok=True,
                target_id=entry["target_id"],
                action="launch",
                lane=entry["lane"],
                message=f"Launched {entry['name']}.",
                details={"argv": argv},
            )

        pkg = entry.get("package")
        if pkg:
            self._launcher([str(pkg)], self.paths.home)
            return ActionResult(
                ok=True,
                target_id=entry["target_id"],
                action="launch",
                lane=entry["lane"],
                message=f"Launched {entry['name']}.",
                details={"argv": [str(pkg)]},
            )

        raise StoreError(f"{entry['name']} does not have a launchable application command.")

    def _target_install_dir(self, entry: dict[str, Any]) -> Path | None:
        raw = entry.get("install_path")
        if not isinstance(raw, str) or not raw.strip():
            return None
        return _expand_user_path(raw, self.paths.home)

    @staticmethod
    def find_running_pids_for_dir(install_dir: Path, *, proc_root: Path = Path("/proc")) -> list[int]:
        """Return PIDs executing binaries inside ``install_dir`` (or an unlinked atomic-swap backup)."""
        if not proc_root.is_dir():
            return []
        cur_pid = os.getpid()
        resolved_dir = str(install_dir.resolve()).rstrip("/") + "/"
        backup_prefix = f"{install_dir.parent.resolve()}/.{install_dir.name}.backup-"
        pids: list[int] = []
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid == cur_pid:
                continue
            try:
                exe = os.readlink(entry / "exe")
            except OSError:
                continue
            clean = exe[:-10] if exe.endswith(" (deleted)") else exe
            if clean.startswith(resolved_dir) or clean.startswith(backup_prefix):
                pids.append(pid)
        return sorted(pids)

    def is_target_running(self, target_id: str, *, proc_root: Path = Path("/proc")) -> bool:
        try:
            entry = self.resolve_target(target_id)
        except StoreError:
            return False
        install_dir = self._target_install_dir(entry)
        if install_dir is None:
            return False
        return bool(self.find_running_pids_for_dir(install_dir, proc_root=proc_root))

    def graceful_restart_target(
        self,
        target_id: str,
        *,
        wait_seconds: float = 10.0,
        proc_root: Path = Path("/proc"),
        killer: Callable[[int, int], None] = os.kill,
    ) -> ActionResult:
        """Send SIGTERM (never SIGKILL) to a running app and relaunch only if it exits cleanly."""
        entry = self.resolve_target(target_id)
        install_dir = self._target_install_dir(entry)
        if install_dir is None:
            self.launch(target_id)
            return ActionResult(
                ok=True,
                target_id=entry["target_id"],
                action="restart",
                lane=entry["lane"],
                message=f"Opened {entry['name']}.",
            )
        pids = self.find_running_pids_for_dir(install_dir, proc_root=proc_root)
        if not pids:
            self.launch(target_id)
            return ActionResult(
                ok=True,
                target_id=entry["target_id"],
                action="restart",
                lane=entry["lane"],
                message=f"Opened {entry['name']}.",
            )
        for pid in pids:
            try:
                killer(pid, signal.SIGTERM)
            except ProcessLookupError:
                continue
            except OSError:
                continue
        deadline = time.monotonic() + max(0.0, wait_seconds)
        remaining = pids
        while remaining and time.monotonic() < deadline:
            time.sleep(0.15)
            remaining = self.find_running_pids_for_dir(install_dir, proc_root=proc_root)
        if remaining:
            return ActionResult(
                ok=False,
                target_id=entry["target_id"],
                action="restart",
                lane=entry["lane"],
                message=f"Save your work and reopen {entry['name']} when ready.",
                details={"still_running": True, "pids": remaining},
            )
        self.launch(target_id)
        return ActionResult(
            ok=True,
            target_id=entry["target_id"],
            action="restart",
            lane=entry["lane"],
            message=f"Restarted {entry['name']}.",
            details={"restarted_from_pids": pids},
        )

    # ------------------------------------------------------------------
    # Updates: Strictly Separated Official (pacman) vs Community (AUR)
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_update_lines(stdout: str, channel: str) -> list[UpdateEntry]:
        entries: list[UpdateEntry] = []
        for raw in stdout.splitlines():
            line = ANSI_ESCAPE_RE.sub("", raw).strip()
            if not line:
                continue
            match = UPDATE_LINE_RE.match(line)
            if match:
                pkg, old_ver, new_ver = match.groups()
                entries.append(
                    UpdateEntry(
                        package=pkg,
                        old_version=old_ver,
                        new_version=new_ver,
                        channel=channel,
                        is_kanso=pkg.startswith("kanso-"),
                    )
                )
        return entries

    def check_interactive_update_needed(self, channel: str = "official_pacman") -> InteractiveUpdateCheck:
        """Dry-run check for package replacements, conflicts, or provider decisions."""
        if channel == "official_pacman":
            if not self._which("pacman"):
                return InteractiveUpdateCheck(False, channel)
            try:
                proc = self._runner(["pacman", "-Su", "--print"], timeout=45)
            except (OSError, subprocess.TimeoutExpired):
                return InteractiveUpdateCheck(False, channel)
            combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
            reasons = _scan_interactive_reasons(combined)
            if proc.returncode != 0 and not reasons and combined:
                reasons.append("System update dry-run requires interactive resolution")
            if reasons:
                return InteractiveUpdateCheck(
                    needs_interactive=True,
                    channel=channel,
                    reasons=reasons,
                    summary=f"{reasons[0]}. Open in Terminal to review and confirm safely.",
                )
            return InteractiveUpdateCheck(False, channel)

        if channel == "community_aur":
            helper = self.detect_aur_helper()
            if not helper:
                return InteractiveUpdateCheck(False, channel)
            try:
                proc = self._runner([helper, "-Suap"], timeout=45)
            except (OSError, subprocess.TimeoutExpired):
                return InteractiveUpdateCheck(False, channel)
            combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
            reasons = _scan_interactive_reasons(combined)
            if proc.returncode != 0 and not reasons and combined:
                reasons.append("Community AUR update requires interactive PKGBUILD review or conflict resolution")
            if reasons:
                return InteractiveUpdateCheck(
                    needs_interactive=True,
                    channel=channel,
                    reasons=reasons,
                    summary=f"{reasons[0]}. Open in Terminal to review PKGBUILDs and confirm.",
                )
            return InteractiveUpdateCheck(False, channel)

        raise StoreError(f"Unsupported update channel: {channel!r}")

    def open_interactive_update_terminal(self, channel: str = "official_pacman") -> ActionResult:
        """Hand off an update requiring user decisions to an interactive terminal."""
        terminal = self.detect_terminal()
        if channel == "official_pacman":
            argv = [terminal, "--title", "Kanso OS System Update", "--", "sudo", "pacman", "-Syu"]
            self._launcher(argv, self.paths.home)
            return ActionResult(
                ok=True,
                target_id="official_pacman",
                action="update-official-interactive",
                lane="pacman-curated",
                message="Opened interactive system update in terminal.",
                details={"channel": channel, "argv": argv},
            )
        if channel == "community_aur":
            helper = self.detect_aur_helper()
            if not helper:
                raise StoreError("No Community AUR helper (yay or paru) is installed.")
            argv = [terminal, "--title", "Community AUR Update", "--", helper, "-Sua"]
            self._launcher(argv, self.paths.home)
            return ActionResult(
                ok=True,
                target_id="community_aur",
                action="update-aur-interactive",
                lane="pacman-curated",
                message="Opened interactive Community AUR update in terminal.",
                details={"channel": channel, "helper": helper, "argv": argv},
            )
        raise StoreError(f"Unsupported update channel: {channel!r}")

    def check_official_updates(self) -> OfficialUpdatesSnapshot:
        """Check Official Kanso OS & Arch pacman updates ONLY (never touches AUR)."""
        safety = self.btrfs_safety_status()
        now = datetime.now(timezone.utc).isoformat()
        if not self._which("checkupdates"):
            return OfficialUpdatesSnapshot(
                checked_at=now,
                btrfs_safety=safety,
                error="checkupdates (pacman-contrib) is not installed.",
            )
        try:
            proc = self._runner(["checkupdates", "--nocolor"], timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return OfficialUpdatesSnapshot(checked_at=now, btrfs_safety=safety, error=str(exc))

        # checkupdates returns 0 (updates found) or 2 (already up to date).
        if proc.returncode not in (0, 2):
            err = (proc.stderr or proc.stdout or f"checkupdates exited with code {proc.returncode}").strip()
            return OfficialUpdatesSnapshot(checked_at=now, btrfs_safety=safety, error=err)

        parsed = self._parse_update_lines(proc.stdout, channel="official_pacman")
        kanso_updates = sorted((u for u in parsed if u.is_kanso), key=lambda u: u.package)
        system_updates = sorted((u for u in parsed if not u.is_kanso), key=lambda u: u.package)
        total_dl_bytes: int | None = None
        if parsed and self._which("pacman"):
            pkg_names = [u.package for u in (*kanso_updates, *system_updates)]
            try:
                si = self._runner(["pacman", "-Si", "--", *pkg_names], timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                si = None
            if si is not None and si.returncode == 0 and si.stdout:
                acc = 0
                found = False
                for line in si.stdout.splitlines():
                    if line.lstrip().startswith("Download Size"):
                        val = line.split(":", 1)[1] if ":" in line else ""
                        parsed_sz = _parse_size_to_bytes(val)
                        if parsed_sz is not None:
                            acc += parsed_sz
                            found = True
                if found:
                    total_dl_bytes = acc
        return OfficialUpdatesSnapshot(
            kanso_updates=kanso_updates,
            system_updates=system_updates,
            checked_at=now,
            btrfs_safety=safety,
            total_download_bytes=total_dl_bytes,
        )

    def detect_retired_defaults(self) -> list[dict[str, str]]:
        """Detect unused former default packages that the user may opt in to removing."""
        if not self._which("pacman"):
            return []
        try:
            import kanso_update

            found = kanso_update.detect_retired_default_packages(
                state_dir=self.paths.state_dir,
                runner=lambda argv: self._runner(argv, timeout=15),
                which=self._which,
            )
            return [asdict(item) for item in found]
        except Exception:
            return []

    def dismiss_retired_defaults(self, packages: Sequence[str]) -> None:
        import kanso_update

        kanso_update.dismiss_retired_packages(packages, state_dir=self.paths.state_dir)

    def remove_retired_packages(self, packages: Sequence[str]) -> ActionResult:
        """Remove opted-in retired default packages through the Polkit helper."""
        targets = [pkg for pkg in packages if pkg in kanso_pkg_helper.RETIRED_DEFAULT_REMOVE_PACKAGES]
        if not targets:
            raise StoreError("No valid retired default packages specified.")
        details = self._run_pkg_helper("remove", targets)
        return ActionResult(
            ok=True,
            target_id=",".join(targets),
            action="remove-retired",
            lane="pacman-curated",
            message=f"Removed {', '.join(targets)}.",
            details=details,
        )

    def check_community_aur_updates(self, *, opt_in: bool = False) -> CommunityAurUpdatesSnapshot:
        """Check Community AUR updates ONLY when explicitly opted in. Never falsify up-to-date on error."""
        now = datetime.now(timezone.utc).isoformat()
        helper = self.detect_aur_helper()
        notice = self.catalog.get("update_channels", {}).get("community_aur", {}).get(
            "trust_notice", COMMUNITY_AUR_HONESTY_BANNER
        )
        full_notice = f"{COMMUNITY_AUR_HONESTY_BANNER}. {notice}"

        if not opt_in:
            return CommunityAurUpdatesSnapshot(
                checked_at=now,
                aur_helper=helper,
                opt_in_enabled=False,
                trust_notice=full_notice,
            )

        if not helper:
            return CommunityAurUpdatesSnapshot(
                checked_at=now,
                aur_helper=None,
                opt_in_enabled=True,
                trust_notice=full_notice,
                error="No Community AUR helper (yay or paru) is installed.",
            )

        try:
            proc = self._runner([helper, "-Qua", "--color", "never"], timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return CommunityAurUpdatesSnapshot(
                checked_at=now,
                aur_helper=helper,
                opt_in_enabled=True,
                trust_notice=full_notice,
                error=f"Could not check Community AUR updates: {exc}",
            )

        stderr_text = (proc.stderr or "").strip()
        stdout_text = (proc.stdout or "").strip()

        # yay/paru -Qua exit 1 with completely empty stdout AND stderr when no AUR updates exist.
        if proc.returncode == 1 and not stdout_text and not stderr_text:
            return CommunityAurUpdatesSnapshot(
                aur_updates=[],
                checked_at=now,
                aur_helper=helper,
                opt_in_enabled=True,
                trust_notice=full_notice,
            )

        if proc.returncode != 0:
            err = (stderr_text or stdout_text or f"{helper} exited with code {proc.returncode}").strip()
            return CommunityAurUpdatesSnapshot(
                checked_at=now,
                aur_helper=helper,
                opt_in_enabled=True,
                trust_notice=full_notice,
                error=f"AUR check failed ({helper}): {err}",
            )

        aur_updates = sorted(
            self._parse_update_lines(proc.stdout, channel="community_aur"),
            key=lambda u: u.package,
        )
        if not aur_updates and stderr_text:
            return CommunityAurUpdatesSnapshot(
                checked_at=now,
                aur_helper=helper,
                opt_in_enabled=True,
                trust_notice=full_notice,
                error=f"AUR check failed ({helper}): {stderr_text}",
            )
        if not aur_updates and stdout_text:
            return CommunityAurUpdatesSnapshot(
                checked_at=now,
                aur_helper=helper,
                opt_in_enabled=True,
                trust_notice=full_notice,
                error=f"Unexpected output from {helper}: {stdout_text[:200]}",
            )

        return CommunityAurUpdatesSnapshot(
            aur_updates=aur_updates,
            checked_at=now,
            aur_helper=helper,
            opt_in_enabled=True,
            trust_notice=full_notice,
        )

    @staticmethod
    def _parse_pkg_progress_line(line: str) -> tuple[str, float | None]:
        """Extract a concise human status and optional progress fraction [0..1] from pacman/yay output."""
        clean = ANSI_ESCAPE_RE.sub("", line).strip()
        if not clean:
            return "", None
        m = re.match(r"^\(\s*(\d+)\s*/\s*(\d+)\s*\)\s*(.+)$", clean)
        if m:
            cur, total, rest = int(m.group(1)), max(1, int(m.group(2))), m.group(3).strip()
            return f"({cur}/{total}) {rest}", min(0.95, max(0.05, cur / total))
        if clean.startswith("::") or clean.startswith("==>"):
            msg = clean.lstrip(":=> ").strip()
            low = msg.lower()
            if "post-transaction" in low:
                return msg, 0.94
            if "installing" in low or "upgrading" in low or "processing package" in low:
                return msg, 0.65
            if "retrieving" in low or "downloading" in low or "synchronizing" in low:
                return msg, 0.25
            return msg, None
        return clean[:90], None

    def _run_streaming_command(
        self,
        argv: Sequence[str],
        *,
        status_cb: Callable[[str, float | None], None] | None = None,
        cancel_event: threading.Event | None = None,
        timeout: int = 900,
    ) -> subprocess.CompletedProcess[str]:
        """Run a command with live line-by-line progress callbacks and instant (<150ms) cancellation."""
        if self._runner is not _default_runner:
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Operation cancelled.")
            return self._runner(list(argv), timeout=timeout)

        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env={**os.environ, "LC_ALL": "C"},
        )

        def _kill_group() -> None:
            if proc.poll() is not None:
                return
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=2)

        lines: list[str] = []
        buf = b""
        deadline = time.monotonic() + timeout
        sel = selectors.DefaultSelector()
        try:
            assert proc.stdout is not None
            os.set_blocking(proc.stdout.fileno(), False)
            sel.register(proc.stdout, selectors.EVENT_READ)
            eof = False
            while not eof:
                if cancel_event is not None and cancel_event.is_set():
                    _kill_group()
                    raise DownloadCancelledError("Update cancelled.")
                if time.monotonic() > deadline:
                    _kill_group()
                    raise subprocess.TimeoutExpired(list(argv), timeout)

                events = sel.select(timeout=0.15)
                if not events:
                    if proc.poll() is not None:
                        eof = True
                    continue

                try:
                    chunk = os.read(proc.stdout.fileno(), 4096)
                except BlockingIOError:
                    continue
                if not chunk:
                    eof = True
                    break
                buf += chunk
                while b"\n" in buf or b"\r" in buf:
                    nl_idx = buf.find(b"\n")
                    cr_idx = buf.find(b"\r")
                    idxs = [i for i in (nl_idx, cr_idx) if i != -1]
                    cut = min(idxs)
                    raw_line = buf[:cut].decode("utf-8", errors="replace")
                    buf = buf[cut + 1 :]
                    lines.append(raw_line + "\n")
                    if status_cb is not None:
                        msg, frac = self._parse_pkg_progress_line(raw_line)
                        if msg:
                            status_cb(msg, frac)
            if buf:
                tail = buf.decode("utf-8", errors="replace")
                lines.append(tail)
                if status_cb is not None:
                    msg, frac = self._parse_pkg_progress_line(tail)
                    if msg:
                        status_cb(msg, frac)
            rc = proc.wait(timeout=10)
        finally:
            sel.close()
            if proc.poll() is None:
                _kill_group()
        return subprocess.CompletedProcess(list(argv), rc, stdout="".join(lines), stderr="")

    def apply_official_updates(
        self,
        *,
        with_snapshot: bool = True,
        status_cb: Callable[[str, float | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ActionResult:
        """Apply Official Kanso OS & Arch updates via Polkit helper (never touches AUR)."""
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("System update cancelled.")
        if status_cb is not None:
            status_cb("Checking for package conflicts…", 0.08)
        interactive = self.check_interactive_update_needed("official_pacman")
        if interactive.needs_interactive:
            return ActionResult(
                ok=False,
                target_id="official_pacman",
                action="update-official",
                lane="pacman-curated",
                message=interactive.summary,
                details={
                    "channel": "official_pacman",
                    "needs_interactive": True,
                    "reasons": interactive.reasons,
                },
            )
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("System update cancelled.")

        safety = self.btrfs_safety_status()
        flags = ("--snapshot",) if (with_snapshot and safety.ready) else ()
        if status_cb is not None:
            status_cb(
                "Creating Btrfs snapshot and applying updates…"
                if flags
                else "Authenticating and applying system updates…",
                0.20,
            )
        if self._runner is _default_runner and status_cb is not None:
            details = self._run_pkg_helper_streaming(
                "update-official",
                (),
                extra_flags=flags,
                status_cb=status_cb,
                cancel_event=cancel_event,
            )
        else:
            details = self._run_pkg_helper("update-official", (), extra_flags=flags)
        try:
            import kanso_migrations

            mig_results = kanso_migrations.run_migrations(
                home=self.paths.home,
                state_dir=self.paths.state_dir,
            )
            details["migrations"] = [asdict(m) for m in mig_results]
        except Exception as exc:
            details["migrations_warning"] = str(exc)
        if status_cb is not None:
            status_cb("System updates complete.", 1.0)
        details["channel"] = "official_pacman"
        details["btrfs_safety"] = asdict(safety)
        return ActionResult(
            ok=True,
            target_id="official_pacman",
            action="update-official",
            lane="pacman-curated",
            message="Official Kanso OS & Arch system updates applied.",
            details=details,
        )

    def apply_community_aur_updates(
        self,
        *,
        opt_in: bool = False,
        status_cb: Callable[[str, float | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ActionResult:
        """Apply Community AUR updates strictly separately and only when opted in."""
        if not opt_in:
            raise AurOptInRequiredError(
                f"Community AUR updates require explicit opt-in. {COMMUNITY_AUR_HONESTY_BANNER}."
            )
        helper = self.detect_aur_helper()
        if not helper:
            raise StoreError("No Community AUR helper (yay or paru) is installed.")
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("Community AUR update cancelled.")
        if status_cb is not None:
            status_cb(f"Checking Community AUR updates ({helper})…", 0.08)
        interactive = self.check_interactive_update_needed("community_aur")
        if interactive.needs_interactive:
            return ActionResult(
                ok=False,
                target_id="community_aur",
                action="update-aur",
                lane="pacman-curated",
                message=interactive.summary,
                details={
                    "channel": "community_aur",
                    "helper": helper,
                    "needs_interactive": True,
                    "reasons": interactive.reasons,
                },
            )
        if self._runner is _default_runner:
            sudo_flags = ["--sudo", "pkexec"] if self._which("pkexec") else []
            if helper == "yay":
                argv = [
                    helper,
                    "-Sua",
                    "--noconfirm",
                    "--answerdiff",
                    "None",
                    "--answerclean",
                    "None",
                    *sudo_flags,
                ]
            else:
                argv = [helper, "-Sua", "--noconfirm", "--skipreview", *sudo_flags]
        else:
            argv = [helper, "-Sua"]
        if status_cb is not None:
            status_cb(f"Building and updating Community AUR packages ({helper})…", 0.15)
        proc = self._run_streaming_command(argv, status_cb=status_cb, cancel_event=cancel_event, timeout=900)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"{helper} exited with code {proc.returncode}").strip()
            raise StoreError(err)
        if status_cb is not None:
            status_cb("Community AUR updates complete.", 1.0)
        return ActionResult(
            ok=True,
            target_id="community_aur",
            action="update-aur",
            lane="pacman-curated",
            message="Community AUR updates applied.",
            details={
                "channel": "community_aur",
                "helper": helper,
                "argv": argv,
                "stdout": proc.stdout,
            },
        )

    def apply_single_aur_package(
        self,
        package: str,
        *,
        opt_in: bool = False,
        status_cb: Callable[[str, float | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ActionResult:
        """Update a single Community AUR package with streaming status and cancel support."""
        if not opt_in:
            raise AurOptInRequiredError(
                f"Community AUR updates require explicit opt-in. {COMMUNITY_AUR_HONESTY_BANNER}."
            )
        if not kanso_pkg_helper.VALID_PKG_RE.fullmatch(package) or package.startswith("-"):
            raise StoreError(f"Invalid AUR package name: {package!r}")
        helper = self.detect_aur_helper()
        if not helper:
            raise StoreError("No Community AUR helper (yay or paru) is installed.")
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError(f"Cancelled updating {package}.")
        if self._runner is _default_runner:
            sudo_flags = ["--sudo", "pkexec"] if self._which("pkexec") else []
            if helper == "yay":
                argv = [
                    helper,
                    "-S",
                    "--needed",
                    "--noconfirm",
                    "--answerdiff",
                    "None",
                    "--answerclean",
                    "None",
                    *sudo_flags,
                    "--",
                    package,
                ]
            else:
                argv = [helper, "-S", "--needed", "--noconfirm", "--skipreview", *sudo_flags, "--", package]
        else:
            argv = [helper, "-S", "--needed", "--", package]
        if status_cb is not None:
            status_cb(f"Building {package}…", 0.15)
        proc = self._run_streaming_command(argv, status_cb=status_cb, cancel_event=cancel_event, timeout=900)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"{helper} exited with code {proc.returncode}").strip()
            raise StoreError(err)
        if status_cb is not None:
            status_cb(f"Updated {package}.", 1.0)
        return ActionResult(
            ok=True,
            target_id=f"aur:{package}",
            action="update-aur-single",
            lane="pacman-curated",
            message=f"Updated {package} from Community AUR.",
            details={"channel": "community_aur", "helper": helper, "package": package, "argv": argv},
        )
