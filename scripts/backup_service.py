#!/usr/bin/env python3
"""Backup service engine: multi-provider cloud synchronization with rclone and end-to-end encryption."""
from __future__ import annotations

import argparse
from configparser import ConfigParser, Error as ConfigError
import fcntl
import json
import os
import random
import re
import secrets
import selectors
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

# Paths and directories
def get_config_dir() -> Path:
    return Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'kanso-backup'


def get_state_dir() -> Path:
    return Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'kanso-backup'


def get_rclone_config() -> Path:
    return get_config_dir() / 'rclone.conf'


def get_lock_file() -> Path:
    return get_state_dir() / 'backup.lock'


def get_log_file() -> Path:
    return get_state_dir() / 'backup.log'


def get_state_file() -> Path:
    return get_state_dir() / 'state.json'


def get_key_file() -> Path:
    return get_state_dir() / 'config.key'


def get_filter_file() -> Path:
    return get_config_dir() / 'filter_rules.txt'


CONFIG_DIR = get_config_dir()
STATE_DIR = get_state_dir()
RCLONE_CONFIG = get_rclone_config()
LOCK_FILE = get_lock_file()
LOG_FILE = get_log_file()
STATE_FILE = get_state_file()
KEY_FILE = get_key_file()
FILTER_FILE = get_filter_file()


def reload_paths() -> None:
    """Refresh module-level path variables when environment or home changes."""
    global CONFIG_DIR, STATE_DIR, RCLONE_CONFIG, LOCK_FILE, LOG_FILE, STATE_FILE, KEY_FILE, FILTER_FILE
    CONFIG_DIR = get_config_dir()
    STATE_DIR = get_state_dir()
    RCLONE_CONFIG = get_rclone_config()
    LOCK_FILE = get_lock_file()
    LOG_FILE = get_log_file()
    STATE_FILE = get_state_file()
    KEY_FILE = get_key_file()
    FILTER_FILE = get_filter_file()


def __getattr__(name: str):
    if name == 'CONFIG_DIR':
        return get_config_dir()
    if name == 'STATE_DIR':
        return get_state_dir()
    if name == 'RCLONE_CONFIG':
        return get_rclone_config()
    if name == 'LOCK_FILE':
        return get_lock_file()
    if name == 'LOG_FILE':
        return get_log_file()
    if name == 'STATE_FILE':
        return get_state_file()
    if name == 'KEY_FILE':
        return get_key_file()
    if name == 'FILTER_FILE':
        return get_filter_file()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


DEFAULT_FOLDERS = [
    {"id": "documents", "name": "Documents", "xdg_key": "DOCUMENTS", "cloud_name": "Documents", "enabled": True, "encrypt": False},
    {"id": "pictures", "name": "Pictures", "xdg_key": "PICTURES", "cloud_name": "Pictures", "enabled": True, "encrypt": False},
    {"id": "desktop", "name": "Desktop", "xdg_key": "DESKTOP", "cloud_name": "Desktop", "enabled": True, "encrypt": False},
    {"id": "music", "name": "Music", "xdg_key": "MUSIC", "cloud_name": "Music", "enabled": True, "encrypt": False},
    {"id": "videos", "name": "Videos", "xdg_key": "VIDEOS", "cloud_name": "Videos", "enabled": True, "encrypt": False},
    {"id": "downloads", "name": "Downloads", "xdg_key": "DOWNLOAD", "cloud_name": "Downloads", "enabled": False, "encrypt": False},
    {"id": "config", "name": "App settings", "path": "~/.config", "cloud_name": ".config", "enabled": False, "encrypt": False},
    {"id": "ssh", "name": "SSH keys", "path": "~/.ssh", "cloud_name": ".ssh", "enabled": False, "encrypt": True},
]

DEFAULTS = {
    "engine": "restic",
    "provider": "",
    "provider_type": "",
    "remote_name": "",
    "account_email": "",
    "folder_name": "",
    "snapshot_directory": "Full backup",
    "full_scope": "home",
    "atomic_paths": [],
    "folders": DEFAULT_FOLDERS,
    "smart_exclusions": True,
    "custom_exclusions": [],
    "archive_history": True,
    "retention_days": 90,
    "schedule": "daily",
    "only_on_ac": True,
    "encrypt_new_folders": False,
    "encryption_enabled": False,
    "configured": False,
}

HARD_EXCLUSIONS = [
    "**/.config/kanso-backup/**",
    "**/.local/state/kanso-backup/**",
    "**/rclone.conf*",
    "**/.local/share/keyrings/**",
    "**/.gnupg/private-keys-v1.d/**",
    "**/secring.*",
    "**/Cookies*",
    "**/Login Data*",
    "**/key4.db*",
    "**/logins.json*",
    "**/Network/Cookies*",
    "**/.env",
    "**/.env.*",
    "**/*.key",
    "**/*.pem",
    "**/*_rsa",
    "**/*_ed25519",
]

SMART_EXCLUSIONS = [
    "node_modules/**",
    "target/**",
    ".venv/**",
    "venv/**",
    "env/**",
    "__pycache__/**",
    "*.pyc",
    ".pytest_cache/**",
    ".tox/**",
    ".mypy_cache/**",
    "build/**",
    "dist/**",
    ".gradle/**",
    ".cargo/registry/**",
    ".cargo/git/**",
    ".rustup/**",
    ".npm/**",
    ".cache/**",
    "*.cache",
    "*.tmp",
    "*.temp",
    "*~",
    "*.swp",
    "*.bak",
    ".Trash/**",
    "Trash/**",
    ".local/share/Trash/**",
    "*.iso",
    "*.qcow2",
    "*.vdi",
    "*.vmdk",
]

PROVIDERS = {
    "drive": {
        "name": "Google Drive",
        "type": "drive",
        "is_oauth": True,
        "web_url": "https://drive.google.com",
        "revoke_url": "https://myaccount.google.com/permissions",
        "scope": "drive.file",
        "description": "Store files in your Google account. Backup only accesses files it creates.",
    },
    "onedrive": {
        "name": "Microsoft OneDrive",
        "type": "onedrive",
        "is_oauth": True,
        "web_url": "https://onedrive.live.com",
        "revoke_url": "https://account.live.com/consent/Manage",
        "description": "Store files in Microsoft OneDrive cloud storage.",
    },
    "dropbox": {
        "name": "Dropbox",
        "type": "dropbox",
        "is_oauth": True,
        "web_url": "https://www.dropbox.com",
        "revoke_url": "https://www.dropbox.com/account/connected_apps",
        "description": "Store files in your personal Dropbox.",
    },
    "box": {
        "name": "Box",
        "type": "box",
        "is_oauth": True,
        "web_url": "https://app.box.com",
        "revoke_url": "https://app.box.com/account",
        "description": "Store files securely on Box.",
    },
    "pcloud": {
        "name": "pCloud",
        "type": "pcloud",
        "is_oauth": True,
        "web_url": "https://my.pcloud.com",
        "revoke_url": "https://my.pcloud.com/#page=settings&tab=security",
        "description": "Store files on pCloud European cloud storage.",
    },
    "webdav": {
        "name": "Nextcloud / WebDAV",
        "type": "webdav",
        "is_oauth": False,
        "web_url": "",
        "revoke_url": "",
        "description": "Self-hosted Nextcloud, ownCloud or standard WebDAV server.",
    },
    "sftp": {
        "name": "SFTP / SSH NAS",
        "type": "sftp",
        "is_oauth": False,
        "web_url": "",
        "revoke_url": "",
        "description": "Network-attached storage or remote Linux server via SSH/SFTP.",
    },
    "s3": {
        "name": "S3-Compatible Storage",
        "type": "s3",
        "is_oauth": False,
        "web_url": "",
        "revoke_url": "",
        "description": "Amazon S3, MinIO, Wasabi, Backblaze B2, or custom S3 endpoint.",
    },
    "alias": {
        "name": "External drive or folder",
        "type": "alias",
        "is_oauth": False,
        "web_url": "",
        "revoke_url": "",
        "description": "Backup to a mounted USB drive, external disk, or local folder.",
    },
    "existing": {
        "name": "Existing remote",
        "type": "existing",
        "is_oauth": False,
        "web_url": "",
        "revoke_url": "",
        "description": "Connected rclone remote from system configuration.",
    },
}


