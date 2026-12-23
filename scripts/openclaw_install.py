#!/usr/bin/env python3
"""Install only the pinned OpenClaw release tarball; never run upstream curl|bash scripts."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

import kanso_paths

REPO = kanso_paths.share_root()
OWNED_RELPATHS = (
    'node_modules/openclaw/openclaw.mjs',
    'node_modules/openclaw/package.json',
    'LICENSE',
)


class OpenClawError(RuntimeError):
    pass


class OpenClawCancelledError(OpenClawError):
    pass


def manifest(root: Path | None = None) -> dict:
    """Return the effective OpenClaw pin.

    The tracked ``packages/openclaw.json`` pin is the default. A user-local
    override (``<installation root>/pin.json``, written by Kanso Store when it
    updates OpenClaw from the npm registry between OS releases) takes
    precedence so users do not have to wait for an OS update for a newer
    OpenClaw. The override has the same shape and undergoes the same
    SHA-256/integrity verification at install time; ``remove()`` deletes it.
    """
    root = root or installation_root()
    override = root / 'pin.json'
    if override.is_file() and not override.is_symlink():
        try:
            data = json.loads(override.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict) and _valid_pin_shape(data):
            return data
    return json.loads(kanso_paths.manifest_file('openclaw.json', repo=REPO).read_text(encoding='utf-8'))


def _valid_pin_shape(data: dict) -> bool:
    archive = data.get('archive')
    return (
        isinstance(data.get('version'), str)
        and _valid_version_dir(str(data.get('version', '')))
        and isinstance(data.get('revision'), str)
        and isinstance(archive, dict)
        and isinstance(archive.get('url'), str)
        and isinstance(archive.get('sha256'), str)
        and len(str(archive.get('sha256'))) == 64
        and isinstance(data.get('dependencies'), list)
    )


def write_user_pin(pin: dict, root: Path | None = None) -> Path:
    """Persist a user-local pin override (see :func:`manifest`)."""
    if not _valid_pin_shape(pin):
        raise OpenClawError('Refusing to record an invalid OpenClaw pin override.')
    root = root or installation_root()
    path = root / 'pin.json'
    write_json(path, pin)
    return path


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def private_directory(path: Path) -> None:
    if path.resolve().is_relative_to(REPO):
        raise OpenClawError(
            'Private OpenClaw artifacts must be outside the desktop source checkout. Repair the local directory links first.'
        )
    if path.is_symlink():
        raise OpenClawError(f'Refusing a linked private directory: {path}')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.stat().st_uid != os.getuid():
        raise OpenClawError(f'This directory belongs to another user: {path}')
    path.chmod(0o700)


def write_json(path: Path, value: dict, mode: int = 0o600) -> None:
    private_directory(path.parent)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            json.dump(value, output, indent=2)
            output.write('\n')
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def installation_root(home: Path | None = None) -> Path:
    return (home or Path.home()) / '.local/share/kanso/openclaw'


@contextmanager
def install_lock(root: Path):
    private_directory(root)
    with (root / 'install.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _valid_version_dir(name: str) -> bool:
    return bool(re.fullmatch(r'\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?', name))


def read_receipt(root: Path) -> dict | None:
    path = root / 'receipt.json'
    if path.is_symlink():
        raise OpenClawError('The OpenClaw receipt must be an ordinary private file.')
    try:
        receipt = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise OpenClawError(
            'The OpenClaw receipt is unreadable. Preserve it before repairing the installation.'
        ) from error
    if not isinstance(receipt, dict) or receipt.get('schema') != 1 or not isinstance(receipt.get('files'), dict):
        raise OpenClawError('The OpenClaw receipt has an unsupported format.')
    current = receipt.get('version', '')
    if not isinstance(current, str) or not _valid_version_dir(current):
        raise OpenClawError('The OpenClaw receipt has an invalid version.')
    for name, checksum in receipt['files'].items():
        rel = Path(name)
        if rel.is_absolute() or '..' in rel.parts or len(rel.parts) < 2 or not _valid_version_dir(rel.parts[0]):
            raise OpenClawError('The OpenClaw receipt contains an invalid owned path.')
        suffix = '/'.join(rel.parts[1:])
        if suffix not in OWNED_RELPATHS:
            raise OpenClawError('The OpenClaw receipt contains an unexpected owned path.')
        if not isinstance(checksum, str) or len(checksum) != 64:
            raise OpenClawError('The OpenClaw receipt contains an invalid checksum.')
    if any(f'{current}/{rel}' not in receipt['files'] for rel in OWNED_RELPATHS):
        raise OpenClawError('The OpenClaw receipt is incomplete.')
    return receipt


def verify_owned(root: Path, receipt: dict) -> None:
    for name, checksum in receipt['files'].items():
        path = root / name
        cursor = path
        while cursor != root:
            if cursor.is_symlink():
                raise OpenClawError(
                    f'OpenClaw file or directory was replaced by a symlink: {cursor}. Preserve local changes before reinstalling.'
                )
            cursor = cursor.parent
        if not path.is_file() or digest(path) != checksum:
            raise OpenClawError(
                f'OpenClaw file is missing or changed: {path}. Preserve local changes before reinstalling or removing it.'
            )


def installed_entrypoint(root: Path | None = None) -> Path:
    root = root or installation_root()
    receipt = read_receipt(root)
    if receipt is None:
        raise OpenClawError('OpenClaw is not installed. Install it from Kanso Store (AI & Agents → OpenClaw).')
    pin = manifest(root)
    if (
        receipt.get('version') != pin['version']
        or receipt.get('revision') != pin['revision']
        or receipt.get('archive_sha256') != pin['archive']['sha256']
    ):
        raise OpenClawError(
            'OpenClaw needs an update to the pinned version selected by this desktop. '
            'Reinstall it from Kanso Store (AI & Agents → OpenClaw) or Settings → Companion.'
        )
    verify_owned(root, receipt)
    return root / receipt['version'] / 'node_modules/openclaw/openclaw.mjs'


def check_dependencies(pin: dict) -> None:
    if platform.system() != 'Linux' or platform.machine() != 'x86_64' or not Path('/etc/arch-release').is_file():
        raise OpenClawError(
            'This OpenClaw package profile supports x86_64 Arch Linux. Other platforms need a separately verified profile.'
        )
    if not shutil.which('pacman'):
        raise OpenClawError('pacman is required to verify the official Arch Node.js dependencies.')
    missing = [
        name
        for name in pin['dependencies']
        if subprocess.run(['pacman', '-Q', name], capture_output=True, timeout=10).returncode
    ]
    if missing:
        raise OpenClawError(
            'Install the missing official Arch packages, then retry: sudo pacman -S --needed ' + ' '.join(missing)
        )
    node_bin = shutil.which('node')
    npm_bin = shutil.which('npm')
    if not node_bin or not npm_bin:
        raise OpenClawError('Node.js and npm must be on PATH. Install them with: sudo pacman -S --needed nodejs npm')
    try:
        res = subprocess.run([node_bin, '--version'], capture_output=True, text=True, timeout=10)
    except OSError as error:
        raise OpenClawError(f'Could not execute node: {error}') from error
    match = re.match(r'^v(\d+)\.', res.stdout.strip())
    min_major = int(pin.get('node_min_major', 24))
    if res.returncode or not match or int(match.group(1)) < min_major:
        raise OpenClawError(
            f'OpenClaw requires Node.js {min_major}+ (found {res.stdout.strip() or "unknown"}). Update official Arch nodejs.'
        )


def download(
    artifact: dict,
    target: Path,
    max_bytes: int = 250_000_000,
    *,
    cancel_event=None,
    progress_cb=None,
) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise OpenClawCancelledError('OpenClaw download cancelled.')
    request = urllib.request.Request(artifact['url'], headers={'User-Agent': 'kanso-openclaw-installer'})
    expected_size = artifact.get('size')
    limit = min(max_bytes, expected_size) if isinstance(expected_size, int) and expected_size > 0 else max_bytes
    try:
        with urllib.request.urlopen(request, timeout=180) as source, target.open('wb') as output:
            header_len = None
            headers = getattr(source, 'headers', None)
            if headers is not None and hasattr(headers, 'get'):
                raw_len = headers.get('Content-Length')
                if raw_len and str(raw_len).isdigit():
                    header_len = int(raw_len)
            total_hint = expected_size if isinstance(expected_size, int) and expected_size > 0 else header_len
            total = 0
            while chunk := source.read(256 * 1024):
                if cancel_event is not None and cancel_event.is_set():
                    raise OpenClawCancelledError('OpenClaw download cancelled.')
                total += len(chunk)
                if total > limit:
                    raise OpenClawError('The OpenClaw download is larger than the expected pinned release artifact.')
                output.write(chunk)
                if progress_cb is not None:
                    progress_cb(total, total_hint)
    except OpenClawCancelledError:
        target.unlink(missing_ok=True)
        raise
    except (OSError, urllib.error.URLError) as error:
        target.unlink(missing_ok=True)
        raise OpenClawError(
            f"Could not download {artifact['url']}. Check the network and retry. {error}"
        ) from error
    if cancel_event is not None and cancel_event.is_set():
        target.unlink(missing_ok=True)
        raise OpenClawCancelledError('OpenClaw download cancelled.')
    if isinstance(expected_size, int) and target.stat().st_size != expected_size:
        raise OpenClawError(
            'The OpenClaw download size did not match the pinned manifest. Nothing was installed. Retry; do not bypass verification.'
        )
    if digest(target) != artifact['sha256']:
        raise OpenClawError(
            'The OpenClaw download failed its SHA-256 integrity check. Nothing was installed. Retry; do not bypass verification.'
        )


def _install_from_archive(archive: Path, payload: Path, *, cancel_event=None) -> None:
    """Install the verified tarball into an isolated prefix without running lifecycle scripts."""
    if cancel_event is not None and cancel_event.is_set():
        raise OpenClawCancelledError('OpenClaw installation cancelled.')
    npm_cache = payload.parent / 'npm-cache'
    npm_cache.mkdir(mode=0o700, exist_ok=True)
    env = {
        **os.environ,
        'npm_config_audit': 'false',
        'npm_config_fund': 'false',
        'npm_config_update_notifier': 'false',
        'npm_config_cache': str(npm_cache),
    }
    argv = [
        'npm',
        'install',
        '--prefix',
        str(payload),
        '--omit=dev',
        '--ignore-scripts',
        '--no-audit',
        '--no-fund',
        '--no-save',
        str(archive),
    ]
    if cancel_event is None:
        try:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=600, env=env)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise OpenClawError(f'Failed to install OpenClaw dependencies: {error}') from error
        if result.returncode:
            detail = (result.stderr.strip() or result.stdout.strip())[-600:]
            raise OpenClawError(f'OpenClaw package installation failed. {detail}')
        return

    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            start_new_session=True,
        )
    except OSError as error:
        raise OpenClawError(f'Failed to install OpenClaw dependencies: {error}') from error

    deadline = time.monotonic() + 600
    try:
        while proc.poll() is None:
            if cancel_event.is_set():
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait(timeout=2)
                raise OpenClawCancelledError('OpenClaw installation cancelled.')
            if time.monotonic() > deadline:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=2)
                raise OpenClawError('Failed to install OpenClaw dependencies: timed out')
            time.sleep(0.1)
    finally:
        stdout, stderr = proc.communicate()

    if proc.returncode:
        detail = ((stderr or '').strip() or (stdout or '').strip())[-600:]
        raise OpenClawError(f'OpenClaw package installation failed. {detail}')


def _sweep_stale_stages(root: Path) -> list[str]:
    """Remove orphaned ``.install-*`` staging directories left by a prior crash/SIGKILL.

    Callers MUST hold ``install_lock(root)`` so no active installer is running.
    """
    removed: list[str] = []
    if not root.is_dir() or root.is_symlink():
        return removed
    for entry in root.iterdir():
        if not entry.name.startswith('.install-'):
            continue
        if entry.is_symlink():
            continue
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
            removed.append(entry.name)
    return removed


def _prune_superseded_versions(root: Path, keep_version: str, prev_files: dict) -> list[str]:
    """Delete older OpenClaw version directories after the new version's receipt is committed."""
    removed: list[str] = []
    resolved_root = root.resolve()
    old_versions = {
        Path(name).parts[0]
        for name in prev_files
        if len(Path(name).parts) >= 2 and Path(name).parts[0] != keep_version
    }
    for version in sorted(old_versions):
        if not _valid_version_dir(version):
            continue
        directory = root / version
        if directory.is_symlink() or not directory.exists():
            continue
        try:
            if not directory.resolve().is_relative_to(resolved_root):
                continue
            if directory.is_dir():
                shutil.rmtree(directory)
                removed.append(version)
        except OSError:
            continue
    return removed


