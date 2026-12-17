"""RAM-gated CoW overlay VM pool with FIFO queuing, idle auto-yield, and golden baselines."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import uuid

import deployment
import freshness
import lab
import sessions

POOL_SCHEMA = 1

DEFAULT_POLICY = {
    'worker_memory_mb': 2560,
    'heavy_memory_mb': 4096,
    'worker_cpus': 3,
    'heavy_cpus': 4,
    'min_host_available_mb': 3584,
    'min_free_disk_gb': 2.0,
    'max_slots': 3,
    'idle_yield_seconds': 180,
    'slot_port_base': 22222,
}


def golden_dir(root: Path) -> Path:
    return Path(root).resolve() / 'golden'


def slots_dir(root: Path) -> Path:
    return Path(root).resolve() / 'slots'


def is_pool(root: Path) -> bool:
    return (golden_dir(root) / 'current.json').is_file()


def _atomic_write(path: Path, data: dict, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, indent=2) + '\n')
    tmp.chmod(mode)
    tmp.replace(path)


@contextmanager
def pool_lock(root: Path):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'pool.lock').open('a+') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _policy_with_defaults(policy: dict | None = None) -> dict:
    merged = dict(DEFAULT_POLICY)
    if policy:
        for key, value in policy.items():
            if key in DEFAULT_POLICY and value is not None:
                merged[key] = value
    return merged


def read_pool(root: Path) -> dict:
    path = Path(root).resolve() / 'pool.json'
    if not path.is_file():
        return {'schema': POOL_SCHEMA, 'policy': _policy_with_defaults(), 'slots': {}, 'queue': []}
    data = json.loads(path.read_text())
    if data.get('schema') != POOL_SCHEMA:
        raise RuntimeError('Unsupported VM pool schema; use its matching controller.')
    data['policy'] = _policy_with_defaults(data.get('policy'))
    data.setdefault('slots', {})
    data.setdefault('queue', [])
    return data


def write_pool(root: Path, data: dict) -> None:
    _atomic_write(Path(root).resolve() / 'pool.json', data)


def current_golden(root: Path) -> dict:
    gdir = golden_dir(root)
    pointer = gdir / 'current.json'
    if not pointer.is_file():
        raise RuntimeError('VM pool is not initialized. Run agent.py pool init first.')
    current = json.loads(pointer.read_text())
    name = current['name']
    meta_path = gdir / f'{name}.json'
    if not meta_path.is_file():
        raise RuntimeError(f'Golden baseline metadata missing: {meta_path}')
    meta = json.loads(meta_path.read_text())
    return {
        'name': name,
        'image': gdir / f'{name}.qcow2',
        'vars': gdir / f'{name}.fd',
        'metadata_path': meta_path,
        'metadata': meta,
        'previous': current.get('previous'),
    }


def host_memory() -> dict:
    """Read Linux /proc/meminfo in MiB; MemAvailable includes reclaimable page cache."""
    values = {}
    with Path('/proc/meminfo').open('r', encoding='utf-8') as handle:
        for line in handle:
            key, _, rest = line.partition(':')
            if key in {'MemTotal', 'MemAvailable', 'MemFree'}:
                values[key] = int(rest.strip().split()[0]) // 1024
    total = values.get('MemTotal', 0)
    avail = values.get('MemAvailable', values.get('MemFree', 0))
    free = values.get('MemFree', 0)
    return {'total_mb': total, 'available_mb': avail, 'free_mb': free}


def host_disk(path: Path) -> dict:
    target = Path(path).resolve()
    while not target.exists() and target.parent != target:
        target = target.parent
    usage = shutil.disk_usage(target)
    return {
        'total_gb': round(usage.total / (2**30), 2),
        'free_gb': round(usage.free / (2**30), 2),
    }


def can_spawn_slot(root: Path, memory_mb: int, active_count: int, policy: dict) -> tuple[bool, str, dict]:
    """Admission gate deciding whether the host can safely start another parallel VM."""
    mem = host_memory()
    disk = host_disk(root)
    resources = {'memory': mem, 'disk': disk, 'requested_memory_mb': memory_mb, 'active_slots': active_count}
    if active_count >= policy['max_slots']:
        return False, f"max_slots limit reached ({active_count}/{policy['max_slots']})", resources
    projected_headroom = mem['available_mb'] - memory_mb
    if projected_headroom < policy['min_host_available_mb']:
        return (
            False,
            f"insufficient host RAM headroom ({mem['available_mb']} MiB available - {memory_mb} MiB slot = "
            f"{projected_headroom} MiB < {policy['min_host_available_mb']} MiB minimum headroom)",
            resources,
        )
    if disk['free_gb'] < policy['min_free_disk_gb']:
        return (
            False,
            f"insufficient free disk ({disk['free_gb']:.1f} GiB < {policy['min_free_disk_gb']:.1f} GiB minimum)",
            resources,
        )
    return True, 'ok', resources


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


def _prune_dead_queue(state: dict) -> bool:
    before = len(state['queue'])
    state['queue'] = [entry for entry in state['queue'] if _pid_alive(entry.get('pid', 0))]
    return len(state['queue']) != before


def _slot_container_name(slot_dir: Path) -> str:
    return 'dotfiles-lab-' + hashlib.sha256(str(slot_dir.resolve()).encode()).hexdigest()[:10]


def _container_running(slot_dir: Path, root: Path) -> bool:
    previous = (lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE)
    try:
        lab.set_lab(slot_dir, root=root, golden_dir=golden_dir(root))
        state = lab.container_state()
        return bool(state and state.get('Running'))
    except Exception:
        return False
    finally:
        lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE = previous


def _stop_slot_container(slot_dir: Path, root: Path, *, force: bool = False) -> None:
    previous = (lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE)
    try:
        lab.set_lab(slot_dir, root=root, golden_dir=golden_dir(root))
        if (slot_dir / 'profile.json').is_file():
            lab.profile()
        state = lab.container_state()
        if state is None:
            return
        if state.get('Running'):
            try:
                lab.stop()
                return
            except Exception:
                if not force:
                    raise
                subprocess.run(['docker', 'kill', lab.CONTAINER], capture_output=True, timeout=15)
        subprocess.run(['docker', 'rm', '-f', lab.CONTAINER], capture_output=True, timeout=15)
    finally:
        lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE = previous


def _next_slot_id_and_port(state: dict, policy: dict) -> tuple[str, int]:
    used_ids = set(state['slots'].keys())
    used_ports = {int(info['port']) for info in state['slots'].values()}
    idx = 0
    while f'slot-{idx}' in used_ids:
        idx += 1
    port = int(policy['slot_port_base'])
    while port in used_ports:
        port += 1
    return f'slot-{idx}', port


def _base_template_profile(root: Path, golden_info: dict) -> dict:
    root_profile = Path(root) / 'profile.json'
    if root_profile.is_file():
        return json.loads(root_profile.read_text())
    return dict(golden_info['metadata']['profile'])


def _relocate_backing_to_golden(root: Path, golden_img: Path, tools_image: str) -> str | None:
    """If a golden qcow2 still references /lab/<base>, move/link <base> into golden/ and rebase header."""
    gdir = golden_dir(root)
    previous = (lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE)
    try:
        lab.set_lab(root, root=root, golden_dir=gdir)
        lab.IMAGE = tools_image
        result = lab.tools(
            'qemu-img', 'info', '--output=json', f'/golden/{golden_img.name}',
            golden_dir=gdir, golden_rw=False, capture_output=True,
        )
        info = json.loads(result.stdout.decode()) if result and getattr(result, 'stdout', None) else {}
        backing = info.get('backing-filename')
        if not backing or not backing.startswith('/lab/'):
            return backing
        base_name = Path(backing).name
        src_base = root / base_name
        dst_base = gdir / base_name
        if not dst_base.exists():
            if not src_base.is_file():
                raise RuntimeError(f'Missing backing image {src_base} required by {golden_img.name}.')
            try:
                os.link(src_base, dst_base)
            except OSError:
                shutil.copy2(src_base, dst_base)
            dst_base.chmod(0o444)
        new_backing = f'/golden/{base_name}'
        golden_img.chmod(0o644)
        try:
            lab.tools(
                'qemu-img', 'rebase', '-u', '-f', 'qcow2', '-F', 'qcow2',
                '-b', new_backing, f'/golden/{golden_img.name}',
                golden_dir=gdir, golden_rw=True,
            )
        finally:
            golden_img.chmod(0o444)
        return new_backing
    finally:
        lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE = previous


def _create_overlay_image(slot_dir: Path, root: Path, golden_name: str, tools_image: str) -> None:
    previous = (lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE)
    try:
        lab.set_lab(slot_dir, root=root, golden_dir=golden_dir(root))
        lab.IMAGE = tools_image
        lab.tools(
            'qemu-img', 'create', '-f', 'qcow2', '-F', 'qcow2',
            '-b', f'/golden/{golden_name}.qcow2', '/lab/desktop.qcow2',
            golden_dir=golden_dir(root),
            golden_rw=False,
        )
    finally:
        lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE = previous


def create_slot(
    root: Path,
    slot_id: str,
    *,
    ephemeral: bool,
    memory_mb: int,
    cpus: int,
    port: int,
    golden_info: dict | None = None,
) -> dict:
    """Create a thin qcow2 CoW overlay slot backed by the read-only golden image."""
    root = Path(root).resolve()
    golden_info = golden_info or current_golden(root)
    gname = golden_info['name']
    base_profile = _base_template_profile(root, golden_info)
    slot_dir = slots_dir(root) / slot_id
    if slot_dir.exists():
        raise RuntimeError(f'Slot directory already exists: {slot_dir}')
    slot_dir.mkdir(parents=True, mode=0o700)
    try:
        (slot_dir / lab.MARKER).write_text('dotfiles-desktop-lab-v1\n')
        for asset in ('id_ed25519', 'id_ed25519.pub', 'seed.iso', 'known_hosts'):
            src = root / asset
            if src.is_file():
                dst = slot_dir / asset
                shutil.copy2(src, dst)
                if asset == 'id_ed25519':
                    dst.chmod(0o600)
        shutil.copyfile(golden_info['vars'], slot_dir / 'OVMF_VARS.fd')
        (slot_dir / 'OVMF_VARS.fd').chmod(0o600)

        profile_data = {
            'schema': 1,
            'lab': str(slot_dir),
            'container': _slot_container_name(slot_dir),
            'port': int(port),
            'graphics': base_profile.get('graphics', 'gl'),
            'memory_mb': int(memory_mb),
            'cpus': int(cpus),
            'tools_image': base_profile['tools_image'],
            'base_sha256': base_profile.get('base_sha256', lab.BASE_SHA256),
            'baseline': gname,
            'golden': gname,
            'golden_dir': str(golden_dir(root)),
            'slot': slot_id,
            'ephemeral': bool(ephemeral),
        }
        _atomic_write(slot_dir / 'profile.json', profile_data)
        _create_overlay_image(slot_dir, root, gname, base_profile['tools_image'])
        deployment.record_reset(slot_dir, gname)
        return {
            'id': slot_id,
            'dir': str(slot_dir),
            'port': int(port),
            'memory_mb': int(memory_mb),
            'cpus': int(cpus),
            'golden': gname,
            'ephemeral': bool(ephemeral),
            'created': time.time(),
        }
    except BaseException:
        shutil.rmtree(slot_dir, ignore_errors=True)
        raise


def reset_slot_overlay(root: Path, slot_dir: Path, golden_info: dict | None = None) -> dict:
    """Discard a slot's CoW overlay and instantaneously recreate a clean overlay on the golden base."""
    root = Path(root).resolve()
    slot_dir = Path(slot_dir).resolve()
    golden_info = golden_info or current_golden(root)
    gname = golden_info['name']
    _stop_slot_container(slot_dir, root)
    disk = slot_dir / 'desktop.qcow2'
    disk.unlink(missing_ok=True)
    shutil.copyfile(golden_info['vars'], slot_dir / 'OVMF_VARS.fd')
    (slot_dir / 'OVMF_VARS.fd').chmod(0o600)
    profile_path = slot_dir / 'profile.json'
    profile_data = json.loads(profile_path.read_text())
    profile_data['baseline'] = gname
    profile_data['golden'] = gname
    profile_data['golden_dir'] = str(golden_dir(root))
    _atomic_write(profile_path, profile_data)
    _create_overlay_image(slot_dir, root, gname, profile_data['tools_image'])
    deployment.record_reset(slot_dir, gname)
    return profile_data


