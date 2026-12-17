#!/usr/bin/env python3
"""Reusable agent workflow for the real desktop VM. Run --help for commands."""
from __future__ import annotations
import argparse
from contextlib import contextmanager, redirect_stdout, redirect_stderr
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
import traceback
import uuid

import lab
import sessions
import deployment
import freshness
import pool


def describe_error(error):
    if isinstance(error,subprocess.TimeoutExpired):
        return f'Command timed out after {error.timeout:g} seconds.'
    if isinstance(error,subprocess.CalledProcessError):
        detail=(error.stderr or error.stdout or b'').decode(errors='replace').strip()
        return f'Command exited with status {error.returncode}.' + (' '+detail[-2000:] if detail else '')
    return str(error)


class Tee:
    def __init__(self, terminal, log):
        self.terminal, self.log = terminal, log
    def write(self, text):
        self.terminal.write(text)
        self.log.write(text)
        self.log.flush()
        return len(text)
    def flush(self):
        self.terminal.flush()
        self.log.flush()


@contextmanager
def evidence(operation):
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    runs_root = lab.ROOT_LAB if lab.GOLDEN_DIR is not None else lab.LAB
    directory = runs_root/'runs'/(stamp+'-'+operation+'-'+uuid.uuid4().hex[:8])
    directory.mkdir(parents=True)
    previous = lab.EVIDENCE
    lab.EVIDENCE = directory
    manifest = dict(schema=1, operation=operation, started=time.time(), result='running',
                    profile=lab.profile(), source=lab.source_manifest(),
                    command=sys.argv[1:], idle_policy=idle_mode(), session=sessions.status(lab.LAB),
                    guest_deployment={key: value for key, value in (deployment.read(lab.LAB) or {}).items() if key != 'files'})
    (directory/'run.json').write_text(json.dumps(manifest,indent=2)+'\n')
    try:
        with (directory/'console.log').open('w') as output, redirect_stdout(Tee(sys.stdout,output)), redirect_stderr(Tee(sys.stderr,output)):
            try:
                yield directory, manifest
                manifest['result'] = 'passed'
            except BaseException as error:
                manifest.update(result='interrupted' if isinstance(error, KeyboardInterrupt) else 'failed', error=describe_error(error))
                traceback.print_exc()
                try:
                    collect(directory)
                except Exception as collection_error:
                    print('Diagnostic collection incomplete: '+str(collection_error),file=sys.stderr)
                raise
    finally:
        manifest['finished'] = time.time()
        (directory/'run.json').write_text(json.dumps(manifest,indent=2)+'\n')
        lab.EVIDENCE = previous
        (runs_root/'latest-run.json').write_text(json.dumps({'path':str(directory),'result':manifest['result']})+'\n')
        print('Evidence: '+str(directory),flush=True)


def probe(command, timeout=15):
    result = lab.ssh(command,capture_output=True,timeout=timeout)
    return result.stdout.decode(errors='replace').strip()


def identity():
    actual = probe('printf "%s:%s" "$(cat /etc/hostname)" "$USER"')
    if actual != 'desktop-lab:tester':
        raise RuntimeError('Unexpected SSH target: '+actual)


def validate_health(data, mode):
    if data['identity'] != 'desktop-lab:tester':
        raise RuntimeError('Unexpected SSH target: '+data['identity'])
    if data['locked']:
        raise RuntimeError('Guest desktop is locked. Recover/reset the lab, or unlock it before UI checks.')
    if data['config_errors']:
        raise RuntimeError('Hyprland configuration errors: '+data['config_errors'])
    monitors = data['monitors']
    if not monitors or not any(m.get('dpmsStatus') for m in monitors):
        raise RuntimeError('The guest has no active desktop display.')
    services = data['system_services']
    if services.splitlines() != ['active']*3:
        raise RuntimeError('A required guest system service is inactive: '+services)
    services = data['audio_services']
    if services.splitlines() != ['active']*2:
        raise RuntimeError('A required audio service is inactive: '+services)
    # A fresh compositor readback proves more than a surviving process or VNC.
    if not data['frame_valid']:
        raise RuntimeError('The compositor did not produce a valid desktop frame.')
    guard = data['idle_guard']
    if mode=='debug' and guard!='active':
        raise RuntimeError('The debug idle guard is inactive. Run ready to restore it.')
    return {key:data[key] for key in ('boot_id','monitors','idle_guard','toolkit_packages',
                                     'desktop_frame_sha256','failed_units')} | {'idle_policy':mode}


def health():
    # One SSH/environment discovery instead of a round trip for every read.
    program = r'''import hashlib,json,os,subprocess
from pathlib import Path
def text(*args,optional=False):
    result=subprocess.run(args,capture_output=True,text=True,timeout=10)
    if not optional: result.check_returncode()
    return result.stdout.strip()
identity=Path('/etc/hostname').read_text().strip()+':'+os.environ.get('USER','')
if identity != 'desktop-lab:tester': raise SystemExit('Unexpected guest: '+identity)
frame=subprocess.check_output(['grim','-'],timeout=20)
print(json.dumps(dict(identity=identity,locked=bool(text('pgrep','-x','hyprlock',optional=True)),
    config_errors=text('hyprctl','--instance','0','configerrors'),
    monitors=json.loads(text('hyprctl','--instance','0','monitors','-j')),
    system_services=text('systemctl','is-active','sshd','NetworkManager',optional=True)+'\n'+('active' if 'active' in (text('systemctl','is-active','tuned-ppd',optional=True),text('systemctl','is-active','power-profiles-daemon',optional=True)) else 'inactive'),
    audio_services=text('systemctl','--user','is-active','pipewire','wireplumber',optional=True),
    frame_valid=frame.startswith(b'\x89PNG\r\n\x1a\n') and len(frame)>=1000,
    desktop_frame_sha256=hashlib.sha256(frame).hexdigest(),
    idle_guard=text('systemctl','--user','is-active','dotfiles-vm-idle-guard.service',optional=True),
    boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
    toolkit_packages=text('pacman','-Q','gtk4','glib2','python-gobject'),
    failed_units=text('systemctl','--failed','--no-legend','--no-pager'))))
'''
    result = lab.desktop_command('python -c '+shlex.quote(program),capture_output=True,timeout=45)
    return validate_health(json.loads(result.stdout), idle_mode())


