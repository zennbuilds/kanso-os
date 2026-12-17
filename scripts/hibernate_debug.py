#!/usr/bin/env python3
"""Capture one hibernate attempt; collect its journal by boot ID after reboot."""
import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import pwd
import selectors
import signal
import subprocess
import sys
import time
import uuid

BASE = Path(__file__).resolve().parents[1] / '.local-state' / 'hibernate-debug'
SLEEP_OVERRIDE = Path('/run/systemd/sleep.conf.d/99-kanso-hibernate-debug.conf')
SERVICE_OVERRIDE = Path('/run/systemd/system/systemd-hibernate.service.d/99-kanso-hibernate-debug.conf')
DEBUG_SETTINGS = {
    '/sys/power/pm_debug_messages': '1',
    '/sys/power/pm_print_times': '1',
    '/sys/module/printk/parameters/console_suspend': 'N',
}
LOCK_PATH = '/run/kanso-hibernate-debug.lock'
SYSRQ_PATH = Path('/proc/sys/kernel/sysrq')
SYSRQ_TRIGGER = Path('/proc/sysrq-trigger')
KMSG_PATH = '/dev/kmsg'


def owner():
    if os.geteuid() == 0 and os.environ.get('KANSO_HIBERNATE_DEBUG_OWNER'):
        entry = pwd.getpwuid(int(os.environ['KANSO_HIBERNATE_DEBUG_OWNER']))
        return entry.pw_uid, entry.pw_gid
    if os.geteuid() == 0 and os.environ.get('SUDO_USER'):
        entry = pwd.getpwnam(os.environ['SUDO_USER'])
        return entry.pw_uid, entry.pw_gid
    return os.getuid(), os.getgid()


def durable(path, data, append=False):
    if isinstance(data, str):
        data = data.encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
    flags |= os.O_APPEND if append else os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    try:
        remaining = memoryview(data)
        while remaining:
            written = os.write(fd, remaining)
            if not written:
                raise OSError('Log write made no progress')
            remaining = remaining[written:]
        os.fsync(fd)
        if os.geteuid() == 0:
            os.fchown(fd, *owner())
    finally:
        os.close(fd)


def event(directory, message):
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    durable(directory / 'events.log', f'{stamp} {message}\n', append=True)


def command(argv, timeout=15):
    try:
        result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=timeout, check=False)
        return result.stdout + f'\n[exit {result.returncode}]\n'.encode()
    except (OSError, subprocess.TimeoutExpired) as error:
        return f'[command unavailable: {error}]\n'.encode()


def capture(directory, name, argv, timeout=15):
    durable(directory / name, command(argv, timeout))


def make_run(kind):
    BASE.mkdir(parents=True, exist_ok=True, mode=0o700)
    if BASE.is_symlink():
        raise RuntimeError('Refusing a symlink as the log directory')
    if os.geteuid() == 0:
        os.chown(BASE, *owner())
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    directory = BASE / f'{stamp}-{os.getpid()}'
    directory.mkdir(mode=0o700)
    if os.geteuid() == 0:
        os.chown(directory, *owner())
    metadata = {
        'kind': kind,
        'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
        'started_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
        'kernel': os.uname().release,
    }
    durable(directory / 'metadata.json', json.dumps(metadata, indent=2) + '\n')
    # Persist the directory entries as well as the log contents.
    for path in (BASE, directory):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return directory


def power_state():
    lines = []
    for parent in (Path('/sys/power'), Path('/sys/power/suspend_stats')):
        if not parent.exists():
            continue
        for path in sorted(parent.iterdir()):
            # wakeup_count can block; diagnostic capture must not wait on it.
            if path.name == 'wakeup_count':
                continue
            if path.is_file():
                try:
                    lines.append(f'{path}: {path.read_text().strip()}')
                except OSError as error:
                    lines.append(f'{path}: {error}')
    return '\n'.join(lines) + '\n'