def reconfigure_slot(root: Path, slot_info: dict, *, memory_mb: int, cpus: int) -> dict:
    """Update a stopped slot's memory/CPU allocation (for example when --heavy is requested)."""
    slot_dir = Path(slot_info['dir']).resolve()
    if _container_running(slot_dir, root):
        _stop_slot_container(slot_dir, root)
    profile_path = slot_dir / 'profile.json'
    data = json.loads(profile_path.read_text())
    data['memory_mb'] = int(memory_mb)
    data['cpus'] = int(cpus)
    _atomic_write(profile_path, data)
    slot_info['memory_mb'] = int(memory_mb)
    slot_info['cpus'] = int(cpus)
    return slot_info


def destroy_slot(root: Path, slot_id: str, state: dict | None = None, *, force_stop: bool = False) -> bool:
    """Stop and delete an ephemeral slot directory and remove it from pool state."""
    root = Path(root).resolve()
    managed_state = state is None
    if managed_state:
        state = read_pool(root)
    info = state['slots'].get(slot_id)
    if not info:
        return False
    slot_dir = Path(info['dir']).resolve()
    if slot_dir.exists():
        st = sessions.status(slot_dir)
        if st['state'] == 'owned':
            raise RuntimeError(f"Cannot destroy owned slot {slot_id} (held by {st['name']}).")
        _stop_slot_container(slot_dir, root, force=force_stop)
        shutil.rmtree(slot_dir, ignore_errors=True)
    state['slots'].pop(slot_id, None)
    if managed_state:
        write_pool(root, state)
    return True