def doctor():
    report = {'schema':1,'checks':[], 'idle_policy':idle_mode()}
    def check(name, task):
        try:
            detail = task()
            report['checks'].append({'name':name,'result':'passed','detail':detail})
        except Exception as error:
            report['checks'].append({'name':name,'result':'failed','detail':str(error)})
    check('Docker',lambda: lab.run(['docker','info','--format','{{.ServerVersion}}'],capture_output=True,timeout=15).stdout.decode().strip())
    check('KVM',lambda: access('/dev/kvm'))
    check('Disk space',disk_space)
    check('SSH client',lambda: require_command('ssh'))
    check('Screenshot support',lambda: __import__('PIL').__version__)
    if (lab.LAB/lab.MARKER).exists():
        config = lab.profile()
        check('Pinned tools image',lambda: lab.run(['docker','image','inspect',config['tools_image'],'--format','{{.Id}}'],capture_output=True,timeout=15).stdout.decode().strip())
        if config['graphics'] == 'gl':
            check('Graphics render node',lambda: access('/dev/dri/renderD128'))
        check('VM ownership and control',lab.status)
        if (lab.container_state() or {}).get('Running'):
            check('Working guest desktop',health)
        else:
            report['checks'].append({'name':'Working guest desktop','result':'not-run','detail':'VM stopped; use ready.'})
        report['profile'] = config
        report['checkpoints'] = {}
        for path in lab.LAB.glob('checkpoint-*.json'):
            metadata=json.loads(path.read_text())
            report['checkpoints'][path.stem.removeprefix('checkpoint-')] = {k:metadata[k] for k in ('role','time','host_source_sha256','evidence') if k in metadata}
        root_lab = lab.ROOT_LAB if lab.GOLDEN_DIR is not None else lab.LAB
        if pool.is_pool(root_lab):
            report['pool'] = pool.pool_status(root_lab, repo=lab.REPO)
            report['baseline_freshness'] = report['pool']['golden']['freshness']
        elif config.get('baseline'):
            ckpt = lab.LAB/('checkpoint-'+config['baseline']+'.json')
            if ckpt.is_file():
                report['baseline_freshness'] = freshness.assess_freshness(lab.REPO, json.loads(ckpt.read_text()))
    else:
        report['checks'].append({'name':'Prepared lab','result':'not-run','detail':'Run lab.py prepare, then the first-install steps in README.md.'})
    report['result'] = 'failed' if any(c['result']=='failed' for c in report['checks']) else 'passed'
    return report


def disk_space():
    free = shutil.disk_usage(lab.LAB if lab.LAB.exists() else lab.LAB.parent).free/2**30
    if free < 2:
        raise RuntimeError(f'Only {free:.1f} GB free; retain at least 2 GB for guest disk growth.')
    return {'free_gb':round(free,1)}


def require_command(name):
    path = shutil.which(name)
    if not path:
        raise RuntimeError('Required command missing: '+name)
    return path


def access(path):
    if not os.access(path,os.R_OK|os.W_OK):
        raise RuntimeError('Read/write access required: '+path)
    return path


def qemu_log():
    result=lab.run(['docker','logs','--tail','250',lab.CONTAINER],capture_output=True,timeout=10)
    return (result.stdout+result.stderr).decode(errors='replace')


def _collect(directory):
    """Bounded allowlist of guest diagnostics; never archive the private lab root."""
    directory = Path(directory)
    directory.mkdir(parents=True,exist_ok=True)
    outcomes = {}
    def save(name, task):
        try:
            result = task()
            (directory/name).write_text(result if isinstance(result,str) else json.dumps(result,indent=2)+'\n')
            outcomes[name] = 'collected'
        except Exception as error:
            outcomes[name] = 'unavailable: '+describe_error(error)
    save('vm-state.json',lab.status)
    save('qemu.log',qemu_log)
    if (lab.LAB/'serial.log').exists():
        with (lab.LAB/'serial.log').open('rb') as serial:
            serial.seek(max(0,(lab.LAB/'serial.log').stat().st_size-128*1024))
            (directory/'serial.log').write_bytes(serial.read())
    save('guest-identity.log',lambda: probe('id; hostname; cat /proc/sys/kernel/random/boot_id; uname -a; cat /proc/cmdline',timeout=8))
    commands = {
        'guest-services.log':'systemctl --failed --no-pager; systemctl --user --failed --no-pager; loginctl list-sessions; free -h; df -h /; swapon --show',
        'guest-journal.log':'sudo journalctl -b -n 300 --no-pager',
        'kernel.log':'sudo journalctl -b -k -n 250 --no-pager',
        'desktop.log':'hyprctl --instance 0 configerrors; hyprctl --instance 0 monitors -j; hyprctl --instance 0 clients -j; systemctl --user status pipewire wireplumber --no-pager',
        'settings.log':'tail -n 200 ~/lab-settings.log 2>/dev/null || true',
        'packages.log':'pacman -Q',
        'idle.log':'systemd-inhibit --list --no-pager; systemctl --user status dotfiles-vm-idle-guard.service --no-pager || true',
        'guest-source.json':'cat ~/.cache/dotfiles-vm/export-registry.json 2>/dev/null || printf "{}"',
    }
    # No need to repeat ten SSH connection timeouts on an unreachable guest.
    if outcomes.get('guest-identity.log') == 'collected':
        for name,command in commands.items():
            save(name,lambda command=command: probe(command,timeout=10))
        save('settings-driver.log',lambda: probe('pgrep -f "^python .*settings_driver.py$" || true',timeout=8))
        if (directory/'settings-driver.log').exists() and (directory/'settings-driver.log').read_text().strip():
            save('settings-tree.json',lambda: lab.ui({'action':'dump'}))
        else:
            outcomes['settings-tree.json']='not-running: Settings driver is not active'
        save('desktop-capture.txt',lambda: str(lab.capture('desktop-diagnostic',desktop=True)))
    save('display-capture.txt',lambda: str(lab.capture('display-diagnostic')))
    (directory/'collection.json').write_text(json.dumps(outcomes,indent=2)+'\n')
    return outcomes


def collect(directory):
    previous = lab.EVIDENCE
    lab.EVIDENCE = Path(directory)
    try:
        return _collect(directory)
    finally:
        lab.EVIDENCE = previous


def require_baseline():
    config = lab.profile()
    baseline = config.get('baseline')
    if not baseline:
        raise RuntimeError('No healthy baseline registered. Complete first install, then agent.py baseline NAME.')
    metadata = lab.LAB/('checkpoint-'+baseline+'.json')
    if not metadata.exists() or json.loads(metadata.read_text()).get('role') != 'healthy-baseline':
        raise RuntimeError('The configured baseline has no verified metadata.')
    data=json.loads(metadata.read_text())
    if lab.hardware(data['profile']) != lab.hardware(config):
        raise RuntimeError('Healthy baseline hardware/tools profile differs from this lab.')
    return baseline


