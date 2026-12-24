#!/usr/bin/env python3
"""Build, seal, compress, and validate portable Kanso OS .qcow2 VM images ("Try Without USB").

Pipeline stages:
  1. Generate NoCloud `cidata` seed ISO (JSON user-data + meta-data) for zero-touch install.
  2. Boot a Kanso OS ISO in headless UEFI KVM (`qemu-system-x86_64`) until automatic poweroff.
  3. Seal the installed image (empty `/etc/machine-id`, strip SSH host keys & pacman cache, `fstrim`).
  4. Compress with `qemu-img convert -c -O qcow2 -o compression_type=zstd`.
  5. Generate SHA-256 checksums and Quick-Start launcher notes for Linux (QEMU/KVM), Windows, and macOS (UTM).

Includes `--validate` and `--dry-run` modes that run cleanly without root, KVM, or downloads.
"""
from __future__ import annotations

import argparse
import configparser
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ISO_DIR = REPO_ROOT / "packaging" / "iso"
RUST_INSTALLER_DIR = REPO_ROOT / "native" / "installer"

FORBIDDEN_ISO_DEV_PACKAGES: tuple[str, ...] = (
    "base-devel",
    "rustup",
    "stow",
    "uv",
    "gcc",
    "cmake",
    "make",
)

FORBIDDEN_LEGACY_BRAND_TOKENS: tuple[str, ...] = (
    "dev.zen_dotfiles",
    "org.zen_desktop",
    "zen-dotfiles",
    "zen-login.png",
    "zen-mark.png",
)

REQUIRED_ISO_FILES: tuple[str, ...] = (
    "profiledef.sh",
    "pacman.conf",
    "packages.x86_64",
    "efiboot/loader/loader.conf",
    "efiboot/loader/entries/01-kanso-iso.conf",
    "syslinux/syslinux.cfg",
    "builder/Dockerfile",
    "builder/build-iso.sh",
    "builder/build-root-image.sh",
    "builder/build-offline-mirror.sh",
    "airootfs/etc/kmscon/kmscon.conf",
    "airootfs/root/.automated_script.sh",
    "airootfs/usr/local/bin/kanso-try-live",
    "airootfs/usr/local/bin/kanso-hardware-detect",
    "airootfs/usr/local/bin/kanso-limine-snapshots",
)

REQUIRED_RUST_INSTALLER_FILES: tuple[str, ...] = (
    "Cargo.toml",
    "Cargo.lock",
    "crates/kanso-installer-core/Cargo.toml",
    "crates/kanso-installer-cli/Cargo.toml",
    "crates/kanso-installer-gui/Cargo.toml",
)

OVMF_CODE_CANDIDATES: tuple[str, ...] = (
    "/usr/share/edk2/x64/OVMF_CODE.4m.fd",
    "/usr/share/edk2/x64/OVMF_CODE.fd",
    "/usr/share/OVMF/OVMF_CODE.fd",
    "/usr/share/qemu/edk2-x86_64-code.fd",
)

OVMF_VARS_CANDIDATES: tuple[str, ...] = (
    "/usr/share/edk2/x64/OVMF_VARS.4m.fd",
    "/usr/share/edk2/x64/OVMF_VARS.fd",
    "/usr/share/OVMF/OVMF_VARS.fd",
    "/usr/share/qemu/edk2-i386-vars.fd",
)


@dataclass(frozen=True)
class VmBuildSpec:
    iso_path: Path
    output_dir: Path
    version: str
    disk_size_gb: int = 32
    memory_mb: int = 4096
    cpus: int = 4
    username: str = "kanso"
    password: str = "kanso"
    hostname: str = "kanso-vm"
    timezone: str = "UTC"
    keyboard: str = "us"

    @property
    def output_qcow2(self) -> Path:
        return self.output_dir / f"kanso-os-{self.version}-x86_64.qcow2"

    @property
    def output_sha256(self) -> Path:
        return self.output_dir / f"kanso-os-{self.version}-x86_64.qcow2.sha256"

    @property
    def quickstart_path(self) -> Path:
        return self.output_dir / "QUICKSTART.md"