def _reap_unowned_ephemeral(root: Path, state: dict) -> list[str]:
    removed = []
    for slot_id, info in list(state['slots'].items()):
        if not info.get('ephemeral'):
            continue
        slot_dir = Path(info['dir'])
        if not slot_dir.exists():
            state['slots'].pop(slot_id, None)
            removed.append(slot_id)
            continue
        st = sessions.status(slot_dir)
        if st['state'] == 'free':
            _stop_slot_container(slot_dir, root, force=True)
            shutil.rmtree(slot_dir, ignore_errors=True)
            state['slots'].pop(slot_id, None)
            removed.append(slot_id)
    return removed


def init_pool(root: Path, repo: Path | None = None, *, policy: dict | None = None) -> dict:
    """Migrate an existing single-VM lab into a read-only golden CoW pool with ~0 extra disk."""
    root = Path(root).resolve()
    if is_pool(root):
        with pool_lock(root):
            golden_info = current_golden(root)
            base_profile = _base_template_profile(root, golden_info)
            _relocate_backing_to_golden(root, golden_info['image'], base_profile['tools_image'])
            state = read_pool(root)
            if not state['slots']:
                eff_policy = _policy_with_defaults(policy or state.get('policy'))
                eff_policy['slot_port_base'] = int(base_profile.get('port', eff_policy['slot_port_base']))
                state['policy'] = eff_policy
                state['slots']['slot-0'] = create_slot(
                    root,
                    'slot-0',
                    ephemeral=False,
                    memory_mb=eff_policy['worker_memory_mb'],
                    cpus=eff_policy['worker_cpus'],
                    port=eff_policy['slot_port_base'],
                    golden_info=golden_info,
                )
                write_pool(root, state)
        return pool_status(root, repo=repo)
    if not (root / lab.MARKER).is_file():
        raise RuntimeError('Run lab.py prepare and register a baseline before initializing the pool.')
    profile_path = root / 'profile.json'
    if not profile_path.is_file():
        raise RuntimeError('Missing profile.json in lab root.')
    root_profile = json.loads(profile_path.read_text())
    baseline_name = root_profile.get('baseline')
    if not baseline_name:
        raise RuntimeError('No healthy baseline registered. Run agent.py baseline NAME before pool init.')
    ckpt_fd = root / f'checkpoint-{baseline_name}.fd'
    ckpt_json = root / f'checkpoint-{baseline_name}.json'
    disk = root / 'desktop.qcow2'
    if not disk.is_file() or not ckpt_fd.is_file() or not ckpt_json.is_file():
        raise RuntimeError(f'Baseline artifacts for {baseline_name} are incomplete; cannot initialize pool.')

    with pool_lock(root):
        st = sessions.status(root)
        if st['state'] in {'owned', 'unresponsive', 'legacy_busy'}:
            raise RuntimeError(
                f"Cannot initialize pool while root lab is {st['state']} "
                f"(held by {st.get('name', 'another process')}). Release and stop the VM first."
            )
        previous = (lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE)
        try:
            lab.set_lab(root)
            lab.profile()
            cstate = lab.container_state()
            if cstate and cstate.get('Running'):
                raise RuntimeError('Stop the running VM (agent.py stop) before initializing the pool.')
            if cstate is not None:
                lab.stop()
            # Restore the registered baseline snapshot in-place before freezing read-only.
            lab.checkpoint(baseline_name, restore=True)
        finally:
            lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE = previous

        gdir = golden_dir(root)
        gdir.mkdir(parents=True, exist_ok=True, mode=0o700)
        golden_img = gdir / f'{baseline_name}.qcow2'
        golden_vars = gdir / f'{baseline_name}.fd'
        golden_meta_path = gdir / f'{baseline_name}.json'

        # Move desktop.qcow2 in-place (zero extra disk copy!) and lock read-only.
        disk.replace(golden_img)
        golden_img.chmod(0o444)
        shutil.copyfile(ckpt_fd, golden_vars)
        golden_vars.chmod(0o444)

        # Relocate any /lab/<base>.qcow2 backing file into /golden/ so slot containers can open the chain.
        _relocate_backing_to_golden(root, golden_img, root_profile['tools_image'])

        meta = json.loads(ckpt_json.read_text())
        meta.setdefault('role', 'healthy-baseline')
        meta['golden_name'] = baseline_name
        meta['converted_to_pool'] = time.time()
        meta.setdefault('arch_updated_at', meta.get('time'))
        if repo is not None and not meta.get('baseline_fingerprint'):
            # Only stamp current fingerprint if the checkpoint source hash actually matches this checkout.
            try:
                cur_snap = lab.source_manifest()
                if cur_snap.get('sha256') == meta.get('host_source_sha256'):
                    meta['baseline_fingerprint'] = freshness.compute_fingerprint(repo)
            except Exception:
                pass
        _atomic_write(golden_meta_path, meta)

        golden_info = {
            'name': baseline_name,
            'image': golden_img,
            'vars': golden_vars,
            'metadata_path': golden_meta_path,
            'metadata': meta,
            'previous': None,
        }
        eff_policy = _policy_with_defaults(policy)
        eff_policy['slot_port_base'] = int(root_profile.get('port', DEFAULT_POLICY['slot_port_base']))
        pool_state = {'schema': POOL_SCHEMA, 'policy': eff_policy, 'slots': {}, 'queue': []}
        slot0 = create_slot(
            root,
            'slot-0',
            ephemeral=False,
            memory_mb=eff_policy['worker_memory_mb'],
            cpus=eff_policy['worker_cpus'],
            port=eff_policy['slot_port_base'],
            golden_info=golden_info,
        )
        pool_state['slots']['slot-0'] = slot0
        _atomic_write(gdir / 'current.json', {'schema': 1, 'name': baseline_name, 'previous': None, 'updated': time.time()})
        write_pool(root, pool_state)

    return pool_status(root, repo=repo)