def reset():
    if lab.GOLDEN_DIR is not None and pool.is_pool(lab.ROOT_LAB):
        collect(lab.artifacts()/'before-reset')
        pool.reset_slot_overlay(lab.ROOT_LAB, lab.LAB)
        return
    baseline = require_baseline()
    collect(lab.artifacts()/'before-reset')
    lab.stop()
    lab.checkpoint(baseline,restore=True)


def idle_mode():
    path=lab.LAB/'idle-policy.json'
    mode=json.loads(path.read_text())['mode'] if path.exists() else 'debug'
    if mode not in {'debug','native'}:
        raise RuntimeError('Unknown VM idle policy; choose debug or native.')
    return mode


def apply_idle():
    mode=idle_mode()
    if mode=='native':
        if probe('systemctl --user is-active dotfiles-vm-idle-guard.service || true')=='active':
            lab.desktop_command('systemctl --user stop dotfiles-vm-idle-guard.service',capture_output=True)
    else:
        command="systemctl --user is-active --quiet dotfiles-vm-idle-guard.service || systemd-run --user --unit=dotfiles-vm-idle-guard --collect --property=Type=exec systemd-inhibit --what=idle --mode=block --who='Desktop lab' --why='Agent debugging; use agent.py idle native for idle tests' sleep infinity"
        lab.desktop_command(command,capture_output=True)
        if probe('systemctl --user is-active dotfiles-vm-idle-guard.service')!='active':
            raise RuntimeError('Could not acquire the guest debug idle guard.')
    return mode


def wake():
    if lab.status().get('status')=='suspended':
        print('Waking the suspended guest.',flush=True)
        lab.qmp('system_wakeup')


def ready(reset_first=False):
    if reset_first:
        reset()
    state = lab.container_state()
    if state and not state['Running']:
        if state.get('ExitCode'):
            collect(lab.artifacts()/'previous-exit')
        lab.stop()
        state = None
    if state is None:
        lab.start()
    wake()
    lab.wait_ssh()
    identity()
    lab.login()
    apply_idle()
    lab.unlock()
    wake_command = 'hyprctl dispatch \'hl.dsp.dpms({ action = "enable" })\'' if lab.lua_config_active() else 'hyprctl dispatch dpms on'
    lab.desktop_command(wake_command,capture_output=True)
    return health()


def activation_requirements(changed, stow_changes=()):
    """Do not claim source copying installs packages or rebuilds system assets."""
    return sorted(set(stow_changes) | {name for name in changed if name.startswith(
        ('packages/', 'packaging/', 'catalog/', 'native/material/', 'system/', 'greeter/', 'plymouth/', 'transitions/', 'scripts/system/'))})


def activate_source(changed):
    # Execute the existing activation policy exclusively inside the identified guest.
    program = '''import contextlib,json,os,sys
from pathlib import Path
if Path('/etc/hostname').read_text().strip() != 'desktop-lab' or os.getuid() == 0 or os.environ.get('USER') != 'tester':
    raise SystemExit('Activation only runs as tester inside desktop-lab')
root=Path.home()/'.local/share/kanso/source'
if not root.is_symlink() or not root.is_dir():
    raise SystemExit('Missing guest runtime source')
sys.path.insert(0,str(root/'scripts'))
from desktop_branch import activate_live_desktop,affected_services_for_paths
changed=json.loads(sys.argv[1])
changed=None if changed is None else set(changed)
with contextlib.redirect_stdout(sys.stderr):
    if any(affected_services_for_paths(changed).values()):
        from settings_backend import Preferences
        preferences=Preferences()
        preferences.initialize()
        if changed is None or any(p.startswith(('themes/','settings/','scripts/render_','scripts/theme_','scripts/switch_theme')) for p in changed):
            import subprocess
            appearance=preferences.read().get('appearance',{})
            theme=appearance.get('theme','sea_glass')
            mode=appearance.get('mode','dark')
            subprocess.run([str(root/'scripts/switch_theme.sh'),'--no-reload','--mode',mode,theme],check=True,stdout=sys.stderr)
            if changed is not None:
                changed.update(('scripts/shell_session.py','scripts/gtk_menu.py'))
    result=activate_live_desktop(root.resolve(),changed_files=changed)
print(json.dumps(result))
'''
    result = lab.desktop_command('python -c '+shlex.quote(program)+' '+shlex.quote(json.dumps(changed)),
                                 capture_output=True, timeout=120)
    activation = json.loads(result.stdout)
    if activation.get('errors') or activation.get('hyprland_new_session_required'):
        raise RuntimeError('Guest activation incomplete: '+json.dumps(activation))
    return activation


def ready_source(reset_first=False, allow_switch=False):
    started = time.monotonic()
    if not reset_first:
        deployment.before_deploy(lab.LAB, lab.REPO, [], lab.profile().get('baseline'), allow_switch=allow_switch)
    desktop = ready(reset_first)
    snapshot = lab.source_manifest()
    state = deployment.read(lab.LAB) or {}
    switching = bool(allow_switch and not reset_first and state.get('checkout') and state.get('checkout') != str(lab.REPO.resolve()))
    from desktop_branch import is_runtime_generated
    # Rendered files and guest UI choices are outputs of the source inputs.
    # Reapply them when their host input changes, not on every subsequent boot.
    # On a live checkout switch, never inherit the previous checkout's guest-edited preferences.
    if switching:
        snapshot['preserve'] = []
    else:
        snapshot['preserve'] = [name for name, value in snapshot['files'].items()
                                if is_runtime_generated(name) and state.get('files', {}).get(name) == value]
    difference = lab.inspect_source(snapshot)
    changed = sorted(set(difference['changed']) | set(difference['removed']))
    requirements = activation_requirements(changed, difference.get('stow_changes', ()))
    if requirements:
        raise RuntimeError('Guest installation or managed-system activation is required for '+
                           ', '.join(requirements[:8])+'. Use the deployment/activation table in scripts/vm/README.md; no source was copied.')
    pending = None if switching else state.get('activation_pending')
    old_files = state.get('files', {})
    host_changed = {name for name in old_files.keys() | snapshot['files'].keys()
                    if old_files.get(name) != snapshot['files'].get(name)}
    activation_paths = None if pending is None else sorted(set(pending) | set(changed) | host_changed)
    if switching:
        probe("pkill -f '^python .*/scripts/vm/settings_driver.py$' || true")
    if changed:
        # Persist drift before export too, so a failed activation is retried even
        # when the next startup sees matching source bytes.
        state['activation_pending'] = activation_paths
        deployment.write(lab.LAB, state)
        deploy_kwargs = {'snapshot': snapshot, 'transfer': difference['changed']}
        if switching:
            deploy_kwargs['allow_switch'] = True
        exported = lab.deploy(**deploy_kwargs)
        if exported['files'] != snapshot['files']:
            raise RuntimeError('Source changed during startup; retry when edits finish.')
    else:
        deployment.record_deploy(lab.LAB, lab.REPO, snapshot)
    activation = activate_source(activation_paths) if activation_paths is None or activation_paths else {'skipped_reason':'source and activation are current'}
    if not activation.get('skipped_reason'):
        desktop = health()
    state = deployment.read(lab.LAB)
    state['activation_pending'] = []
    deployment.write(lab.LAB, state)
    return {'desktop':desktop, 'source_sync':{
        'sha256':snapshot['sha256'], 'changed':changed, 'transferred':bool(changed),
        'transferred_files':len(difference['changed']) if changed else 0,
        'switched_checkout':switching,
        'activation':activation, 'elapsed_ms':round((time.monotonic()-started)*1000)}}


