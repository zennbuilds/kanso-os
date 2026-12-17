#!/usr/bin/env python3
"""In-memory clipboard store, secret filtering, and pinned-clip persistence."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import io
import json
import os
import re
import resource
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

PR_SET_DUMPABLE = 4
MAX_SINGLE_ITEM_BYTES = 20 * 1024 * 1024
MAX_PINNED_IMAGE_BYTES = 5 * 1024 * 1024
MAX_PINNED_ITEMS = 100
HISTORY_LIMIT_CHOICES = (25, 50, 100, 200, 500)
AUTO_CLEAR_CHOICES = (0, 15, 30, 45, 60, 120)

DEFAULT_EXCLUDED_APPS = [
    "keepassxc",
    "bitwarden",
    "1password",
    "enpass",
    "ledger",
    "trezor",
    "electrum",
    "exodus",
    "feather",
    "monero",
]

CLIPBOARD_DEFAULTS: dict[str, object] = {
    "persist_history": False,
    "max_entries": 100,
    "max_memory_mb": 64,
    "clear_on_lock": False,
    "filter_secrets": True,
    "auto_clear_secrets_s": 0,
    "excluded_apps": list(DEFAULT_EXCLUDED_APPS),
}

SECRET_REASON_LABELS: dict[str, str] = {
    "private_key": "private key",
    "api_token": "API token",
    "jwt": "JWT token",
    "auth_header": "authorization header",
    "credential_url": "URL with an embedded password",
    "crypto_key": "crypto wallet key",
    "seed_phrase": "recovery seed phrase",
    "env_secret": "secret assignment",
}

SENSITIVE_MIME_TYPES = frozenset({
    "x-kde-passwordmanagerhint",
    "application/x-password",
    "text/x-password",
    "application/x-keepass",
    "application/x-pem-file",
    "application/pkcs8",
})

PRIVATE_WINDOW_TITLE_TOKENS = (
    "private browsing",
    "inprivate",
    "incognito",
    "tor browser",
)

PREFERRED_IMAGE_MIMES = (
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
    "image/bmp",
    "image/tiff",
    "image/avif",
    "image/svg+xml",
)

PREFERRED_TEXT_MIMES = (
    "text/plain;charset=utf-8",
    "text/plain; charset=utf-8",
    "text/plain",
    "UTF8_STRING",
    "STRING",
)

IMAGE_MIME_RE = re.compile(r"\b(image/[a-zA-Z0-9.+-]+)\b")
WEB_LINK_RE = re.compile(r"https?://[^/\s?#]+\S*", re.IGNORECASE)
COLOR_VALUE_RE = re.compile(r"^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$")

# High-confidence secret detectors (tuned for low false positives).
PEM_PRIVATE_KEY_RE = re.compile(
    r"(?:-----BEGIN\s+(?:[A-Z0-9-]+\s+)*(?:PRIVATE|SECRET)\s+(?:SUB)?KEY(?:\s+BLOCK)?-----"
    r"|PuTTY-User-Key-File-[23]:)",
    re.IGNORECASE,
)
API_TOKEN_PATTERNS = (
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bpypi-[A-Za-z0-9_-]{40,}\b"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bhf_[A-Za-z0-9]{30,}\b"),
)
JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
)
AUTH_HEADER_RE = re.compile(
    r"^(?:authorization:\s*)?(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{20,}$",
    re.IGNORECASE,
)
CREDENTIAL_URL_RE = re.compile(
    r"^(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp|amqps)://[^:\s/]+:[^@\s/]{4,}@[^\s]+$",
    re.IGNORECASE,
)
BITCOIN_WIF_RE = re.compile(r"^[5KL][1-9A-HJ-NP-Za-km-z]{50,51}$")
BIP32_PRIV_RE = re.compile(r"^(?:xprv|yprv|zprv|tprv)[1-9A-HJ-NP-Za-km-z]{100,112}$")
NOSTR_NSEC_RE = re.compile(r"^nsec1[023456789acdefghjklmnpqrstuvwxyz]{58}$")
AGE_SECRET_RE = re.compile(r"\bAGE-SECRET-KEY-1[QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L]{58}\b")
EVM_HEX_KEY_RE = re.compile(r"^(?:0x)?([0-9a-fA-F]{64})$")
SOLANA_B58_KEY_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{87,88}$")
ENV_SECRET_RE = re.compile(
    r"^(?:export\s+)?[A-Z0-9_]*(?:SECRET|PASSWORD|PASSWD|PRIVATE_KEY|API_KEY|ACCESS_TOKEN|AUTH_TOKEN|MNEMONIC|SEED_PHRASE)[A-Z0-9_]*\s*=\s*['\"]?([^\s'\"]{8,})['\"]?$",
    re.IGNORECASE,
)
ENV_PLACEHOLDER_RE = re.compile(
    r"^(?:<[^>]+>|\$\{[^}]+\}|your[_-].*|changeme|example|placeholder|xxx+|\*+)$",
    re.IGNORECASE,
)
NUMBERED_WORD_RE = re.compile(r"^(?:\d{1,2}[.):\-]\s*)?([a-z]{3,8})$")
BIP39_WORD_RE = re.compile(r"^[a-z]{3,8}$")


def harden_process_memory() -> bool:
    """Disable core dumps and same-UID ptrace / /proc/pid/mem inspection."""
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (OSError, ValueError):
        pass
    if not sys.platform.startswith("linux"):
        return False
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        return libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False


def default_state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state")) / "kanso"


def default_pins_path(state_dir: Path | None = None) -> Path:
    return (state_dir or default_state_dir()) / "clipboard-pins.json"


def default_history_path(state_dir: Path | None = None) -> Path:
    return (state_dir or default_state_dir()) / "clipboard-history.json"


def parse_excluded_apps(value: object) -> list[str]:
    if isinstance(value, str):
        raw_items = re.split(r"[\n,]+", value)
    elif isinstance(value, (list, tuple)):
        raw_items = value
    else:
        raise ValueError("Excluded apps must be a list of application names.")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, str):
            raise ValueError("Each excluded application name must be text.")
        token = item.strip().casefold()
        if not token:
            continue
        if len(token) > 64 or any(ord(ch) < 32 for ch in token):
            raise ValueError("Excluded application names cannot contain control characters.")
        if token not in seen:
            seen.add(token)
            cleaned.append(token)
        if len(cleaned) > 64:
            raise ValueError("Keep the excluded application list to 64 entries or fewer.")
    return cleaned


def validate_clipboard_settings(raw: dict) -> dict[str, object]:
    """Validate and normalize clipboard settings for tracked preferences."""
    if not isinstance(raw, dict):
        raise ValueError("Clipboard settings must be an object.")
    merged = deepcopy(CLIPBOARD_DEFAULTS)
    for key in merged:
        if key in raw:
            merged[key] = raw[key]

    max_entries = merged["max_entries"]
    if type(max_entries) is not int or not 10 <= max_entries <= 500:
        raise ValueError("Choose a clipboard history limit between 10 and 500 entries.")

    max_memory_mb = merged["max_memory_mb"]
    if type(max_memory_mb) is not int or not 16 <= max_memory_mb <= 512:
        raise ValueError("Choose a clipboard memory limit between 16 and 512 MB.")

    auto_clear = merged["auto_clear_secrets_s"]
    if type(auto_clear) is not int or (auto_clear != 0 and not 10 <= auto_clear <= 300):
        raise ValueError("Choose Off or between 10 and 300 seconds for secret clipboard clearing.")

    merged["persist_history"] = bool(merged["persist_history"])
    merged["clear_on_lock"] = bool(merged["clear_on_lock"])
    merged["filter_secrets"] = bool(merged["filter_secrets"])
    merged["excluded_apps"] = parse_excluded_apps(merged["excluded_apps"])
    return merged


def normalize_clipboard_settings(raw: object) -> dict[str, object]:
    """Best-effort normalization used at runtime when reading preferences."""
    if not isinstance(raw, dict):
        return deepcopy(CLIPBOARD_DEFAULTS)
    result = deepcopy(CLIPBOARD_DEFAULTS)
    if isinstance(raw.get("persist_history"), bool):
        result["persist_history"] = raw["persist_history"]
    if type(raw.get("max_entries")) is int and 10 <= raw["max_entries"] <= 500:
        result["max_entries"] = raw["max_entries"]
    if type(raw.get("max_memory_mb")) is int and 16 <= raw["max_memory_mb"] <= 512:
        result["max_memory_mb"] = raw["max_memory_mb"]
    if isinstance(raw.get("clear_on_lock"), bool):
        result["clear_on_lock"] = raw["clear_on_lock"]
    if isinstance(raw.get("filter_secrets"), bool):
        result["filter_secrets"] = raw["filter_secrets"]
    auto_clear = raw.get("auto_clear_secrets_s")
    if type(auto_clear) is int and (auto_clear == 0 or 10 <= auto_clear <= 300):
        result["auto_clear_secrets_s"] = auto_clear
    if "excluded_apps" in raw:
        try:
            result["excluded_apps"] = parse_excluded_apps(raw["excluded_apps"])
        except ValueError:
            pass
    return result


def parse_color_hex(text: str) -> str | None:
    stripped = text.strip()
    return stripped if COLOR_VALUE_RE.fullmatch(stripped) else None


def detect_mime(payload: bytes, declared_mime: str = "") -> str:
    declared = IMAGE_MIME_RE.search(declared_mime or "")
    if declared:
        return declared.group(1)
    if not payload:
        return "text/plain"
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if payload.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if payload.startswith(b"GIF87a") or payload.startswith(b"GIF89a"):
        return "image/gif"
    if payload.startswith(b"RIFF") and len(payload) >= 12 and payload[8:12] == b"WEBP":
        return "image/webp"
    if payload.startswith(b"BM") and len(payload) >= 14 and payload[6:10] == b"\x00\x00\x00\x00":
        return "image/bmp"
    if payload.startswith(b"II*\x00") or payload.startswith(b"MM\x00*"):
        return "image/tiff"
    if len(payload) >= 16 and payload[4:8] == b"ftyp" and payload[8:12] in (b"avif", b"avis"):
        return "image/avif"
    header = payload[:512].lstrip()
    if header.startswith(b"<svg") or (header.startswith(b"<?xml") and b"<svg" in header):
        return "image/svg+xml"
    if b"\x00" not in payload[:4096]:
        try:
            payload[:65536].decode("utf-8")
            return "text/plain"
        except UnicodeDecodeError:
            pass
    return "application/octet-stream"


def extract_image_dimensions(payload: bytes) -> tuple[int, int] | None:
    if not payload:
        return None
    if payload.startswith(b"\x89PNG\r\n\x1a\n") and len(payload) >= 24:
        width, height = struct.unpack(">II", payload[16:24])
        if width > 0 and height > 0:
            return width, height
    if (payload.startswith(b"GIF87a") or payload.startswith(b"GIF89a")) and len(payload) >= 10:
        width, height = struct.unpack("<HH", payload[6:10])
        if width > 0 and height > 0:
            return width, height
    try:
        from PIL import Image

        with Image.open(io.BytesIO(payload)) as img:
            width, height = img.size
            if width > 0 and height > 0:
                return int(width), int(height)
    except Exception:
        return None
    return None


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KiB"
    return f"{num_bytes / (1024 * 1024):.1f} MiB"


def is_sensitive_mime_list(mime_types: Iterable[str]) -> bool:
    for raw in mime_types:
        token = raw.strip().split(";", 1)[0].casefold()
        if token in SENSITIVE_MIME_TYPES:
            return True
    return False


def choose_preferred_mime(mime_types: Iterable[str]) -> str | None:
    offered = [item.strip() for item in mime_types if item and item.strip()]
    if not offered:
        return None
    lower_map = {item.casefold(): item for item in offered}
    for candidate in PREFERRED_IMAGE_MIMES:
        if candidate in lower_map:
            return lower_map[candidate]
    for item in offered:
        if item.casefold().startswith("image/"):
            return item
    for candidate in PREFERRED_TEXT_MIMES:
        if candidate.casefold() in lower_map:
            return lower_map[candidate.casefold()]
    for item in offered:
        if item.casefold().startswith("text/plain"):
            return item
    return None


def match_excluded_window(
    window_info: dict | None,
    excluded_apps: Iterable[str],
    *,
    check_private_titles: bool = True,
) -> str | None:
    if not isinstance(window_info, dict):
        return None
    candidates = [
        str(window_info.get(field) or "").strip().casefold()
        for field in ("class", "initialClass")
    ]
    for app in excluded_apps:
        needle = str(app).strip().casefold()
        if not needle:
            continue
        if any(needle in value for value in candidates if value):
            return needle
    if check_private_titles:
        title = str(window_info.get("title") or "").strip().casefold()
        for marker in PRIVATE_WINDOW_TITLE_TOKENS:
            if marker in title:
                return "private_window"
    return None


def _looks_like_bip39_phrase(stripped: str) -> bool:
    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    words: list[str] = []
    if len(lines) in (12, 15, 18, 21, 24):
        for line in lines:
            match = NUMBERED_WORD_RE.fullmatch(line)
            if not match:
                words = []
                break
            words.append(match.group(1))
    if not words:
        tokens = stripped.split()
        if len(tokens) not in (12, 15, 18, 21, 24):
            return False
        if not all(BIP39_WORD_RE.fullmatch(tok) for tok in tokens):
            return False
        words = tokens
    unique_count = len(set(words))
    max_repeats = 1 if len(words) <= 15 else 2
    return unique_count >= len(words) - max_repeats


def _looks_like_solana_keypair_json(stripped: str) -> bool:
    if not (stripped.startswith("[") and stripped.endswith("]") and len(stripped) <= 512):
        return False
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return False
    return (
        isinstance(parsed, list)
        and len(parsed) == 64
        and all(type(item) is int and 0 <= item <= 255 for item in parsed)
        and len(set(parsed)) >= 16
    )


def detect_secret_text(text: str) -> str | None:
    """Return a short reason label when copied text looks like a sensitive secret."""
    if not text:
        return None
    stripped = text.strip()
    if not stripped:
        return None

    if PEM_PRIVATE_KEY_RE.search(stripped) or AGE_SECRET_RE.search(stripped):
        return "private_key"
    for pattern in API_TOKEN_PATTERNS:
        if pattern.search(stripped):
            return "api_token"
    if JWT_RE.search(stripped):
        return "jwt"

    if "\n" not in stripped:
        if AUTH_HEADER_RE.fullmatch(stripped):
            return "auth_header"
        if CREDENTIAL_URL_RE.fullmatch(stripped):
            return "credential_url"
        if BITCOIN_WIF_RE.fullmatch(stripped) or BIP32_PRIV_RE.fullmatch(stripped):
            return "crypto_key"
        if NOSTR_NSEC_RE.fullmatch(stripped):
            return "private_key"
        hex_match = EVM_HEX_KEY_RE.fullmatch(stripped)
        if hex_match and len(set(hex_match.group(1).lower())) >= 6:
            return "crypto_key"
        if (
            SOLANA_B58_KEY_RE.fullmatch(stripped)
            and any(ch.isdigit() for ch in stripped)
            and any(ch.isupper() for ch in stripped)
            and any(ch.islower() for ch in stripped)
        ):
            return "crypto_key"
        env_match = ENV_SECRET_RE.fullmatch(stripped)
        if env_match and not ENV_PLACEHOLDER_RE.fullmatch(env_match.group(1)):
            return "env_secret"

    if _looks_like_solana_keypair_json(stripped):
        return "crypto_key"
    if _looks_like_bip39_phrase(stripped):
        return "seed_phrase"
    return None


def secret_pin_error(entry: "ClipboardItem") -> str | None:
    """Return an explanation if pinning this entry is blocked to protect a secret."""
    if entry.mime.startswith("image/"):
        return None
    reason = detect_secret_text(entry.full_text)
    if reason is None:
        return None
    label = SECRET_REASON_LABELS.get(reason, "sensitive secret")
    return f"Cannot pin a detected {label} — pinned clips are saved to disk."


def payload_digest(payload: bytes, mime: str) -> str:
    family = "image" if mime.startswith("image/") else "text"
    return hashlib.sha256(family.encode() + b"\x00" + payload).hexdigest()


def active_hyprland_window() -> dict | None:
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not signature:
        return None
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    socket_path = Path(runtime) / "hypr" / signature / ".socket.sock"
    if not socket_path.is_socket():
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.25)
            sock.connect(str(socket_path))
            sock.sendall(b"j/activewindow")
            chunks: list[bytes] = []
            while True:
                chunk = sock.recv(16384)
                if not chunk:
                    break
                chunks.append(chunk)
        parsed = json.loads(b"".join(chunks).decode("utf-8", errors="replace"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError):
        return None


def notify_clipboard_picker(action: str) -> bool:
    """Invoke a write-only GApplication action on the running ClipboardPicker."""
    if action not in {"reload-settings", "screen-locked"}:
        raise ValueError(f"Unsupported clipboard action: {action}")
    try:
        result = subprocess.run(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.kanso_os.ClipboardPicker",
                "--object-path",
                "/org/kanso_os/ClipboardPicker",
                "--method",
                "org.gtk.Application.ActivateAction",
                action,
                "[]",
                "{}",
            ],
            check=False,
            capture_output=True,
            timeout=2,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@dataclass
class ClipboardItem:
    item_id: str
    payload: bytes
    mime: str
    preview: str
    full_text: str
    digest: str
    pinned: bool = False
    created_at: float = 0.0
    image_dims: tuple[int, int] | None = None

    @property
    def size_bytes(self) -> int:
        return len(self.payload)

    @property
    def type_label(self) -> str:
        if self.mime.startswith("image/"):
            return f"{self.mime.split(';', 1)[0].removeprefix('image/').upper()} image"
        if parse_color_hex(self.full_text) is not None:
            return "Color"
        return "Link" if WEB_LINK_RE.fullmatch(self.full_text) else "Text"

    @property
    def searchable(self) -> str:
        if self.mime.startswith("image/"):
            return self.type_label.casefold()
        return f"{self.preview}\n{self.full_text}".casefold()


def make_clipboard_item(
    payload: bytes,
    mime: str,
    *,
    pinned: bool = False,
    item_id: str | None = None,
    created_at: float | None = None,
) -> ClipboardItem:
    resolved_mime = detect_mime(payload, mime)
    if resolved_mime == "text/plain" and mime.startswith("text/plain"):
        resolved_mime = mime
    elif resolved_mime == "text/plain":
        resolved_mime = "text/plain;charset=utf-8"

    if resolved_mime.startswith("image/"):
        preview = "Image"
        full_text = ""
        dims = extract_image_dimensions(payload)
    else:
        full_text = payload.decode("utf-8", errors="replace").replace("\x00", "").strip()
        single_line = " ".join(full_text.split())
        preview = single_line[:160]
        dims = None

    return ClipboardItem(
        item_id=item_id or uuid.uuid4().hex,
        payload=payload,
        mime=resolved_mime,
        preview=preview,
        full_text=full_text,
        digest=payload_digest(payload, resolved_mime),
        pinned=pinned,
        created_at=time.time() if created_at is None else float(created_at),
        image_dims=dims,
    )


class ClipboardStore:
    """Thread-safe RAM-first clipboard history with explicit pins and opt-in persistence."""

    def __init__(
        self,
        *,
        pins_path: Path | None = None,
        history_path: Path | None = None,
        settings: dict | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.pins_path = pins_path
        self.history_path = history_path
        self.settings = normalize_clipboard_settings(settings)
        self._items: list[ClipboardItem] = []
        if self.pins_path is not None:
            self.load_pins()
        if self.history_path is not None:
            if self.persist_history:
                self.load_history()
            else:
                self._remove_file_if_regular(self.history_path)

    @property
    def persist_history(self) -> bool:
        return bool(self.settings.get("persist_history", False))

    @property
    def max_entries(self) -> int:
        return int(self.settings["max_entries"])

    @property
    def max_memory_bytes(self) -> int:
        return int(self.settings["max_memory_mb"]) * 1024 * 1024

    def update_settings(self, settings: dict | None) -> None:
        with self._lock:
            was_persistent = self.persist_history
            self.settings = normalize_clipboard_settings(settings)
            self._enforce_limits()
            if self.persist_history:
                if not was_persistent and not any(not item.pinned for item in self._items):
                    self.load_history()
                self._save_history_locked()
            else:
                self._remove_file_if_regular(self.history_path)

    def entries(self) -> list[ClipboardItem]:
        with self._lock:
            pinned = [item for item in self._items if item.pinned]
            unpinned = [item for item in self._items if not item.pinned]
            return pinned + unpinned

    def get(self, item_id: str) -> ClipboardItem | None:
        with self._lock:
            for item in self._items:
                if item.item_id == item_id:
                    return item
            return None

    def counts(self) -> tuple[int, int]:
        """Return (total_count, pinned_count)."""
        with self._lock:
            pinned = sum(1 for item in self._items if item.pinned)
            return len(self._items), pinned

    def add_entry(
        self,
        payload: bytes,
        mime: str,
        *,
        pinned: bool = False,
        now: float | None = None,
    ) -> ClipboardItem | None:
        if not payload or len(payload) > MAX_SINGLE_ITEM_BYTES:
            return None
        candidate = make_clipboard_item(payload, mime, pinned=pinned, created_at=now)
        if not candidate.mime.startswith("image/") and not candidate.full_text:
            return None

        with self._lock:
            existing = next((item for item in self._items if item.digest == candidate.digest), None)
            if existing is not None:
                self._items.remove(existing)
                existing.created_at = candidate.created_at
                if pinned and not existing.pinned:
                    pin_block = secret_pin_error(existing)
                    if pin_block is not None:
                        self._items.insert(0, existing)
                        raise ValueError(pin_block)
                    existing.pinned = True
                    self._save_pins_locked()
                self._items.insert(0, existing)
                self._enforce_limits()
                if not existing.pinned:
                    self._save_history_locked()
                return existing

            if candidate.pinned:
                pin_block = secret_pin_error(candidate)
                if pin_block is not None:
                    raise ValueError(pin_block)
            self._items.insert(0, candidate)
            self._enforce_limits()
            if candidate.pinned:
                self._save_pins_locked()
            else:
                self._save_history_locked()
            return candidate

    def toggle_pin(self, item_id: str) -> ClipboardItem | None:
        with self._lock:
            target = next((item for item in self._items if item.item_id == item_id), None)
            if target is None:
                return None
            if not target.pinned:
                pin_block = secret_pin_error(target)
                if pin_block is not None:
                    raise ValueError(pin_block)
                pinned_count = sum(1 for item in self._items if item.pinned)
                if pinned_count >= MAX_PINNED_ITEMS:
                    raise ValueError(f"You can pin up to {MAX_PINNED_ITEMS} items.")
                if target.mime.startswith("image/") and target.size_bytes > MAX_PINNED_IMAGE_BYTES:
                    raise ValueError("Images larger than 5 MiB cannot be pinned.")
                target.pinned = True
            else:
                target.pinned = False
            self._save_pins_locked()
            self._enforce_limits()
            self._save_history_locked()
            return target

    def delete(self, item_id: str) -> bool:
        with self._lock:
            target = next((item for item in self._items if item.item_id == item_id), None)
            if target is None:
                return False
            was_pinned = target.pinned
            self._items.remove(target)
            if was_pinned:
                self._save_pins_locked()
            else:
                self._save_history_locked()
            return True

    def clear_unpinned(self) -> int:
        with self._lock:
            before = len(self._items)
            self._items = [item for item in self._items if item.pinned]
            self._save_history_locked()
            return before - len(self._items)

    def clear_all(self, *, include_pinned: bool = False) -> int:
        with self._lock:
            if not include_pinned:
                return self.clear_unpinned()
            removed = len(self._items)
            self._items.clear()
            self._save_pins_locked()
            self._save_history_locked()
            return removed

    def _enforce_limits(self) -> None:
        unpinned = [item for item in self._items if not item.pinned]
        if len(unpinned) > self.max_entries:
            drop_ids = {item.item_id for item in unpinned[self.max_entries:]}
            self._items = [item for item in self._items if item.item_id not in drop_ids]
            unpinned = [item for item in self._items if not item.pinned]

        total_bytes = sum(item.size_bytes for item in unpinned)
        while total_bytes > self.max_memory_bytes and len(unpinned) > 1:
            oldest = unpinned.pop()
            total_bytes -= oldest.size_bytes
            self._items.remove(oldest)

    @staticmethod
    def _remove_file_if_regular(path: Path | None) -> None:
        if path is None or path.is_symlink():
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def _load_items_file(path: Path | None, *, pinned: bool, limit: int) -> list[ClipboardItem]:
        if path is None or path.is_symlink() or not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return []
        loaded: list[ClipboardItem] = []
        seen_digests: set[str] = set()
        for raw in data["items"][:limit]:
            if not isinstance(raw, dict):
                continue
            mime = str(raw.get("mime") or "text/plain;charset=utf-8")
            encoding = raw.get("encoding", "utf-8")
            encoded = raw.get("data")
            if not isinstance(encoded, str):
                continue
            try:
                payload = (
                    base64.b64decode(encoded.encode("ascii"), validate=True)
                    if encoding == "base64"
                    else encoded.encode("utf-8")
                )
            except (ValueError, UnicodeEncodeError):
                continue
            if not payload or len(payload) > MAX_SINGLE_ITEM_BYTES:
                continue
            item = make_clipboard_item(
                payload,
                mime,
                pinned=pinned,
                item_id=str(raw.get("id") or "") or None,
                created_at=raw.get("created_at") if isinstance(raw.get("created_at"), (int, float)) else 0.0,
            )
            if item.digest in seen_digests:
                continue
            seen_digests.add(item.digest)
            loaded.append(item)
        return loaded

    def load_pins(self) -> None:
        loaded = self._load_items_file(self.pins_path, pinned=True, limit=MAX_PINNED_ITEMS)
        seen_digests = {item.digest for item in loaded}
        with self._lock:
            unpinned = [item for item in self._items if not item.pinned]
            self._items = loaded + [item for item in unpinned if item.digest not in seen_digests]

    def load_history(self) -> None:
        loaded = self._load_items_file(self.history_path, pinned=False, limit=self.max_entries)
        filter_secrets = bool(self.settings.get("filter_secrets", True))
        scrubbed = False
        with self._lock:
            pinned = [item for item in self._items if item.pinned]
            seen_digests = {item.digest for item in pinned}
            filtered: list[ClipboardItem] = []
            for item in loaded:
                if item.digest in seen_digests:
                    continue
                if filter_secrets and not item.mime.startswith("image/") and detect_secret_text(item.full_text) is not None:
                    scrubbed = True
                    continue
                filtered.append(item)
            self._items = pinned + filtered
            self._enforce_limits()
            if scrubbed:
                self._save_history_locked()

    @staticmethod
    def _write_items_file(path: Path | None, items: list[ClipboardItem], *, max_image_bytes: int) -> None:
        if path is None:
            return
        if path.is_symlink():
            raise OSError("Refusing to write clipboard data through a symbolic link.")
        serializable = [
            item
            for item in items
            if not (item.mime.startswith("image/") and item.size_bytes > max_image_bytes)
        ]
        if not serializable:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return

        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass

        serialized = []
        for item in serializable:
            if item.mime.startswith("image/"):
                encoding = "base64"
                data_str = base64.b64encode(item.payload).decode("ascii")
            else:
                encoding = "utf-8"
                data_str = item.payload.decode("utf-8", errors="replace")
            serialized.append({
                "id": item.item_id,
                "mime": item.mime,
                "encoding": encoding,
                "data": data_str,
                "created_at": item.created_at,
            })

        body = json.dumps({"version": 1, "items": serialized}, indent=2) + "\n"
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.stem}-", dir=path.parent)
        temp_path = Path(temp_name)
        try:
            os.chmod(temp_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
            os.chmod(path, 0o600)
        finally:
            temp_path.unlink(missing_ok=True)

    def _save_pins_locked(self) -> None:
        pinned = [item for item in self._items if item.pinned]
        self._write_items_file(self.pins_path, pinned, max_image_bytes=MAX_PINNED_IMAGE_BYTES)

    def _save_history_locked(self) -> None:
        if self.history_path is None:
            return
        if not self.persist_history:
            self._remove_file_if_regular(self.history_path)
            return
        unpinned = [item for item in self._items if not item.pinned]
        self._write_items_file(self.history_path, unpinned, max_image_bytes=MAX_PINNED_IMAGE_BYTES)
