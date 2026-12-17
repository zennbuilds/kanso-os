#!/usr/bin/env python3
"""Fetch, verify, or stub-seed Kanso OS curated wallpapers from packages/wallpapers.json."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import shutil
import struct
import sys
import tarfile
import tempfile
import urllib.request
import zlib

# Minimal valid 64x36 2-frame animated WebP (loop=0, frame0 != frame1) for zero-dep CI stubs.
_ANIMATED_WEBP_B64 = (
    "UklGRuQAAABXRUJQVlA4WAoAAAACAAAAPwAAIwAAQU5JTQYAAAAAAAAAAABBTk1GWgAAAAAAAAAAAD8AACMAAHgAAAJWUDggQgAAAPAD"
    "AJ0BKkAAJAA+bTabSaQjIqEiqACADYlpBigAAqbJ8a40hAwgTgAA/vk2z7ZO9L/cn5pc/zLRnyB4dh85ghAAAEFOTUZWAAAAAAAAAAAAPw"
    "AAIwAAeAAAAFZQOCA+AAAAVAMAnQEqQAAkAD5tMpJJAioAANiWkGKAACpsnvpfN7g9wMAA/vd+L543mmj9DRp+Hyj+ZzHBwtzyjTAgAAA="
)


def _make_stdlib_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """Build a valid uncompressed-filter RGB PNG using only Python stdlib (no Pillow required)."""
    def _chunk(tag: bytes, payload: bytes) -> bytes:
        body = tag + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    r, g, b = rgb
    row = b"\x00" + bytes((r, g, b)) * width
    raw = zlib.compress(row * height, level=6)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", raw) + _chunk(b"IEND", b"")


def _make_stdlib_webp(name: str) -> bytes:
    """Return a valid 2-frame animated WebP with a unique RIFF sub-chunk per filename."""
    base = bytearray(base64.b64decode(_ANIMATED_WEBP_B64))
    # Append a tiny ignored 'KANS' RIFF metadata chunk so each stub file has a distinct SHA-256.
    tag = hashlib.sha256(name.encode("utf-8")).digest()[:8]
    chunk = b"KANS" + struct.pack("<I", len(tag)) + tag
    base.extend(chunk)
    struct.pack_into("<I", base, 4, len(base) - 8)
    return bytes(base)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "packages/wallpapers.json"
DEFAULT_DEST = REPO_ROOT / "assets/wallpapers"


def load_manifest(path: Path = DEFAULT_MANIFEST) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != 1 or not isinstance(data.get("files"), dict) or not data["files"]:
        raise ValueError(f"Invalid wallpaper manifest: {path}")
    return data


def _sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def verify_wallpapers(dest: Path = DEFAULT_DEST, manifest_path: Path = DEFAULT_MANIFEST) -> tuple[bool, list[str]]:
    manifest = load_manifest(manifest_path)
    errors: list[str] = []
    for name, spec in sorted(manifest["files"].items()):
        target = dest / name
        if not target.is_file():
            errors.append(f"Missing wallpaper: {name}")
            continue
        actual = _sha256(target)
        if actual != spec["sha256"]:
            errors.append(f"SHA-256 mismatch for {name}: expected {spec['sha256']}, got {actual}")
    return len(errors) == 0, errors


def fetch_wallpapers(
    dest: Path = DEFAULT_DEST,
    manifest_path: Path = DEFAULT_MANIFEST,
    *,
    local_dir: Path | None = None,
) -> int:
    manifest = load_manifest(manifest_path)
    dest.mkdir(parents=True, exist_ok=True)

    ok_now, _ = verify_wallpapers(dest, manifest_path)
    if ok_now:
        print(f"All {len(manifest['files'])} wallpapers already verified in {dest}.")
        return 0

    with tempfile.TemporaryDirectory(prefix="kanso-wallpapers-") as td:
        tmp = Path(td)
        if local_dir is not None:
            source_dir = local_dir
        else:
            tar_path = tmp / "wallpapers.tar.gz"
            url = manifest["tarball_url"]
            print(f"Downloading {url} …")
            req = urllib.request.Request(url, headers={"User-Agent": "kanso-os-fetch-wallpapers/1"})
            with urllib.request.urlopen(req, timeout=180) as resp, tar_path.open("wb") as out:
                shutil.copyfileobj(resp, out)
            extract_dir = tmp / "extract"
            extract_dir.mkdir()
            with tarfile.open(tar_path, "r:gz") as tf:
                tf.extractall(extract_dir, filter="data")
            candidates = list(extract_dir.glob("*/wallpapers"))
            if not candidates:
                raise RuntimeError("Wallpaper archive did not contain a wallpapers/ directory.")
            source_dir = candidates[0]

        for name, spec in sorted(manifest["files"].items()):
            src_file = source_dir / name
            if not src_file.is_file():
                raise RuntimeError(f"Wallpaper missing from source: {name}")
            actual = _sha256(src_file)
            if actual != spec["sha256"]:
                raise RuntimeError(f"SHA-256 mismatch for {name}: expected {spec['sha256']}, got {actual}")
            staged = dest / f".{name}.tmp"
            shutil.copy2(src_file, staged)
            staged.replace(dest / name)

    print(f"Verified and installed {len(manifest['files'])} wallpapers into {dest}.")
    return 0


def seed_test_stubs(dest: Path = DEFAULT_DEST, manifest_path: Path = DEFAULT_MANIFEST) -> int:
    """Create tiny valid PNG/WebP placeholders for offline CI checks (zero external deps)."""
    manifest = load_manifest(manifest_path)
    dest.mkdir(parents=True, exist_ok=True)
    created = 0
    for name in sorted(manifest["files"]):
        target = dest / name
        if target.is_file() and target.stat().st_size > 0:
            continue
        is_light = "light" in name or "day" in name
        digest = hashlib.sha256(name.encode("utf-8")).digest()
        if is_light:
            base_color = (210 + digest[0] % 35, 210 + digest[1] % 35, 210 + digest[2] % 35)
        else:
            base_color = (12 + digest[0] % 35, 16 + digest[1] % 35, 22 + digest[2] % 35)
        if name.endswith(".webp"):
            target.write_bytes(_make_stdlib_webp(name))
        else:
            target.write_bytes(_make_stdlib_png(64, 36, base_color))
        created += 1
    return created


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    parser.add_argument("--local-dir", type=Path, default=None, help="Copy and verify from a local wallpapers dir.")
    parser.add_argument("--verify", action="store_true", help="Verify existing wallpapers against SHA-256 manifest.")
    parser.add_argument(
        "--seed-test-stubs",
        action="store_true",
        help="Generate tiny placeholder PNG/WebP files for offline CI testing.",
    )
    args = parser.parse_args(argv)

    if args.verify:
        ok, errors = verify_wallpapers(args.dest, args.manifest)
        if not ok:
            for err in errors:
                print(err, file=sys.stderr)
            return 1
        print(f"Verified all wallpapers in {args.dest}.")
        return 0

    if args.seed_test_stubs:
        n = seed_test_stubs(args.dest, args.manifest)
        print(f"Seeded {n} offline wallpaper test stub(s) in {args.dest}.")
        return 0

    return fetch_wallpapers(args.dest, args.manifest, local_dir=args.local_dir)


if __name__ == "__main__":
    raise SystemExit(main())
