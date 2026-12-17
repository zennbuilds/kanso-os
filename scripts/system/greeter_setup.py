#!/usr/bin/env python3
"""Prepare a reversible graphical login on Plymouth’s tty1 for the next boot."""

from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
MANAGED_FILES = (
    "etc/greetd/config.toml",
    "etc/greetd/regreet.toml",
    "etc/greetd/regreet.css",
    "etc/pam.d/greetd",
    "etc/systemd/system/greetd.service",
    "usr/share/backgrounds/kanso-login.png",
    "usr/share/backgrounds/kanso-mark.png",
    "usr/local/libexec/kanso-greeter",
    "usr/local/lib/kanso-greeter/login.py",
    "usr/local/lib/kanso-greeter/auth.py",
    "etc/greetd/appearance.json",
    "usr/local/libexec/kanso-start-hyprland",
    "usr/local/share/wayland-sessions/hyprland.desktop",
    "usr/local/lib/kanso-greeter/scene_visuals.py",
    "usr/local/lib/kanso-greeter/login_style.py",
    "usr/local/lib/kanso-greeter/login_clock.py",
    "usr/local/lib/kanso-greeter/clock-fonts.zip",
)
LEGACY_FILES = MANAGED_FILES[:7]
APPEARANCE_FILES = {
    "etc/greetd/appearance.json": "appearance.json",
    "etc/greetd/regreet.css": "regreet.css",
    "usr/share/backgrounds/kanso-login.png": "kanso-login.png",
    "usr/share/backgrounds/kanso-mark.png": "kanso-mark.png",
}
LINK_NAMES = {
    "greetd.service",
    "ly@tty2.service",
    "display-manager.service",
    "getty@tty1.service",
    "getty@tty2.service",
}
EXPECTED_LY_LINK = "etc/systemd/system/multi-user.target.wants/ly@tty2.service"
PACKAGES = ("greetd", "greetd-regreet", "cage", "python-gobject", "python-cairo", "python-pillow", "inter-font")
GREETER_COMMAND = (
    "env GTK_USE_PORTAL=0 GDK_DEBUG=no-portals dbus-run-session "
    "cage -s -mlast -d -- /usr/local/libexec/kanso-greeter"
)
UNIT_MARKER = "# Managed by scripts/system/greeter_setup.sh."
STOCK_GREETD_PAM = b'''#%PAM-1.0
auth required pam_securetty.so
auth requisite pam_nologin.so
auth include system-local-login
account include system-local-login
session include system-local-login
'''


class SetupError(RuntimeError):
    pass


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def relative_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts):
        raise SetupError(f"Unsafe path in setup state: {value!r}")
    return path


