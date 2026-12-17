#!/usr/bin/env python3
"""Fetch, verify, or stub-seed Kanso OS curated wallpapers from packages/wallpapers.json."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import urllib.request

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
    """Create tiny valid PNG/WebP placeholders for offline CI checks (never replaces real files)."""
    from PIL import Image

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
            f1 = Image.new("RGB", (64, 36), base_color)
            f2 = Image.new("RGB", (64, 36), (min(255, base_color[0] + 10), min(255, base_color[1] + 10), min(255, base_color[2] + 10)))
            f1.save(target, format="WEBP", save_all=True, append_images=[f2], duration=120, loop=0)
        else:
            img = Image.new("RGB", (64, 36), base_color)
            img.save(target, format="PNG")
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
