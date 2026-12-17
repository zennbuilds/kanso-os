"""One persistent VM owner, with short serialized operations inside its session.

The guardian holds the historical agent.lock continuously, including between
commands. Older clients therefore cannot enter while a new session owns the VM.
It accepts only local ownership/status requests; it never executes commands.
"""
from contextlib import contextmanager
import array
import fcntl
import hashlib
import json
import os
from pathlib import Path
import selectors
import socket
import struct
import subprocess
import sys
import time
import uuid

PROTOCOL = 1


class GuardianDisconnected(RuntimeError):
    pass


def address(lab):
    key = hashlib.sha256(str(Path(lab).resolve()).encode()).hexdigest()[:32]
    return '\0desktop-lab-' + str(os.getuid()) + '-' + key


def read_state(lab):
    path = Path(lab) / 'session.json'
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    if data.get('protocol') != PROTOCOL:
        raise RuntimeError('Unsupported VM session state; use its matching controller.')
    return data


def write_state(lab, data):
    path = Path(lab) / 'session.json'
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    temporary.chmod(0o600)
    temporary.replace(path)


def receive(connection, with_lock=False):
    raw = bytearray()
    descriptor = None
    try:
        while b'\n' not in raw:
            if with_lock and not raw:
                part, ancillary, _, _ = connection.recvmsg(4096, socket.CMSG_SPACE(4), socket.MSG_CMSG_CLOEXEC)
                for level, kind, data in ancillary:
                    if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                        descriptors = array.array('i'); descriptors.frombytes(data)
                        if len(descriptors) != 1:
                            for fd in descriptors: os.close(fd)
                            raise RuntimeError('Invalid VM operation lock receipt.')
                        descriptor = descriptors[0]
            else:
                part = connection.recv(4096)
            if not part:
                raise GuardianDisconnected('VM session guardian disconnected.')
            raw.extend(part)
            if len(raw) > 65536:
                raise RuntimeError('VM session response is too large.')
        response = json.loads(raw.split(b'\n', 1)[0])
        if 'error' in response:
            raise RuntimeError(response['error'])
        if with_lock:
            if descriptor is None:
                raise RuntimeError('VM operation did not receive its OS lock.')
            return response, descriptor
        return response
    except BaseException:
        if descriptor is not None: os.close(descriptor)
        raise


def connect(lab):
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(3)
    try:
        connection.connect(address(lab))
        _, uid, _ = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid():
            raise RuntimeError('VM session guardian belongs to another user.')
        return connection
    except BaseException:
        connection.close()
        raise


def request(lab, **message):
    with connect(lab) as connection:
        connection.sendall((json.dumps(message) + '\n').encode())
        return receive(connection)


def status(lab):
    try:
        return request(lab, action='status')
    except (ConnectionRefusedError, ConnectionResetError, BrokenPipeError, FileNotFoundError, TimeoutError, GuardianDisconnected):
        state = read_state(lab)
        # Only a successfully acquired OS lock proves a guardian/operation ended.
        with (Path(lab) / 'agent.lock').open('a+') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                lock.seek(0)
                if state and state['state'] == 'owned':
                    return {**state, 'state': 'unresponsive'}
                return {'protocol': PROTOCOL, 'state': 'legacy_busy', 'operation': lock.read()}
        if state and state['state'] == 'owned':
            return {**state, 'state': 'stale', 'active': None}
        return {'protocol': PROTOCOL, 'state': 'free', 'previous': state}


def claim(lab, checkout, name, recover=None, reason=None, yieldable=True):
    lab, checkout = Path(lab), str(Path(checkout).resolve())
    if not name.strip() or len(name) > 160 or any(ord(c) < 32 for c in name):
        raise RuntimeError('Use a short, single-line VM session name.')
    current = status(lab)
    if current['state'] == 'owned':
        if current['checkout'] == checkout and not recover:
            return current
        raise RuntimeError(f"VM session {current['id']} belongs to {current['name']} ({current['checkout']}). Wait for release; inspect session status.")
    lock = (lab / 'agent.lock').open('a+')
    process = None
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.seek(0)
            raise RuntimeError('Lab busy: ' + lock.read() + '. Wait for its operation/session; do not remove the lock.')
        # Re-read under the same lock older clients use: stale recovery is CAS.
        previous = read_state(lab)
        lock.seek(0)
        last_lock = lock.read()
        if previous and previous['state'] in {'released', 'yielded'}:
            try:
                unchanged_owner = json.loads(last_lock).get('id') == previous['id']
            except ValueError:
                unchanged_owner = False
            if not unchanged_owner:
                from deployment import mark_unknown
                mark_unknown(lab, 'A legacy controller used the VM after session release.')
        if previous and previous['state'] == 'owned':
            if recover != previous['id'] or not reason or not reason.strip():
                raise RuntimeError(f"Session {previous['id']} lost its guardian. Preserve its evidence, then claim --recover {previous['id']} --reason 'explanation'. No automatic takeover.")
            previous.update(state='abandoned', finished=time.time(), reason=reason)
            archive(lab, previous)
            if previous.get('active') is not None:
                from deployment import mark_unknown
                mark_unknown(lab, 'Guardian was lost during an active operation.')
        elif recover:
            raise RuntimeError('The requested stale session no longer matches; inspect session status.')
        identity = uuid.uuid4().hex
        log = (lab / 'session-guardian.log').open('ab')
        try:
            process = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), str(lab), checkout, name, identity, str(lock.fileno()), '1' if yieldable else '0'],
                pass_fds=(lock.fileno(),), stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        finally:
            log.close()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError('VM session guardian failed to start; see session-guardian.log.')
            try:
                result = request(lab, action='status')
                if result['id'] == identity:
                    return result
            except (ConnectionRefusedError, FileNotFoundError):
                pass
            time.sleep(.02)
        raise RuntimeError('VM session guardian did not become ready.')
    except BaseException:
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        raise
    finally:
        # Do not LOCK_UN: the guardian inherited this same flock description.
        lock.close()