def resolve_slot_for_checkout(root: Path, checkout: Path) -> dict | None:
    root = Path(root).resolve()
    if not is_pool(root):
        return None
    target = str(Path(checkout).resolve())
    state = read_pool(root)
    for slot_id, info in state['slots'].items():
        slot_dir = Path(info['dir'])
        if not slot_dir.exists():
            continue
        st = sessions.status(slot_dir)
        if st['state'] == 'owned' and st.get('checkout') == target:
            return {**info, 'id': slot_id, 'session': st}
    return None


def resolve_lab(root: Path, checkout: Path, *, observer: bool = False) -> tuple[Path, dict | None, Path | None]:
    """Resolve the active lab directory for a checkout (transparently routing to its owned pool slot)."""
    root = Path(root).resolve()
    if not is_pool(root):
        return root, None, None
    owned = resolve_slot_for_checkout(root, checkout)
    if owned is not None:
        return Path(owned['dir']).resolve(), owned, golden_dir(root)
    if observer:
        state = read_pool(root)
        if 'slot-0' in state['slots'] and Path(state['slots']['slot-0']['dir']).exists():
            return Path(state['slots']['slot-0']['dir']).resolve(), state['slots']['slot-0'], golden_dir(root)
        for info in state['slots'].values():
            if Path(info['dir']).exists():
                return Path(info['dir']).resolve(), info, golden_dir(root)
    return root, None, golden_dir(root)