def validate(data: dict) -> dict:
    """Validate backup preference dictionary."""
    if not isinstance(data, dict):
        raise ValueError("Backup preferences must be a dictionary.")
    merged = {**DEFAULTS, **data}
    for key in ("provider", "provider_type", "remote_name", "folder_name"):
        val = merged.get(key, "")
        if not isinstance(val, str) or len(val) > 120:
            raise ValueError(f"Invalid {key} setting in backup preferences.")
    folders = merged.get("folders", [])
    if not isinstance(folders, list):
        raise ValueError("Folders must be a list.")
    for f in folders:
        if not isinstance(f, dict) or not f.get("id") or not f.get("name") or (not f.get("path") and not f.get("xdg_key")):
            raise ValueError("Each backup folder requires id, name, and path or xdg_key.")
        if not isinstance(f.get("enabled", True), bool):
            raise ValueError("Folder enabled state must be boolean.")
        if not isinstance(f.get("encrypt", False), bool):
            raise ValueError("Folder encrypt state must be boolean.")
    if merged.get('snapshot_directory') not in {'restic', 'Full backup'}:
        raise ValueError('Choose a supported snapshot location.')
    if merged.get('full_scope') not in {'home', 'selected', 'system'}:
        raise ValueError('Choose a supported backup scope.')
    if not isinstance(merged.get('atomic_paths'), list) or not all(isinstance(path, str) for path in merged['atomic_paths']):
        raise ValueError('Choose files or folders for Atomic backups.')
    if merged.get("engine") not in {"restic", "sync"}:
        raise ValueError("Choose a supported backup format.")
    if merged.get("schedule") not in {"off", "hourly", "daily"}:
        raise ValueError("Schedule must be 'off', 'hourly', or 'daily'.")
    if not isinstance(merged.get("smart_exclusions", True), bool):
        raise ValueError("smart_exclusions must be boolean.")
    if not isinstance(merged.get("archive_history", True), bool):
        raise ValueError("archive_history must be boolean.")
    retention = merged.get("retention_days", 90)
    if not isinstance(retention, int) or retention < 0 or retention > 3650:
        raise ValueError("retention_days must be an integer between 0 and 3650.")
    if not isinstance(merged.get("custom_exclusions", []), list):
        raise ValueError("custom_exclusions must be a list of glob patterns.")
    return merged


XDG_KEY_MAP = {
    "DOCUMENTS": "Documents",
    "PICTURES": "Pictures",
    "DESKTOP": "Desktop",
    "MUSIC": "Music",
    "VIDEOS": "Videos",
    "DOWNLOAD": "Downloads",
    "DOWNLOADS": "Downloads",
}

FOLDER_ID_TO_XDG = {
    "documents": "DOCUMENTS",
    "pictures": "PICTURES",
    "desktop": "DESKTOP",
    "music": "MUSIC",
    "videos": "VIDEOS",
    "downloads": "DOWNLOAD",
}


def resolve_xdg_user_dir(xdg_key: str) -> Path | None:
    """Resolve an XDG user directory key via user-dirs.dirs, xdg-user-dir, or fallback."""
    canonical_key = xdg_key.upper()
    if canonical_key == "DOWNLOADS":
        canonical_key = "DOWNLOAD"

    home_dir = str(Path.home().resolve())
    root_dir = str(Path("/").resolve())

    # 1. Parse ~/.config/user-dirs.dirs or $XDG_CONFIG_HOME/user-dirs.dirs
    cfg_dir = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    user_dirs_file = cfg_dir / "user-dirs.dirs"
    if user_dirs_file.is_file():
        try:
            pattern = re.compile(rf'^\s*XDG_{re.escape(canonical_key)}_DIR\s*=\s*["\']?(.*?)["\']?\s*$')
            for line in user_dirs_file.read_text().splitlines():
                m = pattern.match(line)
                if m:
                    raw_val = m.group(1).strip()
                    if not raw_val:
                        return None
                    expanded = raw_val.replace("$HOME", home_dir).replace("${HOME}", home_dir)
                    target = Path(expanded).expanduser().resolve()
                    # In XDG user-dirs specification, pointing a directory to $HOME or / disables that directory
                    if str(target) == home_dir or str(target) == root_dir:
                        return None
                    return target
        except OSError:
            pass

    # 2. Try xdg-user-dir command
    if shutil.which("xdg-user-dir"):
        try:
            res = subprocess.run(["xdg-user-dir", canonical_key], capture_output=True, text=True, timeout=3)
            if res.returncode == 0:
                out = res.stdout.strip()
                if out:
                    target = Path(out).expanduser().resolve()
                    if str(target) == home_dir or str(target) == root_dir:
                        return None
                    return target
        except Exception:
            pass

    # 3. Fallback to standard capitalized English name in home
    sub = XDG_KEY_MAP.get(canonical_key, canonical_key.capitalize())
    return Path.home() / sub


def resolve_folder_path(folder: dict) -> Path | None:
    """Resolve local path for a folder entry, using xdg_key if present."""
    if not isinstance(folder, dict):
        return None
    xdg_key = folder.get("xdg_key")
    if not xdg_key and folder.get("id") in FOLDER_ID_TO_XDG:
        xdg_key = FOLDER_ID_TO_XDG[folder["id"]]
    if xdg_key:
        return resolve_xdg_user_dir(xdg_key)
    path_val = folder.get("path")
    if path_val:
        return Path(path_val).expanduser().resolve()
    return None


def format_bytes(num_bytes: int | float | None) -> str:
    """Human-readable byte size."""
    if num_bytes is None:
        return "0 B"
    val = float(num_bytes)
    for unit in ["B", "KB", "MB", "GB", "TB", "PB"]:
        if val < 1024.0 or unit == "PB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} PB"


