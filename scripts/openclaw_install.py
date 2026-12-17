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
import subprocess
import tempfile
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


def download(artifact: dict, target: Path, max_bytes: int = 250_000_000) -> None:
    request = urllib.request.Request(artifact['url'], headers={'User-Agent': 'kanso-openclaw-installer'})
    expected_size = artifact.get('size')
    limit = min(max_bytes, expected_size) if isinstance(expected_size, int) and expected_size > 0 else max_bytes
    try:
        with urllib.request.urlopen(request, timeout=180) as source, target.open('wb') as output:
            total = 0
            while chunk := source.read(1024 * 1024):
                total += len(chunk)
                if total > limit:
                    raise OpenClawError('The OpenClaw download is larger than the expected pinned release artifact.')
                output.write(chunk)
    except (OSError, urllib.error.URLError) as error:
        raise OpenClawError(
            f"Could not download {artifact['url']}. Check the network and retry. {error}"
        ) from error
    if isinstance(expected_size, int) and target.stat().st_size != expected_size:
        raise OpenClawError(
            'The OpenClaw download size did not match the pinned manifest. Nothing was installed. Retry; do not bypass verification.'
        )
    if digest(target) != artifact['sha256']:
        raise OpenClawError(
            'The OpenClaw download failed its SHA-256 integrity check. Nothing was installed. Retry; do not bypass verification.'
        )


def _install_from_archive(archive: Path, payload: Path) -> None:
    """Install the verified tarball into an isolated prefix without running lifecycle scripts."""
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
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=600, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OpenClawError(f'Failed to install OpenClaw dependencies: {error}') from error
    if result.returncode:
        detail = (result.stderr.strip() or result.stdout.strip())[-600:]
        raise OpenClawError(f'OpenClaw package installation failed. {detail}')


def install(root: Path | None = None, progress=None, pin: dict | None = None) -> dict:
    progress = progress or (lambda _msg: None)
    root = root or installation_root()
    pin = pin if pin is not None else manifest(root)
    if not _valid_pin_shape(pin):
        raise OpenClawError('Refusing to install OpenClaw from an invalid pin.')
    check_dependencies(pin)
    with install_lock(root):
        receipt = read_receipt(root)
        if receipt:
            verify_owned(root, receipt)
            if (
                receipt.get('version') == pin['version']
                and receipt.get('revision') == pin['revision']
                and receipt.get('archive_sha256') == pin['archive']['sha256']
            ):
                return {'version': pin['version'], 'result': 'already-installed'}
        destination = root / pin['version']
        reuse = bool(receipt and all(f"{pin['version']}/{rel}" in receipt['files'] for rel in OWNED_RELPATHS))
        if destination.exists() or destination.is_symlink():
            if not reuse:
                raise OpenClawError(f'Refusing to adopt or overwrite an unowned OpenClaw directory: {destination}')
        with tempfile.TemporaryDirectory(prefix='.install-', dir=root) as temporary:
            stage = Path(temporary)
            archive = stage / f"openclaw-{pin['version']}.tgz"
            progress(f"Downloading OpenClaw {pin['version']}…")
            download(pin['archive'], archive)
            payload = stage / 'payload'
            payload.mkdir(mode=0o700)
            progress('Verifying license…')
            download(pin['notice'], payload / 'LICENSE', max_bytes=1024 * 1024)
            progress('Installing OpenClaw into private storage…')
            _install_from_archive(archive, payload)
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
            files = dict(receipt['files']) if receipt else {}
            if reuse and any(
                digest(payload / rel) != files[f"{pin['version']}/{rel}"] for rel in OWNED_RELPATHS
            ):
                raise OpenClawError(
                    'The selected release differs from the retained owned version. Preserve the receipt and files before choosing a different version.'
                )
            files.update({f"{pin['version']}/{rel}": digest(payload / rel) for rel in OWNED_RELPATHS})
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
                    'files': files,
                },
            )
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