def _find_yieldable_slot(state: dict, policy: dict, now: float) -> tuple[str, dict, dict, float] | None:
    candidates = []
    min_idle = float(policy['idle_yield_seconds'])
    for slot_id, info in state['slots'].items():
        slot_dir = Path(info['dir'])
        if not slot_dir.exists():
            continue
        st = sessions.status(slot_dir)
        if st['state'] != 'owned':
            continue
        if st.get('active') is not None:
            continue
        if not st.get('yieldable', True):
            continue
        last_act = float(st.get('last_activity', st.get('created', now)))
        idle = now - last_act
        if idle >= min_idle:
            candidates.append((idle, slot_id, info, st))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    idle, slot_id, info, st = candidates[0]
    return slot_id, info, st, idle


def claim_slot(
    root: Path,
    checkout: Path,
    name: str,
    *,
    heavy: bool = False,
    memory_mb: int | None = None,
    wait_timeout: float = 0.0,
    yieldable: bool = True,
    recover: str | None = None,
    reason: str | None = None,
    poll_interval: float = 0.25,
) -> dict:
    """Claim a VM slot from the pool: reuse free slot, spawn RAM-gated CoW slot, yield idle slot, or queue."""
    root = Path(root).resolve()
    checkout_str = str(Path(checkout).resolve())
    ticket = uuid.uuid4().hex
    deadline = time.monotonic() + max(0.0, float(wait_timeout))
    queued = False

    def _dequeue():
        if not queued:
            return
        with pool_lock(root):
            st = read_pool(root)
            before = len(st['queue'])
            st['queue'] = [entry for entry in st['queue'] if entry.get('ticket') != ticket]
            if len(st['queue']) != before:
                write_pool(root, st)

    try:
        while True:
            with pool_lock(root):
                state = read_pool(root)
                policy = state['policy']
                req_mem = int(memory_mb) if memory_mb is not None else int(policy['heavy_memory_mb'] if heavy else policy['worker_memory_mb'])
                req_cpus = int(policy['heavy_cpus'] if (heavy or req_mem >= policy['heavy_memory_mb']) else policy['worker_cpus'])

                dirty = _prune_dead_queue(state)
                if _reap_unowned_ephemeral(root, state):
                    dirty = True

                # 1. Idempotent re-claim if this checkout already owns a slot.
                for slot_id, info in state['slots'].items():
                    slot_dir = Path(info['dir'])
                    if not slot_dir.exists():
                        continue
                    st = sessions.status(slot_dir)
                    if st['state'] == 'owned' and st.get('checkout') == checkout_str and not recover:
                        if dirty:
                            write_pool(root, state)
                        return {**st, 'slot': slot_id, 'slot_dir': str(slot_dir), 'port': info['port'], 'memory_mb': info['memory_mb'], 'ephemeral': info['ephemeral']}

                # Respect FIFO ordering if a queue already exists.
                head_is_us = not state['queue'] or state['queue'][0].get('ticket') == ticket

                if head_is_us:
                    # 2. Recover explicit stale slot if requested.
                    if recover:
                        for slot_id, info in state['slots'].items():
                            slot_dir = Path(info['dir'])
                            if not slot_dir.exists():
                                continue
                            st = sessions.status(slot_dir)
                            if st['state'] == 'stale' and st.get('id') == recover:
                                claimed = sessions.claim(slot_dir, checkout_str, name, recover=recover, reason=reason, yieldable=yieldable)
                                state['queue'] = [e for e in state['queue'] if e.get('ticket') != ticket]
                                write_pool(root, state)
                                return {**claimed, 'slot': slot_id, 'slot_dir': str(slot_dir), 'port': info['port'], 'memory_mb': info['memory_mb'], 'ephemeral': info['ephemeral']}

                    # 3. Reuse a free existing slot (prefer matching deployment checkout, then slot-0).
                    free_slots = []
                    active_count = 0
                    busy_summaries = []
                    for slot_id, info in state['slots'].items():
                        slot_dir = Path(info['dir'])
                        if not slot_dir.exists():
                            continue
                        st = sessions.status(slot_dir)
                        if st['state'] == 'free':
                            dep = deployment.read(slot_dir) or {}
                            same_checkout = dep.get('checkout') == checkout_str
                            free_slots.append((0 if same_checkout else 1, 0 if slot_id == 'slot-0' else 1, slot_id, info))
                        else:
                            active_count += 1
                            last_act = float(st.get('last_activity', st.get('created', time.time())))
                            idle_s = round(max(0.0, time.time() - last_act))
                            busy_summaries.append(f"{slot_id}={st.get('name', st['state'])} (idle {idle_s}s, active={'yes' if st.get('active') else 'no'})")

                    if free_slots:
                        free_slots.sort(key=lambda item: (item[0], item[1], item[2]))
                        _, _, slot_id, info = free_slots[0]
                        if info['memory_mb'] < req_mem or (heavy and info['cpus'] < req_cpus):
                            reconfigure_slot(root, info, memory_mb=req_mem, cpus=req_cpus)
                        claimed = sessions.claim(Path(info['dir']), checkout_str, name, yieldable=yieldable)
                        state['queue'] = [e for e in state['queue'] if e.get('ticket') != ticket]
                        write_pool(root, state)
                        return {**claimed, 'slot': slot_id, 'slot_dir': info['dir'], 'port': info['port'], 'memory_mb': info['memory_mb'], 'ephemeral': info['ephemeral']}

                    # 4. Try spawning a new RAM-gated ephemeral CoW slot.
                    allowed, deny_reason, _ = can_spawn_slot(root, req_mem, active_count, policy)
                    if allowed:
                        slot_id, port = _next_slot_id_and_port(state, policy)
                        info = create_slot(
                            root,
                            slot_id,
                            ephemeral=True,
                            memory_mb=req_mem,
                            cpus=req_cpus,
                            port=port,
                        )
                        state['slots'][slot_id] = info
                        claimed = sessions.claim(Path(info['dir']), checkout_str, name, yieldable=yieldable)
                        state['queue'] = [e for e in state['queue'] if e.get('ticket') != ticket]
                        write_pool(root, state)
                        return {**claimed, 'slot': slot_id, 'slot_dir': info['dir'], 'port': info['port'], 'memory_mb': info['memory_mb'], 'ephemeral': info['ephemeral'], 'spawned': True}

                    # 5. RAM/max_slots full -> check if any idle, unpinned slot can be yielded.
                    yieldable_candidate = _find_yieldable_slot(state, policy, time.time())
                    if yieldable_candidate is not None:
                        slot_id, info, _, _ = yieldable_candidate
                        slot_dir = Path(info['dir'])
                        sessions.yield_idle(slot_dir, checkout_str, name, policy['idle_yield_seconds'])
                        if info['memory_mb'] < req_mem or (heavy and info['cpus'] < req_cpus):
                            reconfigure_slot(root, info, memory_mb=req_mem, cpus=req_cpus)
                        claimed = sessions.claim(slot_dir, checkout_str, name, yieldable=yieldable)
                        state['queue'] = [e for e in state['queue'] if e.get('ticket') != ticket]
                        write_pool(root, state)
                        return {**claimed, 'slot': slot_id, 'slot_dir': info['dir'], 'port': info['port'], 'memory_mb': info['memory_mb'], 'ephemeral': info['ephemeral'], 'yielded_previous': True}
                else:
                    deny_reason = f'waiting behind {len(state["queue"])} queued checkout(s)'
                    busy_summaries = [f"{sid}" for sid in state['slots']]

                # 6. No slot available right now: fail fast or wait in FIFO queue.
                if wait_timeout <= 0 or time.monotonic() >= deadline:
                    if dirty:
                        write_pool(root, state)
                    owners = ', '.join(busy_summaries) if busy_summaries else 'none'
                    hint = ' Re-run with --wait SECONDS to queue automatically.' if wait_timeout <= 0 else f' Timed out after {wait_timeout:g}s waiting in FIFO queue.'
                    raise RuntimeError(
                        f'No VM pool slot available ({deny_reason}; active slots: {owners}).{hint}'
                    )

                if not queued:
                    state['queue'].append({
                        'ticket': ticket,
                        'checkout': checkout_str,
                        'name': name,
                        'pid': os.getpid(),
                        'since': time.time(),
                    })
                    queued = True
                    write_pool(root, state)
                elif dirty:
                    write_pool(root, state)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                continue
            time.sleep(min(poll_interval, remaining))
    finally:
        _dequeue()