def format_duration(seconds: float | None) -> str:
    """Format duration in seconds."""
    if seconds is None or seconds < 0:
        return "Calculating…"
    secs = int(seconds)
    if secs < 60:
        return f"{secs}s"
    mins = secs // 60
    rem_secs = secs % 60
    if mins < 60:
        return f"{mins}m {rem_secs}s"
    hours = mins // 60
    rem_mins = mins % 60
    return f"{hours}h {rem_mins}m"


def has_battery() -> bool:
    """Check if the device has a battery."""
    power_dir = Path("/sys/class/power_supply")
    if not power_dir.is_dir():
        return False
    for supply in power_dir.iterdir():
        type_file = supply / "type"
        if type_file.is_file():
            try:
                if type_file.read_text().strip().lower() == "battery":
                    return True
            except OSError:
                pass
    return False


def is_on_ac_power() -> bool:
    """Check if device is connected to AC power."""
    power_dir = Path("/sys/class/power_supply")
    if not power_dir.is_dir():
        return True
    ac_found = False
    for supply in power_dir.iterdir():
        type_file = supply / "type"
        online_file = supply / "online"
        status_file = supply / "status"
        if type_file.is_file():
            try:
                stype = type_file.read_text().strip().lower()
                if stype in ("mains", "ac"):
                    ac_found = True
                    if online_file.is_file() and online_file.read_text().strip() == "1":
                        return True
                elif stype == "battery":
                    if status_file.is_file():
                        status = status_file.read_text().strip().lower()
                        if status in ("charging", "full", "not charging"):
                            return True
            except OSError:
                pass
    return not ac_found  # If no battery found, it's a desktop on mains


def default_folder_name() -> str:
    """Compute default backup folder name."""
    try:
        machine_info = Path("/etc/machine-info")
        if machine_info.is_file():
            for line in machine_info.read_text().splitlines():
                if line.startswith("PRETTY_HOSTNAME="):
                    name = line.split("=", 1)[1].strip('"\'; ')
                    if name:
                        return name
    except OSError:
        pass
    if has_battery():
        return "My Laptop"
    return "My Computer"


def redact_secrets(text: str) -> str:
    """Redact sensitive credentials, OAuth tokens, and passwords from logs."""
    if not text:
        return ""
    # Google OAuth token
    text = re.sub(r'ya29\.[a-zA-Z0-9_\-]+', '[REDACTED_TOKEN]', text)
    # Bearer tokens
    text = re.sub(r'(Bearer\s+)[a-zA-Z0-9_\-\.]+', r'\1[REDACTED_BEARER]', text, flags=re.I)
    # Passwords in URLs
    text = re.sub(r'(://[^:]+:)[^@]+(@)', r'\1[REDACTED_PASSWORD]\2', text)
    # Key-value password fields
    text = re.sub(r'((?:password|pass|secret|client_secret|access_key|token)\s*[:=]\s*)([^\s,"]+)', r'\1[REDACTED]', text, flags=re.I)
    return text


def is_keyring_active() -> bool:
    """Check if Secret Service keyring is available."""
    if not shutil.which("secret-tool"):
        return False
    try:
        subprocess.run(["secret-tool", "lookup", "service", "kanso-backup", "user", "default"],
                       capture_output=True, timeout=2)
        return True
    except Exception:
        return False


