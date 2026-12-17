#!/usr/bin/env python3
"""One local Cua lifecycle for Settings, the CLI and standard stdio MCP."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import signal
import shlex
import socket
import stat
import struct
import subprocess
import sys
import time
import uuid

from cua_install import REPO, CuaError, install, installed_binary, manifest, private_directory, remove, write_json
import kanso_paths

UNIT = 'kanso-cua-driver.service'
SESSION_ENV = ('WAYLAND_DISPLAY', 'DISPLAY', 'HYPRLAND_INSTANCE_SIGNATURE', 'XDG_RUNTIME_DIR',
               'DBUS_SESSION_BUS_ADDRESS', 'XDG_CURRENT_DESKTOP', 'XDG_SESSION_TYPE', 'PATH')


def access_file(home=None):
    return (home or Path.home()) / '.local/state/kanso/agent-access.json'


def identity():
    return {'machine': Path('/etc/machine-id').read_text().strip(), 'uid': os.getuid()}


def grant():
    path = access_file()
    try:
        if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
            raise CuaError('Agent access state must be a private file owned by you. Disable access and enable it again.')
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise CuaError('Local agent access state could not be read. Disable access to revoke it, then enable it again.') from error
    if not isinstance(value, dict):
        raise CuaError('Local agent access state has an invalid format. Disable access and enable it again.')
    if value.get('schema') != 1 or any(value.get(key) != expected for key, expected in identity().items()):
        return None
    return value if value.get('enabled') is True and isinstance(value.get('generation'), str) else None


def command(*argv, timeout=15):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CuaError(f'{argv[0]} could not respond: {error}') from error
    if result.returncode:
        raise CuaError((result.stderr.strip() or result.stdout.strip() or 'The service could not apply this change.')[-900:])
    return result.stdout.strip()


def session_peer():
    """Attest the named Wayland and Hyprland IPC sockets belong to one user/session."""
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', ''))
    display = os.environ.get('WAYLAND_DISPLAY', '')
    signature = os.environ.get('HYPRLAND_INSTANCE_SIGNATURE', '')
    if not runtime.is_absolute() or not display or not signature or not all(c.isalnum() or c == '_' for c in signature):
        raise CuaError('Agent access needs your graphical Hyprland session. Open Settings in that session and retry.')
    if Path(display).is_absolute():
        display_path = Path(display)
    elif len(Path(display).parts) == 1:
        display_path = runtime / display
    else:
        raise CuaError('The Wayland display name is invalid.')
    paths = (display_path, runtime / 'hypr' / signature / '.socket.sock')
    peers = []
    try:
        for path in paths:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(2)
                connection.connect(str(path))
                pid, uid, _ = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if uid != os.getuid():
                    raise CuaError('The graphical session belongs to another user.')
                peers.append(pid)
    except OSError as error:
        raise CuaError('The graphical session is unavailable. Log in to Hyprland and enable access again.') from error
    if peers[0] <= 0 or peers[0] != peers[1]:
        raise CuaError('Wayland and Hyprland point to different sessions. Access was refused.')
    return peers[0]


def endpoint():
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}')
    if not runtime.is_absolute() or not runtime.is_dir() or runtime.stat().st_uid != os.getuid():
        raise CuaError('Your private user runtime directory is unavailable.')
    return runtime / 'kanso-cua-driver/driver.sock'


def driver_environment():
    # Host HTTP listeners, optional runtimes, history, policy overrides and
    # telemetry cannot be inherited from an unrelated harness environment.
    environment = {k: v for k, v in os.environ.items() if not k.startswith('CUA_')}
    environment.update(CUA_DRIVER_RS_ENABLE_WAYLAND='1', CUA_DRIVER_RS_TELEMETRY_ENABLED='false',
                       CUA_DRIVER_RS_HOME=str(Path.home() / '.local/state/kanso/cua-driver'))
    return environment


def service_properties():
    output = command('systemctl', '--user', 'show', UNIT, '--property=LoadState,ActiveState,SubState,MainPID')
    return dict(line.split('=', 1) for line in output.splitlines() if '=' in line)


def _cua_cli(home=None):
    local = (home or Path.home()) / '.local/bin/desktop-cua'
    if kanso_paths.is_checkout(REPO):
        return local
    packaged = Path('/usr/bin/kanso-cua')
    return packaged if packaged.is_file() and os.access(packaged, os.X_OK) else local


def _cua_unit(home=None):
    local = (home or Path.home()) / '.config/systemd/user' / UNIT
    if kanso_paths.is_checkout(REPO):
        return local
    packaged = Path('/usr/lib/systemd/user') / UNIT
    return packaged if packaged.is_file() else local


def setup_error():
    home = Path.home()
    cli = _cua_cli(home)
    unit = _cua_unit(home)
    if not cli.is_file() or not os.access(cli, os.X_OK) or not unit.is_file():
        return ('Desktop setup is incomplete. Reinstall the kanso-settings package '
                '(or re-stow kanso and run desktop-cua install), then reopen Settings.')
    return ''


def require_setup():
    error = setup_error()
    if error:
        raise CuaError(error)


def socket_identity(path):
    try:
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return None
        return info.st_dev, info.st_ino
    except FileNotFoundError:
        return None


def require_access():
    allowed = grant()
    if not allowed:
        raise CuaError('Agent access is off. Enable it in Settings → Agent access. A client cannot start it automatically.')
    properties = service_properties()
    path = endpoint()
    token = socket_identity(path)
    if properties.get('ActiveState') != 'active' or not token:
        raise CuaError('Agent access is enabled but the session service is unavailable. Open Settings → Agent access and restart access; inspect Troubleshooting if it fails.')
    return allowed['generation'], path, token


def call(tool, arguments=None, timeout=20):
    _, path, _ = require_access()
    try:
        result = subprocess.run([str(installed_binary()), 'call', tool, json.dumps(arguments or {}), '--socket', str(path)],
                                capture_output=True, text=True, timeout=timeout, env=driver_environment())
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CuaError(f'Cua Driver did not respond. Restart access from Settings. {error}') from error
    if result.returncode:
        raise CuaError((result.stderr.strip() or result.stdout.strip())[-900:])
    try:
        return json.loads(result.stdout)
    except ValueError as error:
        raise CuaError('Cua Driver returned an unexpected response. Restart access and check its version.') from error


def status():
    info = {'version': manifest()['version'], 'installed': False, 'enabled': False, 'running': False,
            'session': False, 'atspi': False, 'native_wayland': False, 'window_count': None,
            'error': '', 'cli': str(_cua_cli()), 'setup_ready': False}
    setup = setup_error()
    info['setup_ready'] = not setup
    try:
        installed_binary()
        info['installed'] = True
    except CuaError as error:
        info['error'] = str(error)
    try:
        info['enabled'] = bool(grant())
        session_peer()
        info['session'] = True
        if info['enabled'] and info['installed'] and info['setup_ready']:
            permission = call('check_permissions')
            windows = call('list_windows')
            health = call('health_report')
            info.update(running=True, atspi=permission.get('atspi') is True,
                        native_wayland=permission.get('wayland_enabled') is True and permission.get('wayland') is True,
                        window_count=len(windows['windows']), runtime_version=health.get('driver_version'),
                        capture_protocol=any(c.get('name') == 'screen_capture_capability' and c.get('status') == 'pass' for c in health.get('checks', [])))
    except (CuaError, OSError, KeyError) as error:
        info['error'] = str(error)
    if setup:
        info['error'] = setup
    return info


def start_session():
    session_peer()
    require_setup()
    installed_binary()
    if not grant():
        return
    # Import only the actual graphical session's allowlisted environment. Clear
    # stale optional values first (DISPLAY is not always present on Wayland).
    command('systemctl', '--user', 'unset-environment', *SESSION_ENV)
    present = [key for key in SESSION_ENV if key in os.environ]
    command('systemctl', '--user', 'import-environment', *present)
    command('systemctl', '--user', 'daemon-reload')
    command('systemctl', '--user', 'restart', UNIT)


def enable():
    session_peer()
    require_setup()
    installed_binary()
    write_json(access_file(), {'schema': 1, **identity(), 'enabled': True, 'generation': uuid.uuid4().hex})
    try:
        start_session()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                call('check_permissions', timeout=3)
                return status()
            except CuaError:
                time.sleep(.2)
        raise CuaError('Cua Driver did not become ready. Open Troubleshooting for the session service log.')
    except BaseException:
        disable()
        raise


def disable():
    # Revoke first: existing configured clients and the daemon watch this file.
    # Even a failed systemctl stop leaves their local grant invalidated.
    try:
        write_json(access_file(), {'schema': 1, **identity(), 'enabled': False})
    finally:
        # A damaged private directory must not prevent the emergency service stop.
        try:
            command('systemctl', '--user', 'stop', UNIT, timeout=20)
        except CuaError:
            # A fresh or partially upgraded desktop has nothing to stop. Check
            # machine-readable state; bus/permission/loaded-service errors still
            # fail, and an unloaded but running service must still be stopped.
            properties = service_properties()
            if not (properties.get('LoadState') == 'not-found' and
                    properties.get('ActiveState') == 'inactive' and properties.get('MainPID') == '0'):
                raise


@contextmanager
def lifecycle_lock():
    path = access_file().parent / 'agent-access.lock'
    private_directory(path.parent)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as lock:
        if os.fstat(lock.fileno()).st_uid != os.getuid():
            raise CuaError('The local agent access lock belongs to another user.')
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def stop_child(process):
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=4)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=4)
    except ProcessLookupError:
        pass


def supervise(argv, alive, environment):
    """Keep stdio untouched for upstream MCP and terminate its child on revoke."""
    process = subprocess.Popen(argv, env=environment, start_new_session=True)
    def interrupted(_signal, _frame):
        raise KeyboardInterrupt()
    previous = {s: signal.signal(s, interrupted) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        while process.poll() is None:
            if not alive():
                print('Desktop agent access was stopped or its session changed. Reconnect after enabling access.', file=sys.stderr)
                return 1
            time.sleep(.15)
        return process.returncode
    except KeyboardInterrupt:
        return 1
    finally:
        stop_child(process)
        for s, handler in previous.items():
            signal.signal(s, handler)


def serve():
    allowed = grant()
    if not allowed:
        raise CuaError('Agent access is off; the service cannot start without local enablement.')
    peer = session_peer()
    path = endpoint()
    private_directory(path.parent)
    private_directory(Path(driver_environment()['CUA_DRIVER_RS_HOME']))
    def alive():
        current = grant()
        return bool(current and current['generation'] == allowed['generation'] and session_peer() == peer)
    return supervise([str(installed_binary()), 'serve', '--socket', str(path), '--permission-mode', 'standard'], alive, driver_environment())


def client(arguments):
    if not arguments:
        print('Usage: desktop-cua status|enable|disable|install|remove|mcp|call TOOL JSON|describe TOOL|list-tools|doctor')
        return 0
    name = arguments[0]
    if name not in {'mcp', 'call', 'describe', 'list-tools', 'doctor', 'manifest', '--version', '--help'}:
        raise CuaError('Use the upstream call, describe, list-tools or mcp interface. Manage access in Settings; standalone runtime/update commands are outside this managed entry point.')
    if name == 'mcp' and len(arguments) != 1:
        raise CuaError('Managed MCP takes no runtime options. Its service and socket are selected by Settings.')
    if any(value.split('=')[0] in {'--socket', '--direct', '--embedded', '--permission-mode', '--grant', '--capability-manifest', '--dangerously-bypass-approvals', '--experimental-history'} for value in arguments[1:]):
        raise CuaError('Runtime overrides are unavailable through managed access. Use the socket and permissions selected by Settings.')
    binary = installed_binary()
    if name in {'mcp', 'call'}:
        generation, path, token = require_access()
        def alive():
            current = grant()
            return bool(current and current['generation'] == generation and socket_identity(path) == token)
        return supervise([str(binary), *arguments, '--socket', str(path)], alive, driver_environment())
    return subprocess.call([str(binary), *arguments], env=driver_environment())


def main(arguments=None):
    arguments = sys.argv[1:] if arguments is None else arguments
    try:
        if arguments in (['enable'], ['disable'], ['install'], ['remove'], ['_session']):
            with ExitStack() as stack:
                try:
                    stack.enter_context(lifecycle_lock())
                except (CuaError, OSError):
                    if arguments == ['disable']:
                        # Lock corruption cannot prevent an emergency stop.
                        # Report the damaged state even if this stop succeeds.
                        disable()
                    raise
                return manage(arguments[0])
        if arguments == ['status']:
            print(json.dumps(status(), indent=2))
        elif arguments == ['_serve']:
            return serve()
        else:
            return client(arguments)
        return 0
    except (CuaError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f'desktop-cua: {error}', file=sys.stderr)
        return 1


def manage(action):
    if action == 'enable':
        print(json.dumps(enable(), indent=2))
    elif action == 'disable':
        disable()
        print('Agent access is off. Connected managed clients were revoked.')
    elif action == 'install':
        # Repeat-install of the same verified component does not change the
        # local grant. An update must revoke the old generation first.
        try:
            installed_binary()
        except CuaError:
            disable()
        require_setup()
        print(json.dumps(install(), indent=2))
    elif action == 'remove':
        disable()
        print(json.dumps(remove(), indent=2))
    elif action == '_session':
        if grant():
            start_session()
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