def release_slot(
    root: Path,
    checkout: Path,
    *,
    identity: str | None = None,
    reason: str | None = None,
    keep: bool = False,
    stop_primary: bool = False,
) -> dict:
    """Release the checkout's slot and immediately reap ephemeral CoW slots to reclaim RAM/disk."""
    root = Path(root).resolve()
    checkout_str = str(Path(checkout).resolve())
    with pool_lock(root):
        state = read_pool(root)
        target_id = None
        target_info = None
        for slot_id, info in state['slots'].items():
            slot_dir = Path(info['dir'])
            if not slot_dir.exists():
                continue
            st = sessions.status(slot_dir)
            if st['state'] != 'owned':
                continue
            if identity is not None and st.get('id') == identity:
                target_id, target_info = slot_id, info
                break
            if identity is None and st.get('checkout') == checkout_str:
                target_id, target_info = slot_id, info
                break
        if target_id is None or target_info is None:
            raise RuntimeError('No live VM pool session owned by this checkout; inspect session status.')

        slot_dir = Path(target_info['dir'])
        result = sessions.release(slot_dir, checkout_str, identity=identity, reason=reason)
        reaped = False
        if target_info.get('ephemeral') and not keep:
            destroy_slot(root, target_id, state=state, force_stop=True)
            reaped = True
        elif stop_primary:
            _stop_slot_container(slot_dir, root)
        write_pool(root, state)
        return {**result, 'slot': target_id, 'reaped': reaped}