def get_config_password() -> str:
    """Retrieve or generate the encryption password for rclone.conf."""
    state_dir = get_state_dir()
    config_dir = get_config_dir()
    key_file = get_key_file()

    state_dir.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)
    try:
        state_dir.chmod(0o700)
        config_dir.chmod(0o700)
    except OSError:
        pass

    # 1. Try Secret Service keyring via secret-tool
    if shutil.which("secret-tool"):
        try:
            res = subprocess.run(
                ["secret-tool", "lookup", "service", "kanso-backup", "user", "default"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if res.returncode == 0 and res.stdout.strip():
                # If key was found in keyring and fallback file still lingers, clean it up
                if key_file.exists():
                    try:
                        key_file.unlink()
                    except OSError:
                        pass
                return res.stdout.strip()
        except Exception:
            pass

    # 2. Check local key_file (0600 fallback)
    if key_file.is_file():
        try:
            val = key_file.read_text().strip()
            if val:
                # If keyring is available now, migrate key to keyring and remove fallback file
                if shutil.which("secret-tool"):
                    try:
                        proc = subprocess.run(
                            ["secret-tool", "store", "--label=Backup Configuration Key", "service", "kanso-backup", "user", "default"],
                            input=val,
                            text=True,
                            capture_output=True,
                            timeout=4,
                        )
                        if proc.returncode == 0:
                            try:
                                key_file.unlink()
                            except OSError:
                                pass
                    except Exception:
                        pass
                return val
        except OSError:
            pass

    # 3. Generate new key
    new_key = secrets.token_hex(24)

    # Store in keyring if possible
    saved_in_keyring = False
    if shutil.which("secret-tool"):
        try:
            proc = subprocess.run(
                ["secret-tool", "store", "--label=Backup Configuration Key", "service", "kanso-backup", "user", "default"],
                input=new_key,
                text=True,
                capture_output=True,
                timeout=4,
            )
            if proc.returncode == 0:
                saved_in_keyring = True
        except Exception:
            saved_in_keyring = False

    # Only fall back to key_file if Secret Service was unavailable
    if not saved_in_keyring:
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
            mode = 0o600
            fd = os.open(str(key_file), flags, mode)
            with os.fdopen(fd, 'w') as f:
                f.write(new_key + '\n')
            sys.stderr.write("Warning: System keyring unavailable; falling back to 0600 config.key.\n")
        except OSError:
            pass
    else:
        # Keyring storage succeeded; ensure no plaintext fallback key lingers
        if key_file.exists():
            try:
                key_file.unlink()
            except OSError:
                pass

    return new_key


def get_password_command() -> str:
    """Command passed to rclone to retrieve config encryption password."""
    return shlex.join([sys.executable, str(Path(__file__).resolve()), 'get-config-password'])


def ensure_rclone_config_encrypted() -> None:
    """Ensure rclone.conf exists with 0600 permissions and is encrypted at rest."""
    config_dir = get_config_dir()
    rclone_conf = get_rclone_config()
    config_dir.mkdir(parents=True, exist_ok=True)
    try:
        config_dir.chmod(0o700)
    except OSError:
        pass

    pass_cmd = get_password_command()
    env = os.environ.copy()
    env["RCLONE_PASSWORD_COMMAND"] = pass_cmd

    if not rclone_conf.exists():
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(str(rclone_conf), flags, 0o600)
        os.close(fd)
        subprocess.run(
            ["rclone", "--config", str(rclone_conf), "config", "encryption", "set"],
            env=env,
            capture_output=True,
            timeout=10,
        )
        return

    # Check if already encrypted
    check = subprocess.run(
        ["rclone", "--config", str(rclone_conf), "config", "encryption", "check"],
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if check.returncode != 0 and "not encrypted" in (check.stderr + check.stdout).lower():
        subprocess.run(
            ["rclone", "--config", str(rclone_conf), "config", "encryption", "set"],
            env=env,
            capture_output=True,
            timeout=10,
        )


def run_rclone(args: list[str], env_extra: dict | None = None, timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    """Execute rclone with dedicated configuration, keyring password, and timeout."""
    if not shutil.which("rclone"):
        raise RuntimeError("rclone is not installed. Please install rclone via pacman.")

    ensure_rclone_config_encrypted()

    env = os.environ.copy()
    env["RCLONE_PASSWORD_COMMAND"] = get_password_command()
    if env_extra:
        env.update(env_extra)

    cmd = ["rclone", "--config", str(get_rclone_config())] + args
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)
    return res


def list_remotes() -> list[str]:
    """Return all configured rclone remote names from dedicated and user configs."""
    if not shutil.which("rclone"):
        return []
    remotes: set[str] = set()
    # 1. Dedicated config
    try:
        res = run_rclone(["listremotes"], timeout=5)
        if res.returncode == 0:
            for r in res.stdout.splitlines():
                clean_name = r.strip().rstrip(":")
                if clean_name:
                    remotes.add(clean_name)
    except Exception:
        pass
    # 2. Standard user config (~/.config/rclone/rclone.conf) if present
    try:
        user_cfg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "rclone" / "rclone.conf"
        if user_cfg.is_file():
            res_user = subprocess.run(["rclone", "listremotes"], capture_output=True, text=True, timeout=5)
            if res_user.returncode == 0:
                for r in res_user.stdout.splitlines():
                    clean_name = r.strip().rstrip(":")
                    if clean_name:
                        remotes.add(clean_name)
    except Exception:
        pass
    return sorted(remotes)


def signed_in_drive_remotes() -> list[str]:
    """Find saved OAuth grants without querying Google or loading unredacted tokens."""
    names = set()
    user_config = get_config_dir().with_name('rclone') / 'rclone.conf'
    for config in (get_rclone_config(), user_config):
        if not config.is_file():
            continue
        try:
            if config == get_rclone_config():
                result = run_rclone(['config', 'redacted', '--ask-password=false'], timeout=5)
            else:
                result = subprocess.run(['rclone', '--config', str(config), 'config', 'redacted',
                                         '--ask-password=false'], capture_output=True, text=True, timeout=5)
            if result.returncode:
                continue
            parsed = ConfigParser(interpolation=None)
            parsed.read_string(result.stdout)
            names.update(name for name in parsed.sections()
                         if parsed.get(name, 'type', fallback='') == 'drive'
                         and parsed.get(name, 'token', fallback='').strip())
        except (ConfigError, OSError, RuntimeError, subprocess.TimeoutExpired):
            continue
    return sorted(names)


def drive_pacing(prefs: dict) -> dict[str, str]:
    if prefs.get('provider_type') == 'drive' or (
        prefs.get('provider_type') == 'existing' and prefs.get('remote_name') in signed_in_drive_remotes()
    ):
        return {'RCLONE_TPSLIMIT': '4', 'RCLONE_TPSLIMIT_BURST': '1',
                'RCLONE_DRIVE_PACER_MIN_SLEEP': '250ms', 'RCLONE_DRIVE_PACER_BURST': '1',
                'RCLONE_DRIVE_CHUNK_SIZE': '32Mi'}
    return {}


DRIVE_TRANSFER_LOG = {'RCLONE_LOG_LEVEL': 'DEBUG', 'RCLONE_USE_JSON_LOG': 'true'}


def request_limited(message: bytes) -> bool:
    return bool(re.search(rb'ratelimitexceeded|rate_limit_exceeded|rate limit exceeded|'
                          rb'too many requests|(?:error|status(?: code)?)[: ]+429\b',
                          message, re.IGNORECASE))


def recently_limited(record: dict) -> bool:
    return time.time() - record.get('rate_limited_at', 0) < 30


def retry_transfer(command, env, log_path, lock_fd, record, save, pause_requested, collect=None):
    """Wait out a Drive quota refusal before restarting an interrupted copy or backup."""
    for delay in (10, 30, 0):
        if pause_requested():
            save(status='pausing', retry_at=0)
            return 1
        save(rate_limited_at=0, retry_at=0)
        code = monitor_transfer(command, env, log_path, lock_fd, record, save, pause_requested, collect)
        if (not delay or code not in {1, 5, 6, 7} or record['status'] == 'pausing' or record.get('snapshot')
                or not recently_limited(record)):
            return code
        delay += random.uniform(0, 1)
        save(retry_at=time.time() + delay)
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline and not pause_requested():
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))


def monitor_transfer(command, env, log_path, lock_fd, record, save, pause_requested, collect=None):
    """Keep normal diagnostics and turn Drive quota retries into job status."""
    with log_path.open('ab') as log, selectors.DefaultSelector() as selector:
        def diagnostic(line):
            payload = line.removeprefix(b'rclone: ')
            message = line
            debug = False
            if payload.startswith(b'{'):
                try:
                    event = json.loads(payload)
                except ValueError:
                    event = None
                if isinstance(event, dict) and isinstance(event.get('msg'), str):
                    message = event['msg'].encode()
                    debug = event.get('level') == 'debug'
            if request_limited(message) and time.time() - record.get('rate_limited_at', 0) >= 1:
                save(rate_limited_at=time.time())
            if not debug:
                log.write(line + b'\n')
                log.flush()

        with subprocess.Popen(command, env=env, stdout=subprocess.PIPE if collect else log,
                              stderr=subprocess.PIPE, pass_fds=(lock_fd,)) as process:
            selector.register(process.stderr, selectors.EVENT_READ, diagnostic)
            if collect:
                selector.register(process.stdout, selectors.EVENT_READ, collect)
            remainders = {}
            while selector.get_map() or process.poll() is None:
                if process.poll() is None and record['status'] != 'pausing' and pause_requested():
                    try:
                        process.send_signal(signal.SIGINT)
                    except PermissionError:
                        if not record.get('authorization_pending'):
                            raise
                    else:
                        save(status='pausing')
                for key, _ in selector.select(0.25):
                    chunk = os.read(key.fd, 64 * 1024)
                    pending = remainders.pop(key.fd, b'')
                    if not chunk:
                        selector.unregister(key.fileobj)
                        if pending:
                            key.data(pending)
                        continue
                    *lines, remainders[key.fd] = (pending + chunk).split(b'\n')
                    for line in lines:
                        key.data(line)
            return process.wait()


def drive_folder_url(target: str, on_retry=None) -> str:
    """Look up a private browser URL without changing the Drive folder's sharing."""
    parent, name = target.rsplit('/', 1)
    missing = 'This backup folder will appear in Google Drive after the first upload starts.'
    args = ['lsjson', '--dirs-only', '--ask-password=false', '--low-level-retries', '2',
            '--retries', '1', '--contimeout', '5s', '--timeout', '8s', '--', parent]
    for delay in (2, 5, 10, 0):
        try:
            result = run_rclone(args, timeout=16)
        except subprocess.TimeoutExpired:
            reason = 'timeout'
            error = 'Google Drive took too long to respond after retrying. Try opening the folder again.'
        else:
            if not result.returncode:
                break
            if request_limited(result.stderr.encode()):
                reason = 'quota'
                error = 'Google Drive is still limiting requests after retrying. Try again in a minute.'
            elif result.returncode in {3, 4}:
                raise RuntimeError(missing)
            elif re.search(r'invalid_grant|invalid_client|unauthorized|reconnect', result.stderr, re.IGNORECASE):
                raise RuntimeError('Google Drive needs you to reconnect under Cloud storage.')
            else:
                raise RuntimeError('Could not open the folder. Check the Google Drive connection and try again.')
        if not delay:
            raise RuntimeError(error)
        if on_retry:
            on_retry(reason)
        time.sleep(delay + random.uniform(0, 0.5))
    try:
        items = json.loads(result.stdout)
        if not isinstance(items, list):
            raise ValueError
    except ValueError as exc:
        raise RuntimeError('Google Drive did not return a folder list. Try again.') from exc
    matches = [item for item in items if isinstance(item, dict) and item.get('Name') == name and item.get('IsDir')]
    if not matches:
        raise RuntimeError(missing)
    if len(matches) > 1:
        raise RuntimeError(f'Google Drive has more than one folder named {name} in this backup location.')
    identifier = matches[0].get('ID')
    folder_id = identifier.split('\t', 1)[0] if isinstance(identifier, str) else ''
    if not re.fullmatch(r'[A-Za-z0-9_-]+', folder_id):
        raise RuntimeError('Google Drive did not return a link for this folder.')
    return f'https://drive.google.com/drive/folders/{folder_id}'


def import_existing_remote(remote_name: str) -> bool:
    """Import a remote section from standard user rclone config into dedicated encrypted config."""
    clean_name = remote_name.strip().rstrip(":")
    if not clean_name or not shutil.which("rclone"):
        return False

    ensure_rclone_config_encrypted()

    # 1. Check if already configured in dedicated config
    try:
        check = run_rclone(["config", "show", clean_name], timeout=5)
        if check.returncode == 0 and f"[{clean_name}]" in check.stdout:
            return True
    except Exception:
        pass

    # 2. Extract section from standard user config
    try:
        user_res = subprocess.run(["rclone", "config", "show", clean_name], capture_output=True, text=True, timeout=5)
        if user_res.returncode != 0 or not user_res.stdout.strip():
            return False
        section = user_res.stdout.strip()
    except Exception:
        return False

    # 3. Decrypt dedicated config, append section, re-encrypt
    try:
        run_rclone(["config", "encryption", "remove"], timeout=10)
        try:
            rclone_conf = get_rclone_config()
            current = rclone_conf.read_text()
            if f"[{clean_name}]" not in current:
                rclone_conf.write_text(current.rstrip() + "\n\n" + section + "\n")
        finally:
            run_rclone(["config", "encryption", "set"], timeout=10)
        return True
    except Exception:
        return False


def import_drive_connection(source: Path, remote_name: str) -> None:
    """Copy one saved Drive connection into Backup's encrypted configuration."""
    result = subprocess.run(['rclone', '--config', str(source), '--ask-password=false',
                             'config', 'show', remote_name], capture_output=True, text=True, timeout=10)
    incoming = ConfigParser(interpolation=None)
    if result.returncode or not result.stdout.strip():
        raise RuntimeError('The saved Google Drive connection could not be opened.')
    try:
        incoming.read_string(result.stdout)
    except ConfigError:
        raise RuntimeError('The saved Google Drive connection could not be read.') from None
    if incoming.get(remote_name, 'type', fallback='') != 'drive' or not incoming.has_option(remote_name, 'token'):
        raise RuntimeError('The saved connection has no Google Drive authorization.')

    result = run_rclone(['config', 'show'], timeout=10)
    if result.returncode:
        raise RuntimeError('Backup could not open its cloud connections.')
    current = ConfigParser(interpolation=None)
    try:
        current.read_string(result.stdout)
    except ConfigError:
        raise RuntimeError('Backup could not read its cloud connections.') from None
    if current.has_section(remote_name):
        if current.get(remote_name, 'type', fallback='') != 'drive':
            raise RuntimeError('Backup already uses that connection name.')
        return
    current[remote_name] = dict(incoming[remote_name])

    destination = get_rclone_config()
    env = {**os.environ, 'RCLONE_PASSWORD_COMMAND': get_password_command()}
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        candidate = Path(staging) / 'rclone.conf'
        with candidate.open('w', encoding='utf-8') as output:
            current.write(output)
        candidate.chmod(0o600)
        command = ['rclone', '--config', str(candidate), 'config', 'encryption']
        for action in ('set', 'check'):
            result = subprocess.run([*command, action], env=env, capture_output=True, timeout=10)
            if result.returncode:
                raise RuntimeError('Backup could not protect the imported connection.')
        candidate.replace(destination)


def local_alias_directory(prefs: dict) -> Path | None:
    if prefs.get('provider_type') not in {'alias', 'existing'}:
        return None
    remote = prefs['remote_name']
    result = run_rclone(['config', 'show', remote], timeout=10)
    if result.returncode:
        raise RuntimeError('The backup destination could not be read.')
    config = ConfigParser(interpolation=None)
    try:
        config.read_string(result.stdout)
    except ConfigError:
        raise RuntimeError('The backup destination could not be read.') from None
    path = Path(config.get(remote, 'remote', fallback=''))
    if config.get(remote, 'type', fallback='') == 'alias' and path.is_absolute():
        return path.resolve() / (prefs.get('folder_name') or default_folder_name())
    return None


def get_remote_quota(remote_name: str) -> dict | None:
    """Query storage quota for a remote via rclone about."""
    if not remote_name:
        return None
    try:
        res = run_rclone(["about", f"{remote_name}:", "--json"], timeout=8)
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            total = data.get("total", 0)
            used = data.get("used", 0)
            free = data.get("free", 0)
            pct = (used / total * 100.0) if total > 0 else 0.0
            return {
                "total": total,
                "used": used,
                "free": free,
                "percent": min(100.0, max(0.0, pct)),
                "total_str": format_bytes(total),
                "used_str": format_bytes(used),
                "free_str": format_bytes(free),
            }
    except Exception:
        pass
    return None


def get_remote_user(remote_name: str) -> str:
    """Retrieve logged in user email or display name. Never returns the internal remote name."""
    if not remote_name:
        return ""
    clean_remote = remote_name.strip().rstrip(":")
    # 1. Try rclone config userinfo
    try:
        res = run_rclone(["config", "userinfo", f"{clean_remote}:", "--json"], timeout=6)
        if res.returncode == 0 and res.stdout.strip():
            info = json.loads(res.stdout)
            for k in ("email", "mail", "user", "name", "id"):
                val = info.get(k)
                if val and str(val).strip() and str(val).strip().lower() != clean_remote.lower():
                    return str(val).strip()
    except Exception:
        pass
    # 2. Try rclone about
    try:
        res = run_rclone(["about", f"{clean_remote}:", "--json"], timeout=6)
        if res.returncode == 0 and res.stdout.strip():
            info = json.loads(res.stdout)
            for k in ("email", "mail", "user", "name"):
                val = info.get(k)
                if val and str(val).strip() and str(val).strip().lower() != clean_remote.lower():
                    return str(val).strip()
    except Exception:
        pass
    return ""


def calculate_folder_size(path_str: str) -> tuple[int | None, str]:
    """Calculate directory size on disk."""
    p = Path(path_str).expanduser()
    if not p.exists():
        return 0, "Missing"
    try:
        res = subprocess.run(["du", "-sb", str(p)], capture_output=True, text=True, timeout=4)
        if res.returncode == 0 and res.stdout.strip():
            val = int(res.stdout.split()[0])
            return val, format_bytes(val)
    except Exception:
        pass
    return None, "Scanning…"


def generate_filter_file(smart_exclusions: bool, custom_exclusions: list[str], target_file: Path | None = None) -> Path:
    """Write sanitized filter rules to filter_rules.txt."""
    dest = target_file or get_filter_file()
    dest.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Automated Backup filter rules", "# Hard security exclusions (always active)"]
    for pattern in HARD_EXCLUSIONS:
        lines.append(f"- {pattern}")
    if smart_exclusions:
        lines.append("\n# Smart developer and build exclusions")
        for pattern in SMART_EXCLUSIONS:
            lines.append(f"- {pattern}")
    if custom_exclusions:
        lines.append("\n# Custom user exclusions")
        for pattern in custom_exclusions:
            p = pattern.strip()
            if p:
                lines.append(f"- {p}")
    lines.append("\n# Include remaining files")
    lines.append("+ **")

    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def get_existing_crypt_recovery_key(crypt_remote: str) -> str | None:
    """Retrieve decrypted recovery key from existing crypt remote in rclone config."""
    try:
        res = run_rclone(["config", "dump"], timeout=8)
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            remote_info = data.get(crypt_remote, {})
            obscured = remote_info.get("password")
            if obscured:
                proc = subprocess.run(["rclone", "reveal", obscured], capture_output=True, text=True, timeout=5)
                if proc.returncode == 0 and proc.stdout.strip():
                    return proc.stdout.strip()
    except Exception:
        pass
    return None


def setup_crypt_remote(base_remote: str, folder_name: str, passphrase: str | None = None) -> tuple[str, str]:
    """Configure an rclone crypt remote for end-to-end encryption.
    If already configured and passphrase is None, retrieves existing recovery key.
    Returns (crypt_remote_name, plaintext_recovery_key)."""
    crypt_remote = f"{base_remote}-crypt"

    # If already configured and no new passphrase requested, preserve existing key
    if not passphrase and crypt_remote in list_remotes():
        existing_key = get_existing_crypt_recovery_key(crypt_remote)
        if existing_key:
            return crypt_remote, existing_key

    recovery_key = passphrase.strip() if passphrase else secrets.token_hex(16)

    # Obscure password via STDIN to avoid exposing secret in command argv
    obs_res = subprocess.run(
        ["rclone", "obscure", "-"],
        input=recovery_key + "\n",
        capture_output=True,
        text=True,
        check=True,
    )
    obscured = obs_res.stdout.strip()

    cloud_dest = f"{base_remote}:{folder_name} (encrypted)"
    args = [
        "config", "create", crypt_remote, "crypt",
        f"remote={cloud_dest}",
        "filename_encryption=standard",
        "directory_name_encryption=true",
        f"password={obscured}",
    ]
    res = run_rclone(args, timeout=10)
    if res.returncode != 0:
        raise RuntimeError(f"Failed to configure encryption: {redact_secrets(res.stderr)}")

    # Store in keyring if secret-tool is available
    if shutil.which("secret-tool"):
        try:
            subprocess.run(
                ["secret-tool", "store", "--label=Backup Recovery Key", "service", "kanso-backup-recovery", "user", crypt_remote],
                input=recovery_key,
                text=True,
                capture_output=True,
                timeout=4,
            )
        except Exception:
            pass

    return crypt_remote, recovery_key


def generate_recovery_kit_text(folder_name: str, recovery_key: str, provider_name: str) -> str:
    """Generate the plain-language recovery kit text."""
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    return f"""================================================================================
BACKUP END-TO-END ENCRYPTION RECOVERY KIT
================================================================================
Keep this document safe and private. If you lose access to this computer,
you will need this recovery key to decrypt and restore your encrypted files.
No one—not even the operating system developers—can recover encrypted files
without this key.

Backup Device Name:    {folder_name}
Cloud Storage Service: {provider_name}
Generated On:          {date_str}

RECOVERY KEY:
{recovery_key}

--------------------------------------------------------------------------------
HOW TO RESTORE ON A NEW COMPUTER:
--------------------------------------------------------------------------------
1. In Settings → Backup, select "Restore from existing cloud backup".
2. Connect your {provider_name} account.
3. When prompted, enter the recovery key shown above.
4. Your files will be restored safely to ~/Restored files/.

Or restore from the command line using standard rclone:
  rclone config create backup-crypt crypt remote="{provider_name}:{folder_name} (encrypted)" password="..."
  rclone copy backup-crypt: ~/Restored_Files/
================================================================================
"""


def check_source_safety(source_path: Path, remote_dest: str) -> tuple[bool, str]:
    """Safety pre-flight: ensure local source is not empty/missing when remote has files."""
    has_local_content = False
    if source_path.exists():
        try:
            for item in source_path.iterdir():
                has_local_content = True
                break
        except OSError:
            pass

    if not has_local_content:
        # Check if remote has files
        try:
            res = run_rclone(["lsf", remote_dest, "--max-depth", "1"], timeout=8)
            if res.returncode == 0 and res.stdout.strip():
                return False, f"Local directory '{source_path.name}' is missing or empty, but remote copy contains files. Backup paused to prevent accidental data loss."
        except Exception:
            pass
    return True, "OK"


class BackupRunner:
    """Executes a single backup run with status, progress reporting, and cancellation."""
    def __init__(self, prefs: dict):
        self.prefs = prefs
        self.cancel_requested = False
        self.current_proc: subprocess.Popen | None = None
        self.lock_handle = None

    def cancel(self) -> None:
        """Cancel ongoing backup."""
        self.cancel_requested = True
        if self.current_proc and self.current_proc.poll() is None:
            try:
                self.current_proc.terminate()
            except OSError:
                pass

    def run(self, scheduled: bool = False, progress_callback=None, log_callback=None) -> tuple[bool, str]:
        """Execute the backup run."""
        get_state_dir().mkdir(parents=True, exist_ok=True)
        get_config_dir().mkdir(parents=True, exist_ok=True)

        # Acquire lock
        self.lock_handle = open(get_lock_file(), "a")
        try:
            fcntl.flock(self.lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            msg = "Another backup operation is currently in progress."
            if log_callback:
                log_callback(msg)
            return False, msg

        try:
            return self._execute(scheduled, progress_callback, log_callback)
        finally:
            try:
                fcntl.flock(self.lock_handle, fcntl.LOCK_UN)
                self.lock_handle.close()
            except Exception:
                pass

    def _execute(self, scheduled: bool, progress_callback, log_callback) -> tuple[bool, str]:
        if scheduled and self.prefs.get("only_on_ac", True) and not is_on_ac_power():
            msg = "Scheduled backup skipped: running on battery power."
            if log_callback:
                log_callback(msg)
            return True, msg

        remote_name = self.prefs.get("remote_name")
        folder_name = self.prefs.get("folder_name") or default_folder_name()
        if not remote_name:
            return False, "Cloud storage provider is not configured."

        folders = [f for f in self.prefs.get("folders", []) if f.get("enabled", True)]
        if not folders:
            return False, "No folders selected for backup."

        smart_excl = self.prefs.get("smart_exclusions", True)
        custom_excl = self.prefs.get("custom_exclusions", [])
        filter_file = generate_filter_file(smart_excl, custom_excl)

        archive_history = self.prefs.get("archive_history", True)
        today_stamp = datetime.now().strftime("%Y-%m-%d")

        # Save state: running
        self._record_state({
            "status": "running",
            "progress": 0,
            "speed": "",
            "eta": "",
            "current_file": "",
            "summary": "Starting backup…",
            "error": "",
        })

        total_folders = len(folders)
        overall_start = time.time()
        any_failed = False
        last_error = ""

        # Pre-create crypt remote if any folder needs encryption
        crypt_needed = any(f.get("encrypt", False) for f in folders)
        crypt_remote = f"{remote_name}-crypt"
        if crypt_needed and crypt_remote not in list_remotes():
            setup_crypt_remote(remote_name, folder_name)

        pass_cmd = get_password_command()
        env = os.environ.copy()
        env["RCLONE_PASSWORD_COMMAND"] = pass_cmd

        # Pre-flight quota check
        total_estimated_bytes = 0
        for f in folders:
            resolved = resolve_folder_path(f)
            if resolved:
                sz, _ = calculate_folder_size(resolved)
                if sz:
                    total_estimated_bytes += sz

        quota = get_remote_quota(remote_name)
        if quota and quota.get("free") is not None and quota["free"] > 0:
            if total_estimated_bytes > quota["free"]:
                quota_warning = (
                    f"Warning: Estimated backup size ({format_bytes(total_estimated_bytes)}) "
                    f"exceeds available cloud storage ({quota['free_str']} free)."
                )
                if log_callback:
                    log_callback(quota_warning)
                self._record_state({"warning": quota_warning})

        for idx, folder in enumerate(folders, 1):
            if self.cancel_requested:
                self._record_state({"status": "cancelled", "summary": "Backup cancelled by user."})
                return False, "Cancelled by user"

            src_path = resolve_folder_path(folder)
            if not src_path or not src_path.exists():
                if log_callback and src_path:
                    log_callback(f"Skipping missing directory: {src_path}")
                continue

            sub_name = folder.get("cloud_name") or src_path.name
            is_encrypted = folder.get("encrypt", False)

            if is_encrypted:
                dest_target = f"{crypt_remote}:{sub_name}"
                archive_target = f"{crypt_remote}:(previous versions)/{today_stamp}/{sub_name}"
            else:
                dest_target = f"{remote_name}:{folder_name}/{sub_name}"
                archive_target = f"{remote_name}:{folder_name} (previous versions)/{today_stamp}/{sub_name}"

            # Safety check
            safe, reason = check_source_safety(src_path, dest_target)
            if not safe:
                last_error = reason
                any_failed = True
                if log_callback:
                    log_callback(f"Warning: {reason}")
                continue

            cmd = [
                "rclone", "--config", str(get_rclone_config()),
                "sync", str(src_path), dest_target,
                "--use-json-log",
                "--stats", "500ms",
                "--stats-log-level", "NOTICE",
                "--filter-from", str(filter_file),
                "--transfers", "4",
                "--checkers", "8",
            ]
            if archive_history:
                cmd.extend(["--backup-dir", archive_target])

            try:
                self.current_proc = subprocess.Popen(
                    cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
                )
                if self.current_proc.stdout:
                    for line in self.current_proc.stdout:
                        if self.cancel_requested:
                            self.current_proc.terminate()
                            break
                        line_str = line.strip()
                        if not line_str:
                            continue
                        try:
                            data = json.loads(line_str)
                            if "stats" in data:
                                st = data["stats"]
                                bytes_done = st.get("bytes", 0)
                                total_bytes = st.get("totalBytes", 0)
                                speed = st.get("speed", 0)
                                eta = st.get("eta")
                                transferring = st.get("transferring", [])
                                cur_file = transferring[0].get("name", "") if transferring else ""
                                pct = (bytes_done / total_bytes * 100.0) if total_bytes > 0 else 0.0

                                payload = {
                                    "status": "running",
                                    "folder_name": folder["name"],
                                    "folder_index": idx,
                                    "total_folders": total_folders,
                                    "progress": round(min(100.0, max(0.0, pct)), 1),
                                    "bytes_done": bytes_done,
                                    "total_bytes": total_bytes,
                                    "speed": f"{format_bytes(speed)}/s" if speed else "",
                                    "eta": format_duration(eta) if eta is not None else "",
                                    "current_file": cur_file,
                                }
                                self._record_state(payload)
                                if progress_callback:
                                    progress_callback(payload)
                        except json.JSONDecodeError:
                            pass
                self.current_proc.wait()
                if self.current_proc.returncode != 0 and not self.cancel_requested:
                    last_error = f"Sync for {folder['name']} exited with code {self.current_proc.returncode}"
                    any_failed = True
                elif not self.cancel_requested:
                    # Sync succeeded! If folder switched between encrypted and unencrypted,
                    # purge the old copy in the alternate mode after successful upload.
                    old_target = f"{remote_name}:{folder_name}/{sub_name}" if is_encrypted else f"{crypt_remote}:{sub_name}"
                    try:
                        chk = run_rclone(["lsf", old_target, "--max-depth", "1"], timeout=8)
                        if chk.returncode == 0 and chk.stdout.strip():
                            if log_callback:
                                log_callback(f"Cleaning up previous cloud copy for {sub_name} after successful mode change…")
                            run_rclone(["purge", old_target], timeout=30)
                    except Exception:
                        pass
            except Exception as e:
                last_error = str(e)
                any_failed = True

        if self.cancel_requested:
            self._record_state({"status": "cancelled", "summary": "Backup cancelled."})
            return False, "Backup cancelled"

        # Retention pruning of previous versions
        retention = self.prefs.get("retention_days", 90)
        if retention > 0:
            try:
                unenc_archive = f"{remote_name}:{folder_name} (previous versions)"
                run_rclone(["delete", unenc_archive, "--min-age", f"{retention}d"], timeout=30)
                run_rclone(["rmdirs", unenc_archive, "--leave-root"], timeout=15)
                if crypt_needed:
                    enc_archive = f"{crypt_remote}:(previous versions)"
                    run_rclone(["delete", enc_archive, "--min-age", f"{retention}d"], timeout=30)
                    run_rclone(["rmdirs", enc_archive, "--leave-root"], timeout=15)
            except Exception:
                pass

        elapsed = time.time() - overall_start
        if any_failed:
            summary = f"Completed with warnings ({last_error})"
            self._record_state({
                "status": "failed",
                "last_run": datetime.now(timezone.utc).isoformat(),
                "summary": summary,
                "error": last_error,
            })
            self._notify("Backup Error", last_error, critical=True)
            return False, summary

        summary = f"Up to date · completed in {format_duration(elapsed)}"
        state_data = self._read_state()
        first_success = not state_data.get("first_success_notified", False)

        self._record_state({
            "status": "success",
            "last_run": datetime.now(timezone.utc).isoformat(),
            "summary": summary,
            "error": "",
            "first_success_notified": True,
        })

        if first_success:
            self._notify("Backup Complete", "Your files are safely backed up to the cloud.")

        if log_callback:
            log_callback(summary)
        return True, summary

    def _read_state(self) -> dict:
        state_file = get_state_file()
        if state_file.is_file():
            try:
                return json.loads(state_file.read_text())
            except Exception:
                pass
        return {}

    def _record_state(self, updates: dict) -> None:
        current = self._read_state()
        current.update(updates)
        try:
            state_file = get_state_file()
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
            fd = os.open(str(state_file), flags, 0o600)
            with os.fdopen(fd, 'w') as f:
                json.dump(current, f, indent=2)
        except OSError:
            pass

    def _notify(self, title: str, body: str, critical: bool = False) -> None:
        """Send desktop notification via notify-send."""
        if shutil.which("notify-send"):
            try:
                cmd = ["notify-send", title, body, "-i", "emblem-synchronizing-symbolic"]
                if critical:
                    cmd.extend(["-u", "critical"])
                subprocess.run(cmd, timeout=3, capture_output=True)
            except Exception:
                pass


def restore(remote_source: str, dest_dir: Path | None = None) -> tuple[bool, str]:
    """Restore backed-up files from remote into local destination."""
    if not remote_source:
        return False, "No remote source specified."
    if dest_dir is None:
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        dest_dir = Path.home() / "Restored files" / stamp
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        dest_dir.chmod(0o700)
    except OSError:
        pass

    res = run_rclone(["copy", remote_source, str(dest_dir), "--progress"], timeout=300)
    if res.returncode != 0:
        return False, f"Restore failed: {redact_secrets(res.stderr)}"
    return True, f"Files successfully restored to {dest_dir}"


def rename_cloud_folder(remote_name: str, old_folder: str, new_folder: str, move_existing: bool) -> tuple[bool, str]:
    """Update cloud destination folder name and optionally move existing files."""
    if not old_folder or not new_folder or old_folder == new_folder:
        return True, "No change"
    if move_existing and remote_name:
        src = f"{remote_name}:{old_folder}"
        dst = f"{remote_name}:{new_folder}"
        res = run_rclone(["moveto", src, dst], timeout=60)
        if res.returncode != 0:
            return False, f"Could not move remote folder: {redact_secrets(res.stderr)}"
        # Also move encrypted folder if present
        src_enc = f"{remote_name}:{old_folder} (encrypted)"
        dst_enc = f"{remote_name}:{new_folder} (encrypted)"
        run_rclone(["moveto", src_enc, dst_enc], timeout=60)
    return True, "Folder renamed"


def main() -> int:
    parser = argparse.ArgumentParser(description="Backup service engine and CLI")
    sub = parser.add_subparsers(dest="action")

    p_run = sub.add_parser("run", help="Run backup synchronization")
    p_run.add_argument("--scheduled", action="store_true", help="Run as scheduled timer job")
    sub.add_parser("run-snapshot", help="Start or resume an encrypted snapshot")
    sub.add_parser("run-atomic", help="Copy the selected items to cloud storage")

    p_status = sub.add_parser("status", help="Show backup status and quota")
    p_status.add_argument("--json", action="store_true", help="Output status as JSON")

    p_restore = sub.add_parser("restore", help="Restore files from cloud backup")
    p_restore.add_argument("source", help="Remote source path (e.g. backup-drive:Documents)")
    p_restore.add_argument("--dest", help="Destination folder (defaults to ~/Restored files/<date>)")

    sub.add_parser("get-config-password", help="Retrieve configuration encryption password")
    sub.add_parser("list-remotes", help="List configured rclone remotes")

    args = parser.parse_args()

    if args.action == "get-config-password":
        sys.stdout.write(get_config_password() + "\n")
        return 0

    if args.action == "list-remotes":
        remotes = list_remotes()
        for r in remotes:
            print(r)
        return 0

    # Load preferences from preferences.json
    import kanso_paths
    prefs_file = kanso_paths.readable_preferences_file()
    prefs = DEFAULTS.copy()
    if prefs_file.is_file():
        try:
            from settings_schema import migrate
            data = migrate(json.loads(prefs_file.read_text()))
            prefs.update(data.get("backup", {}))
        except Exception:
            pass

    if args.action in {'run-atomic', 'run-snapshot'}:
        if not prefs.get('configured') or prefs.get('engine') != 'restic':
            return 1
        if args.action == 'run-atomic':
            from backup_atomic import run as start_transfer
        else:
            from backup_snapshots import run as start_transfer
        indicator = subprocess.Popen([sys.executable, str(Path(__file__).with_name('backup_indicator.py'))],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            start_transfer(prefs)
        finally:
            indicator.terminate()
            indicator.wait()
        return 0

    if args.action == "run":
        if prefs.get("engine") == "restic":
            return 0
        runner = BackupRunner(prefs)
        success, message = runner.run(scheduled=args.scheduled, log_callback=print)
        print(message)
        return 0 if success else 1

    if args.action == "restore":
        dest = Path(args.dest).expanduser().resolve() if args.dest else None
        success, message = restore(args.source, dest)
        print(message)
        return 0 if success else 1

    if args.action == "status":
        state = {}
        state_file = get_state_file()
        if state_file.is_file():
            try:
                state = json.loads(state_file.read_text())
            except Exception:
                pass
        quota = get_remote_quota(prefs.get("remote_name", ""))
        payload = {
            "configured": prefs.get("configured", False),
            "provider": prefs.get("provider", ""),
            "remote_name": prefs.get("remote_name", ""),
            "folder_name": prefs.get("folder_name", "") or default_folder_name(),
            "state": state,
            "quota": quota,
            "on_ac_power": is_on_ac_power(),
            "has_battery": has_battery(),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"Configured: {payload['configured']}")
            account_info = (prefs.get("account_email") or "").strip()
            remote_val = (prefs.get("remote_name") or "").strip().rstrip(":")
            if account_info and account_info.lower() != remote_val.lower():
                print(f"Provider:   {payload['provider']} ({account_info})")
            else:
                print(f"Provider:   {payload['provider']}")
            print(f"Folder:     {payload['folder_name']}")
            print(f"Status:     {state.get('status', 'idle')} ({state.get('summary', 'Never backed up')})")
            if quota:
                print(f"Quota:      {quota['used_str']} used of {quota['total_str']} ({quota['free_str']} free)")
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
