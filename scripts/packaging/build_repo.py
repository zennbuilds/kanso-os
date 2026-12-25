#!/usr/bin/env python3
"""Build, validate, and publish a static Cloudflare R2-ready [kanso] Arch repository.

Orchestrates isolated container builds of packaging/kanso/* PKGBUILDs, optional
GPG signing, pacman database generation (repo-add kanso.db.tar.zst), and static
object-store materialization without modifying host system state.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any
import xml.etree.ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGING_ROOT = REPO_ROOT / "packaging" / "kanso"
REPO_NAME = "kanso"
DEFAULT_ARCH = "x86_64"
DEFAULT_BUILDER_IMAGE = "archlinux:base-devel"
DEFAULT_R2_BASE_URL = "https://raw.githubusercontent.com/zennbuilds/kanso-os/main"
RELEASE_CACHE = "https://github.com/zennbuilds/kanso-os/releases/latest/download"

# Prebuilt third-party packages living directly under packaging/ (outside packaging/kanso/).
THIRD_PARTY_PACKAGES: tuple[str, ...] = (
    "whitesur-icon-theme",
)

# Topological build order so downstream packages can resolve local dependencies.
PACKAGE_ORDER: tuple[str, ...] = (
    "kanso-release",
    "kanso-themes",
    "kanso-plymouth",
    "kanso-material",
    "kanso-shell",
    "kanso-greeter",
    "kanso-defaults",
    "kanso-settings",
    "kanso-meta",
)

REQUIRED_PKGBUILD_FIELDS: tuple[str, ...] = (
    "pkgname",
    "pkgver",
    "pkgrel",
    "pkgdesc",
    "arch",
    "license",
)

REQUIRED_OS_RELEASE: dict[str, str] = {
    "NAME": "Kanso OS",
    "PRETTY_NAME": "Kanso OS",
    "ID": "kanso",
    "ID_LIKE": "arch",
    "ANSI_COLOR": "38;2;98;214;245",
    "LOGO": "kanso",
    "VERSION_ID": (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(),
}

FORBIDDEN_PACKAGED_PATHS: tuple[str, ...] = (
    "tests/",
    "scripts/ci/",
    "scripts/packaging/",
    "Makefile",
    "settings/preferences.json",
)

FORBIDDEN_LEGACY_IDENTIFIERS: tuple[str, ...] = (
    "dev.zen_dotfiles",
    "org.zen_desktop",
    "zen-shell",
    "zen-desktop",
    "zen-dotfiles",
    "zen-login.png",
    "zen-mark.png",
)

FORBIDDEN_META_DEPENDS: tuple[str, ...] = (
    "base-devel",
    "rustup",
    "stow",
    "uv",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def strip_bash_comments(text: str) -> str:
    """Return non-comment PKGBUILD lines (preserving shebangs and heredocs)."""
    cleaned: list[str] = []
    in_heredoc: str | None = None
    for line in text.splitlines():
        if in_heredoc is not None:
            cleaned.append(line)
            if line.strip() == in_heredoc:
                in_heredoc = None
            continue
        match = re.search(r"<<-?\s*['\"]?([A-Za-z0-9_]+)['\"]?", line)
        if match:
            in_heredoc = match.group(1)
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        cleaned.append(line)
    return "\n".join(cleaned)


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _parse_bash_array(code: str, name: str) -> list[str]:
    match = re.search(rf"(?m)^{re.escape(name)}=\((.*?)\)", code, flags=re.DOTALL)
    if not match:
        return []
    body = match.group(1)
    tokens: list[str] = []
    for raw in re.findall(r"'([^']*)'|\"([^\"]*)\"|([^\s]+)", body):
        token = raw[0] or raw[1] or raw[2]
        if token:
            tokens.append(token)
    return tokens


def _parse_bash_scalar(code: str, name: str) -> str:
    match = re.search(rf"(?m)^{re.escape(name)}=(.+)$", code)
    if not match:
        return ""
    value = match.group(1).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse_pkgbuild_metadata(pkgbuild: Path) -> dict[str, Any]:
    raw_text = pkgbuild.read_text(encoding="utf-8")
    code = strip_bash_comments(raw_text)
    meta: dict[str, Any] = {
        "path": str(pkgbuild),
        "pkgname": _parse_bash_scalar(code, "pkgname"),
        "pkgver": _parse_bash_scalar(code, "pkgver"),
        "pkgrel": _parse_bash_scalar(code, "pkgrel"),
        "pkgdesc": _parse_bash_scalar(code, "pkgdesc"),
        "url": _parse_bash_scalar(code, "url"),
        "arch": _parse_bash_array(code, "arch"),
        "license": _parse_bash_array(code, "license"),
        "depends": _parse_bash_array(code, "depends"),
        "makedepends": _parse_bash_array(code, "makedepends"),
        "optdepends": _parse_bash_array(code, "optdepends"),
        "source": _parse_bash_array(code, "source"),
        "sha256sums": _parse_bash_array(code, "sha256sums"),
        "has_package_fn": bool(re.search(r"(?m)^package\(\)\s*\{", code)),
        "code": code,
    }
    return meta


def validate_pkgbuild_dir(pkg_dir: Path, expected_name: str | None = None) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    pkgbuild = pkg_dir / "PKGBUILD"
    if not pkgbuild.is_file():
        return {}, [f"Missing PKGBUILD in {pkg_dir}"]

    syntax = subprocess.run(
        ["bash", "-n", str(pkgbuild)],
        capture_output=True,
        text=True,
        check=False,
    )
    if syntax.returncode != 0:
        errors.append(f"{pkgbuild}: bash -n failed: {(syntax.stderr or syntax.stdout).strip()}")

    meta = parse_pkgbuild_metadata(pkgbuild)
    for field in REQUIRED_PKGBUILD_FIELDS:
        if not meta.get(field):
            errors.append(f"{pkgbuild}: missing required field '{field}'")

    if not meta["has_package_fn"]:
        errors.append(f"{pkgbuild}: missing package() function")

    if expected_name and meta["pkgname"] != expected_name:
        errors.append(f"{pkgbuild}: pkgname '{meta['pkgname']}' does not match directory '{expected_name}'")

    sources = meta["source"]
    sums = meta["sha256sums"]
    if sources and len(sources) != len(sums):
        errors.append(f"{pkgbuild}: source count ({len(sources)}) != sha256sums count ({len(sums)})")
    else:
        for src_entry, expected_sum in zip(sources, sums):
            if "://" in src_entry or "::" in src_entry:
                continue
            local_file = pkg_dir / src_entry
            if not local_file.is_file():
                errors.append(f"{pkgbuild}: missing local source file '{src_entry}'")
                continue
            if expected_sum != "SKIP":
                actual_sum = sha256_file(local_file)
                if actual_sum != expected_sum:
                    errors.append(
                        f"{pkgbuild}: sha256 mismatch for '{src_entry}' "
                        f"(expected {expected_sum}, got {actual_sum})"
                    )

    code = meta["code"]
    for forbidden in FORBIDDEN_PACKAGED_PATHS:
        if forbidden in code:
            errors.append(f"{pkgbuild}: forbidden dev/test/VM path referenced: '{forbidden}'")

    for legacy in FORBIDDEN_LEGACY_IDENTIFIERS:
        if legacy in code:
            errors.append(f"{pkgbuild}: legacy Zen identifier referenced: '{legacy}'")

    return meta, errors


def _resolve_package_dir(pkg_name: str, packaging_root: Path) -> Path:
    direct = packaging_root / pkg_name
    if direct.is_dir():
        return direct
    sibling = packaging_root.parent / pkg_name
    if sibling.is_dir():
        return sibling
    return direct


def validate_packaging_tree(
    packaging_root: Path = PACKAGING_ROOT,
    packages: tuple[str, ...] = PACKAGE_ORDER,
) -> dict[str, Any]:
    errors: list[str] = []
    package_summaries: list[dict[str, Any]] = []

    if not packaging_root.is_dir():
        return {
            "ok": False,
            "packaging_root": str(packaging_root),
            "packages": [],
            "errors": [f"Packaging directory not found: {packaging_root}"],
        }

    metadata_by_name: dict[str, dict[str, Any]] = {}
    for pkg_name in packages:
        pkg_dir = _resolve_package_dir(pkg_name, packaging_root)
        if not pkg_dir.is_dir():
            errors.append(f"Missing package directory: {pkg_dir}")
            continue
        meta, pkg_errors = validate_pkgbuild_dir(pkg_dir, expected_name=pkg_name)
        errors.extend(pkg_errors)
        if meta:
            metadata_by_name[pkg_name] = meta
            package_summaries.append({
                "pkgname": meta["pkgname"],
                "pkgver": meta["pkgver"],
                "pkgrel": meta["pkgrel"],
                "arch": meta["arch"],
                "depends_count": len(meta["depends"]),
            })

    # Verify kanso-release os-release & lsb-release keys.
    release_dir = packaging_root / "kanso-release"
    os_release_path = release_dir / "os-release"
    lsb_release_path = release_dir / "lsb-release"
    if not os_release_path.is_file():
        errors.append(f"Missing {os_release_path}")
    else:
        os_rel = parse_env_file(os_release_path)
        for key, expected in REQUIRED_OS_RELEASE.items():
            if os_rel.get(key) != expected:
                errors.append(
                    f"{os_release_path}: expected {key}={expected!r}, got {os_rel.get(key)!r}"
                )
    if not lsb_release_path.is_file():
        errors.append(f"Missing {lsb_release_path}")
    else:
        lsb_rel = parse_env_file(lsb_release_path)
        if lsb_rel.get("DISTRIB_ID") != "Kanso OS":
            errors.append(f"{lsb_release_path}: expected DISTRIB_ID='Kanso OS'")

    # Verify kanso-settings Polkit policy & rules namespace.
    settings_dir = packaging_root / "kanso-settings"
    policy_path = settings_dir / "org.kanso_os.policy"
    rules_path = settings_dir / "50-kanso-os.rules"
    if not policy_path.is_file():
        errors.append(f"Missing {policy_path}")
    else:
        try:
            tree = ET.parse(policy_path)
            actions = [elem.attrib.get("id", "") for elem in tree.findall(".//action")]
            if not actions:
                errors.append(f"{policy_path}: no Polkit <action> elements found")
            for action_id in actions:
                if not action_id.startswith("org.kanso_os."):
                    errors.append(f"{policy_path}: action '{action_id}' must use org.kanso_os.* namespace")
        except ET.ParseError as exc:
            errors.append(f"{policy_path}: invalid XML: {exc}")
    if not rules_path.is_file():
        errors.append(f"Missing {rules_path}")
    else:
        rules_text = rules_path.read_text(encoding="utf-8")
        if "org.kanso_os." not in rules_text:
            errors.append(f"{rules_path}: must scope authorization to org.kanso_os.*")

    # Verify kanso-plymouth drop-in enforces Theme=kanso and zero boot delay.
    plymouth_conf = packaging_root / "kanso-plymouth" / "kanso-plymouth.conf"
    if not plymouth_conf.is_file():
        errors.append(f"Missing {plymouth_conf}")
    else:
        ply_cfg = parse_env_file(plymouth_conf)
        if ply_cfg.get("Theme") != "kanso":
            errors.append(f"{plymouth_conf}: expected Theme=kanso")
        if ply_cfg.get("ShowDelay") != "0":
            errors.append(f"{plymouth_conf}: expected ShowDelay=0 (zero artificial delay)")

    # Verify kanso-meta ties all sibling kanso-* packages and excludes dev build tools.
    meta_pkg = metadata_by_name.get("kanso-meta")
    if meta_pkg:
        meta_deps = set(meta_pkg["depends"])
        for sibling in PACKAGE_ORDER:
            if sibling in ("kanso-meta", "kanso-material"):
                continue
            if sibling not in meta_deps:
                errors.append(f"kanso-meta/PKGBUILD: missing dependency on '{sibling}'")
        for forbidden_dep in FORBIDDEN_META_DEPENDS:
            if forbidden_dep in meta_deps:
                errors.append(f"kanso-meta/PKGBUILD: must not depend on dev-only package '{forbidden_dep}'")

    return {
        "ok": len(errors) == 0,
        "packaging_root": str(packaging_root),
        "packages": package_summaries,
        "errors": errors,
    }


def detect_container_runtime(preferred: str = "auto") -> str:
    if preferred != "auto":
        return preferred
    for candidate in ("docker", "podman"):
        if shutil.which(candidate):
            return candidate
    return "docker"


def build_plan(
    *,
    output_dir: Path,
    packaging_root: Path = PACKAGING_ROOT,
    packages: tuple[str, ...] = PACKAGE_ORDER,
    arch: str = DEFAULT_ARCH,
    runtime: str = "auto",
    image: str = DEFAULT_BUILDER_IMAGE,
    repo_url: str = DEFAULT_R2_BASE_URL,
    gpg_key: str | None = None,
    network: str | None = None,
) -> dict[str, Any]:
    resolved_runtime = detect_container_runtime(runtime)
    resolved_output_dir = output_dir.resolve()
    resolved_packaging_root = packaging_root.resolve()
    resolved_repo_root = REPO_ROOT.resolve()
    arch_dir = resolved_output_dir / arch
    db_path = arch_dir / f"{REPO_NAME}.db.tar.zst"

    host_uid = os.getuid()
    host_gid = os.getgid()
    steps: list[dict[str, Any]] = []
    for pkg in packages:
        pkg_dir = _resolve_package_dir(pkg, resolved_packaging_root)
        container_cmd = [
            resolved_runtime,
            "run",
            "--rm",
            "--security-opt=no-new-privileges",
            # Optional container network (e.g. "host" on LANs where Docker
            # bridge DNS does not resolve).
            *([f"--network={network}"] if network else []),
            "--mount",
            f"type=bind,source={resolved_repo_root},target=/src,readonly",
            "--mount",
            f"type=bind,source={pkg_dir},target=/pkgbuild,readonly",
            "--mount",
            f"type=bind,source={arch_dir},target=/out",
            "--env",
            "KANSO_SRC_ROOT=/src",
            "--env",
            "PKGDEST=/out",
            "--env",
            f"HOST_UID={host_uid}",
            "--env",
            f"HOST_GID={host_gid}",
            image,
            "bash",
            "-euo",
            "pipefail",
            "-c",
            (
                "useradd -m -s /bin/bash builder || true; "
                "cp -a /pkgbuild/. /tmp/build/; chown -R builder:builder /tmp/build /out; "
                # --nodeps, not --syncdeps: the container runs with
                # no-new-privileges and an unprivileged builder user, so
                # makepkg's sudo-based dependency installation can never
                # work there, and kanso-meta depends on sibling kanso-*
                # packages that public repositories cannot resolve anyway.
                # The builder image (--image) must therefore provide every
                # depends/makedepends toolchain package (compilation still
                # needs the real libraries; only makepkg's install/check
                # step is skipped).
                "su - builder -c 'cd /tmp/build && KANSO_SRC_ROOT=/src PKGDEST=/out "
                "makepkg --noconfirm --cleanbuild --nodeps'; "
                'chown -R "${HOST_UID}:${HOST_GID}" /out'
            ),
        ]
        steps.append({"package": pkg, "command": container_cmd})

    repo_add_cmd = ["repo-add"]
    if gpg_key:
        repo_add_cmd.extend(["--sign", "--key", gpg_key])
    repo_add_cmd.extend([str(db_path), str(arch_dir / "*.pkg.tar.zst")])

    return {
        "repo_name": REPO_NAME,
        "arch": arch,
        "runtime": resolved_runtime,
        "network": network,
        "image": image,
        "output_dir": str(resolved_output_dir),
        "repo_arch_dir": str(arch_dir),
        "repo_url": f"{repo_url.rstrip('/')}/{arch}",
        "gpg_signing": bool(gpg_key),
        "gpg_key": gpg_key,
        "packages": list(packages),
        "build_steps": steps,
        "repo_add_command": repo_add_cmd,
        "r2_static_files": [
            f"{arch}/{REPO_NAME}.db.tar.zst",
            f"{arch}/{REPO_NAME}.db",
            f"{arch}/{REPO_NAME}.files.tar.zst",
            f"{arch}/{REPO_NAME}.files",
            f"{arch}/manifest.json",
            "pacman.conf.snippet",
        ],
    }


def generate_pacman_snippet(*, repo_url: str, signed: bool) -> str:
    base = repo_url.rstrip("/")
    lines = [f"[{REPO_NAME}]", "SigLevel = Required TrustedOnly"]
    if base == DEFAULT_R2_BASE_URL:
        lines.append(f"CacheServer = {RELEASE_CACHE}")
    lines.append(f"Server = {base}/$arch")
    if not signed:
        # Keep unsigned local builds from generating a usable remote channel.
        lines = ["# Unsigned development build. Use --local-repo only."] + [
            f"# {line}" for line in lines
        ]
    return "\n".join(lines) + "\n"


def materialize_static_repo(
    repo_arch_dir: Path,
    *,
    repo_name: str = REPO_NAME,
    gpg_key: str | None = None,
    repo_url: str = DEFAULT_R2_BASE_URL,
    repo_add_bin: str = "repo-add",
    runtime: str | None = None,
    image: str | None = None,
) -> dict[str, Any]:
    """Run repo-add and materialize regular-file DB aliases for Cloudflare R2."""
    repo_arch_dir.mkdir(parents=True, exist_ok=True)
    pkg_files = sorted(repo_arch_dir.glob("*.pkg.tar.zst"))
    if not pkg_files:
        raise RuntimeError(f"No built *.pkg.tar.zst packages found in {repo_arch_dir}")

    if gpg_key:
        for pkg_file in pkg_files:
            # Rebuilding the same filename or rotating keys invalidates any
            # old signature. Always sign exactly what repo-add will index.
            subprocess.run(
                ["gpg", "--batch", "--yes", "--detach-sign", "--local-user", gpg_key, str(pkg_file)],
                check=True,
            )

    db_tar = repo_arch_dir / f"{repo_name}.db.tar.zst"
    files_tar = repo_arch_dir / f"{repo_name}.files.tar.zst"
    if shutil.which(repo_add_bin):
        cmd = [repo_add_bin]
        if gpg_key:
            cmd.extend(["--sign", "--key", gpg_key])
        cmd.append(str(db_tar))
        cmd.extend(str(p) for p in pkg_files)
        subprocess.run(cmd, check=True)
    elif runtime and image and shutil.which(runtime):
        # Non-Arch hosts (e.g. Ubuntu CI runners): run repo-add in the Arch
        # builder container (which embeds existing .pkg.tar.zst.sig entries),
        # then sign the generated DB archives on the host so private keys never
        # enter Docker.
        abs_out = repo_arch_dir.resolve()
        host_uid = os.getuid()
        host_gid = os.getgid()
        container_pkgs = [f"/out/{p.name}" for p in pkg_files]
        subprocess.run(
            [
                runtime,
                "run",
                "--rm",
                "--security-opt=no-new-privileges",
                "--mount",
                f"type=bind,source={abs_out},target=/out",
                image,
                "bash",
                "-euo",
                "pipefail",
                "-c",
                f'repo-add "/out/{db_tar.name}" "$@" && chown -R {host_uid}:{host_gid} /out',
                "--",
                *container_pkgs,
            ],
            check=True,
        )
        if gpg_key:
            for archive in (db_tar, files_tar):
                if archive.is_file():
                    subprocess.run(
                        ["gpg", "--batch", "--yes", "--detach-sign", "--local-user", gpg_key, str(archive)],
                        check=True,
                    )
    else:
        raise RuntimeError(
            f"'{repo_add_bin}' is not installed and no container fallback is available."
        )

    # Cloudflare R2 / S3 static buckets do not preserve POSIX symlinks created by repo-add.
    # Materialize kanso.db and kanso.files (plus .sig) as regular file copies.
    for stem in (f"{repo_name}.db", f"{repo_name}.files"):
        for suffix in ("", ".sig"):
            target_archive = repo_arch_dir / f"{stem}.tar.zst{suffix}"
            alias_path = repo_arch_dir / f"{stem}{suffix}"
            if not target_archive.is_file():
                continue
            if alias_path.is_symlink() or alias_path.exists():
                alias_path.unlink()
            shutil.copy2(target_archive, alias_path)

    artifacts: list[dict[str, Any]] = []
    for item in sorted(repo_arch_dir.iterdir()):
        if not item.is_file() or item.name == "manifest.json":
            continue
        artifacts.append({
            "name": item.name,
            "size": item.stat().st_size,
            "sha256": sha256_file(item),
        })

    manifest = {
        "repo": repo_name,
        "arch": repo_arch_dir.name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "signed": bool(gpg_key),
        "packages": [p.name for p in pkg_files],
        "artifacts": artifacts,
    }
    (repo_arch_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n",
        encoding="utf-8",
    )
    (repo_arch_dir.parent / "pacman.conf.snippet").write_text(
        generate_pacman_snippet(repo_url=repo_url, signed=bool(gpg_key)),
        encoding="utf-8",
    )
    return manifest


def _export_clean_source_tree(dest: Path) -> None:
    """Create a clean source snapshot excluding dev/test/VM/git artifacts."""
    # NOTE: ignore_patterns matches basenames at every depth, so "Makefile"
    # must not be listed here — it silently dropped native/material/Makefile
    # and broke the kanso-material build. Exclude the root Makefile by path.
    ignore = shutil.ignore_patterns(
        ".git",
        "__pycache__",
        "*.pyc",
        "tests",
        "backups",
        "docs",
        "packaging",
        "preferences.json",
    )
    shutil.copytree(REPO_ROOT, dest, ignore=ignore, symlinks=True)
    for unwanted in (
        dest / "Makefile",
        dest / "scripts" / "vm",
        dest / "scripts" / "ci",
        dest / "scripts" / "packaging",
    ):
        if unwanted.is_dir():
            shutil.rmtree(unwanted)
        elif unwanted.exists():
            unwanted.unlink()


def run_container_builds(plan: dict[str, Any]) -> dict[str, Any]:
    runtime = plan["runtime"]
    if not shutil.which(runtime):
        raise RuntimeError(
            f"Container runtime '{runtime}' is not installed. Use --dry-run or install Docker/Podman."
        )
    repo_arch_dir = Path(plan["repo_arch_dir"])
    repo_arch_dir.mkdir(parents=True, exist_ok=True)

    resolved_repo_root = REPO_ROOT.resolve()
    with tempfile.TemporaryDirectory(prefix="kanso-repo-src-") as tmp_dir:
        clean_src = Path(tmp_dir) / "kanso-src"
        _export_clean_source_tree(clean_src)
        os.chmod(clean_src, 0o755)

        for step in plan["build_steps"]:
            cmd = [
                arg.replace(
                    f"source={resolved_repo_root},target=/src",
                    f"source={clean_src.resolve()},target=/src",
                )
                for arg in step["command"]
            ]
            subprocess.run(cmd, check=True)

    return materialize_static_repo(
        repo_arch_dir,
        repo_name=plan["repo_name"],
        gpg_key=plan["gpg_key"],
        repo_url=plan["repo_url"].rsplit("/", 1)[0],
        runtime=runtime,
        image=plan["image"],
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate all PKGBUILDs, os-release/lsb-release, Polkit policy, and packaging hygiene.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print the isolated container build + R2 publishing plan without running builds.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("dist/kanso-repo"),
        help="Output directory for the Cloudflare R2-ready [kanso] repository.",
    )
    parser.add_argument("--arch", default=DEFAULT_ARCH, help="Target Arch architecture (default: x86_64).")
    parser.add_argument(
        "--repo-url",
        default=DEFAULT_R2_BASE_URL,
        help="Public base URL where the static [kanso] repo will be hosted (e.g. Cloudflare R2).",
    )
    parser.add_argument(
        "--gpg-key",
        default=os.environ.get("KANSO_GPG_KEY") or None,
        help="Optional GPG key fingerprint/ID for signing packages and repo DB.",
    )
    parser.add_argument(
        "--runtime",
        choices=("auto", "docker", "podman"),
        default="auto",
        help="Container runtime for isolated PKGBUILD compilation.",
    )
    parser.add_argument(
        "--image",
        default=DEFAULT_BUILDER_IMAGE,
        help=f"Arch Linux builder container image (default: {DEFAULT_BUILDER_IMAGE}).",
    )
    parser.add_argument(
        "--network",
        default=None,
        help=(
            "Container network mode for the build containers "
            "(default: runtime default bridge). Use 'host' where Docker "
            "bridge DNS cannot resolve public mirrors."
        ),
    )
    parser.add_argument(
        "--packages",
        default="",
        help="Optional comma-separated subset of packages to validate/build.",
    )
    parser.add_argument(
        "--packaging-root",
        type=Path,
        default=PACKAGING_ROOT,
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    selected = (
        tuple(p.strip() for p in args.packages.split(",") if p.strip())
        if args.packages
        else THIRD_PARTY_PACKAGES + PACKAGE_ORDER
    )

    report = validate_packaging_tree(args.packaging_root, packages=selected)
    if not report["ok"]:
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print("Kanso packaging validation FAILED:", file=sys.stderr)
            for err in report["errors"]:
                print(f"  - {err}", file=sys.stderr)
        return 1

    if args.validate and not args.dry_run:
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(f"Validated {len(report['packages'])} Kanso OS packages cleanly:")
            for pkg in report["packages"]:
                print(f"  - {pkg['pkgname']} {pkg['pkgver']}-{pkg['pkgrel']} ({','.join(pkg['arch'])})")
        return 0

    plan = build_plan(
        output_dir=args.output_dir,
        packaging_root=args.packaging_root,
        packages=selected,
        arch=args.arch,
        runtime=args.runtime,
        image=args.image,
        repo_url=args.repo_url,
        gpg_key=args.gpg_key,
        network=args.network,
    )

    if args.dry_run:
        payload = {"validation": report, "plan": plan}
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"[dry-run] Validated {len(selected)} packages for [{REPO_NAME}] ({args.arch})")
            print(f"[dry-run] Container runtime: {plan['runtime']} ({plan['image']})")
            print(f"[dry-run] GPG signing: {'enabled (' + plan['gpg_key'] + ')' if plan['gpg_signing'] else 'disabled'}")
            print(f"[dry-run] Build order: {' -> '.join(plan['packages'])}")
            print(f"[dry-run] Repo DB command: {' '.join(plan['repo_add_command'])}")
            print(f"[dry-run] Static R2 output: {plan['output_dir']}")
        return 0

    manifest = run_container_builds(plan)
    if args.json:
        print(json.dumps({"validation": report, "manifest": manifest}, indent=2))
    else:
        print(f"Built [{REPO_NAME}] repository at {plan['repo_arch_dir']} ({len(manifest['packages'])} packages)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