def require_maintenance_quiescent(root: Path, *, stop_free: bool = False) -> list[str]:
    """Ensure no slot is owned before modifying the golden baseline; optionally stop free warm slots."""
    root = Path(root).resolve()
    if not is_pool(root):
        return []
    state = read_pool(root)
    busy = []
    free_running = []
    for slot_id, info in state['slots'].items():
        slot_dir = Path(info['dir'])
        if not slot_dir.exists():
            continue
        st = sessions.status(slot_dir)
        if st['state'] in {'owned', 'unresponsive', 'legacy_busy'}:
            busy.append(f"{slot_id} ({st.get('name', st['state'])})")
        elif _container_running(slot_dir, root):
            if stop_free:
                free_running.append((slot_id, slot_dir))
            else:
                busy.append(f'{slot_id} (container running)')
    if busy:
        raise RuntimeError(
            'Cannot refresh golden baseline while pool slots are active: ' + ', '.join(busy) +
            '. Wait for agents to release and stop running slots first.'
        )
    stopped = []
    for slot_id, slot_dir in free_running:
        _stop_slot_container(slot_dir, root)
        stopped.append(slot_id)
    return stopped


def pool_gc(root: Path) -> dict:
    """Reap orphaned ephemeral slots and dead queue waiters."""
    root = Path(root).resolve()
    if not is_pool(root):
        return {'pool': False, 'reaped_slots': [], 'pruned_queue': False}
    with pool_lock(root):
        state = read_pool(root)
        reaped = _reap_unowned_ephemeral(root, state)
        pruned = _prune_dead_queue(state)
        if reaped or pruned:
            write_pool(root, state)
    return {'pool': True, 'reaped_slots': reaped, 'pruned_queue': pruned}