def read_repo_version(repo_root: Path = REPO_ROOT) -> str:
    # VERSION (via project_metadata) is the single desktop version source;
    # fall back to the base version only for source archives without it.
    try:
        scripts_dir = str(Path(__file__).resolve().parent.parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from project_metadata import version

        return version(Path(repo_root))
    except Exception:
        return "0.1.0"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_cidata_payload(spec: VmBuildSpec) -> dict[str, Any]:
    """Generate the NoCloud cidata JSON payload for unattended KVM VM installation."""
    return {
        "kanso": {
            "keyboard": spec.keyboard,
            "timezone": spec.timezone,
            "locale": "en_US.UTF-8",
            "hostname": spec.hostname,
            "user": {
                "full_name": "Kanso OS",
                "username": spec.username,
                "password": spec.password,
            },
            # This pipeline always boots the ISO under OVMF (UEFI); say so
            # explicitly so the installer refuses a mismatched BIOS boot.
            "firmware": "uefi",
            "disk": {
                "target": "/dev/vda",
                "mode": "full_disk",
            },
            "security": {
                "luks_enabled": False,
            },
            "qemu_guest_agent": True,
            "post_install_action": "poweroff",
        }
    }


def build_cidata_metadata(spec: VmBuildSpec) -> str:
    return f"instance-id: kanso-vm-{spec.version}\nlocal-hostname: {spec.hostname}\n"


def detect_ovmf_firmware() -> tuple[str, str]:
    code = next((p for p in OVMF_CODE_CANDIDATES if Path(p).is_file()), OVMF_CODE_CANDIDATES[0])
    vars_tpl = next((p for p in OVMF_VARS_CANDIDATES if Path(p).is_file()), OVMF_VARS_CANDIDATES[0])
    return code, vars_tpl


def build_seal_commands(staging_qcow2: Path) -> list[list[str]]:
    """Return guest-sealing commands run via virt-customize on the freshly installed image."""
    return [
        [
            "virt-customize",
            "-a",
            str(staging_qcow2),
            "--run-command",
            "truncate -s 0 /etc/machine-id",
            "--run-command",
            "rm -f /etc/ssh/ssh_host_*",
            "--run-command",
            "rm -rf /var/cache/pacman/pkg/* /tmp/* /var/tmp/* /var/log/journal/*",
            "--run-command",
            "fstrim -av || true",
        ]
    ]


def build_compress_command(staging_qcow2: Path, output_qcow2: Path) -> list[str]:
    return [
        "qemu-img",
        "convert",
        "-c",
        "-O",
        "qcow2",
        "-o",
        "compression_type=zstd",
        str(staging_qcow2),
        str(output_qcow2),
    ]


def build_kvm_install_command(
    spec: VmBuildSpec,
    *,
    staging_qcow2: Path,
    cidata_iso: Path,
    ovmf_code: str,
    ovmf_vars: Path,
) -> list[str]:
    return [
        "qemu-system-x86_64",
        "-name",
        f"kanso-vm-builder-{spec.version}",
        "-machine",
        "type=q35,accel=kvm:tcg",
        "-cpu",
        "host",
        "-smp",
        str(spec.cpus),
        "-m",
        str(spec.memory_mb),
        "-display",
        "none",
        "-serial",
        "stdio",
        "-no-reboot",
        "-drive",
        f"if=pflash,format=raw,readonly=on,file={ovmf_code}",
        "-drive",
        f"if=pflash,format=raw,file={ovmf_vars}",
        "-drive",
        f"file={staging_qcow2},if=virtio,format=qcow2,discard=unmap,detect-zeroes=unmap",
        "-drive",
        f"file={spec.iso_path},media=cdrom,readonly=on",
        "-drive",
        f"file={cidata_iso},media=cdrom,readonly=on",
        "-boot",
        "order=dc",
        "-netdev",
        "user,id=net0",
        "-device",
        "virtio-net-pci,netdev=net0",
        "-device",
        "virtio-rng-pci",
    ]


def render_quickstart_markdown(spec: VmBuildSpec) -> str:
    img_name = spec.output_qcow2.name
    return f"""# Kanso OS — Try Without USB (`.qcow2` VM Quick Start)

Image: `{img_name}`
Default VM credentials: username **`{spec.username}`** / password **`{spec.password}`**
Root filesystem: compressed Btrfs (`@`, `@home`, `@factory` snapshot) with Limine UEFI boot.

---

## 1. Linux (QEMU / KVM)

```bash
qemu-system-x86_64 \\
  -enable-kvm -machine q35 -cpu host -smp 4 -m 4096 \\
  -drive if=pflash,format=raw,readonly=on,file=/usr/share/edk2/x64/OVMF_CODE.4m.fd \\
  -drive file=./{img_name},if=virtio,format=qcow2,discard=unmap \\
  -device virtio-vga-gl -display gtk,gl=on \\
  -device virtio-net-pci,netdev=net0 -netdev user,id=net0 \\
  -device intel-hda -device hda-duplex
```

> Tip: For copy-on-write experiments without modifying the downloaded image, create an overlay first:
> `qemu-img create -f qcow2 -b {img_name} -F qcow2 kanso-session.qcow2`

---

## 2. Windows (QEMU for Windows / WHPX)

Install QEMU for Windows (e.g. `winget install SoftwareFreedomConservancy.QEMU`), then run in PowerShell:

```powershell
qemu-system-x86_64.exe `
  -accel whpx -machine q35 -smp 4 -m 4096 `
  -drive if=pflash,format=raw,readonly=on,file="C:\\Program Files\\qemu\\share\\edk2-x86_64-code.fd" `
  -drive file=.\\{img_name},if=virtio,format=qcow2 `
  -device virtio-vga -display sdl `
  -device virtio-net-pci,netdev=net0 -netdev user,id=net0
```

> Using VirtualBox or Hyper-V instead? Convert once with:
> `qemu-img convert -O vdi {img_name} kanso-os.vdi` (VirtualBox, enable EFI in VM Settings) or `-O vhdx` (Hyper-V Gen 2).

---

## 3. macOS (UTM)

1. Install [UTM](https://mac.getutm.app/) (`brew install --cask utm`).
2. Click **Create a New Virtual Machine** -> **Emulate** (Apple Silicon) or **Virtualize** (Intel Mac) -> **Other**.
3. Check **Skip ISO boot**, set **4096 MB RAM** and **4 CPU cores**, and leave **UEFI Boot** enabled.
4. Open VM **Settings -> Drives -> New -> Import**, select `{img_name}` with interface **VirtIO**, and remove the default empty drive.
5. Under **Display**, choose `virtio-gpu-pci` (or `virtio-gpu-gl-pci` where supported) and click **Start**.
"""


def validate_iso_and_vm_pipeline(iso_dir: Path = ISO_DIR) -> dict[str, Any]:
    """Validate archiso profile, shell scripts, pacman config, installer modules, and VM spec."""
    errors: list[str] = []
    checked_scripts: list[str] = []

    for rel in REQUIRED_ISO_FILES:
        target = iso_dir / rel
        if not target.is_file():
            errors.append(f"Missing required ISO file: packaging/iso/{rel}")

    for rel in REQUIRED_RUST_INSTALLER_FILES:
        target = RUST_INSTALLER_DIR / rel
        if not target.is_file():
            errors.append(f"Missing required Rust installer file: native/installer/{rel}")

    # Reject weakened policies and stale repository addresses in the installed root.
    pacman_conf = iso_dir / "pacman.conf"
    if pacman_conf.is_file():
        config = configparser.ConfigParser(allow_no_value=True, interpolation=None)
        try:
            config.read(pacman_conf, encoding="utf-8")
            if config.get("kanso", "Server", fallback="") != "https://raw.githubusercontent.com/zennbuilds/kanso-os/main/$arch":
                errors.append("packaging/iso/pacman.conf must use the official [kanso] repository.")
            if config.get("kanso", "SigLevel", fallback="") != "Required TrustedOnly":
                errors.append("Kanso packages and databases must require trusted signatures.")
        except configparser.Error as exc:
            errors.append(f"Invalid packaging/iso/pacman.conf: {exc}")

    # Validate packages.x86_64 has zero dev bloat and includes required live tools.
    pkg_file = iso_dir / "packages.x86_64"
    iso_packages: list[str] = []
    if pkg_file.is_file():
        iso_packages = [
            line.strip()
            for line in pkg_file.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        for forbidden in FORBIDDEN_ISO_DEV_PACKAGES:
            if forbidden in iso_packages:
                errors.append(f"packaging/iso/packages.x86_64 must not contain developer package: {forbidden}")
        for required_pkg in ("kmscon", "btrfs-progs", "cryptsetup", "limine", "python", "squashfs-tools"):
            if required_pkg not in iso_packages:
                errors.append(f"packaging/iso/packages.x86_64 is missing required live package: {required_pkg}")

    # Syntax-check every bash script under iso/ using `bash -n`.
    bash_scripts = sorted(
        p
        for p in iso_dir.rglob("*")
        if p.is_file()
        and (
            p.suffix == ".sh"
            or p.name in ("kanso-try-live", "kanso-hardware-detect", "kanso-limine-snapshots")
        )
    )
    for script in bash_scripts:
        rel = str(script.relative_to(iso_dir))
        checked_scripts.append(rel)
        proc = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            errors.append(f"bash -n failed for packaging/iso/{rel}: {proc.stderr.strip()}")

    # Check zero legacy Zen branding tokens across iso/ text files.
    for path in sorted(iso_dir.rglob("*")):
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for token in FORBIDDEN_LEGACY_BRAND_TOKENS:
            if token in content:
                errors.append(f"Forbidden legacy identifier {token!r} found in packaging/iso/{path.relative_to(iso_dir)}")

    # Validate generated cidata payload shape & rules match the Rust installer contract.
    try:
        sample_spec = VmBuildSpec(
            iso_path=Path("dist/iso/kanso-os-0.1.0-x86_64.iso"),
            output_dir=Path("dist/vm"),
            version=read_repo_version(),
        )
        payload = build_cidata_payload(sample_spec)
        kanso_cfg = payload.get("kanso", {})
        if kanso_cfg.get("post_install_action") != "poweroff":
            errors.append("VM cidata payload must set post_install_action='poweroff'.")
        if kanso_cfg.get("firmware") not in ("uefi", "bios"):
            errors.append("VM cidata payload must specify firmware ('uefi' or 'bios').")
        if not kanso_cfg.get("disk", {}).get("target", "").startswith("/dev/"):
            errors.append("VM cidata payload must specify a valid /dev/ disk target.")
        if len(kanso_cfg.get("user", {}).get("password", "")) < 4:
            errors.append("VM cidata payload password must be at least 4 characters.")
        build_root_text = (iso_dir / "builder" / "build-root-image.sh").read_text(encoding="utf-8")
        if "Exec=/usr/local/bin/kanso-installer-gui" not in build_root_text:
            errors.append("LiveInstall.desktop must launch the native /usr/local/bin/kanso-installer-gui.")
        if "kitty" in build_root_text and "LiveInstall" in build_root_text:
            errors.append("LiveInstall.desktop must not wrap the installer inside kitty/TUI.")
    except Exception as exc:
        errors.append(f"Failed validating installer cidata payload: {exc}")

    return {
        "ok": not errors,
        "errors": errors,
        "checked_scripts": checked_scripts,
        "iso_package_count": len(iso_packages),
    }


def build_plan(spec: VmBuildSpec) -> dict[str, Any]:
    ovmf_code, ovmf_vars_tpl = detect_ovmf_firmware()
    work_stub = spec.output_dir / ".work"
    staging_qcow2 = work_stub / "kanso-staging.qcow2"
    cidata_iso = work_stub / "cidata.iso"
    ovmf_vars = work_stub / "OVMF_VARS.fd"

    return {
        "iso_path": str(spec.iso_path),
        "output_qcow2": str(spec.output_qcow2),
        "output_sha256": str(spec.output_sha256),
        "quickstart_path": str(spec.quickstart_path),
        "disk_size_gb": spec.disk_size_gb,
        "cidata_payload": build_cidata_payload(spec),
        "ovmf_code": ovmf_code,
        "ovmf_vars_template": ovmf_vars_tpl,
        "create_disk_command": ["qemu-img", "create", "-f", "qcow2", str(staging_qcow2), f"{spec.disk_size_gb}G"],
        "kvm_install_command": build_kvm_install_command(
            spec,
            staging_qcow2=staging_qcow2,
            cidata_iso=cidata_iso,
            ovmf_code=ovmf_code,
            ovmf_vars=ovmf_vars,
        ),
        "seal_commands": build_seal_commands(staging_qcow2),
        "compress_command": build_compress_command(staging_qcow2, spec.output_qcow2),
        "quickstart_platforms": ["Linux (QEMU/KVM)", "Windows", "macOS (UTM)"],
    }


def create_cidata_iso(cidata_dir: Path, output_iso: Path) -> None:
    if shutil.which("xorriso"):
        cmd = [
            "xorriso",
            "-as",
            "mkisofs",
            "-output",
            str(output_iso),
            "-volid",
            "CIDATA",
            "-joliet",
            "-rock",
            str(cidata_dir),
        ]
    elif shutil.which("genisoimage"):
        cmd = ["genisoimage", "-output", str(output_iso), "-V", "CIDATA", "-r", "-J", str(cidata_dir)]
    elif shutil.which("mkisofs"):
        cmd = ["mkisofs", "-output", str(output_iso), "-V", "CIDATA", "-r", "-J", str(cidata_dir)]
    else:
        raise RuntimeError("Need xorriso, genisoimage, or mkisofs to create the NoCloud cidata seed ISO.")
    subprocess.run(cmd, check=True)


def run_build(spec: VmBuildSpec) -> dict[str, Any]:
    if not spec.iso_path.is_file():
        raise FileNotFoundError(f"Kanso OS ISO not found: {spec.iso_path}")
    for binary in ("qemu-system-x86_64", "qemu-img", "virt-customize"):
        if not shutil.which(binary):
            raise RuntimeError(f"Required VM pipeline tool not found in PATH: {binary}")

    ovmf_code, ovmf_vars_tpl = detect_ovmf_firmware()
    if not Path(ovmf_code).is_file() or not Path(ovmf_vars_tpl).is_file():
        raise FileNotFoundError(f"OVMF UEFI firmware not found ({ovmf_code} / {ovmf_vars_tpl}).")

    spec.output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kanso-vm-build-") as tmp_str:
        work = Path(tmp_str)
        cidata_dir = work / "cidata"
        cidata_dir.mkdir()
        (cidata_dir / "meta-data").write_text(build_cidata_metadata(spec), encoding="utf-8")
        (cidata_dir / "kanso-install.json").write_text(
            json.dumps(build_cidata_payload(spec), indent=2) + "\n",
            encoding="utf-8",
        )
        cidata_iso = work / "cidata.iso"
        create_cidata_iso(cidata_dir, cidata_iso)

        ovmf_vars = work / "OVMF_VARS.fd"
        shutil.copy2(ovmf_vars_tpl, ovmf_vars)

        staging_qcow2 = work / "kanso-staging.qcow2"
        subprocess.run(["qemu-img", "create", "-f", "qcow2", str(staging_qcow2), f"{spec.disk_size_gb}G"], check=True)

        # Unattended UEFI KVM install until installer powers off cleanly.
        subprocess.run(
            build_kvm_install_command(
                spec,
                staging_qcow2=staging_qcow2,
                cidata_iso=cidata_iso,
                ovmf_code=ovmf_code,
                ovmf_vars=ovmf_vars,
            ),
            check=True,
        )

        # Seal the installed disk image.
        for seal_cmd in build_seal_commands(staging_qcow2):
            subprocess.run(seal_cmd, check=True)

        # Compress with zstd into final portable .qcow2 image.
        subprocess.run(build_compress_command(staging_qcow2, spec.output_qcow2), check=True)

    digest = sha256_file(spec.output_qcow2)
    spec.output_sha256.write_text(f"{digest}  {spec.output_qcow2.name}\n", encoding="utf-8")
    spec.quickstart_path.write_text(render_quickstart_markdown(spec), encoding="utf-8")
    return {
        "ok": True,
        "output_qcow2": str(spec.output_qcow2),
        "sha256": digest,
        "quickstart_path": str(spec.quickstart_path),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", action="store_true", help="Validate ISO profile, scripts, installer & VM pipeline.")
    parser.add_argument("--dry-run", action="store_true", help="Validate and emit the complete VM build plan without running KVM.")
    parser.add_argument("--iso", type=Path, default=None, help="Path to built Kanso OS ISO image.")
    parser.add_argument("--output-dir", type=Path, default=Path("dist/vm"), help="Output directory for .qcow2 and QUICKSTART.md.")
    parser.add_argument("--version", default=read_repo_version(), help="Version tag for the output .qcow2 filename.")
    parser.add_argument("--disk-size-gb", type=int, default=32, help="Virtual disk size in GiB (default: 32).")
    parser.add_argument("--memory-mb", type=int, default=4096, help="KVM RAM in MiB during install (default: 4096).")
    parser.add_argument("--cpus", type=int, default=4, help="vCPU count during install (default: 4).")
    parser.add_argument("--write-quickstart", action="store_true", help="Write QUICKSTART.md into --output-dir even during --dry-run.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    validation = validate_iso_and_vm_pipeline(ISO_DIR)
    if not validation["ok"]:
        if args.json:
            print(json.dumps(validation, indent=2))
        else:
            print("Kanso ISO/VM validation FAILED:", file=sys.stderr)
            for err in validation["errors"]:
                print(f"  - {err}", file=sys.stderr)
        return 1

    if args.validate and not args.dry_run:
        if args.json:
            print(json.dumps(validation, indent=2))
        else:
            print(
                f"Validated Kanso OS ISO & VM pipeline cleanly "
                f"({len(validation['checked_scripts'])} bash scripts, {validation['iso_package_count']} live ISO packages)."
            )
        return 0

    iso_path = args.iso or Path(f"dist/iso/kanso-os-{args.version}-x86_64.iso")
    spec = VmBuildSpec(
        iso_path=iso_path,
        output_dir=args.output_dir,
        version=args.version,
        disk_size_gb=args.disk_size_gb,
        memory_mb=args.memory_mb,
        cpus=args.cpus,
    )
    plan = build_plan(spec)

    if args.dry_run:
        if args.write_quickstart:
            spec.output_dir.mkdir(parents=True, exist_ok=True)
            spec.quickstart_path.write_text(render_quickstart_markdown(spec), encoding="utf-8")
        payload = {"validation": validation, "plan": plan}
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"[dry-run] Kanso OS .qcow2 VM Image Plan (v{spec.version})")
            print(f"[dry-run] Source ISO : {plan['iso_path']}")
            print(f"[dry-run] Output IMG : {plan['output_qcow2']}")
            print(f"[dry-run] Seal steps : {' '.join(plan['seal_commands'][0])}")
            print(f"[dry-run] Compress   : {' '.join(plan['compress_command'])}")
            print(f"[dry-run] Quickstart : {plan['quickstart_path']} ({', '.join(plan['quickstart_platforms'])})")
        return 0

    result = run_build(spec)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Built sealed & zstd-compressed VM image: {result['output_qcow2']}")
        print(f"Quick-start guide written to: {result['quickstart_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