def driver():
    identity()
    probe("pkill -f '^python .*/scripts/vm/settings_driver.py$' || true")
    if lab.lua_config_active():
        lab.desktop_command('hyprctl dispatch \'hl.dsp.exec_cmd("python $HOME/.local/share/kanso/source/scripts/vm/settings_driver.py > $HOME/lab-settings.log 2>&1")\'',capture_output=True)
    else:
        lab.desktop_command('hyprctl dispatch exec "python $HOME/.local/share/kanso/source/scripts/vm/settings_driver.py > $HOME/lab-settings.log 2>&1"',capture_output=True)
    deadline = time.monotonic()+20
    while time.monotonic()<deadline:
        if probe('pgrep -f "^python .*settings_driver.py$" || true'):
            return lab.wait_ui()
        time.sleep(.2)
    raise RuntimeError('Settings driver did not launch. See settings.log in the evidence bundle.')


def baseline_metadata(root_lab):
    root_lab = Path(root_lab).resolve()
    if pool.is_pool(root_lab):
        info = pool.current_golden(root_lab)
        return info['name'], info['metadata'], 'pool'
    profile_path = root_lab / 'profile.json'
    if not profile_path.is_file():
        return None, None, 'single'
    cfg = json.loads(profile_path.read_text())
    name = cfg.get('baseline')
    if not name:
        return None, None, 'single'
    meta_path = root_lab / f'checkpoint-{name}.json'
    if not meta_path.is_file():
        return name, None, 'single'
    return name, json.loads(meta_path.read_text()), 'single'


def baseline_status(root_lab, repo):
    name, meta, mode = baseline_metadata(root_lab)
    report = freshness.assess_freshness(repo, meta)
    return {'mode': mode, 'baseline': name, **report}


