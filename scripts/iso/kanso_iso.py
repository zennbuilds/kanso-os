#!/usr/bin/env python3
"""Unified CLI entrypoint for Kanso OS ISO & .qcow2 VM image pipelines."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
ISO_BUILDER = REPO_ROOT / "packaging" / "iso" / "builder" / "build-iso.sh"
VM_BUILDER = SCRIPT_DIR / "build_vm_image.py"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate ISO profile, builder scripts, installer & VM pipeline.")
    p_val.add_argument("--json", action="store_true", help="Emit JSON report.")

    p_iso = sub.add_parser("build-iso", help="Run packaging/iso/builder/build-iso.sh (supports --local-repo and --dry-run).")
    p_iso.add_argument("--local-repo", default="", help="Local [kanso] repo directory for dev builds.")
    p_iso.add_argument("--repo-url", default="", help="Public R2 [kanso] repo URL.")
    p_iso.add_argument("--output-dir", default="", help="Output directory for ISO.")
    p_iso.add_argument("--dry-run", action="store_true", help="Print build plan without executing.")

    p_vm = sub.add_parser("build-vm", help="Run scripts/iso/build_vm_image.py (supports --dry-run and --validate).")
    p_vm.add_argument("--iso", default="", help="Path to built Kanso OS ISO.")
    p_vm.add_argument("--output-dir", default="dist/vm", help="Output directory for .qcow2 image.")
    p_vm.add_argument("--dry-run", action="store_true", help="Print build plan without running KVM.")
    p_vm.add_argument("--json", action="store_true", help="Emit JSON output.")

    args = parser.parse_args(argv)
    if args.command == "validate":
        cmd = [sys.executable, str(VM_BUILDER), "--validate"]
        if args.json:
            cmd.append("--json")
        return subprocess.run(cmd, check=False).returncode

    if args.command == "build-iso":
        cmd = ["bash", str(ISO_BUILDER)]
        if args.local_repo:
            cmd.extend(["--local-repo", args.local_repo])
        if args.repo_url:
            cmd.extend(["--repo-url", args.repo_url])
        if args.output_dir:
            cmd.extend(["--output-dir", args.output_dir])
        if args.dry_run:
            cmd.append("--dry-run")
        return subprocess.run(cmd, check=False).returncode

    if args.command == "build-vm":
        cmd = [sys.executable, str(VM_BUILDER), "--output-dir", args.output_dir]
        if args.iso:
            cmd.extend(["--iso", args.iso])
        if args.dry_run:
            cmd.append("--dry-run")
        if args.json:
            cmd.append("--json")
        return subprocess.run(cmd, check=False).returncode

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