def snapshot(directory):
    captures = {
        'kernel.txt': ['uname', '-a'],
        'cmdline.txt': ['cat', '/proc/cmdline'],
        'memory.txt': ['free', '-h'],
        'swap.txt': ['swapon', '--show', '--bytes'],
        'swap-extents.txt': ['filefrag', '-v', '/swapfile'],
        'mounts.txt': ['findmnt'],
        'hardware.txt': ['lspci', '-nnk'],
        'modules.txt': ['lsmod'],
        'packages.txt': ['pacman', '-Q', 'linux', 'linux-lts', 'systemd', 'hyprland', 'hypridle', 'tlp', 'upower'],
        'sleep-policy.txt': ['systemd-analyze', 'cat-config', 'systemd/sleep.conf'],
        'lid-policy.txt': ['systemd-analyze', 'cat-config', 'systemd/logind.conf'],
        'inhibitors.txt': ['systemd-inhibit', '--list', '--no-pager'],
        'hibernate-unit.txt': ['systemctl', 'cat', 'systemd-hibernate.service'],
        'kernel-before.txt': ['dmesg', '--time-format', 'iso'],
        'journal-before.txt': ['journalctl', '-b', '--no-pager', '-n', '400', '-o', 'short-monotonic'],
        'initramfs-config.txt': ['cat', '/etc/mkinitcpio.conf'],
        'battery-policy.txt': ['cat', '/etc/UPower/UPower.conf'],
    }
    for name, argv in captures.items():
        capture(directory, name, argv)
    durable(directory / 'power-before.txt', power_state())
    firmware = []
    for name in ('product_name', 'product_version', 'bios_version', 'bios_date'):
        path = Path('/sys/class/dmi/id') / name
        try:
            firmware.append(f'{name}: {path.read_text().strip()}')
        except OSError:
            pass
    durable(directory / 'firmware.txt', '\n'.join(firmware) + '\n')
    event(directory, 'Baseline snapshot complete')


def task_snapshot(directory):
    output = [f'\n--- monotonic {time.monotonic():.3f} ---\n']
    for name in ('cgroup.events', 'cgroup.freeze'):
        path = Path('/sys/fs/cgroup/user.slice') / name
        try:
            output.append(f'{path}: {path.read_text()}')
        except OSError:
            pass
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            comm = (proc / 'comm').read_text().strip()
            status = (proc / 'status').read_text()
            state = next(line for line in status.splitlines() if line.startswith('State:'))
            # D-state tasks and the PM service are the useful lockup candidates.
            if comm != 'systemd-sleep' and 'D (' not in state:
                continue
            output.append(f'PID {proc.name} {comm} {state}\n')
            for item in ('wchan', 'stack'):
                try:
                    output.append(f'{item}: {(proc / item).read_text()}\n')
                except OSError as error:
                    output.append(f'{item}: {error}\n')
        except (OSError, StopIteration):
            continue
    durable(directory / 'tasks.log', ''.join(output), append=True)


def require_root():
    if os.geteuid() != 0:
        raise RuntimeError('Run this command with sudo; kernel capture and the temporary service require it.')


