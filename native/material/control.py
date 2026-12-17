#!/usr/bin/env python3
"""Explicit, session-only lifecycle for the private native material probe."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time

SOURCE = Path(__file__).resolve().parent
SUPPORTED_COMMIT = "11cbc6c577b84ffb1edf4df3fc5b6128c3ae6947"
ARTIFACTS = (
    "native-material.so", "material-demo", "libnative-material-client.so", "protocol-test", "descriptor-test", "damage-test",
    "protocol.o", "protocol.c", "server.h", "client.h", "commit-protocol.o",
    "commit-protocol.c", "commit-client.h",
)
DEPENDENCIES = {
    "AQUAMARINE_VERSION": "Aquamarine", "HYPRUTILS_VERSION": "Hyprutils",
    "HYPRGRAPHICS_VERSION": "Hyprgraphics", "HYPRCURSOR_VERSION": "Hyprcursor",
    "HYPRLANG_VERSION": "Hyprlang",
}


def run(*args: str) -> str:
    return subprocess.run(args, check=True, text=True, capture_output=True, timeout=30).stdout.strip()


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compiler(path: Path) -> str:
    text = run("readelf", "-p", ".comment", str(path))
    matches = re.findall(r"GCC: \(GNU\) ([^\n]+)", text)
    if not matches or len(set(matches)) != 1:
        raise ValueError("An unambiguous GCC compiler identity is required")
    return matches[0].strip()


def headers() -> dict[str, str]:
    includes = shlex.split(run("pkg-config", "--cflags-only-I", "hyprland"))
    for flag in includes:
        candidate = Path(flag[2:]) / "src/version.h"
        if flag.startswith("-I") and candidate.is_file():
            return dict(re.findall(r'^#define\s+(\w+)\s+"([^"]+)"', candidate.read_text(), re.M))
    raise ValueError("Installed Hyprland version headers are unavailable")


def receipt(directory: Path) -> None:
    info = headers()
    if info.get("GIT_COMMIT_HASH") != SUPPORTED_COMMIT:
        raise ValueError("Only the declared Hyprland 0.57.2 source profile is supported")
    data = {
        "schema": 1, "commit": info["GIT_COMMIT_HASH"],
        "headers_clean": info.get("GIT_DIRTY") == "clean",
        "compiler": compiler(directory / "native-material.so"),
        "dependencies": {value: info[key] for key, value in DEPENDENCIES.items()},
        "files": {name: sha(directory / name) for name in ARTIFACTS if (directory / name).is_file()},
    }
    (directory / "build.json").write_text(json.dumps(data, indent=2) + "\n")


def compatible(built: dict, running: dict, live_compiler: str) -> None:
    if built.get("schema") != 1 or built.get("commit") != SUPPORTED_COMMIT or running.get("commit") != SUPPORTED_COMMIT:
        raise ValueError("Unsupported compositor source profile; no plugin was loaded")
    if built.get("headers_clean") is not True or running.get("dirty") is not False:
        raise ValueError("Modified compositor source profiles require separate validation")
    if built.get("compiler") != live_compiler:
        raise ValueError("Compositor/compiler mismatch; rebuild with the running compositor's compiler")
    abi = SUPPORTED_COMMIT + "".join(
        "_" + key + "_" + ".".join(built["dependencies"][name].split(".")[:2])
        for key, name in (("aq", "Aquamarine"), ("hu", "Hyprutils"), ("hg", "Hyprgraphics"), ("hc", "Hyprcursor"), ("hlg", "Hyprlang"))
    )
    if running.get("abiHash") != abi:
        raise ValueError("Compositor ABI mismatch; no plugin was loaded")
    for name, version in built["dependencies"].items():
        if running.get("build" + name) != version or running.get("system" + name) != version:
            raise ValueError(f"{name} dependency mismatch; no plugin was loaded")


def preflight(directory: Path) -> dict:
    built = json.loads((directory / "build.json").read_text())
    if built.get("files", {}).get("native-material.so") != sha(directory / "native-material.so"):
        raise ValueError("Plugin bytes differ from their build receipt; rebuild before loading")
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    instances = json.loads(run("hyprctl", "-j", "instances"))
    instance = next((item for item in instances if item.get("instance") == signature), None)
    if not instance or not isinstance(instance.get("pid"), int):
        raise ValueError("Run this command inside the intended Hyprland session")
    running = json.loads(run("hyprctl", "-j", "version"))
    compatible(built, running, compiler(Path(f"/proc/{instance['pid']}/exe")))
    return running


def loaded(directory: Path) -> bool:
    plugins = json.loads(run("hyprctl", "-j", "plugin", "list"))
    if not isinstance(plugins, list) or any(not isinstance(item, dict) or not isinstance(item.get("name"), str) for item in plugins):
        raise ValueError("Cannot establish renderer state; build artifacts were preserved")
    return any(item["name"] == "native-material" for item in plugins)


def disable(directory: Path) -> None:
    if loaded(directory):
        state = json.loads(run("hyprctl", "materialstatus"))
        if "retiring" in state:
            retirement = ("hyprctl", "materialretire") if state.get("retire_command") else ("hyprctl", "dispatch", "glassretire")
            if run(*retirement) != "ok":
                raise ValueError("Renderer retirement failed; module was preserved")
            deadline = time.monotonic() + 3
            quiet = None
            while time.monotonic() < deadline:
                state = json.loads(run("hyprctl", "materialstatus"))
                if state.get("retiring") is not True:
                    raise ValueError("Renderer did not retire; module was preserved")
                if state.get("surfaces") == 0 and state.get("managers") == 0:
                    if quiet is None:
                        quiet = time.monotonic()
                    elif time.monotonic() - quiet >= .15:
                        break
                else:
                    quiet = None
                time.sleep(.02)
            else:
                raise ValueError("Rendering is off, but a client has not released its material resources; close attached glass applications and retry disable")
        elif state.get("surfaces") != 0:
            raise ValueError("This older renderer cannot drain clients; close attached glass applications before disable, then rebuild")
        result = run("hyprctl", "plugin", "unload", str(directory / "native-material.so"))
        if result != "ok":
            raise ValueError(result)


def remove(directory: Path) -> None:
    # Refuse every modification if any receipt-owned file was replaced.
    built = json.loads((directory / "build.json").read_text())
    files = built.get("files", {})
    if not files or any(name not in ARTIFACTS for name in files):
        raise ValueError("Invalid build receipt")
    for name, digest in files.items():
        path = directory / name
        if path.is_symlink() or (path.exists() and sha(path) != digest):
            raise ValueError(f"Preserving modified artifact: {name}")
    disable(directory)
    for name in files:
        (directory / name).unlink(missing_ok=True)
    (directory / "build.json").unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("build", "receipt", "check", "enable", "disable", "status", "remove"))
    parser.add_argument("--build-dir", type=Path, default=Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "native-material-build")
    args = parser.parse_args(argv)
    directory = args.build_dir.expanduser().resolve()
    try:
        if not re.fullmatch(r"[\w/.-]+", str(directory)):
            raise ValueError("Build directory must contain letters, digits, /, _, . or -")
        if args.command == "build":
            if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and loaded(directory):
                raise ValueError("Disable the renderer before rebuilding its loaded shared library")
            subprocess.run(["make", "--always-make", "-C", str(SOURCE), f"BUILD={directory}", "all", "check"], check=True, timeout=300)
        elif args.command == "receipt":
            receipt(directory)
        elif args.command == "check":
            print(json.dumps({"compatible": True, "running": preflight(directory)}))
        elif args.command == "enable":
            preflight(directory)
            if not loaded(directory):
                result = run("hyprctl", "plugin", "load", str(directory / "native-material.so"))
                if result != "ok":
                    raise ValueError(result)
            state = run("hyprctl", "materialstatus")
            if json.loads(state).get("retiring") is True:
                raise ValueError("Renderer retirement is pending; close attached glass applications and finish disable before re-enabling")
            print(state)
        elif args.command == "disable":
            disable(directory)
            print("Renderer disabled for this session")
        elif args.command == "status":
            print(run("hyprctl", "materialstatus") if loaded(directory) else '{"enabled":false}')
        else:
            remove(directory)
            print("Receipt-owned build artifacts removed")
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"native material: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