def _promote_slot_to_golden(root_lab, slot_dir, *, target_name, verified, guest_export, meta_updates, promotion):
    """Promote a stopped maintenance slot's CoW overlay into the read-only golden baseline."""
    gdir = pool.golden_dir(root_lab)
    current = pool.current_golden(root_lab)
    old_name = current['name']
    old_img = current['image']
    old_vars = current['vars']
    old_meta = dict(current['metadata'])

    previous = (lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE)
    try:
        lab.set_lab(slot_dir, root=root_lab, golden_dir=gdir)
        cfg = lab.profile()
        lab.tools('qemu-img', 'check', '/lab/desktop.qcow2', golden_dir=gdir, golden_rw=False)

        if promotion['strategy'] == 'commit-inplace':
            final_name = old_name
            final_img = old_img
            final_vars = old_vars
            final_meta_path = current['metadata_path']
            old_img.chmod(0o644)
            try:
                lab.tools('qemu-img', 'commit', '/lab/desktop.qcow2', golden_dir=gdir, golden_rw=True)
                lab.tools('qemu-img', 'check', f'/golden/{final_name}.qcow2', golden_dir=gdir, golden_rw=False)
            finally:
                old_img.chmod(0o444)
            old_vars.chmod(0o644)
            try:
                shutil.copyfile(slot_dir / 'OVMF_VARS.fd', final_vars)
            finally:
                final_vars.chmod(0o444)
            previous_name = current.get('previous')
        else:
            final_name = target_name or (old_name.split('-r')[0] + '-r' + datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S'))
            if final_name == old_name:
                final_name = f"{old_name}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
            final_img = gdir / f'{final_name}.qcow2'
            final_vars = gdir / f'{final_name}.fd'
            final_meta_path = gdir / f'{final_name}.json'
            lab.tools('qemu-img', 'convert', '-O', 'qcow2', '/lab/desktop.qcow2', f'/golden/{final_name}.qcow2', golden_dir=gdir, golden_rw=True)
            lab.tools('qemu-img', 'check', f'/golden/{final_name}.qcow2', golden_dir=gdir, golden_rw=False)
            final_img.chmod(0o444)
            shutil.copyfile(slot_dir / 'OVMF_VARS.fd', final_vars)
            final_vars.chmod(0o444)
            previous_name = old_name if promotion.get('keep_previous') else None
            if not promotion.get('keep_previous') and old_img.exists():
                old_img.chmod(0o644)
                old_img.unlink()
                if old_vars.exists():
                    old_vars.chmod(0o644)
                    old_vars.unlink()

        updated_meta = {
            **old_meta,
            'schema': 1,
            'role': 'healthy-baseline',
            'golden_name': final_name,
            'profile': {**cfg, 'baseline': final_name, 'golden': final_name},
            'desktop_health': verified,
            'guest_export': guest_export,
            'time': time.time(),
            **meta_updates,
        }
        pool._atomic_write(final_meta_path, updated_meta)
        pool._atomic_write(gdir / 'current.json', {'schema': 1, 'name': final_name, 'previous': previous_name, 'updated': time.time()})
        return {'golden': final_name, 'strategy': promotion['strategy'], 'previous': previous_name}
    finally:
        lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE = previous


def refresh_baseline(root_lab, repo, *, sysupgrade=False, force=False, in_place=None, keep_previous=False, skip_verify=False, target_name=None):
    """Incrementally update the VM baseline with only the drifted packages/shell/system steps."""
    root_lab = Path(root_lab).resolve()
    if not pool.is_pool(root_lab):
        raise RuntimeError('Incremental baseline refresh requires pool mode. Run agent.py pool init first.')

    with pool.pool_lock(root_lab):
        pool.require_maintenance_quiescent(root_lab, stop_free=True)
        current = pool.current_golden(root_lab)
        report = freshness.assess_freshness(repo, current['metadata'])
        steps = list(report['refresh_plan'])
        if sysupgrade:
            for item in ('deploy', 'sysupgrade', 'fstrim', 'reboot'):
                if item not in steps:
                    steps.append(item)
        if force and not steps:
            steps = ['deploy', 'packages', 'stow_layout', 'rust_shell', 'system_assets', 'fstrim', 'reboot']
        if not steps:
            return {'refreshed': False, 'reason': 'Baseline is already fresh.', 'freshness': report}

        disk = pool.host_disk(root_lab)
        golden_gb = current['image'].stat().st_size / (2**30) if current['image'].is_file() else 0.0
        promotion = freshness.plan_promotion_strategy(
            disk['free_gb'],
            golden_gb,
            in_place=in_place,
            keep_previous=keep_previous,
        )

        state = pool.read_pool(root_lab)
        policy = state['policy']
        slot_id = 'slot-refresh-' + uuid.uuid4().hex[:6]
        _, port = pool._next_slot_id_and_port(state, policy)
        info = pool.create_slot(
            root_lab,
            slot_id,
            ephemeral=True,
            memory_mb=policy['heavy_memory_mb'],
            cpus=policy['heavy_cpus'],
            port=port,
            golden_info=current,
        )
        state['slots'][slot_id] = info
        pool.write_pool(root_lab, state)

    slot_dir = Path(info['dir'])
    previous = (lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE, lab.REPO)
    try:
        sessions.claim(slot_dir, repo, 'baseline-refresh', yieldable=False)
        lab.set_lab(slot_dir, root=root_lab, golden_dir=pool.golden_dir(root_lab), port=info['port'])
        lab.REPO = Path(repo).resolve()
        with lab.lease('agent.py baseline refresh'):
            lab.profile()
            with evidence('baseline-refresh') as (ev_dir, ev_manifest):
                ready()
                snapshot = lab.deploy()
                executed = []
                for step_name, command, timeout in freshness.guest_refresh_commands(steps):
                    lab.ssh(command, timeout=timeout)
                    executed.append(step_name)
                if 'reboot' in steps:
                    lab.ssh('sudo systemctl reboot --no-block', timeout=30)
                    time.sleep(2)
                    ready()
                else:
                    activate_source(None)
                verified = health()
                if not skip_verify:
                    import smoke
                    smoke.run(pages_only=True)
                    probe("pkill -f '^python .*/scripts/vm/settings_driver.py$' || true")
                guest_export = json.loads(probe('cat ~/.cache/dotfiles-vm/export-registry.json 2>/dev/null || printf "{}"'))
                ev_manifest['executed_steps'] = executed
                lab.stop()

        now = time.time()
        meta_updates = {
            'host_source_sha256': snapshot['sha256'],
            'baseline_fingerprint': freshness.compute_fingerprint(repo),
            'arch_updated_at': now if 'sysupgrade' in executed else (current['metadata'].get('arch_updated_at') or current['metadata'].get('time') or now),
            'last_refresh_steps': executed,
        }
        with pool.pool_lock(root_lab):
            sessions.release(slot_dir, repo)
            promoted = _promote_slot_to_golden(
                root_lab,
                slot_dir,
                target_name=target_name,
                verified=verified,
                guest_export=guest_export,
                meta_updates=meta_updates,
                promotion=promotion,
            )
            state = pool.read_pool(root_lab)
            pool.destroy_slot(root_lab, slot_id, state=state, force_stop=True)
            # Refresh primary warm slot overlay so the next agent immediately gets the updated golden image.
            if 'slot-0' in state['slots']:
                slot0_dir = Path(state['slots']['slot-0']['dir'])
                if slot0_dir.exists() and sessions.status(slot0_dir)['state'] == 'free':
                    pool.reset_slot_overlay(root_lab, slot0_dir)
                    state['slots']['slot-0']['golden'] = promoted['golden']
            pool.write_pool(root_lab, state)
        return {
            'refreshed': True,
            'executed_steps': executed,
            'promotion': promoted,
            'freshness': baseline_status(root_lab, repo),
        }
    except BaseException:
        try:
            st = sessions.status(slot_dir)
            if st['state'] == 'owned':
                sessions.release(slot_dir, repo)
        except Exception:
            pass
        with pool.pool_lock(root_lab):
            state = pool.read_pool(root_lab)
            pool.destroy_slot(root_lab, slot_id, state=state, force_stop=True)
            pool.write_pool(root_lab, state)
        raise
    finally:
        lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE, lab.REPO = previous


def baseline(name):
    verified = health()
    guest_export = probe('cat ~/.cache/dotfiles-vm/export-registry.json 2>/dev/null || printf "{}"')
    now = time.time()
    fp = freshness.compute_fingerprint(lab.REPO)
    if lab.GOLDEN_DIR is not None and pool.is_pool(lab.ROOT_LAB):
        lab.stop()
        disk = pool.host_disk(lab.ROOT_LAB)
        cur = pool.current_golden(lab.ROOT_LAB)
        golden_gb = cur['image'].stat().st_size / (2**30) if cur['image'].is_file() else 0.0
        promotion = freshness.plan_promotion_strategy(disk['free_gb'], golden_gb)
        _promote_slot_to_golden(
            lab.ROOT_LAB,
            lab.LAB,
            target_name=name,
            verified=verified,
            guest_export=json.loads(guest_export),
            meta_updates={
                'host_source_sha256': lab.source_manifest()['sha256'],
                'baseline_fingerprint': fp,
                'arch_updated_at': now,
            },
            promotion=promotion,
        )
        print('Golden baseline registered: ' + name)
        return
    lab.stop()
    lab.checkpoint(name)
    config = lab.profile()
    config['baseline'] = name
    (lab.LAB/'profile.json').write_text(json.dumps(config,indent=2)+'\n')
    metadata = lab.LAB/('checkpoint-'+name+'.json')
    data = json.loads(metadata.read_text())
    data.update(
        role='healthy-baseline',
        profile=config,
        desktop_health=verified,
        guest_export=json.loads(guest_export),
        baseline_fingerprint=fp,
        arch_updated_at=now,
    )
    metadata.write_text(json.dumps(data,indent=2)+'\n')
    print('Healthy baseline registered: '+name)


def recover():
    if lab.GOLDEN_DIR is not None and pool.is_pool(lab.ROOT_LAB):
        collect(lab.artifacts())
        state = lab.container_state()
        if state and state['Running']:
            try:
                lab.qmp('quit')
            except (OSError, EOFError):
                pass
            for _ in range(30):
                if not (lab.container_state() or {}).get('Running'):
                    break
                time.sleep(.2)
            else:
                lab.run(['docker', 'kill', lab.CONTAINER], capture_output=True, timeout=15)
        pool.reset_slot_overlay(lab.ROOT_LAB, lab.LAB)
        print('Pool slot overlay restored from golden baseline.')
        return ready(reset_first=False)
    require_baseline()
    # Preserve evidence and the damaged disk state before restoring anything.
    collect(lab.artifacts())
    state = lab.container_state()
    if state and state['Running']:
        try:
            lab.qmp('quit')
        except (OSError,EOFError):
            pass
        for _ in range(30):
            if not (lab.container_state() or {}).get('Running'):
                break
            time.sleep(.2)
        else:
            lab.run(['docker','kill',lab.CONTAINER],capture_output=True,timeout=15)
    lab.stop()
    name = 'failure-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:4]
    lab.checkpoint(name)
    metadata = lab.LAB/('checkpoint-'+name+'.json')
    data = json.loads(metadata.read_text())
    data.update(role='diagnostic', evidence=str(lab.artifacts()))
    metadata.write_text(json.dumps(data,indent=2)+'\n')
    print('Damaged guest preserved as '+name)
    return ready(reset_first=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true', help='Emit one result object on stdout; progress goes to stderr')
    sub = parser.add_subparsers(dest='action',required=True)
    p = sub.add_parser('session', help='Own a VM (or pool slot) across commands, inspect ownership, or release it')
    controls = p.add_subparsers(dest='session_action', required=True)
    controls.add_parser('status', help='Read live owner and active operation; never takes ownership')
    claim = controls.add_parser('claim', help='Reserve a VM or pool slot for the current checkout until explicit release')
    claim.add_argument('--name', default=lab.REPO.name, help='Short purpose shown to competing agents')
    claim.add_argument('--recover', metavar='SESSION_ID', help='Acknowledge a lost guardian by exact stale identity')
    claim.add_argument('--reason', help='Required explanation for stale recovery')
    claim.add_argument('--wait', nargs='?', const=600.0, default=0.0, type=float, metavar='SECONDS', help='Queue in FIFO order until a slot frees, spawns, or yields (default 600s when flag given)')
    claim.add_argument('--heavy', action='store_true', help='Request a 4 GiB / 4 vCPU slot for guest builds or installation')
    claim.add_argument('--memory', type=int, default=None, metavar='MB', help='Explicit slot memory in MiB (pool mode)')
    claim.add_argument('--pin', action='store_true', help='Prevent idle auto-yield while holding this session')
    release = controls.add_parser('release', help='Release an idle session; ephemeral pool slots are stopped and reaped')
    release.add_argument('--id', help='Exact session identity; required for a foreign idle handoff')
    release.add_argument('--reason', help='Required explanation for a foreign idle handoff')
    release.add_argument('--keep', action='store_true', help='Keep an ephemeral pool slot warm instead of deleting its overlay')
    release.add_argument('--stop', action='store_true', help='Also stop the primary warm slot container on release')
    pool_parser = sub.add_parser('pool', help='Manage the RAM-gated CoW overlay VM pool')
    pool_controls = pool_parser.add_subparsers(dest='pool_action', required=True)
    pool_controls.add_parser('status', help='Inspect golden baseline, active slots, host RAM headroom, queue, and freshness')
    pool_controls.add_parser('init', help='Convert a stopped single-VM lab with a baseline into a read-only CoW pool (~0 extra disk)')
    pool_controls.add_parser('gc', help='Reap unowned ephemeral overlays and dead queue entries')
    pool_cfg = pool_controls.add_parser('configure', help='Tune pool RAM headroom, slot limits, and idle-yield TTL')
    pool_cfg.add_argument('--worker-memory', type=int, default=None, metavar='MB')
    pool_cfg.add_argument('--heavy-memory', type=int, default=None, metavar='MB')
    pool_cfg.add_argument('--worker-cpus', type=int, default=None)
    pool_cfg.add_argument('--heavy-cpus', type=int, default=None)
    pool_cfg.add_argument('--min-host-available', type=int, default=None, metavar='MB')
    pool_cfg.add_argument('--min-free-disk', type=float, default=None, metavar='GB')
    pool_cfg.add_argument('--max-slots', type=int, default=None)
    pool_cfg.add_argument('--idle-yield', type=int, default=None, metavar='SECONDS')
    sub.add_parser('doctor',help='Check host prerequisites, lab state and live guest health; no boot/reset')
    p=sub.add_parser('ready',help='Start/login and verify a rendered desktop, without changing source')
    p.add_argument('--reset',action='store_true',help='Collect current evidence and discard guest edits by restoring the healthy baseline')
    p.add_argument('--deploy',action='store_true',help='Mirror current checkout and activate ordinary desktop changes; skip unchanged source')
    p.add_argument('--switch',action='store_true',help='Allow fast live checkout switching without reboot when the warm guest has no system mutations')
    p=sub.add_parser('deploy',help='Copy current source; prune old exported files only in selected scopes')
    p.add_argument('paths',nargs='*',help='Repository-relative paths; no paths means the entire source, including tracked preferences')
    p=sub.add_parser('check',help='Run real UI/service checks and preserve a unique evidence bundle')
    p.add_argument('suite',choices=['pages','smoke','preview','cua'])
    p.add_argument('--reset',action='store_true')
    p.add_argument('--deploy',nargs='*',default=None,metavar='PATH',help='Deploy source before checking; no PATH means full export')
    p=sub.add_parser('exec',help='Run a command in the actual guest desktop environment, with evidence')
    p.add_argument('command')
    p.add_argument('--timeout',type=int,default=60)
    p=sub.add_parser('ui',help='Launch the real Settings driver if needed; inspect or act using semantic selectors')
    p.add_argument('request',nargs='?',default='{"action":"dump"}')
    p.add_argument('--restart',action='store_true')
    p.add_argument('--wait',action='store_true',help='Wait for page loading and debounced edits to finish')
    p.add_argument('--timeout',type=float,default=45,help='UI settling deadline in seconds')
    p=sub.add_parser('capture',help='Capture current desktop pixels or the boot/login display')
    p.add_argument('--display',action='store_true',help='Use QMP/VNC for boot/login; may show a stale surface after GPU recovery')
    p=sub.add_parser('visual',help='Run a bounded native scenario; return a clip/keyframes or recorder-free CPU observations')
    p.add_argument('scenario',help='Trusted developer-authored scenario JSON; commands execute in the guest')
    p.add_argument('--mode',choices=['capture','observe'],default='capture')
    p=sub.add_parser('key',help='Send QEMU key codes to the guest; e.g. meta_l+ret or esc')
    p.add_argument('keys')
    p=sub.add_parser('click',help='Click pixel coordinates in a fresh desktop screenshot')
    p.add_argument('x',type=int)
    p.add_argument('y',type=int)
    sub.add_parser('collect',help='Gather bounded guest/QEMU diagnostics; keep the VM state')
    sub.add_parser('recover',help='Preserve failed state, forcibly stop only this VM, restore the healthy baseline')
    p=sub.add_parser('idle',help='Choose debug (pause automatic idle actions) or native (test real timers)')
    p.add_argument('mode',choices=['debug','native'])
    sub.add_parser('stop',help='Cleanly shut down this VM, retaining its disk changes')
    p=sub.add_parser('baseline',help='Inspect baseline freshness (status), incrementally refresh (refresh), or register a named checkpoint')
    p.add_argument('name',help='Either "status", "refresh", or a new baseline checkpoint name')
    p.add_argument('--sysupgrade',action='store_true',help='Include full guest Arch pacman -Syu during baseline refresh')
    p.add_argument('--force',action='store_true',help='Run baseline refresh even if no drift was detected')
    p.add_argument('--in-place',dest='in_place',action='store_true',default=None,help='Commit refreshed overlay into existing golden image in-place (~0 extra disk)')
    p.add_argument('--keep-previous',action='store_true',help='Flatten a new golden image and retain the previous golden rollback (requires >= golden size + 2 GB free)')
    p.add_argument('--skip-verify',action='store_true',help='Skip Settings page sweep after health check during baseline refresh')
    p.add_argument('--target-name',default=None,help='Explicit golden name when flattening a new copy during refresh')
    args=parser.parse_args()
    if not args.json:
        return dispatch(args)
    response = {'schema':1, 'operation':args.action, 'result':'failed', 'evidence':None, 'data':None}
    previous = lab.PROGRESS_STREAM
    lab.PROGRESS_STREAM = 2  # Child process output must also leave stdout as JSON only.
    try:
        with redirect_stdout(sys.stderr):
            code = dispatch(args, response)
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        response.update(result='interrupted' if isinstance(error, KeyboardInterrupt) else 'failed', error=describe_error(error))
        code = 1
    finally:
        lab.PROGRESS_STREAM = previous
    print(json.dumps(response, indent=2))
    return code


def _single_lab_claim_with_wait(root_lab, args):
    wait_timeout = float(getattr(args, 'wait', 0.0) or 0.0)
    yieldable = not bool(getattr(args, 'pin', False))
    if wait_timeout <= 0:
        return sessions.claim(root_lab, lab.REPO, args.name, args.recover, args.reason, yieldable=yieldable)
    deadline = time.monotonic() + wait_timeout
    while True:
        try:
            return sessions.claim(root_lab, lab.REPO, args.name, args.recover, args.reason, yieldable=yieldable)
        except RuntimeError as error:
            if time.monotonic() >= deadline or 'No automatic takeover' in str(error):
                raise
            st = sessions.status(root_lab)
            if st['state'] == 'owned' and st.get('active') is None and st.get('yieldable', True):
                idle = time.time() - float(st.get('last_activity', st.get('created', time.time())))
                if idle >= pool.DEFAULT_POLICY['idle_yield_seconds']:
                    try:
                        sessions.yield_idle(root_lab, lab.REPO, args.name, pool.DEFAULT_POLICY['idle_yield_seconds'])
                        continue
                    except RuntimeError:
                        pass
            time.sleep(min(0.25, max(0.01, deadline - time.monotonic())))


def dispatch(args, response=None):
    root_lab = lab.LAB
    if args.action == 'pool':
        if args.pool_action == 'init':
            result = pool.init_pool(root_lab, repo=lab.REPO)
        elif args.pool_action == 'gc':
            result = pool.pool_gc(root_lab)
        elif args.pool_action == 'configure':
            updates = {
                'worker_memory_mb': args.worker_memory,
                'heavy_memory_mb': args.heavy_memory,
                'worker_cpus': args.worker_cpus,
                'heavy_cpus': args.heavy_cpus,
                'min_host_available_mb': args.min_host_available,
                'min_free_disk_gb': args.min_free_disk,
                'max_slots': args.max_slots,
                'idle_yield_seconds': args.idle_yield,
            }
            result = {'policy': pool.configure_pool(root_lab, updates)}
        else:
            result = pool.pool_status(root_lab, repo=lab.REPO)
        if response is None:
            print(json.dumps(result, indent=2))
        else:
            response.update(result='passed', data=result)
        return 0
    if args.action == 'baseline' and args.name in {'status', 'refresh'}:
        if args.name == 'status':
            result = baseline_status(root_lab, lab.REPO)
        else:
            result = refresh_baseline(
                root_lab,
                lab.REPO,
                sysupgrade=args.sysupgrade,
                force=args.force,
                in_place=args.in_place,
                keep_previous=args.keep_previous,
                skip_verify=args.skip_verify,
                target_name=args.target_name,
            )
        if response is None:
            print(json.dumps(result, indent=2))
        else:
            response.update(result='passed', data=result)
        return 0
    if args.action == 'session':
        if pool.is_pool(root_lab):
            if args.session_action == 'claim':
                result = pool.claim_slot(
                    root_lab,
                    lab.REPO,
                    args.name,
                    heavy=args.heavy,
                    memory_mb=args.memory,
                    wait_timeout=args.wait,
                    yieldable=not args.pin,
                    recover=args.recover,
                    reason=args.reason,
                )
            elif args.session_action == 'release':
                result = pool.release_slot(
                    root_lab,
                    lab.REPO,
                    identity=args.id,
                    reason=args.reason,
                    keep=args.keep,
                    stop_primary=args.stop,
                )
            else:
                result = pool.pool_status(root_lab, repo=lab.REPO)
                owned = pool.resolve_slot_for_checkout(root_lab, lab.REPO)
                result['owned_slot'] = owned['id'] if owned else None
        else:
            lab.validate_lab(create=args.session_action == 'claim')
            if args.session_action == 'claim':
                result = _single_lab_claim_with_wait(root_lab, args)
            elif args.session_action == 'release':
                result = sessions.release(root_lab, lab.REPO, args.id, args.reason)
            else:
                result = sessions.status(root_lab)
        if response is None:
            print(json.dumps(result, indent=2))
        else:
            response.update(result='passed', data=result)
        return 0
    if args.action == 'exec' and args.timeout <= 0:
        raise ValueError('Guest command timeout must be positive.')
    if args.action == 'ui' and args.wait and not 0 < args.timeout <= 300:
        raise ValueError('UI timeout must be between 0 and 300 seconds.')
    observer = args.action in {'doctor', 'collect', 'capture'}
    previous_lab = (lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE)
    if pool.is_pool(root_lab):
        slot_dir, slot_info, gdir = pool.resolve_lab(root_lab, lab.REPO, observer=observer)
        if slot_info is None and not observer:
            raise RuntimeError('No live VM pool session for this checkout. Run agent.py session claim --name FEATURE (or --wait).')
        if slot_info is not None:
            lab.set_lab(slot_dir, root=root_lab, golden_dir=gdir, port=slot_info['port'])
    try:
        if args.action=='doctor' and not (lab.LAB/lab.MARKER).exists():
            result=doctor()
            if response is None:
                print(json.dumps(result,indent=2))
            if response is not None:
                response.update(result=result['result'], data=result)
            return int(result['result']=='failed')
        lab.validate_lab()
        with lab.lease('agent.py '+args.action, observer=observer):
            lab.profile()
            return execute(args, response)
    finally:
        if pool.is_pool(root_lab):
            lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE = previous_lab


def execute(args, response=None):
    machine = response is not None
    response = {} if response is None else response
    with evidence(args.action) as (directory,manifest):
        response.update(evidence=str(directory), source={key: manifest['source'].get(key) for key in ('version','revision','dirty','sha256')})
        response['source']['file_count'] = len(manifest['source'].get('files',{}))
        if args.action in {'exec', 'ui', 'key', 'click', 'idle', 'baseline', 'visual'} or (args.action == 'ready' and not args.reset and not getattr(args,'deploy',False)):
            deployment.require_checkout(lab.LAB, lab.REPO)
        if args.action=='doctor':
            report=doctor()
            (directory/'doctor.json').write_text(json.dumps(report,indent=2)+'\n')
            response['data'] = report
            if not machine:
                print(json.dumps(report,indent=2))
            if report['result']=='failed':
                raise RuntimeError('Doctor found a failed prerequisite or desktop check.')
        elif args.action=='ready':
            if args.deploy:
                allow_switch = bool(getattr(args, 'switch', False)) or (lab.GOLDEN_DIR is not None and not args.reset)
                response['data'] = ready_source(args.reset, allow_switch=allow_switch)
                manifest['startup_sync'] = response['data']['source_sync']
            else:
                manifest['desktop']=ready(args.reset)
                response['data'] = manifest['desktop']
        elif args.action=='deploy':
            identity()
            manifest['deployed']=lab.deploy(args.paths)
            response['data'] = {'deployed':{key:manifest['deployed'].get(key) for key in ('sha256','version','revision','dirty')}, 'file_count':len(manifest['deployed']['files']), 'guest_apply':manifest['deployed']['guest_apply']}
        elif args.action=='check':
            manifest['desktop']=ready(args.reset)
            if args.deploy is not None:
                manifest['deployed']=lab.deploy(args.deploy)
            deployment.require_checkout(lab.LAB, lab.REPO)
            if args.suite=='cua':
                deployment.mark_system_dirty(lab.LAB, 'check cua')
                import cua_checks as suite
                run_suite=suite.run
            elif args.suite=='preview':
                deployment.mark_system_dirty(lab.LAB, 'check preview')
                import power_checks as suite
                run_suite=suite.preview
            else:
                if args.suite=='smoke':
                    deployment.mark_system_dirty(lab.LAB, 'check smoke')
                import smoke as suite
                run_suite=lambda: suite.run(pages_only=args.suite=='pages')
            try:
                run_suite()
            except Exception as error:
                suite.REPORT['checks'].append({'name':'Integration run','result':'failed','error':str(error)})
                raise
            finally:
                (directory/'checks.json').write_text(json.dumps(suite.REPORT,indent=2)+'\n')
            collect(directory)
            response['data'] = {'checks':suite.REPORT['checks'], 'captures':[str(path) for path in sorted((directory/'captures').glob('*.png'))]}
        elif args.action=='exec':
            identity()
            try:
                result=lab.desktop_command(args.command,capture_output=True,timeout=args.timeout)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                response['data'] = {'stdout':(error.stdout or b'').decode(errors='replace'), 'stderr':(error.stderr or b'').decode(errors='replace'), 'exit_code':getattr(error, 'returncode', None)}
                print((error.stdout or b'').decode(errors='replace'),end='')
                print((error.stderr or b'').decode(errors='replace'),end='',file=sys.stderr)
                raise
            response['data'] = {'stdout':result.stdout.decode(errors='replace'), 'stderr':result.stderr.decode(errors='replace'), 'exit_code':result.returncode}
            print(result.stdout.decode(errors='replace'),end='')
            print(result.stderr.decode(errors='replace'),end='',file=sys.stderr)
        elif args.action=='ui':
            manifest['desktop']=ready()
            if args.restart or not probe('pgrep -f "^python .*settings_driver.py$" || true'):
                driver()
            state=lab.ui(json.loads(args.request))
            if args.wait:
                state=lab.wait_ui(state, timeout=args.timeout)
            response['data']=state
            (directory/'ui.json').write_text(json.dumps(state,indent=2)+'\n')
            if not machine:
                print(json.dumps(state,indent=2))
        elif args.action=='capture':
            response['data']={'capture':str(lab.capture('display' if args.display else 'desktop',desktop=not args.display))}
        elif args.action=='visual':
            identity()
            import visual
            response['data']=visual.run(args.scenario,args.mode,directory)
        elif args.action=='key':
            lab.key(*args.keys.split('+'))
        elif args.action=='click':
            from PIL import Image
            before=lab.capture('before-click',desktop=True)
            with Image.open(before) as frame:
                width,height=frame.size
            lab.click(args.x,args.y,width,height)
            time.sleep(.3)
            response['data']={'capture':str(lab.capture('after-click',desktop=True))}
        elif args.action=='collect':
            collect(directory)
        elif args.action=='recover':
            manifest['desktop']=recover()
        elif args.action=='idle':
            if args.mode == 'native':
                deployment.mark_system_dirty(lab.LAB, 'idle native')
            (lab.LAB/'idle-policy.json').write_text(json.dumps({'schema':1,'mode':args.mode})+'\n')
            manifest['desktop']=ready()
            manifest['idle_policy']=args.mode
        elif args.action=='baseline':
            baseline(args.name)
        else:
            lab.stop()
    response['result']='passed'
    return 0


if __name__=='__main__':
    try:
        raise SystemExit(main())
    except (Exception,KeyboardInterrupt) as error:
        print('VM workflow: '+describe_error(error),file=sys.stderr)
        raise SystemExit(1)