def worker(directory):
    require_root()
    lock = open(LOCK_PATH, 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise RuntimeError('Another hibernate diagnostic is already running')
    saved, created = {}, []
    streams = selectors.DefaultSelector()
    journal = None
    request = None
    request_handle = None
    kernel_fd = None

    def stop(signum, frame):
        raise InterruptedError(f'Received signal {signum}')

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        for path in (SLEEP_OVERRIDE, SERVICE_OVERRIDE):
            if path.exists() or path.is_symlink():
                raise RuntimeError(f'Refusing to overwrite {path}')
        if '[none]' not in Path('/sys/power/pm_test').read_text():
            raise RuntimeError('A kernel PM test mode is already enabled; restore pm_test to none before hibernating')
        snapshot(directory)
        for filename, value in DEBUG_SETTINGS.items():
            path = Path(filename)
            if path.exists():
                saved[filename] = path.read_text().strip()
                path.write_text(value + '\n')
        sysrq = SYSRQ_PATH
        saved[str(sysrq)] = sysrq.read_text().strip()
        old = int(saved[str(sysrq)])
        # Keep all-functions mode if already set; otherwise enable debug/sync.
        sysrq.write_text(str(1 if old == 1 else old | 8 | 16) + '\n')
        durable(directory / 'original-debug-settings.json', json.dumps(saved, indent=2) + '\n')
        for path, content in (
            (SLEEP_OVERRIDE, '[Sleep]\nAllowHibernation=yes\n'),
            (SERVICE_OVERRIDE, '[Service]\nEnvironment=SYSTEMD_LOG_LEVEL=debug\n'),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('x') as handle:
                created.append(path)
                handle.write(content)
            path.chmod(0o644)
        subprocess.run(['systemctl', 'daemon-reload'], check=True, timeout=15)
        subprocess.run(['systemctl', 'reload', 'systemd-logind.service'], check=True, timeout=15)
        capture(directory, 'effective-sleep-policy.txt', ['systemd-analyze', 'cat-config', 'systemd/sleep.conf'])
        # /dev/kmsg includes sequence numbers and monotonic timestamps. An
        # independent system.slice reader survives the user.slice freezer.
        kernel_fd = os.open(KMSG_PATH, os.O_RDONLY | os.O_NONBLOCK)
        os.lseek(kernel_fd, 0, os.SEEK_END)
        streams.register(kernel_fd, selectors.EVENT_READ, 'kernel-live.log')
        journal = subprocess.Popen(['journalctl', '-f', '-n', '0', '-o', 'short-monotonic', '--no-pager'],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        streams.register(journal.stdout, selectors.EVENT_READ, 'journal-live.log')
        event(directory, 'Temporary debug settings enabled; requesting hibernation with the configured mode in 5 seconds')
        time.sleep(5)
        task_snapshot(directory)
        subprocess.run(['journalctl', '--sync'], check=False, timeout=15)
        event(directory, 'Calling systemctl hibernate (normal logind path; session freezing remains enabled)')
        started = time.monotonic()
        durable(directory / 'hibernate-request.txt', '')
        request_handle = (directory / 'hibernate-request.txt').open('ab', buffering=0)
        request = subprocess.Popen(['systemctl', 'hibernate'], stdout=request_handle, stderr=subprocess.STDOUT)
        next_sample = started
        observed_active = False
        dumps = set()
        while time.monotonic() - started < 600:
            for key, _ in streams.select(timeout=1):
                try:
                    data = os.read(key.fd, 65536)
                except BlockingIOError:
                    continue
                except OSError as error:
                    # EPIPE means the kernel ring buffer overran; keep reading.
                    event(directory, f'{key.data} read error: {error}')
                    continue
                if data:
                    durable(directory / key.data, data, append=True)
                elif key.data == 'journal-live.log':
                    streams.unregister(key.fileobj)
            now = time.monotonic()
            if now < next_sample:
                continue
            task_snapshot(directory)
            os.fsync(request_handle.fileno())
            if request.poll() not in (None, 0):
                event(directory, f'Hibernate request failed with exit {request.returncode}')
                raise RuntimeError('Hibernate request failed; see hibernate-request.txt')
            state = command(['systemctl', 'show', 'systemd-hibernate.service',
                             '-p', 'ActiveState', '-p', 'SubState', '-p', 'Result'], timeout=3).decode(errors='replace')
            event(directory, state.strip())
            active = 'ActiveState=activating' in state or 'ActiveState=active\n' in state
            observed_active |= active
            if request.poll() == 0 and not active and (observed_active or now - started >= 10):
                event(directory, 'Hibernate service finished; inspect journal-after.txt for success or failure')
                break
            for threshold in (30, 90):
                if active and now - started >= threshold and threshold not in dumps:
                    # Debug output only: no forced crash, reboot, or task killing.
                    SYSRQ_TRIGGER.write_text('w\n')
                    dumps.add(threshold)
                    event(directory, f'Requested blocked-task dump after {threshold} seconds')
            next_sample = now + 3
        else:
            event(directory, 'Capture reached its 10-minute limit; hibernation may still be stuck')
    finally:
        if request is not None and request.poll() is None:
            request.terminate()
            try:
                request.wait(timeout=3)
            except subprocess.TimeoutExpired:
                request.kill()
                request.wait()
        if request_handle is not None:
            os.fsync(request_handle.fileno())
            request_handle.close()
        if journal is not None:
            journal.terminate()
            try:
                journal.wait(timeout=3)
            except subprocess.TimeoutExpired:
                journal.kill()
                journal.wait()
        streams.close()
        if kernel_fd is not None:
            os.close(kernel_fd)
        for filename, value in saved.items():
            try:
                Path(filename).write_text(value + '\n')
            except OSError as error:
                event(directory, f'Could not restore {filename}: {error}')
        for path in created:
            path.unlink(missing_ok=True)
        if created:
            command(['systemctl', 'daemon-reload'])
            command(['systemctl', 'reload', 'systemd-logind.service'])
        event(directory, 'Temporary settings removed (a reboot also clears these runtime settings)')
        report(directory)
        lock.close()


def latest():
    runs = sorted(path for path in BASE.glob('*') if (path / 'metadata.json').is_file())
    runs = [path for path in runs if json.loads((path / 'metadata.json').read_text()).get('kind') == 'hibernate']
    if not runs:
        raise RuntimeError(f'No diagnostic runs found in {BASE}')
    return runs[-1]


def report(directory):
    metadata = json.loads((directory / 'metadata.json').read_text())
    # journalctl's optional -b argument expects the compact 128-bit ID, not
    # the dashed UUID representation returned by /proc.
    boot = uuid.UUID(metadata['boot_id']).hex
    capture(directory, 'journal-after.txt', ['journalctl', '-b', boot, '--since', metadata['started_utc'],
                                           '--no-pager', '-o', 'short-monotonic'], timeout=30)
    capture(directory, 'kernel-after.txt', ['journalctl', '-b', boot, '-k', '--no-pager', '-o', 'short-monotonic'], timeout=30)
    capture(directory, 'current-boot-kernel.txt', ['journalctl', '-b', '-k', '--no-pager', '-o', 'short-monotonic'])
    durable(directory / 'power-after.txt', power_state())
    pstore = Path('/sys/fs/pstore')
    try:
        for path in pstore.iterdir():
            if path.is_file():
                durable(directory / ('pstore-' + path.name), path.read_bytes())
    except OSError as error:
        durable(directory / 'pstore-status.txt', str(error) + '\n')
    print(f'Diagnostic logs: {directory}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', nargs='?', default='hibernate', choices=['hibernate', 'snapshot', 'report', 'worker'])
    parser.add_argument('--run-dir', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.action == 'worker':
        if args.run_dir is None or args.run_dir.resolve().parent != BASE.resolve():
            parser.error('Worker requires a run directory inside the diagnostic log directory')
        worker(args.run_dir)
    elif args.action == 'report':
        report(latest())
    elif args.action == 'snapshot':
        directory = make_run('snapshot')
        snapshot(directory)
        print(f'Snapshot only; no hibernation requested. Logs: {directory}')
    else:
        require_root()
        directory = make_run('hibernate')
        unit = 'kanso-hibernate-debug-' + directory.name.lower()
        durable(directory / 'collector-unit.txt', unit + '\n')
        print(f'Logs: {directory}\nHibernation will start after the baseline is captured. Save work before running this command.', flush=True)
        subprocess.run(['systemd-run', '--unit=' + unit, '--collect', '--property=Slice=system.slice',
                        '--property=Type=exec', '--property=TimeoutStopSec=15s',
                        '--setenv=KANSO_HIBERNATE_DEBUG_OWNER=' + str(owner()[0]),
                        sys.executable, str(Path(__file__).resolve()), 'worker', '--run-dir', str(directory)], check=True)
        print('Collector started outside your desktop session. If it freezes, reboot and run this script with report.', flush=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, InterruptedError) as error:
        print(f'Hibernate diagnostic: {error}', file=sys.stderr)
        sys.exit(1)
