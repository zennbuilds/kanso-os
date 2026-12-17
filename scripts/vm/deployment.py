"""Remember whose complete source is in the shared guest before scoped updates."""
import hashlib
import json
from pathlib import Path
import time


def read(lab):
    path = Path(lab) / 'deployment.json'
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    if data.get('schema') != 1:
        raise RuntimeError('Unsupported VM deployment provenance.')
    return data


def write(lab, data):
    path = Path(lab) / 'deployment.json'
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    temporary.chmod(0o600)
    temporary.replace(path)


def before_deploy(lab, checkout, scopes, baseline, allow_switch=False):
    previous = read(lab)
    owner = str(Path(checkout).resolve())
    if previous and previous.get('requires_reset'):
        raise RuntimeError('Guest provenance is unknown after legacy access or interrupted ownership. Preserve evidence, then ready --reset before deployment.')
    if previous and previous.get('phase') == 'applying' and scopes:
        raise RuntimeError('Previous deployment was interrupted. Retry a full deployment before scoped updates.')
    if previous and previous.get('checkout') not in {None, owner}:
        if allow_switch and not scopes:
            if previous.get('system_dirty'):
                reason = previous.get('system_dirty_reason') or 'mutating system check'
                raise RuntimeError(f'Guest has system-level mutations ({reason}); run ready --reset --deploy instead of a live switch.')
        else:
            raise RuntimeError('Guest source belongs to another checkout. Preserve its evidence, then ready --reset and deploy the full source before scoped updates.')
    if previous is None and baseline:
        raise RuntimeError('Existing guest has no checkout provenance. Preserve its evidence, then ready --reset and deploy the full source once.')
    if scopes and (not previous or previous.get('checkout') != owner):
        raise RuntimeError('A scoped deploy needs a complete source from this checkout. Deploy without paths first; it replaces tracked guest preferences.')


def record_reset(lab, baseline):
    write(lab, {'schema': 1, 'checkout': None, 'baseline': baseline, 'reset': time.time(), 'files': {},
                'activation_pending': None})


def record_deploy(lab, checkout, manifest):
    previous = read(lab) or {}
    scopes = manifest['scopes']
    files = {name: value for name, value in previous.get('files', {}).items()
             if scopes and not any(name == scope or name.startswith(scope + '/') for scope in scopes)}
    files.update(manifest['files'])
    old_files = previous.get('files', {})
    changed = {name for name in old_files.keys() | files.keys() if old_files.get(name) != files.get(name)}
    pending = previous.get('activation_pending')
    pending = sorted(set(pending) | changed) if pending is not None else None
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    write(lab, {'schema': 1, 'checkout': str(Path(checkout).resolve()), 'files': files,
                'sha256': digest, 'last_export': manifest['sha256'], 'last_scopes': scopes,
                'revision': manifest.get('revision'), 'updated': time.time(),
                'activation_pending': pending})


def require_checkout(lab, checkout):
    previous = read(lab)
    if not previous or previous.get('requires_reset') or previous.get('phase') == 'applying' or previous.get('checkout') != str(Path(checkout).resolve()):
        raise RuntimeError('Guest source is not a complete deployment from this checkout. Use check pages --reset --deploy once before UI/exec operations; inspect session status before any handoff.')


def mark_unknown(lab, reason):
    previous = read(lab) or {'schema': 1}
    write(lab, {**previous, 'requires_reset': True, 'reason': reason})


def mark_system_dirty(lab, reason):
    """Record guest system/service mutations that require a clean reset before switching checkouts."""
    previous = read(lab) or {'schema': 1}
    write(lab, {**previous, 'system_dirty': True, 'system_dirty_reason': reason})


def begin_deploy(lab, checkout):
    previous = read(lab) or {'schema': 1, 'files': {}}
    write(lab, {**previous, 'checkout': str(Path(checkout).resolve()), 'phase': 'applying'})