def install(
    root: Path | None = None,
    progress=None,
    pin: dict | None = None,
    *,
    cancel_event=None,
    progress_cb=None,
    archive_path: Path | None = None,
) -> dict:
    progress = progress or (lambda _msg: None)
    root = root or installation_root()
    pin = pin if pin is not None else manifest(root)
    if not _valid_pin_shape(pin):
        raise OpenClawError('Refusing to install OpenClaw from an invalid pin.')
    if cancel_event is not None and cancel_event.is_set():
        raise OpenClawCancelledError('OpenClaw installation cancelled.')
    check_dependencies(pin)
    if cancel_event is not None and cancel_event.is_set():
        raise OpenClawCancelledError('OpenClaw installation cancelled.')
    with install_lock(root):
        _sweep_stale_stages(root)
        if cancel_event is not None and cancel_event.is_set():
            raise OpenClawCancelledError('OpenClaw installation cancelled.')
        receipt = read_receipt(root)
        if receipt:
            verify_owned(root, receipt)
            if (
                receipt.get('version') == pin['version']
                and receipt.get('revision') == pin['revision']
                and receipt.get('archive_sha256') == pin['archive']['sha256']
            ):
                _prune_superseded_versions(root, pin['version'], receipt['files'])
                return {'version': pin['version'], 'result': 'already-installed'}
        prev_files = dict(receipt['files']) if receipt else {}
        destination = root / pin['version']
        reuse = bool(receipt and all(f"{pin['version']}/{rel}" in receipt['files'] for rel in OWNED_RELPATHS))
        if destination.exists() or destination.is_symlink():
            if not reuse:
                raise OpenClawError(f'Refusing to adopt or overwrite an unowned OpenClaw directory: {destination}')
        with tempfile.TemporaryDirectory(prefix='.install-', dir=root) as temporary:
            stage = Path(temporary)
            archive = stage / f"openclaw-{pin['version']}.tgz"
            if archive_path is not None and archive_path.is_file():
                progress(f"Using verified OpenClaw {pin['version']} archive…")
                expected_size = pin['archive'].get('size')
                if isinstance(expected_size, int) and archive_path.stat().st_size != expected_size:
                    raise OpenClawError(
                        'The OpenClaw download size did not match the pinned manifest. Nothing was installed. Retry; do not bypass verification.'
                    )
                if digest(archive_path) != pin['archive']['sha256']:
                    raise OpenClawError(
                        'The OpenClaw download failed its SHA-256 integrity check. Nothing was installed. Retry; do not bypass verification.'
                    )
                shutil.copy2(archive_path, archive)
            else:
                progress(f"Downloading OpenClaw {pin['version']}…")
                if cancel_event is not None or progress_cb is not None:
                    download(pin['archive'], archive, cancel_event=cancel_event, progress_cb=progress_cb)
                else:
                    download(pin['archive'], archive)
            if cancel_event is not None and cancel_event.is_set():
                raise OpenClawCancelledError('OpenClaw installation cancelled.')
            payload = stage / 'payload'
            payload.mkdir(mode=0o700)
            progress('Verifying license…')
            if cancel_event is not None:
                download(pin['notice'], payload / 'LICENSE', max_bytes=1024 * 1024, cancel_event=cancel_event)
            else:
                download(pin['notice'], payload / 'LICENSE', max_bytes=1024 * 1024)
            if cancel_event is not None and cancel_event.is_set():
                raise OpenClawCancelledError('OpenClaw installation cancelled.')
            progress('Installing OpenClaw into private storage…')
            if cancel_event is not None:
                _install_from_archive(archive, payload, cancel_event=cancel_event)
            else:
                _install_from_archive(archive, payload)
            if cancel_event is not None and cancel_event.is_set():
                raise OpenClawCancelledError('OpenClaw installation cancelled.')
            entrypoint = payload / 'node_modules/openclaw/openclaw.mjs'
            if not entrypoint.is_file():
                raise OpenClawError('The pinned OpenClaw archive did not contain openclaw.mjs.')
            progress('Checking OpenClaw executable…')
            try:
                version = subprocess.run(
                    ['node', str(entrypoint), '--version'],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env={**os.environ, 'OPENCLAW_DISABLE_BONJOUR': '1'},
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                raise OpenClawError(f'OpenClaw could not run under Node.js: {error}') from error
            if version.returncode or pin['version'] not in version.stdout:
                raise OpenClawError(
                    f"The downloaded OpenClaw executable did not report version {pin['version']}."
                )
            if cancel_event is not None and cancel_event.is_set():
                raise OpenClawCancelledError('OpenClaw installation cancelled.')
            if reuse and any(
                digest(payload / rel) != prev_files[f"{pin['version']}/{rel}"] for rel in OWNED_RELPATHS
            ):
                raise OpenClawError(
                    'The selected release differs from the retained owned version. Preserve the receipt and files before choosing a different version.'
                )
            # Keep only the active version in receipt.json and prune superseded version dirs.
            new_files = {f"{pin['version']}/{rel}": digest(payload / rel) for rel in OWNED_RELPATHS}
            if not reuse:
                payload.rename(destination)
            write_json(
                root / 'receipt.json',
                {
                    'schema': 1,
                    'version': pin['version'],
                    'tag': pin['tag'],
                    'revision': pin['revision'],
                    'source': pin['source'],
                    'license': pin['license'],
                    'archive_sha256': pin['archive']['sha256'],
                    'files': new_files,
                },
            )
            _prune_superseded_versions(root, pin['version'], prev_files)
        return {'version': pin['version'], 'result': 'restored' if reuse else 'installed'}


def _remove_legacy_installs(home: Path | None = None) -> list[str]:
    """Remove pre-rebrand (``zen-desktop``) OpenClaw runtime installs.

    Companion development installed OpenClaw under
    ``~/.local/share/zen-desktop/openclaw`` before the Kanso OS rebrand; the
    current install lives under ``~/.local/share/kanso/openclaw``. The legacy
    runtime is a full duplicate (~680 MB). Only the legacy *runtime* (share
    tree) is removed — legacy state/workspace data is never touched here.
    """
    home = home or Path.home()
    removed: list[str] = []
    for legacy in (home / '.local/share/zen-desktop/openclaw',):
        if legacy.is_symlink() or not legacy.is_dir():
            continue
        shutil.rmtree(legacy)
        removed.append(str(legacy))
    return removed


def remove(root: Path | None = None) -> dict:
    root = root or installation_root()
    with install_lock(root):
        receipt = read_receipt(root)
        # Conventional layout is ~/.local/share/kanso/openclaw; only then is
        # the sibling legacy tree (~/.local/share/zen-desktop/openclaw) ours
        # to clean. Custom/test roots never trigger legacy removal.
        legacy_home = root.parent.parent.parent.parent if (
            len(root.parts) >= 5 and root.parent.parent.parent.name == '.local'
        ) else None
        legacy_removed = _remove_legacy_installs(legacy_home) if legacy_home is not None else []
        if not receipt:
            (root / 'pin.json').unlink(missing_ok=True)
            return {'result': 'not-installed', 'legacy_removed': legacy_removed}
        verify_owned(root, receipt)
        versions = {Path(name).parts[0] for name in receipt['files']}
        for version in versions:
            directory = root / version
            if directory.is_symlink():
                raise OpenClawError(f'Refusing to remove symlinked version directory: {directory}')
            if directory.exists():
                shutil.rmtree(directory)
        (root / 'receipt.json').unlink()
        (root / 'pin.json').unlink(missing_ok=True)
        return {'result': 'removed', 'version': receipt['version'], 'legacy_removed': legacy_removed}