def archive(lab, state):
    folder = Path(lab) / 'sessions'
    folder.mkdir(exist_ok=True, mode=0o700)
    path = folder / (state['id'] + '.json')
    path.write_text(json.dumps(state, indent=2) + '\n')
    path.chmod(0o600)


def _wait_guardian_exit(lab, previous_id):
    deadline = time.monotonic() + 3
    with (Path(lab) / 'agent.lock').open('a+') as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                latest = read_state(lab)
                if latest and latest['id'] != previous_id:
                    break  # Already handed off to a newer session.
                if time.monotonic() >= deadline:
                    raise RuntimeError('Session released but guardian still owns the lock; inspect session status.')
                time.sleep(.01)


def release(lab, checkout, identity=None, reason=None):
    current = status(lab)
    if current['state'] != 'owned':
        raise RuntimeError('No live VM session to release; inspect session status.')
    checkout = str(Path(checkout).resolve())
    if identity is not None and identity != current['id']:
        raise RuntimeError('Session identity changed; refusing stale release.')
    if checkout != current['checkout'] and (identity != current['id'] or not reason or not reason.strip()):
        raise RuntimeError('Another checkout owns this session. An explicit --id and --reason are required for an idle handoff.')
    result = request(lab, action='release', checkout=checkout, id=identity or current['id'], reason=reason)
    _wait_guardian_exit(lab, current['id'])
    return result


def yield_idle(lab, requester_checkout, requester_name, min_idle_seconds):
    """Politely yield a live idle, unpinned session once its idle TTL has elapsed."""
    current = status(lab)
    if current['state'] != 'owned':
        raise RuntimeError('No live VM session to yield.')
    result = request(
        lab,
        action='yield_idle',
        id=current['id'],
        checkout=str(Path(requester_checkout).resolve()),
        name=requester_name,
        min_idle_seconds=float(min_idle_seconds),
    )
    _wait_guardian_exit(lab, current['id'])
    return result


@contextmanager
def operation(lab, checkout, name, observer=False):
    try:
        connection = connect(lab)
    except (ConnectionRefusedError, FileNotFoundError):
        raise RuntimeError('No live VM session. Run agent.py session claim --name FEATURE; stale sessions require explicit recovery.')
    with connection:
        connection.sendall((json.dumps({'action': 'enter', 'checkout': str(Path(checkout).resolve()), 'operation': name, 'observer': observer}) + '\n').encode())
        state, descriptor = receive(connection, with_lock=True)
        failed = False
        try:
            yield state
        except BaseException:
            failed = True
            raise
        finally:
            try:
                connection.sendall(b'{"action":"leave"}\n')
                receive(connection)
            except (OSError, RuntimeError) as error:
                if not failed:
                    raise RuntimeError('VM session guardian was lost during this operation; preserve evidence and inspect session status.') from error
            finally:
                os.close(descriptor)