class GreeterSetup:
    def __init__(self, root: Path = Path("/"), *, testing: bool = False):
        self.root = root.resolve()
        self.testing = testing
        if testing and (not root.exists() or self.root == Path("/")):
            raise SetupError("Test mode requires an existing, isolated root other than /")
        self.state_dir = self.path("var/lib/kanso-greeter-setup")
        self.state_file = self.state_dir / "state.json"
        self.lock_file = self.path("run/lock/kanso-greeter-setup.lock")

    def path(self, relative: str) -> Path:
        return self.root / relative_path(relative)

    def _check_ancestors(self, path: Path, *, include_leaf: bool = False) -> None:
        try:
            relative = path.relative_to(self.root)
        except ValueError as exc:
            raise SetupError(f"Path escapes selected root: {path}") from exc
        parts = relative.parts if include_leaf else relative.parts[:-1]
        current = self.root
        for part in parts:
            current = current / part
            try:
                mode = current.lstat().st_mode
            except FileNotFoundError:
                break
            if stat.S_ISLNK(mode):
                raise SetupError(f"Refusing path through symbolic link: {current}")
            if not stat.S_ISDIR(mode) and current != path:
                raise SetupError(f"Expected a directory in path: {current}")

    def _regular_or_absent(self, relative: str) -> Path:
        path = self.path(relative)
        self._check_ancestors(path)
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return path
        if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
            raise SetupError(f"Refusing non-regular managed path: /{relative}")
        return path

    def _read_regular(self, relative: str) -> bytes:
        path = self._regular_or_absent(relative)
        try:
            return path.read_bytes()
        except FileNotFoundError as exc:
            raise SetupError(f"Required file is missing: /{relative}") from exc

    def _os_release_is_arch(self) -> bool:
        content = None
        for candidate in ("usr/lib/os-release", "etc/arch-release"):
            try:
                content = self._read_regular(candidate).decode("utf-8")
                if candidate.endswith("arch-release"):
                    return True
                break
            except (SetupError, UnicodeDecodeError):
                continue
        if content is None:
            return False
        values = {}
        for line in content.splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key] = value.strip().strip('"\'')
        id_val = values.get("ID", "").lower()
        id_like = values.get("ID_LIKE", "").lower().split()
        return id_val in {"arch", "kanso"} or "arch" in id_like

    def _published_appearance(self, directory: Path) -> dict[str, bytes]:
        """Read only the caller's staged, non-executable appearance outputs."""
        caller = int(os.environ.get("PKEXEC_UID", os.environ.get("SUDO_UID", os.getuid())))
        limit = 16 * 1024 * 1024
        try:
            root = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                if os.fstat(root).st_uid != caller:
                    raise SetupError("The staged login appearance must belong to the invoking user")
                result = {}
                for relative, name in APPEARANCE_FILES.items():
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
                    with os.fdopen(fd, "rb") as handle:
                        info = os.fstat(handle.fileno())
                        if not stat.S_ISREG(info.st_mode) or info.st_uid != caller or info.st_size > limit:
                            raise SetupError(f"Invalid staged login appearance file: {name}")
                        data = handle.read(limit + 1)
                        if not data or len(data) > limit:
                            raise SetupError(f"Invalid staged login appearance size: {name}")
                        result[relative] = data
            finally:
                os.close(root)
        except OSError as exc:
            raise SetupError(f"Could not read the staged login appearance: {exc}") from exc
        return result

    def _source_files(self, appearance_dir: Path | None = None) -> dict[str, bytes]:
        sources = {
            "usr/local/libexec/kanso-greeter": REPO_ROOT / "system/greeter/launch.py",
            "etc/greetd/regreet.toml": REPO_ROOT / "system/greeter/regreet.toml",
            "etc/greetd/regreet.css": REPO_ROOT / "system/greeter/regreet.css",
            "usr/share/backgrounds/kanso-login.png": REPO_ROOT / "system/greeter/kanso-login.png",
            "usr/share/backgrounds/kanso-mark.png": REPO_ROOT / "system/greeter/kanso-mark.png",
            "usr/local/lib/kanso-greeter/login.py": REPO_ROOT / "system/greeter/login.py",
            "usr/local/lib/kanso-greeter/auth.py": REPO_ROOT / "system/greeter/auth.py",
            "usr/local/lib/kanso-greeter/scene_visuals.py": REPO_ROOT / "scripts/scene_visuals.py",
            "usr/local/lib/kanso-greeter/login_style.py": REPO_ROOT / "scripts/login_style.py",
            "usr/local/lib/kanso-greeter/login_clock.py": REPO_ROOT / "scripts/login_clock.py",
            "etc/greetd/appearance.json": REPO_ROOT / "system/greeter/appearance.json",
            "usr/local/libexec/kanso-start-hyprland": REPO_ROOT / "system/greeter/start-hyprland.sh",
            "usr/local/share/wayland-sessions/hyprland.desktop": REPO_ROOT / "system/greeter/hyprland.desktop",
        }
        result: dict[str, bytes] = {}
        for destination, source in sources.items():
            try:
                if source.is_symlink() or not source.is_file():
                    raise SetupError(f"Required source asset is missing or unsafe: {source}")
                result[destination] = source.read_bytes()
            except OSError as exc:
                raise SetupError(f"Could not read source file {source}: {exc}") from exc
        # Managed greeters run outside the session user's home. Include the
        # bundled clock fonts with their individual OFL notices.
        theme_root = REPO_ROOT / "themes"
        with io.BytesIO() as fonts:
            with zipfile.ZipFile(fonts, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for directory in ("sea_glass/fonts/nunito", "cloud/fonts/fraunces", "y2k/fonts/manrope"):
                    folder = theme_root / directory
                    font_files = sorted(folder.glob("*.ttf"))
                    if not font_files or not (folder / "OFL.txt").is_file():
                        raise SetupError(f"Missing clock font or license: {directory}")
                    for path in (*font_files, folder / "OFL.txt", *folder.glob("FONTLOG.txt")):
                        if path.is_symlink() or not path.is_file():
                            raise SetupError(f"Unsafe clock font asset: {path}")
                        member = zipfile.ZipInfo(str(path.relative_to(theme_root)))
                        archive.writestr(member, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
            result["usr/local/lib/kanso-greeter/clock-fonts.zip"] = fonts.getvalue()
        if appearance_dir is not None:
            result.update(self._published_appearance(appearance_dir))
            try:
                name = json.loads(result["etc/greetd/appearance.json"])["name"]
                if not isinstance(name, str) or len(name) > 40 or any(ord(ch) < 32 for ch in name):
                    raise ValueError("Invalid greeting")
            except (TypeError, KeyError, ValueError) as exc:
                raise SetupError(f"Invalid login appearance metadata: {exc}") from exc
            template = result["etc/greetd/regreet.toml"].decode("utf-8")
            greeting = "greeting_msg = " + json.dumps(name or "Welcome", ensure_ascii=False)
            result["etc/greetd/regreet.toml"] = re.sub(
                r"^greeting_msg = .*$", lambda _: greeting, template, flags=re.M,
            ).encode()
        try:
            regreet = tomllib.loads(result["etc/greetd/regreet.toml"].decode("utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise SetupError(f"Invalid ReGreet TOML: {exc}") from exc
        if regreet.get("background", {}).get("path") != "/usr/share/backgrounds/kanso-login.png":
            raise SetupError("ReGreet background.path must point at /usr/share/backgrounds/kanso-login.png")
        for key, payload in result.items():
            if key.endswith(".png") and not payload.startswith(b"\x89PNG\r\n\x1a\n"):
                raise SetupError(f"Invalid PNG source asset: {key}")
        return result

    @staticmethod
    def _session_pam(data: bytes) -> bytes:
        # Ly's extra greeter-class registration belongs to its own process
        # model. greetd already distinguishes greeter/user sessions and login
        # includes pam_systemd. Preserve every authentication/keyring rule.
        try:
            text = data.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise SetupError('Login PAM is not UTF-8') from exc
        if not re.search(r'(?m)^\s*session\s+include\s+(?:login|system-local-login)\s*$', text):
            raise SetupError('Login PAM lacks the reviewed system session include')
        lines = text.splitlines(keepends=True)
        return ''.join(line for line in lines if not re.fullmatch(
            r'\s*-?session\s+optional\s+(?:pam_systemd\.so\s+class=greeter|pam_elogind\.so)\s*', line)).encode()

    def _validate_pam(self) -> bytes:
        if not self._regular_or_absent("etc/pam.d/ly").exists():
            self._read_regular("etc/pam.d/system-local-login")
            path = self._regular_or_absent("etc/pam.d/greetd")
            data = path.read_bytes() if path.exists() else STOCK_GREETD_PAM
            def rules(payload):
                return [' '.join(line.split()) for line in payload.decode('utf-8').splitlines()
                        if line.strip() and not line.lstrip().startswith('#')]
            try:
                if rules(data) != rules(STOCK_GREETD_PAM):
                    raise SetupError("Existing greetd PAM differs from Arch's default; refusing to replace login authentication")
            except UnicodeDecodeError as exc:
                raise SetupError("greetd PAM is not UTF-8") from exc
            return data
        data = self._read_regular("etc/pam.d/ly")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SetupError("Ly PAM file is not UTF-8; refusing to change login authentication") from exc
        required = (
            r"(?m)^\s*auth\s+include\s+login\s*$",
            r"(?m)^\s*account\s+include\s+login\s*$",
            r"(?m)^\s*password\s+include\s+login\s*$",
            r"(?m)^\s*session\s+include\s+login\s*$",
        )
        if not all(re.search(pattern, text) for pattern in required):
            raise SetupError("Ly PAM stack differs from the reviewed login-stack contract; refusing to copy it")
        if "initial_session" in text or "pam_permit.so" in text:
            raise SetupError("Ly PAM contains an unsupported autologin/permissive rule")
        return self._session_pam(data)

    def _unit_for_login(self) -> bytes:
        vendor = self._read_regular("usr/lib/systemd/system/greetd.service")
        try:
            lines = vendor.decode("utf-8").splitlines()
        except UnicodeDecodeError as exc:
            raise SetupError("Packaged greetd.service is not UTF-8") from exc
        sections: dict[str, list[tuple[int, str]]] = {}
        section = ""
        for index, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                section = stripped[1:-1]
                sections.setdefault(section, [])
            elif section:
                sections.setdefault(section, []).append((index, line))
        if not {"Unit", "Service", "Install"}.issubset(sections):
            raise SetupError("Unsupported greetd.service layout; expected Unit, Service, and Install sections")

        unit_directives = [line.strip() for _, line in sections["Unit"] if line.strip() and not line.lstrip().startswith("#")]
        service_directives = [line.strip() for _, line in sections["Service"] if line.strip() and not line.lstrip().startswith("#")]
        install_directives = [line.strip() for _, line in sections["Install"] if line.strip() and not line.lstrip().startswith("#")]
        if not any(re.fullmatch(r"Conflicts\s*=\s*getty@tty1\.service", line) for line in unit_directives):
            raise SetupError("Unsupported greetd unit: expected Conflicts=getty@tty1.service")
        if not any(re.fullmatch(r"ExecStart\s*=\s*(?:/usr/bin/)?greetd", line) for line in service_directives):
            raise SetupError("Unsupported greetd unit: expected ExecStart=greetd")
        if not re.search(r"(?m)^\s*Type=simple\s*$", "\n".join(service_directives)):
            raise SetupError("Unsupported greetd unit service type; expected Type=simple")
        if install_directives != ["Alias=display-manager.service"]:
            raise SetupError("Unsupported greetd unit install directives; expected only Alias=display-manager.service")
        if any("getty@tty1.service" in line and not re.match(r"^(After|Before|Conflicts|Wants|Requires)=", line) for line in unit_directives):
            raise SetupError("Unsupported tty1 reference in greetd.service")

        # Retained Plymouth keeps tty1 in KD_GRAPHICS with VT_AUTO. Linux
        # refuses to switch away from that combination. Use the same VT so
        # greetd can take over directly. Reserve tty2 for the sleep splash;
        # tty3 remains the independent recovery console.
        text = "\n".join(lines).rstrip()
        text = re.sub(r"(?m)^Conflicts=getty@tty1\.service$",
                      "Conflicts=getty@tty1.service getty@tty2.service", text)
        return (UNIT_MARKER + "\n" + text + "\n").encode("utf-8")

    def _ly_unit_supported(self) -> None:
        if not self._regular_or_absent("usr/lib/systemd/system/ly@.service").exists() and not self._regular_or_absent("etc/pam.d/ly").exists():
            return
        data = self._read_regular("usr/lib/systemd/system/ly@.service")
        text = data.decode("utf-8", errors="replace")
        if not re.search(r"(?m)^\s*Conflicts=getty@%i\.service\s*$", text):
            raise SetupError("Unsupported Ly template: expected Conflicts=getty@%i.service")
        if not re.search(r"(?m)^\s*WantedBy=multi-user\.target\s*$", text):
            raise SetupError("Unsupported Ly template install target")
        if re.search(r"(?m)^\s*Alias=", text):
            raise SetupError("Refusing a Ly Alias directive that could affect display-manager.service")

    def _check_arch(self) -> None:
        if not self.testing and not self._os_release_is_arch():
            raise SetupError("This setup is intentionally limited to Arch Linux")

    def _snapshot_file(self, relative: str) -> dict[str, Any]:
        path = self._regular_or_absent(relative)
        try:
            info = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            return {"exists": False}
        data = path.read_bytes()
        return {
            "exists": True,
            "data": base64.b64encode(data).decode("ascii"),
            "sha256": digest(data),
            "mode": stat.S_IMODE(info.st_mode),
            "uid": info.st_uid,
            "gid": info.st_gid,
        }

    def _parent_existence(self) -> dict[str, bool]:
        parents = {str(PurePosixPath(item).parent) for item in MANAGED_FILES}
        return {parent: self.path(parent).is_dir() for parent in sorted(parents)}

    def _link_map(self) -> dict[str, str]:
        base = self.path("etc/systemd/system")
        self._check_ancestors(base)
        if not base.exists():
            return {}
        result: dict[str, str] = {}
        for directory, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = [name for name in dirs if not (Path(directory) / name).is_symlink()]
            for name in files:
                path = Path(directory) / name
                if name not in LINK_NAMES:
                    continue
                try:
                    mode = path.lstat().st_mode
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(mode):
                    result[path.relative_to(self.root).as_posix()] = os.readlink(path)
                elif name == "display-manager.service":
                    raise SetupError("Unsupported regular /etc/systemd/system/display-manager.service collision")
        return dict(sorted(result.items()))

    def _normalized_link_target(self, rel: str, target: str) -> str:
        if target.startswith("/"):
            return os.path.normpath(target.lstrip("/"))
        link_parent = PurePosixPath(rel).parent
        return os.path.normpath(str(link_parent / target))

    def _check_collisions(self, links: dict[str, str]) -> None:
        if self._regular_or_absent("etc/systemd/system/greetd.service").exists():
            raise SetupError("A local greetd.service already exists; refusing to overwrite an unsupported unit")
        dropins = self.path("etc/systemd/system/greetd.service.d")
        self._check_ancestors(dropins)
        if dropins.exists() or dropins.is_symlink():
            raise SetupError("Existing greetd.service.d overrides are unsupported; refusing to combine them")
        greetd_links = [name for name in links if name.endswith("/greetd.service")]
        if greetd_links:
            raise SetupError("greetd already has systemd enablement links; rollback or review the existing setup first")
        dm_links = [name for name in links if name.endswith("/display-manager.service")]
        if dm_links:
            raise SetupError("Existing display-manager.service alias collision; refusing to replace it with greetd")
        ly_links = [name for name in links if name.endswith("/ly@tty2.service")]
        if any(name != EXPECTED_LY_LINK for name in ly_links):
            raise SetupError("Ly tty2 has an unexpected enablement link; refusing to change it")
        if ly_links:
            target = self._normalized_link_target(ly_links[0], links[ly_links[0]])
            if target not in (
                "usr/lib/systemd/system/ly@.service",
                "etc/systemd/system/ly@tty2.service",
            ):
                raise SetupError("Ly tty2 enablement link points to an unsupported unit")

    def _required_files(self) -> None:
        for relative in ("usr/bin/greetd", "usr/bin/regreet", "usr/bin/cage", "usr/bin/dbus-run-session"):
            path = self.path(relative)
            self._check_ancestors(path)
            try:
                mode = path.stat(follow_symlinks=False).st_mode
            except FileNotFoundError as exc:
                raise SetupError(f"Required program is missing: /{relative}; install greetd, greetd-regreet, and cage") from exc
            if not stat.S_ISREG(mode) or not (mode & 0o111):
                raise SetupError(f"Required program is not an executable regular file: /{relative}")
        self._read_regular("usr/lib/systemd/system/greetd.service")
        self._ly_unit_supported()
        self._read_regular("usr/lib/systemd/system/getty@.service")
        self._validate_pam()
        passwd = self._read_regular("etc/passwd")
        if not any(line.split(":", 1)[0] == "greeter" for line in passwd.decode("utf-8", errors="replace").splitlines()):
            raise SetupError("The greetd `greeter` system user is missing; install the official greetd package first")

    def _state(self) -> dict[str, Any] | None:
        state_dir = self.state_dir
        self._check_ancestors(state_dir)
        if not state_dir.exists():
            return None
        mode = state_dir.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise SetupError("Setup state directory is not a normal directory")
        if not self.testing and (stat.S_IMODE(mode) & 0o077 or state_dir.stat().st_uid != 0):
            raise SetupError("Setup state directory must be root-owned and mode 0700")
        if not self.testing and not os.access(state_dir, os.R_OK | os.X_OK):
            raise SetupError("Saved setup state is root-only; run status or rollback with sudo")
        manifest = self.state_file
        if not manifest.exists() and not manifest.is_symlink():
            raise SetupError("Setup state directory exists without a state file; review it before proceeding")
        self._check_ancestors(manifest)
        info = manifest.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise SetupError("Setup state file is not a regular file")
        if not self.testing and (stat.S_IMODE(info.st_mode) & 0o077 or info.st_uid != 0):
            raise SetupError("Setup state file must be root-owned and mode 0600")
        try:
            state = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SetupError(f"Could not read setup state file: {exc}") from exc
        if state.get("schema") != 1 or state.get("phase") not in {"preparing", "applied"}:
            raise SetupError("Unsupported setup state format")
        if set(state.get("files_before", {})) not in (
            set(MANAGED_FILES), set(MANAGED_FILES[:-2]), set(MANAGED_FILES[:-3]), set(MANAGED_FILES[:-4]),
            set(LEGACY_FILES), set(MANAGED_FILES[:8]),
        ):
            raise SetupError("Setup state is missing one or more original file snapshots")
        if not isinstance(state.get("links_before"), dict) or not isinstance(state.get("links_applied"), dict):
            raise SetupError("Setup state is missing systemd enablement snapshots")
        for rel in state.get("files_before", {}):
            if rel not in MANAGED_FILES:
                raise SetupError(f"Unexpected managed path in state file: {rel}")
        for key in ("links_before", "links_applied"):
            for rel in state.get(key, {}):
                path = relative_path(rel)
                if path.parts[:3] != ("etc", "systemd", "system") or path.name not in LINK_NAMES:
                    raise SetupError(f"Unexpected service link in state file: {rel}")
        return state

    def _atomic_state(self, state: dict[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.state_dir, 0o700)
        if not self.testing:
            os.chown(self.state_dir, 0, 0)
        data = (json.dumps(state, sort_keys=True, indent=2) + "\n").encode("utf-8")
        self._atomic_write(self.state_file, data, 0o600)
        if not self.testing:
            os.chown(self.state_file, 0, 0)
        os.chmod(self.state_file, 0o600)

    def _atomic_write(self, path: Path, data: bytes, mode: int) -> None:
        self._check_ancestors(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._check_ancestors(path)
        if path.is_symlink():
            raise SetupError(f"Refusing to replace symbolic link: {path}")
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(tmp_path, mode)
            if not self.testing:
                os.chown(tmp_path, 0, 0)
            os.replace(tmp_path, path)
        finally:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass

    def _command_path(self, env_name: str, default: str) -> str:
        override = os.environ.get(env_name)
        if self.testing and override:
            return override
        return default

    def _run_systemctl(self, verb: str, *units: str) -> None:
        systemctl = self._command_path("KANSO_GREETER_SYSTEMCTL", "/usr/bin/systemctl")
        command = [systemctl, f"--root={self.root}", verb, *units]
        subprocess.run(command, check=True)

    def _save_original_state(self, links_before: dict[str, str]) -> dict[str, Any]:
        parents = self._parent_existence()
        return {
            "schema": 1,
            "phase": "preparing",
            "files_before": {rel: self._snapshot_file(rel) for rel in MANAGED_FILES},
            "parent_dirs_before": parents,
            "links_before": links_before,
            "package_generated": {},
            "files_written": {},
            "links_applied": links_before,
            "package_attempted": False,
        }

    def _package_installed_files(self, state: dict[str, Any]) -> None:
        generated: dict[str, Any] = {}
        for rel in MANAGED_FILES:
            baseline = state["files_before"][rel]
            path = self.path(rel)
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
                raise SetupError(f"Package created an unsafe managed target: /{rel}")
            data = path.read_bytes()
            if baseline["exists"]:
                if digest(data) != baseline["sha256"]:
                    raise SetupError(f"A pre-existing managed file changed during package installation: /{rel}")
            else:
                generated[rel] = {"sha256": digest(data), "mode": stat.S_IMODE(path.stat().st_mode)}
        state["package_generated"] = generated
        self._atomic_state(state)

    def _write_managed(self, state: dict[str, Any], contents: dict[str, bytes]) -> None:
        for rel, data in contents.items():
            state["files_written"][rel] = {"sha256": digest(data), "mode": 0o755 if rel in {"usr/local/libexec/kanso-greeter", "usr/local/libexec/kanso-start-hyprland"} else 0o644}
        self._atomic_state(state)
        for rel, data in contents.items():
            path = self._regular_or_absent(rel)
            mode = state["files_written"][rel]["mode"]
            self._atomic_write(path, data, mode)

    def _capture_package_failure_files(self, state: dict[str, Any]) -> None:
        generated = state.get("package_generated", {})
        for rel in MANAGED_FILES:
            if state["files_before"][rel]["exists"] or rel in state.get("files_written", {}) or rel in generated:
                continue
            path = self._regular_or_absent(rel)
            if path.exists():
                data = path.read_bytes()
                generated[rel] = {"sha256": digest(data), "mode": stat.S_IMODE(path.stat().st_mode)}
        state["package_generated"] = generated
        self._atomic_state(state)

    def _validate_files_restore(self, state: dict[str, Any], *, strict: bool) -> None:
        before = state.get("files_before", {})
        written = state.get("files_written", {})
        generated = state.get("package_generated", {})
        for rel in before:
            current_path = self._regular_or_absent(rel)
            try:
                current_data = current_path.read_bytes()
                current_mode = stat.S_IMODE(current_path.stat().st_mode)
                exists = True
            except FileNotFoundError:
                current_data = b""
                current_mode = None
                exists = False
            baseline = before[rel]
            if strict:
                if baseline["exists"]:
                    if not exists or digest(current_data) != baseline["sha256"] or current_mode != baseline["mode"]:
                        expected = written.get(rel)
                        if not expected or not exists or digest(current_data) != expected["sha256"] or current_mode != expected["mode"]:
                            raise SetupError(f"Refusing rollback because /{rel} changed after setup")
                elif exists:
                    allowed = [entry["sha256"] for entry in (written.get(rel), generated.get(rel)) if entry]
                    if digest(current_data) not in allowed:
                        raise SetupError(f"Refusing rollback because /{rel} was created or changed outside setup")
            else:
                if baseline["exists"]:
                    if not exists:
                        raise SetupError(f"Refusing recovery because /{rel} disappeared outside setup")
                    allowed = {(baseline["sha256"], int(baseline["mode"]))}
                    if rel in written:
                        allowed.add((written[rel]["sha256"], int(written[rel]["mode"])))
                    if rel in generated:
                        allowed.add((generated[rel]["sha256"], int(generated[rel]["mode"])))
                    if (digest(current_data), current_mode) not in allowed:
                        raise SetupError(f"Refusing recovery because /{rel} has unexpected contents")
                elif exists:
                    allowed = {(entry["sha256"], int(entry["mode"])) for entry in (written.get(rel), generated.get(rel)) if entry}
                    if (digest(current_data), current_mode) not in allowed:
                        raise SetupError(f"Refusing recovery because /{rel} has unexpected contents")

    def _validate_preparing_links(self, original: dict[str, str], current: dict[str, str]) -> None:
        def by_name(mapping: dict[str, str], name: str) -> dict[str, str]:
            return {path: target for path, target in mapping.items() if path.endswith("/" + name)}

        for name in ("getty@tty1.service", "getty@tty2.service"):
            if by_name(original, name) != by_name(current, name):
                raise SetupError(f"Refusing interrupted rollback because protected {name} enablement changed")
        if by_name(original, "display-manager.service"):
            raise SetupError("Refusing interrupted rollback because the original display-manager alias was unsupported")
        current_dm = by_name(current, "display-manager.service")
        if current_dm:
            if set(current_dm) != {"etc/systemd/system/display-manager.service"} or self._normalized_link_target(
                "etc/systemd/system/display-manager.service", current_dm["etc/systemd/system/display-manager.service"]
            ) != "etc/systemd/system/greetd.service":
                raise SetupError("Refusing interrupted rollback because display-manager.service changed unexpectedly")
        original_ly = by_name(original, "ly@tty2.service")
        current_ly = by_name(current, "ly@tty2.service")
        if current_ly not in ({}, original_ly):
            raise SetupError("Refusing interrupted rollback because Ly tty2 enablement changed unexpectedly")
        ignored = {"display-manager.service", "ly@tty2.service"}
        original_rest = {path: target for path, target in original.items() if PurePosixPath(path).name not in ignored}
        current_rest = {path: target for path, target in current.items() if PurePosixPath(path).name not in ignored}
        if original_rest != current_rest:
            raise SetupError("Refusing interrupted rollback because unrelated systemd enablement changed")

    def _restore_files(self, state: dict[str, Any], *, strict: bool) -> None:
        self._validate_files_restore(state, strict=strict)
        before = state.get("files_before", {})
        for rel in reversed(tuple(before)):
            path = self._regular_or_absent(rel)
            baseline = before[rel]
            if baseline["exists"]:
                data = base64.b64decode(baseline["data"], validate=True)
                self._atomic_write(path, data, int(baseline["mode"]))
                if not self.testing:
                    os.chown(path, int(baseline["uid"]), int(baseline["gid"]))
            else:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
        for rel, existed in sorted(state.get("parent_dirs_before", {}).items(), key=lambda item: item[0].count("/"), reverse=True):
            if existed:
                continue
            path = self.path(rel)
            try:
                path.rmdir()
            except (FileNotFoundError, OSError):
                pass

    def _restore_links(self, expected_current: dict[str, str], original: dict[str, str]) -> None:
        current = self._link_map()
        if current != expected_current:
            raise SetupError("Refusing rollback because systemd service links changed after setup")
        all_links = set(current) | set(original)
        for rel in all_links:
            path = self.path(rel)
            self._check_ancestors(path)
            if path.is_symlink():
                path.unlink()
            elif path.exists():
                raise SetupError(f"Refusing to replace non-symlink service path: /{rel}")
        for rel, target in original.items():
            path = self.path(rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, path)

    def _check_guard_links(self, before: dict[str, str], after: dict[str, str]) -> None:
        for name in ("getty@tty1.service", "getty@tty2.service"):
            left = {path: target for path, target in before.items() if path.endswith("/" + name)}
            right = {path: target for path, target in after.items() if path.endswith("/" + name)}
            if left != right:
                raise SetupError(f"Setup would alter protected {name} enablement; changes were rolled back")
        before_dm = {path: target for path, target in before.items() if path.endswith("/display-manager.service")}
        after_dm = {path: target for path, target in after.items() if path.endswith("/display-manager.service")}
        if before_dm:
            if after_dm != before_dm:
                raise SetupError("Setup would alter an existing display-manager.service alias")
        elif (
            set(after_dm) != {"etc/systemd/system/display-manager.service"}
            or self._normalized_link_target("etc/systemd/system/display-manager.service", after_dm["etc/systemd/system/display-manager.service"])
            != "etc/systemd/system/greetd.service"
        ):
            raise SetupError("systemctl did not create greetd's standard display-manager.service alias")

    def _lock(self):
        self._check_ancestors(self.lock_file)
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        self._check_ancestors(self.lock_file)
        if self.lock_file.is_symlink():
            raise SetupError("Setup lock path is a symbolic link")
        fd = os.open(self.lock_file, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        if not self.testing and os.geteuid() == 0:
            os.fchown(fd, 0, 0)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd

    def _require_root(self) -> None:
        if not self.testing and os.geteuid() != 0:
            raise SetupError("Run apply and rollback with sudo; status and dry-run are read-only")

    def status(self) -> int:
        state = self._state()
        print("Kanso greetd + ReGreet setup")
        config = self._regular_or_absent("etc/greetd/config.toml")
        if config.exists():
            try:
                vt = tomllib.loads(config.read_text()).get("terminal", {}).get("vt")
                print(f"  Login terminal: tty{vt}")
                if vt != 1:
                    print("  Attention: retained Plymouth on tty1 cannot hand off to this terminal. Refresh the managed login before the next boot.")
            except (OSError, ValueError):
                print("  Attention: login configuration could not be read.")
        print(f"  Distribution: {'Arch Linux' if self._os_release_is_arch() else 'not detected as Arch Linux'}")
        print(f"  Packages: {', '.join(p for p in PACKAGES if (self.path(f'usr/bin/{p}' if p != 'greetd-regreet' else 'usr/bin/regreet').exists())) or 'not installed'}")
        if state is None:
            print("  Setup state: not applied")
            return 0
        print(f"  Setup state: {state['phase']}")
        if state["phase"] == "preparing":
            print("  Recovery: an interrupted setup needs `rollback` or manual review")
        else:
            print("  Rollback: `sudo scripts/system/greeter_setup.sh rollback`")
        return 0

    def dry_run(self) -> int:
        self._check_arch()
        if self._state() is not None:
            raise SetupError("Setup state already exists; run status or rollback before another apply")
        source = self._source_files()
        pam = self._validate_pam()
        links = self._link_map()
        self._check_collisions(links)
        self._ly_unit_supported()
        print("Dry run: no files, services, packages, or system state were changed.")
        print(f"  Install official Arch packages when missing: {' '.join(PACKAGES)}")
        print("  Configure greetd on tty1 with the native greeter in Cage; preserve Ly authentication/keyring rules with one system-session registration, otherwise use Arch's default greetd PAM.")
        print("  Install ReGreet configuration, stylesheet, and two PNG assets.")
        print("  Enable greetd for the next boot; tty3 remains available for recovery.")
        print(f"  Validated source assets: {len(source)} files; login PAM: {len(pam)} bytes.")
        return 0

    def apply(self, *, skip_packages: bool) -> int:
        self._require_root()
        self._check_arch()
        lock_fd = self._lock()
        try:
            if self._state() is not None:
                raise SetupError("Setup state already exists; run status or rollback before another apply")
            source = self._source_files()
            pam = self._validate_pam()
            links_before = self._link_map()
            self._check_collisions(links_before)
            state = self._save_original_state(links_before)
            self._atomic_state(state)
            try:
                if not skip_packages:
                    pacman = self._command_path("KANSO_GREETER_PACMAN", "/usr/bin/pacman")
                    state["package_attempted"] = True
                    self._atomic_state(state)
                    subprocess.run([pacman, "-S", "--needed", "--noconfirm", *PACKAGES], check=True)
                self._package_installed_files(state)
                self._required_files()
                self._ly_unit_supported()
                service = self._unit_for_login()
                contents = {
                    "usr/local/libexec/kanso-greeter": source["usr/local/libexec/kanso-greeter"],
                    "etc/greetd/config.toml": (
                        "[terminal]\nvt = 1\n\n"
                        "[default_session]\n"
                        f'command = "{GREETER_COMMAND}"\n'
                        'user = "greeter"\n'
                    ).encode("utf-8"),
                    "etc/greetd/regreet.toml": source["etc/greetd/regreet.toml"],
                    "etc/greetd/regreet.css": source["etc/greetd/regreet.css"],
                    "etc/pam.d/greetd": pam,
                    "etc/systemd/system/greetd.service": service,
                    "usr/share/backgrounds/kanso-login.png": source["usr/share/backgrounds/kanso-login.png"],
                    "usr/share/backgrounds/kanso-mark.png": source["usr/share/backgrounds/kanso-mark.png"],
                }
                self._atomic_state(state)
                contents.update(source)
                self._write_managed(state, contents)
                if self.path("usr/lib/systemd/system/ly@.service").exists():
                    self._run_systemctl("disable", "ly@tty2.service")
                state["links_applied"] = self._link_map()
                self._atomic_state(state)
                self._run_systemctl("enable", "greetd.service")
                links_after = self._link_map()
                self._check_guard_links(links_before, links_after)
                dm_alias = links_after.get("etc/systemd/system/display-manager.service")
                if dm_alias is None or self._normalized_link_target("etc/systemd/system/display-manager.service", dm_alias) != "etc/systemd/system/greetd.service":
                    raise SetupError("systemctl did not create greetd's standard display-manager.service alias")
                if any(path.endswith("/ly@tty2.service") for path in links_after):
                    raise SetupError("systemctl did not disable ly@tty2 for the next boot")
                state["links_applied"] = links_after
                state["phase"] = "applied"
                self._atomic_state(state)
                print("Prepared the native graphical login for the next boot. The current greeter was not stopped.")
                print("No service was started or restarted; systemd enablement and PAM rollback snapshots are preserved.")
                print("Rollback with: sudo scripts/system/greeter_setup.sh rollback")
                return 0
            except Exception as exc:
                try:
                    if state.get("package_attempted") and not state.get("package_generated"):
                        self._capture_package_failure_files(state)
                    current_links = self._link_map()
                    for name in ("getty@tty1.service", "getty@tty2.service"):
                        before_guard = {key: value for key, value in links_before.items() if key.endswith("/" + name)}
                        current_guard = {key: value for key, value in current_links.items() if key.endswith("/" + name)}
                        if before_guard != current_guard:
                            raise SetupError(f"Unexpected protected {name} change during failure recovery")
                    current_dm = {key: value for key, value in current_links.items() if key.endswith("/display-manager.service")}
                    if current_dm:
                        if set(current_dm) != {"etc/systemd/system/display-manager.service"} or self._normalized_link_target(
                            "etc/systemd/system/display-manager.service", current_dm["etc/systemd/system/display-manager.service"]
                        ) != "etc/systemd/system/greetd.service":
                            raise SetupError("Unexpected display-manager.service alias during failure recovery")
                    for key, target in current_links.items():
                        if key.endswith("/greetd.service") and self._normalized_link_target(key, target) != "etc/systemd/system/greetd.service":
                            raise SetupError("Unexpected greetd enablement link during failure recovery")
                        if key.endswith("/ly@tty2.service") and key != EXPECTED_LY_LINK:
                            raise SetupError("Unexpected Ly enablement link during failure recovery")
                    self._validate_files_restore(state, strict=False)
                    self._restore_links(current_links, links_before)
                    self._restore_files(state, strict=False)
                    shutil.rmtree(self.state_dir)
                except Exception as recovery_exc:
                    raise SetupError(f"Apply failed: {exc}; automatic recovery needs review: {recovery_exc}") from exc
                raise SetupError(f"Apply failed and changes were rolled back: {exc}") from exc
        finally:
            os.close(lock_fd)

    def _refresh_packaged_appearance(self, appearance_dir: Path) -> int:
        published = self._published_appearance(appearance_dir)
        try:
            name = json.loads(published["etc/greetd/appearance.json"])["name"]
            if not isinstance(name, str) or len(name) > 40 or any(ord(ch) < 32 for ch in name):
                raise ValueError("Invalid greeting")
        except (TypeError, KeyError, ValueError) as exc:
            raise SetupError(f"Invalid login appearance metadata: {exc}") from exc
        for key, payload in published.items():
            if key.endswith(".png") and not payload.startswith(b"\x89PNG\r\n\x1a\n"):
                raise SetupError(f"Invalid PNG source asset: {key}")
        for rel, payload in published.items():
            self._atomic_write(self._regular_or_absent(rel), payload, 0o644)
        toml_src = self.path("etc/greetd/regreet.toml")
        if not toml_src.is_file():
            toml_src = self.path("usr/share/kanso/greeter/regreet.toml")
        if toml_src.is_file():
            template = toml_src.read_text(encoding="utf-8")
            greeting = "greeting_msg = " + json.dumps(name or "Welcome", ensure_ascii=False)
            updated_toml = re.sub(r"^greeting_msg = .*$", lambda _: greeting, template, flags=re.M)
            self._atomic_write(self._regular_or_absent("etc/greetd/regreet.toml"), updated_toml.encode("utf-8"), 0o644)
        print("Updated packaged login styling for the next login.")
        return 0

    def refresh(self, appearance_dir: Path | None = None) -> int:
        """Update our installed assets, retaining the original rollback snapshots."""
        self._require_root()
        self._check_arch()
        lock_fd = self._lock()
        try:
            state = self._state()
            if state is None:
                if appearance_dir is not None and self.path("usr/lib/kanso/libexec/kanso-greeter").is_file():
                    return self._refresh_packaged_appearance(appearance_dir)
                raise SetupError("Refresh requires a completed managed installation")
            if state["phase"] != "applied":
                raise SetupError("Refresh requires a completed managed installation")
            self._validate_files_restore(state, strict=True)
            if self._link_map() != state["links_applied"]:
                raise SetupError("Service links changed outside setup; review them before refresh")
            source = self._source_files(appearance_dir)
            if appearance_dir is None:
                # A code upgrade must preserve any already-installed palette and photo.
                for rel in (*APPEARANCE_FILES, "etc/greetd/regreet.toml"):
                    if rel in state["files_written"]:
                        source.pop(rel)
            source['etc/systemd/system/greetd.service'] = self._unit_for_login()
            source['etc/pam.d/greetd'] = self._session_pam(self._read_regular('etc/pam.d/greetd'))
            source["etc/greetd/config.toml"] = (
                "[terminal]\nvt = 1\n\n[default_session]\n"
                f'command = "{GREETER_COMMAND}"\nuser = "greeter"\n'
            ).encode()
            old_state = json.loads(json.dumps(state))
            previous = {rel: self._snapshot_file(rel) for rel in source}
            for rel in source:
                if rel not in state["files_before"]:
                    state["files_before"][rel] = previous[rel]
                    for parent, existed in self._parent_existence().items():
                        state["parent_dirs_before"].setdefault(parent, existed)
            self._atomic_state(state)
            try:
                self._write_managed(state, source)
            except Exception:
                for rel, snapshot in previous.items():
                    path = self._regular_or_absent(rel)
                    if snapshot["exists"]:
                        self._atomic_write(path, base64.b64decode(snapshot["data"]), snapshot["mode"])
                        if not self.testing:
                            os.chown(path, snapshot["uid"], snapshot["gid"])
                    else:
                        path.unlink(missing_ok=True)
                self._atomic_state(old_state)
                raise
            print("Updated login styling and available-session discovery for the next login.")
            print("The running desktop was left open; original rollback snapshots are preserved.")
            return 0
        finally:
            os.close(lock_fd)

    def rollback(self) -> int:
        self._require_root()
        lock_fd = self._lock()
        try:
            state = self._state()
            if state is None:
                raise SetupError("No saved greetd setup state is available")
            strict = state["phase"] == "applied"
            current_links = self._link_map()
            if strict:
                if current_links != state["links_applied"]:
                    raise SetupError("Refusing rollback because systemd service enablement changed after setup")
            else:
                self._validate_preparing_links(state["links_before"], current_links)
            self._validate_files_restore(state, strict=strict)
            self._restore_files(state, strict=state["phase"] == "applied")
            self._restore_links(current_links, state["links_before"])
            shutil.rmtree(self.state_dir)
            print("Restored the saved configuration and systemd enablement. No service was started or stopped.")
            print("Packages installed by apply remain installed.")
            return 0
        finally:
            os.close(lock_fd)


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare the optional Kanso greetd + ReGreet login for the next boot.",
        usage="%(prog)s status|dry-run|apply [--skip-packages]|refresh [--appearance-dir DIR]|rollback",
    )
    parser.add_argument("action", choices=("status", "dry-run", "apply", "refresh", "rollback"))
    parser.add_argument("--skip-packages", action="store_true", help="Use only when greetd, ReGreet, and Cage are installed")
    parser.add_argument("--appearance-dir", type=Path, help="Publish staged login appearance files during refresh")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = make_parser().parse_args(argv)
    if args.skip_packages and args.action != "apply":
        raise SetupError("--skip-packages is valid only with apply")
    if args.appearance_dir is not None and args.action != "refresh":
        raise SetupError("--appearance-dir is valid only with refresh")
    testing = os.environ.get("KANSO_GREETER_TESTING") == "1"
    root_env = os.environ.get("KANSO_GREETER_ROOT")
    if testing:
        if not root_env:
            raise SetupError("KANSO_GREETER_TESTING requires KANSO_GREETER_ROOT")
        root = Path(root_env)
    else:
        if root_env:
            raise SetupError("KANSO_GREETER_ROOT is only available to isolated tests")
        root = Path("/")
    setup = GreeterSetup(root, testing=testing)
    if args.action == "status":
        return setup.status()
    if args.action == "dry-run":
        return setup.dry_run()
    if args.action == "apply":
        return setup.apply(skip_packages=args.skip_packages)
    if args.action == "refresh":
        return setup.refresh(args.appearance_dir)
    return setup.rollback()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SetupError as exc:
        print(f"greeter setup: {exc}", file=sys.stderr)
        raise SystemExit(1)
