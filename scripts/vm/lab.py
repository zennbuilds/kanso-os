#!/usr/bin/env python3
"""Disposable KVM desktop lab. Only guest disks under the lab directory are attached."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import sys
import struct
import shlex
import subprocess
import time
import urllib.request
import uuid

import sessions

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO/'scripts'))
from source_snapshot import manifest as snapshot_manifest, write_archive
from hyprland_lua_config import config_call
LAB = Path(os.environ.get('DOTFILES_VM_DIR', Path.home() / '.cache/dotfiles-vm')).resolve()
ROOT_LAB = LAB
GOLDEN_DIR = None
TOOLS_TAG = 'dotfiles-vm-tools'
IMAGE = TOOLS_TAG
CONTAINER = 'dotfiles-lab-' + hashlib.sha256(str(LAB).encode()).hexdigest()[:10]
BASE = 'Arch-Linux-x86_64-cloudimg-20261001.604814.qcow2'
BASE_SHA256 = '360f0fa49db6813bdc8e35bed230a2dc2ae3567b7b5ab74719c0a706e4e34e87'
BASE_URL = 'https://geo.mirror.pkgbuild.com/images/v20261001.604814/' + BASE
PORT = 22222 if LAB == (Path.home()/'.cache/dotfiles-vm').resolve() else 22000 + int(hashlib.sha256(str(LAB).encode()).hexdigest()[:4], 16) % 10000
MARKER = '.dotfiles-desktop-lab'
EVIDENCE = None
_LEASE_DEPTH = 0


def set_lab(path, root=None, golden_dir=None, port=None):
    """Point module globals at a specific lab or pool slot directory."""
    global LAB, ROOT_LAB, GOLDEN_DIR, CONTAINER, PORT, IMAGE
    LAB = Path(path).resolve()
    ROOT_LAB = Path(root).resolve() if root is not None else LAB
    GOLDEN_DIR = Path(golden_dir).resolve() if golden_dir is not None else None
    CONTAINER = 'dotfiles-lab-' + hashlib.sha256(str(LAB).encode()).hexdigest()[:10]
    if port is not None:
        PORT = int(port)
    else:
        PORT = 22222 if LAB == (Path.home()/'.cache/dotfiles-vm').resolve() else 22000 + int(hashlib.sha256(str(LAB).encode()).hexdigest()[:4], 16) % 10000
    IMAGE = TOOLS_TAG


def profile():
    """Persist the exact tools image and virtual hardware across restart/restore."""
    global CONTAINER, PORT, IMAGE, GOLDEN_DIR
    path = LAB/'profile.json'
    if path.exists():
        data = json.loads(path.read_text())
        if data.get('schema') != 1 or data.get('lab') != str(LAB):
            raise RuntimeError('This lab profile belongs to a different directory or schema.')
        for env, field in [('DOTFILES_VM_GRAPHICS', 'graphics'), ('DOTFILES_VM_PORT', 'port')]:
            if env in os.environ and str(data[field]) != os.environ[env]:
                raise RuntimeError(f'{env} conflicts with the saved lab profile. Use another lab directory.')
        if data.get('golden_dir') and GOLDEN_DIR is None:
            GOLDEN_DIR = Path(data['golden_dir']).resolve()
    else:
        image = run(['docker','image','inspect',IMAGE,'--format','{{.Id}}'], capture_output=True, timeout=15).stdout.decode().strip()
        memory_mb = int(os.environ.get('DOTFILES_VM_MEMORY_MB', 4096))
        cpus = int(os.environ.get('DOTFILES_VM_CPUS', 4))
        if not 1024 <= memory_mb <= 65536 or not 1 <= cpus <= 64:
            raise RuntimeError('Use realistic VM memory (1024-65536 MB) and CPU count (1-64).')
        data = dict(schema=1, lab=str(LAB), container=CONTAINER,
                    port=int(os.environ.get('DOTFILES_VM_PORT', PORT)),
                    graphics=os.environ.get('DOTFILES_VM_GRAPHICS', 'gl'),
                    memory_mb=memory_mb, cpus=cpus, tools_image=image, base_sha256=BASE_SHA256,
                    baseline=None)
        if GOLDEN_DIR is not None:
            data['golden_dir'] = str(GOLDEN_DIR)
        if data['graphics'] not in {'gl','software'} or not 1024 <= data['port'] <= 65535:
            raise RuntimeError('Use graphics gl/software and an unprivileged SSH port.')
        path.write_text(json.dumps(data, indent=2)+'\n')
    CONTAINER, PORT, IMAGE = data['container'], data['port'], data['tools_image']
    return data


def hardware(config):
    return {k:v for k,v in config.items() if k not in {'baseline', 'golden', 'golden_dir', 'slot', 'ephemeral'}}


def container_state():
    result = subprocess.run(['docker','inspect',CONTAINER], capture_output=True, timeout=15)
    if result.returncode:
        # Distinguish a stopped lab from a broken/unreachable Docker daemon.
        run(['docker','info','--format','{{.ServerVersion}}'], capture_output=True, timeout=15)
        return None
    data = json.loads(result.stdout)[0]
    labels = data['Config'].get('Labels') or {}
    mounts = [m for m in data.get('Mounts',[]) if m.get('Destination') == '/lab']
    if labels.get('io.dotfiles.lab-dir') != str(LAB) or len(mounts) != 1 or Path(mounts[0]['Source']).resolve() != LAB:
        raise RuntimeError('Refusing to control a container that is not owned by this lab.')
    return data['State']


@contextmanager
def lease(operation, observer=False):
    """Serialize one operation inside a persistent, checkout-owned session."""
    global _LEASE_DEPTH
    if _LEASE_DEPTH:
        _LEASE_DEPTH += 1
        try:
            yield
        finally:
            _LEASE_DEPTH -= 1
        return
    validate_lab()
    if observer and sessions.status(LAB)['state'] in {'free', 'stale', 'legacy_busy'}:
        # Read-only diagnostics remain usable before claiming or after a crash.
        with (LAB/'agent.lock').open('a+') as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.seek(0)
                raise RuntimeError('Lab busy: ' + handle.read())
            _LEASE_DEPTH = 1
            try:
                yield
            finally:
                _LEASE_DEPTH = 0
        return
    with sessions.operation(LAB, REPO, operation, observer=observer):
        _LEASE_DEPTH = 1
        try:
            yield
        finally:
            _LEASE_DEPTH = 0


def artifacts():
    return EVIDENCE or LAB


def source_manifest(paths=()):
    return snapshot_manifest(REPO, paths)


def validate_lab(create=False):
    home = Path.home().resolve()
    if LAB == home or LAB in home.parents or LAB == REPO or LAB in REPO.parents or REPO in LAB.parents:
        raise SystemExit('Choose a dedicated VM directory outside the home root and repository.')
    marker = LAB / MARKER
    if create and not marker.exists():
        if LAB.exists() and any(LAB.iterdir()):
            raise SystemExit('Refusing to use an existing nonempty directory without a desktop-lab marker.')
        LAB.mkdir(parents=True, exist_ok=True)
        marker.write_text('dotfiles-desktop-lab-v1\n')
    if not marker.is_file() or marker.read_text() != 'dotfiles-desktop-lab-v1\n':
        raise SystemExit('Run prepare in a dedicated lab directory first.')


PROGRESS_STREAM = None


def run(args, **kwargs):
    if PROGRESS_STREAM is not None and not kwargs.get('capture_output'):
        kwargs.setdefault('stdout', PROGRESS_STREAM)
    return subprocess.run([str(a) for a in args], check=True, **kwargs)


def _golden_mount(golden_dir=None, writable=False):
    target = Path(golden_dir).resolve() if golden_dir is not None else GOLDEN_DIR
    if target is None:
        return []
    mode = 'rw' if writable else 'ro'
    return ['-v', f'{target}:/golden:{mode}']


def tools(*args, golden_dir=None, golden_rw=False, **kwargs):
    return run(['docker', 'run', '--rm', '--network=none', '--user', f'{os.getuid()}:{os.getgid()}',
                '-v', f'{LAB}:/lab', *_golden_mount(golden_dir, writable=golden_rw), IMAGE, *args], **kwargs)


def sync(paths=(), snapshot=None, transfer=None):
    """Snapshot exact non-ignored source bytes, including uncommitted changes."""
    from desktop_branch import is_runtime_generated
    for attempt in range(3):
        manifest = snapshot if snapshot is not None else source_manifest(paths)
        if transfer is not None:
            manifest = {**manifest, 'transfer': list(transfer)}
        try:
            write_archive(REPO, LAB/'dotfiles.tar.gz', manifest, transfer)
            break
        except ValueError as error:
            msg = str(error)
            if snapshot is None and attempt < 2 and ': ' in msg and is_runtime_generated(msg.rsplit(': ', 1)[-1].strip()):
                time.sleep(0.25)
                continue
            raise
    (LAB/'source-manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
    print('Exported source '+manifest['sha256'][:12], flush=True)
    return manifest


def deploy(paths=(), snapshot=None, transfer=None, allow_switch=False):
    from deployment import before_deploy, begin_deploy, record_deploy
    before_deploy(LAB, REPO, paths, profile().get('baseline'), allow_switch=allow_switch)
    manifest = sync(paths, snapshot, transfer)
    begin_deploy(LAB, REPO)
    # Apply in a guest-side helper; it prunes only previously exported files in
    # the selected scope, never arbitrary guest files. Tar paths/links checked.
    ssh('mkdir -p "$HOME/.cache/dotfiles-vm"')
    with (LAB/'dotfiles.tar.gz').open('rb') as archive:
        ssh('cat > "$HOME/.cache/dotfiles-vm/source.tar.gz"', stdin=archive, timeout=120)
    with (REPO/'scripts/vm/deploy_guest.py').open('rb') as helper:
        ssh('cat > "$HOME/.cache/dotfiles-vm/deploy.py"', stdin=helper)
    applied=ssh('python "$HOME/.cache/dotfiles-vm/deploy.py"', input=json.dumps(manifest).encode(), capture_output=True)
    manifest['guest_apply']=json.loads(applied.stdout)
    record_deploy(LAB, REPO, manifest)
    print(f"Deployed {len(manifest['files'])} files; pruned {len(manifest['guest_apply']['removed'])} old exported files.",flush=True)
    return manifest


def inspect_source(manifest):
    """A bounded startup comparison; no watcher or archive transfer."""
    program = (REPO/'scripts/vm/deploy_guest.py').read_text()
    result = ssh('python -c '+shlex.quote(program)+' --inspect',
                 input=json.dumps(manifest).encode(), capture_output=True, timeout=60)
    return json.loads(result.stdout)


def prepare():
    validate_lab(create=True)
    LAB.mkdir(parents=True, exist_ok=True)
    LAB.chmod(0o700)
    run(['docker', 'build', '--network=host', '-t', TOOLS_TAG, REPO / 'scripts/vm'])
    base = LAB / BASE
    if not base.exists():
        partial = base.with_suffix('.qcow2.part')
        run(['curl', '--fail', '--location', '--retry', '3', '-o', partial, BASE_URL])
        partial.rename(base)
    digest = hashlib.file_digest(base.open('rb'), 'sha256').hexdigest()
    if digest != BASE_SHA256:
        raise SystemExit('Cloud image checksum failed; refusing to boot it.')
    sig = LAB / 'base.qcow2.sig'
    if not sig.exists():
        urllib.request.urlretrieve(BASE_URL + '.sig', sig)
    keyring = LAB / 'gnupg'
    keyring.mkdir(mode=0o700, exist_ok=True)
    run(['gpg', '--batch', '--homedir', keyring, '--import', REPO / 'scripts/vm/arch-boxes.asc'])
    run(['gpg', '--batch', '--homedir', keyring, '--verify', sig, base])
    key = LAB / 'id_ed25519'
    if not key.exists():
        run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', key])
    seed = LAB / 'seed'
    seed.mkdir(exist_ok=True)
    public = key.with_suffix('.pub').read_text().strip()
    (seed / 'meta-data').write_text('instance-id: dotfiles-desktop-lab\nlocal-hostname: desktop-lab\n')
    # This password belongs only to a disposable test account inside the VM.
    (seed / 'user-data').write_text(f'''#cloud-config
users:
  - name: tester
    gecos: Desktop Tester
    groups: [wheel]
    shell: /bin/bash
    lock_passwd: false
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys:
      - {public}
chpasswd:
  expire: false
  users:
    - name: tester
      password: desktop-lab
      type: text
ssh_pwauth: false
disable_root: true
bootcmd:
  - [systemctl, enable, --now, sshd]
runcmd:
  - [systemctl, enable, --now, sshd]
''')
    tools('xorriso', '-as', 'mkisofs', '-quiet', '-V', 'cidata', '-o', '/lab/seed.iso', '/lab/seed')
    if not (LAB / 'desktop.qcow2').exists():
        tools('qemu-img', 'create', '-f', 'qcow2', '-F', 'qcow2', '-b', f'/lab/{BASE}',
              '/lab/desktop.qcow2', '24G')
    if not (LAB / 'OVMF_VARS.fd').exists():
        tools('cp', '/usr/share/edk2/x64/OVMF_VARS.4m.fd', '/lab/OVMF_VARS.fd')
    profile()
    sync()


def start():
    if not os.access('/dev/kvm', os.W_OK):
        raise SystemExit('Writable /dev/kvm is required for this desktop lab.')
    config = profile()
    if container_state() is not None:
        raise SystemExit('A lab container already exists. Stop it before starting another.')
    for name in ['qmp.sock', 'vnc.sock']:
        (LAB / name).unlink(missing_ok=True)
    graphics = config['graphics']
    if graphics not in {'gl', 'software'}:
        raise SystemExit('DOTFILES_VM_GRAPHICS must be gl or software.')
    devices = []
    display = ['-device', 'virtio-vga,xres=1600,yres=1000', '-display', 'none']
    if graphics == 'gl':
        render = Path('/dev/dri/renderD128')
        if not os.access(render, os.R_OK | os.W_OK):
            raise SystemExit('A writable render node is required. Use DOTFILES_VM_GRAPHICS=software for the fallback profile.')
        devices = ['--device='+str(render), '--group-add', str(render.stat().st_gid)]
        display = ['-device', 'virtio-vga-gl,xres=1600,yres=1000',
                   '-display', 'egl-headless,rendernode='+str(render)]
    golden_mount = _golden_mount(config.get('golden_dir'), writable=False)
    run(['docker', 'run', '-d', '--name', CONTAINER, '--label', 'io.dotfiles.desktop-lab=true', '--label', f'io.dotfiles.lab-dir={LAB}', '--network=host',
         '--user', f'{os.getuid()}:{os.getgid()}', '--group-add', str(Path('/dev/kvm').stat().st_gid),
         '-e', 'HOME=/lab',
         '--device=/dev/kvm',
         *devices,
         '-v', f'{LAB}:/lab', *golden_mount, IMAGE, 'qemu-system-x86_64',
         '-name', 'Dotfiles desktop lab', '-machine', 'q35,accel=kvm', '-cpu', 'host',
         '-smp', str(config['cpus']), '-m', str(config['memory_mb']),
         '-drive', 'if=pflash,format=raw,readonly=on,file=/usr/share/edk2/x64/OVMF_CODE.4m.fd',
         '-drive', 'if=pflash,format=raw,file=/lab/OVMF_VARS.fd',
         '-drive', 'file=/lab/desktop.qcow2,if=virtio,format=qcow2,discard=unmap',
         '-drive', 'file=/lab/seed.iso,media=cdrom,readonly=on',
         *display,
         '-vnc', 'unix:/lab/vnc.sock',
         '-device', 'qemu-xhci', '-device', 'usb-tablet',
         '-device', 'virtio-rng-pci',
         '-device', 'virtio-balloon,free-page-reporting=on',
         '-device', 'ich9-intel-hda', '-device', 'hda-duplex',
         '-netdev', f'user,id=net0,hostfwd=tcp:127.0.0.1:{PORT}-:22',
         '-device', 'virtio-net-pci,netdev=net0',
         '-serial', 'file:/lab/serial.log', '-qmp', 'unix:/lab/qmp.sock,server=on,wait=off'])
    deadline = time.monotonic()+15
    while time.monotonic() < deadline:
        if (LAB/'qmp.sock').exists() and (LAB/'vnc.sock').exists():
            return
        state = subprocess.run(['docker', 'inspect', '-f', '{{.State.Running}}', CONTAINER], capture_output=True, text=True)
        if state.returncode or state.stdout.strip() != 'true':
            raise RuntimeError('QEMU exited before its control sockets were ready. Inspect the retained container logs.')
        time.sleep(.1)
    raise RuntimeError('QEMU did not create its control sockets within 15 seconds.')


def ssh(command, **kwargs):
    kwargs.setdefault('timeout', 60)
    return run(['ssh', '-i', LAB / 'id_ed25519', '-p', PORT,
                '-o', 'StrictHostKeyChecking=accept-new', '-o', f'UserKnownHostsFile={LAB}/known_hosts',
                '-o', 'ConnectTimeout=5', '-o', 'BatchMode=yes', '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2', 'tester@127.0.0.1', command], **kwargs)


def wait_ssh(timeout=120):
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        try:
            ssh('true', capture_output=True,timeout=min(10,max(1,deadline-time.monotonic())))
            return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            time.sleep(1)
    raise RuntimeError(f'Guest SSH did not become available within {timeout} seconds.')


def stop():
    state = container_state()
    if state is None:
        return
    if state['Running']:
        qmp('system_powerdown')
        for _ in range(45):
            state = container_state()
            if not state or not state['Running']:
                break
            time.sleep(1)
        else:
            raise RuntimeError('Guest did not shut down cleanly. Use agent.py collect, then recover if needed.')
    run(['docker','rm',CONTAINER], timeout=15)


def status():
    state = container_state()
    if state is None:
        return {'status':'stopped', 'running':False}
    if not state['Running']:
        return {'status':state['Status'], 'running':False, 'exit_code':state['ExitCode']}
    if not (LAB/'qmp.sock').exists():
        return {'status':'control socket unavailable', 'running':True}
    return qmp('query-status')


def qmp(command, arguments=None):
    if not (container_state() or {}).get('Running'):
        raise RuntimeError('The owned lab container is not running.')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(20)
        sock.connect(str(LAB / 'qmp.sock'))
        stream = sock.makefile('rwb', buffering=0)
        greeting = stream.readline()
        if not greeting:
            raise EOFError('QEMU closed its control socket')
        json.loads(greeting)
        for request in [{'execute': 'qmp_capabilities'},
                        {'execute': command, 'arguments': arguments or {}}]:
            stream.write(json.dumps(request).encode() + b'\n')
            while True:
                line = stream.readline()
                if not line:
                    raise EOFError('QEMU closed its control socket')
                response = json.loads(line)
                if 'error' in response:
                    raise RuntimeError(response['error'])
                if 'return' in response:
                    break
        return response['return']


def capture(name, desktop=False):
    if not name.replace('-', '').replace('_', '').isalnum():
        raise ValueError('Use a simple screenshot name.')
    directory = artifacts()/'captures'
    directory.mkdir(parents=True, exist_ok=True)
    target = directory/(name+'.png')
    if desktop:
        target.write_bytes(desktop_command('grim -', capture_output=True, timeout=15).stdout)
        origin = 'guest-grim'
    else:
        try:
            try:
                rel = target.relative_to(LAB).as_posix()
                qmp('screendump', {'filename':'/lab/'+rel, 'format':'png'})
            except ValueError:
                staged = LAB / ('.screendump-' + uuid.uuid4().hex[:8] + '.png')
                try:
                    qmp('screendump', {'filename':'/lab/'+staged.name, 'format':'png'})
                    staged.replace(target)
                finally:
                    staged.unlink(missing_ok=True)
            origin = 'qmp'
        except RuntimeError as error:
            if 'no surface' not in str(error):
                raise
            capture_vnc(target)
            origin = 'vnc'
    target.with_suffix('.json').write_text(json.dumps({'source':origin, 'time':time.time(),
        'note':'QMP/VNC may retain a stale console surface; use guest-grim for desktop rendering.' if origin != 'guest-grim' else ''})+'\n')
    print(target, flush=True)
    return target


def desktop_command(command, **kwargs):
    """Use the actual guest compositor environment, never the host session."""
    deadline = kwargs.get('timeout', 60)
    if not isinstance(deadline, (int, float)) or not math.isfinite(deadline) or deadline <= 0:
        raise ValueError('Guest command timeout must be a positive finite number of seconds.')
    # Bound the guest process group before the SSH watchdog disconnects. Give
    # TERM-resistant commands five seconds to stop, then allow SSH to return
    # their partial output and status before the host-side transport deadline.
    kwargs['timeout'] = deadline + 10
    program = r'''import json,os,subprocess,sys
from pathlib import Path
raw=subprocess.check_output(['hyprctl','instances','-j']).strip()
instances=[] if raw in (b'',b']') else json.loads(raw)
if len(instances)!=1: raise SystemExit('Expected one active guest Hyprland session')
pid=instances[0]['pid']
allowed={'WAYLAND_DISPLAY','DISPLAY','HYPRLAND_INSTANCE_SIGNATURE','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS','XDG_CURRENT_DESKTOP','XDG_SESSION_TYPE'}
env=dict(os.environ)
for pair in Path(f'/proc/{pid}/environ').read_bytes().split(b'\0'):
 key,_,value=pair.partition(b'=')
 if key.decode(errors='replace') in allowed: env[key.decode()]=value.decode()
env['HYPRLAND_INSTANCE_SIGNATURE']=instances[0]['instance']
env['XDG_RUNTIME_DIR']=f'/run/user/{os.getuid()}'
env['DBUS_SESSION_BUS_ADDRESS']='unix:path='+env['XDG_RUNTIME_DIR']+'/bus'
# Hyprland's exported Wayland socket may be absent from its initial /proc env.
if instances[0].get('wl_socket'): env['WAYLAND_DISPLAY']=instances[0]['wl_socket']
if not env.get('WAYLAND_DISPLAY'):
 sockets=[p.name for p in Path(env['XDG_RUNTIME_DIR']).glob('wayland-*') if p.is_socket()]
 if len(sockets)!=1: raise SystemExit('Cannot identify the active Wayland socket')
 env['WAYLAND_DISPLAY']=sockets[0]
result=subprocess.call(['timeout','--signal=TERM','--kill-after=5s',sys.argv[2],'/bin/bash','-lc',sys.argv[1]],env=env)
raise SystemExit(result if result>=0 else 128-result)
'''
    return ssh('python -c '+shlex.quote(program)+' '+shlex.quote(command)+' '+shlex.quote(f'{deadline:g}s'), **kwargs)


def capture_vnc(target):
    from PIL import Image
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        sock.connect(str(LAB / 'vnc.sock'))
        def read(count):
            data = bytearray()
            while len(data) < count:
                part = sock.recv(count-len(data))
                if not part:
                    raise EOFError('QEMU closed its display socket')
                data.extend(part)
            return bytes(data)
        if read(12) != b'RFB 003.008\n':
            raise RuntimeError('Unexpected QEMU VNC protocol')
        sock.sendall(b'RFB 003.008\n')
        security = read(read(1)[0])
        if 1 not in security:
            raise RuntimeError('Expected the local private VNC socket')
        sock.sendall(b'\x01')
        if read(4) != b'\0\0\0\0':
            raise RuntimeError('QEMU display handshake failed')
        sock.sendall(b'\x01')
        info = read(24)
        width, height = struct.unpack('>HH', info[:4])
        if not (0 < width <= 8192 and 0 < height <= 8192):
            raise RuntimeError('Unexpected guest display dimensions')
        read(struct.unpack('>I', info[20:])[0])
        # Raw BGRX readback: no viewer application, network listener or input.
        sock.sendall(b'\0\0\0\0'+struct.pack('>BBBBHHHBBBxxx',32,24,0,1,255,255,255,16,8,0))
        sock.sendall(b'\x02\0\0\x01'+struct.pack('>i',0))
        sock.sendall(b'\x03\0'+struct.pack('>HHHH',0,0,width,height))
        header = read(4)
        if header[0] != 0:
            raise RuntimeError('Unexpected QEMU display update')
        picture = Image.new('RGB', (width,height))
        for _ in range(struct.unpack('>H', header[2:])[0]):
            x,y,w,h,encoding = struct.unpack('>HHHHi',read(12))
            if encoding != 0 or x+w > width or y+h > height:
                raise RuntimeError('Unexpected QEMU display rectangle')
            picture.paste(Image.frombytes('RGB',(w,h),read(w*h*4),'raw','BGRX'),(x,y))
        picture.save(target)


def ui(request):
    request = {**request, 'id': str(uuid.uuid4())}
    program = '''import json,sys,time
from pathlib import Path
root=Path.home()/'.local/state/dotfiles-vm-driver'
data=json.load(sys.stdin)
tmp=root/'request.tmp'
tmp.write_text(json.dumps(data))
tmp.replace(root/'request.json')
for i in range(300):
 try:
  reply=json.loads((root/'response.json').read_text())
  if reply.get('id')==data['id']:
   print(json.dumps(reply));break
 except (FileNotFoundError,ValueError): pass
 time.sleep(.1)
else: raise SystemExit('The Settings UI driver did not respond.')
'''
    result = ssh('python -c '+shlex.quote(program), input=json.dumps(request).encode(), capture_output=True)
    response = json.loads(result.stdout)
    if not response['ok']:
        raise RuntimeError(response.get('error'))
    return response['ui']


def wait_ui(state=None, timeout=45):
    """Wait for two idle observations; return notices for the caller to assess."""
    if not 0 < timeout <= 300:
        raise ValueError('UI timeout must be between 0 and 300 seconds.')
    deadline = time.monotonic()+timeout
    idle = 0
    while time.monotonic() < deadline:
        state = ui({'action':'dump'}) if state is None else state
        idle = idle+1 if not state['busy'] and not state.get('pending') else 0
        if idle >= 2:
            return state
        time.sleep(.2)
        state = None
    raise RuntimeError(f'Settings did not settle within {timeout:g} seconds.')


def key(*keys):
    qmp('send-key', {'keys': [{'type': 'qcode', 'data': key} for key in keys], 'hold-time': 40})


def click(x, y, width, height):
    if width < 2 or height < 2 or not (0 <= x < width and 0 <= y < height):
        raise ValueError('Click coordinates must lie within the captured guest display.')
    events = [{'type':'abs','data':{'axis':'x','value':round(x*32767/(width-1))}},
              {'type':'abs','data':{'axis':'y','value':round(y*32767/(height-1))}}]
    qmp('input-send-event',{'events':events})
    for down in (True,False):
        qmp('input-send-event',{'events':[{'type':'btn','data':{'button':'left','down':down}}]})


def login():
    if ssh('cat /etc/hostname', capture_output=True).stdout.strip() != b'desktop-lab':
        raise RuntimeError('Unexpected guest')
    def instances():
        data = ssh('hyprctl instances -j', capture_output=True).stdout.strip()
        # Hyprctl 0.56 emits a lone closing bracket with zero instances.
        return [] if data in {b'', b']'} else json.loads(data)
    if instances():
        return
    type_password()
    for _ in range(30):
        time.sleep(.5)
        if instances():
            return
    raise RuntimeError('Login did not start Hyprland. Inspect the retained guest display and greetd journal.')


def type_password():
    key('ctrl','a')
    key('backspace')
    for char in 'desktop-lab':
        key('minus' if char == '-' else char)
        time.sleep(.18)
    key('ret')


def unlock():
    if not ssh('pgrep -x hyprlock || true',capture_output=True).stdout.strip():
        return
    native_lua = lua_config_active()
    key = 'input.kb_layout' if native_lua else 'input:kb_layout'
    original = json.loads(ssh('hyprctl --instance 0 -j getoption '+key,capture_output=True).stdout)['str']
    try:
        if native_lua:
            desktop_command('hyprctl dispatch \'hl.dsp.dpms({ action = "enable" })\'; hyprctl eval '+shlex.quote(config_call({'input:kb_layout':'us'})),capture_output=True)
        else:
            desktop_command('hyprctl dispatch dpms on; hyprctl keyword input:kb_layout us',capture_output=True)
        type_password()
        for _ in range(30):
            if not ssh('pgrep -x hyprlock || true',capture_output=True).stdout.strip():
                return
            time.sleep(.5)
        raise RuntimeError('Guest lock screen did not accept the test account password.')
    finally:
        command = 'hyprctl eval '+shlex.quote(config_call({'input:kb_layout':original})) if native_lua else 'hyprctl keyword input:kb_layout '+shlex.quote(original)
        desktop_command(command,capture_output=True)


def lua_config_active():
    result = ssh("hyprctl --instance 0 eval 'return true'", capture_output=True)
    return result.stdout.strip() == b'ok'


def checkpoint(name, restore=False):
    if not name or not name.replace('-', '').replace('_', '').isalnum():
        raise SystemExit('Use a simple checkpoint name.')
    active = container_state()
    if active and active['Running']:
        raise SystemExit('Stop the VM cleanly before using disk checkpoints.')
    variables = LAB / ('checkpoint-'+name+'.fd')
    if restore:
        if not variables.is_file():
            raise SystemExit('Checkpoint not found.')
        meta = LAB/('checkpoint-'+name+'.json')
        if meta.exists() and hardware(json.loads(meta.read_text())['profile']) != hardware(profile()):
            raise RuntimeError('Checkpoint virtual hardware/tools profile differs from this lab.')
        tools('qemu-img', 'snapshot', '-a', name, '/lab/desktop.qcow2')
        (LAB / 'OVMF_VARS.fd').write_bytes(variables.read_bytes())
        from deployment import record_reset
        record_reset(LAB, name)
    else:
        if variables.exists():
            raise SystemExit('Checkpoint already exists.')
        tools('qemu-img', 'snapshot', '-c', name, '/lab/desktop.qcow2')
        variables.write_bytes((LAB / 'OVMF_VARS.fd').read_bytes())
        (LAB/('checkpoint-'+name+'.json')).write_text(json.dumps({'schema':1,'profile':profile(), 'host_source_sha256':source_manifest()['sha256'], 'time':time.time()},indent=2)+'\n')


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'start', 'stop', 'sync', 'deploy', 'ssh', 'wait', 'login', 'capture', 'status', 'ui', 'key', 'checkpoint', 'restore'])
    parser.add_argument('argument', nargs='?')
    parser.add_argument('--timeout',type=int,default=60,help='SSH command deadline in seconds')
    args = parser.parse_args()
    if args.action != 'prepare':
        validate_lab()
        profile()
    if args.action in {'prepare', 'start', 'stop', 'sync', 'deploy', 'login'}:
        globals()[args.action]()
    elif args.action == 'wait':
        wait_ssh()
    elif args.action == 'ssh':
        ssh(args.argument or 'true',timeout=args.timeout)
    elif args.action == 'capture':
        capture(args.argument or 'desktop')
    elif args.action == 'ui':
        print(json.dumps(ui(json.loads(args.argument or '{"action":"dump"}')), indent=2))
    elif args.action == 'key':
        key(*(args.argument or 'ret').split('+'))
    elif args.action in {'checkpoint', 'restore'}:
        checkpoint(args.argument, restore=args.action == 'restore')
    else:
        print(json.dumps(status(), indent=2))


def main():
    if '--help' in os.sys.argv or '-h' in os.sys.argv:
        _main()
        return
    if len(os.sys.argv) > 1 and os.sys.argv[1] == 'prepare':
        validate_lab(create=True)
    with lease('lab.py '+ ' '.join(os.sys.argv[1:2]), observer=len(os.sys.argv) > 1 and os.sys.argv[1] in {'status', 'capture'}):
        _main()


if __name__ == '__main__':
    main()