def serve(lab, checkout, name, identity, descriptor, yieldable=True):
    lab = Path(lab)
    now = time.time()
    state = {'protocol': PROTOCOL, 'state': 'owned', 'id': identity, 'checkout': checkout,
             'name': name, 'pid': os.getpid(), 'created': now, 'last_activity': now,
             'yieldable': bool(yieldable), 'active': None}
    lock = os.fdopen(descriptor, 'r+')
    def publish():
        write_state(lab, state)
        lock.seek(0); lock.truncate()
        json.dump({'pid': os.getpid(), 'operation': 'VM session: ' + name, 'checkout': checkout, 'id': identity, 'active': state['active']}, lock)
        lock.flush()
    selector = selectors.DefaultSelector()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    clients = {}
    active = None
    released = False
    def close(connection):
        nonlocal active
        if connection is active:
            active = None; state['active'] = None; state['last_activity'] = time.time(); publish()
        selector.unregister(connection)
        clients.pop(connection, None)
        connection.close()
    def reply(connection, data, keep=False):
        payload = (json.dumps(data) + '\n').encode()
        if keep:
            # Share the same flock description. A live operation remains protected
            # if its guardian dies; exec children do not inherit the client FD.
            connection.sendmsg([payload], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', [lock.fileno()]))])
        else:
            connection.sendall(payload)
        if not keep:
            close(connection)
    try:
        listener.bind(address(lab)); listener.listen(16); listener.setblocking(False)
        selector.register(listener, selectors.EVENT_READ)
        publish()
        while not released:
            # No periodic wakeups while idle or while an operation is running.
            pending = [c for c in clients if c is not active]
            for key, _ in selector.select(timeout=5 if pending else None):
                connection = key.fileobj
                if connection is listener:
                    connection, _ = listener.accept()
                    pid, uid, _ = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid != os.getuid() or len(clients) >= 64:
                        connection.close(); continue
                    connection.setblocking(False)
                    clients[connection] = {'buffer': b'', 'pid': pid, 'since': time.monotonic()}
                    selector.register(connection, selectors.EVENT_READ)
                    continue
                try:
                    part = connection.recv(4096)
                    if not part:
                        close(connection); continue
                    client = clients[connection]; client['buffer'] += part
                    if len(client['buffer']) > 65536:
                        raise ValueError('Request too large.')
                    if b'\n' not in client['buffer']:
                        continue
                    raw, client['buffer'] = client['buffer'].split(b'\n', 1)
                    message = json.loads(raw)
                    action = message['action']
                    if action == 'status':
                        reply(connection, state)
                    elif action == 'enter':
                        if active is not None:
                            raise ValueError('Lab busy: ' + json.dumps(state['active']) + '. Wait for that operation.')
                        if message['checkout'] != checkout and not message.get('observer', False):
                            raise ValueError(f"VM session {identity} belongs to {name} ({checkout}); wait for release.")
                        active = connection
                        entered = time.time()
                        state['last_activity'] = entered
                        state['active'] = {'pid': client['pid'], 'operation': message['operation'], 'checkout': message['checkout'], 'since': entered}
                        publish(); reply(connection, state, keep=True)
                    elif action == 'leave' and connection is active:
                        reply(connection, {'released_operation': True})
                    elif action == 'release':
                        if message['id'] != identity:
                            raise ValueError('Session identity changed; refusing stale release.')
                        if active is not None:
                            raise ValueError('Lab busy: cannot release during an active operation.')
                        if message['checkout'] != checkout and not (message.get('reason') or '').strip():
                            raise ValueError('An idle handoff requires a reason.')
                        state.update(state='released', finished=time.time(), reason=message.get('reason'))
                        publish(); archive(lab, state)
                        reply(connection, state); released = True
                    elif action == 'yield_idle':
                        if message['id'] != identity:
                            raise ValueError('Session identity changed; refusing stale yield.')
                        if active is not None:
                            raise ValueError('Lab busy: cannot yield during an active operation.')
                        if not state.get('yieldable', True):
                            raise ValueError('Session is pinned (--pin) and cannot be auto-yielded.')
                        min_idle = float(message.get('min_idle_seconds', 0))
                        idle = time.time() - float(state.get('last_activity', state['created']))
                        if idle < min_idle:
                            raise ValueError(f'Session has only been idle for {idle:.0f}s (minimum {min_idle:.0f}s).')
                        requester_checkout = message.get('checkout') or ''
                        requester_name = message.get('name') or 'waiting checkout'
                        state.update(
                            state='yielded',
                            finished=time.time(),
                            yielded_to={'checkout': requester_checkout, 'name': requester_name},
                            reason=f'Auto-yielded after {idle:.0f}s idle to {requester_name} ({requester_checkout})',
                        )
                        publish(); archive(lab, state)
                        reply(connection, state); released = True
                    else:
                        raise ValueError('Unsupported VM session request.')
                except (OSError, ValueError, KeyError, TypeError) as error:
                    try:
                        reply(connection, {'error': str(error)})
                    except OSError:
                        if connection in clients: close(connection)
            for connection, client in list(clients.items()):
                if connection is not active and time.monotonic() - client['since'] > 5:
                    close(connection)
    finally:
        for connection in list(clients):
            close(connection)
        selector.close(); listener.close(); lock.close()


if __name__ == '__main__':
    serve(*sys.argv[1:5], int(sys.argv[5]), yieldable=(sys.argv[6] != '0' if len(sys.argv) > 6 else True))