def configure_pool(root: Path, updates: dict) -> dict:
    """Update pool policy settings (memory, headroom, max_slots, idle_yield_seconds)."""
    root = Path(root).resolve()
    with pool_lock(root):
        state = read_pool(root)
        for key, value in updates.items():
            if value is None:
                continue
            if key not in DEFAULT_POLICY:
                raise ValueError(f'Unknown pool policy key: {key}')
            state['policy'][key] = value
        if not 1024 <= state['policy']['worker_memory_mb'] <= 65536:
            raise ValueError('worker_memory_mb must be between 1024 and 65536.')
        if not 1 <= state['policy']['max_slots'] <= 16:
            raise ValueError('max_slots must be between 1 and 16.')
        if state['policy']['min_host_available_mb'] < 512:
            raise ValueError('min_host_available_mb must be at least 512 MiB.')
        if state['policy']['idle_yield_seconds'] < 0:
            raise ValueError('idle_yield_seconds must be non-negative.')
        write_pool(root, state)
        return state['policy']


def pool_status(root: Path, repo: Path | None = None) -> dict:
    """Return live summary of pool slots, host admission headroom, queue, and baseline freshness."""
    root = Path(root).resolve()
    if not is_pool(root):
        return {
            'pool': False,
            'root': str(root),
            'host_memory': host_memory(),
            'host_disk': host_disk(root),
            'session': sessions.status(root) if (root / lab.MARKER).is_file() else None,
        }
    state = read_pool(root)
    policy = state['policy']
    golden_info = current_golden(root)
    now = time.time()
    slot_reports = []
    active_count = 0
    for slot_id, info in sorted(state['slots'].items()):
        slot_dir = Path(info['dir'])
        if not slot_dir.exists():
            continue
        st = sessions.status(slot_dir)
        if st['state'] != 'free':
            active_count += 1
        disk_path = slot_dir / 'desktop.qcow2'
        overlay_mb = round(disk_path.stat().st_size / (2**20), 1) if disk_path.is_file() else 0.0
        idle_s = None
        if st['state'] == 'owned' and st.get('active') is None:
            idle_s = round(max(0.0, now - float(st.get('last_activity', st.get('created', now)))), 1)
        dep = deployment.read(slot_dir) or {}
        slot_reports.append({
            'id': slot_id,
            'dir': str(slot_dir),
            'port': info['port'],
            'memory_mb': info['memory_mb'],
            'cpus': info['cpus'],
            'golden': info.get('golden'),
            'ephemeral': bool(info.get('ephemeral')),
            'overlay_mb': overlay_mb,
            'running': _container_running(slot_dir, root),
            'session': st,
            'idle_seconds': idle_s,
            'deployed_checkout': dep.get('checkout'),
            'system_dirty': bool(dep.get('system_dirty')),
        })

    can_spawn, spawn_reason, resources = can_spawn_slot(root, policy['worker_memory_mb'], active_count, policy)
    golden_img = golden_info['image']
    golden_gb = round(golden_img.stat().st_size / (2**30), 2) if golden_img.is_file() else 0.0
    fresh = freshness.assess_freshness(repo, golden_info['metadata']) if repo is not None else None

    return {
        'pool': True,
        'root': str(root),
        'golden': {
            'name': golden_info['name'],
            'size_gb': golden_gb,
            'previous': golden_info.get('previous'),
            'freshness': fresh,
        },
        'policy': policy,
        'admission': {
            'can_spawn_worker': can_spawn,
            'reason': spawn_reason,
            **resources,
        },
        'slots': slot_reports,
        'queue': [e for e in state['queue'] if _pid_alive(e.get('pid', 0))],
    }
