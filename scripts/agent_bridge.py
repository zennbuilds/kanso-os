"""Small, versioned JSON command boundary shared by optional agent integrations."""
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import tempfile
import time

PROTOCOL = 1
LIMIT = 128 * 1024


def invoke(argv, request, timeout=45, cancel_event=None):
    if not isinstance(argv, list) or not 1 <= len(argv) <= 32 or any(not isinstance(v, str) or not v or '\0' in v or len(v) > 4096 for v in argv):
        raise ValueError('Use a JSON array of command arguments.')
    payload = json.dumps({'protocol': PROTOCOL, **request}, ensure_ascii=False).encode()
    if len(payload) > LIMIT:
        raise ValueError('The bridge request is too large.')
    # A file for stdin avoids a pipe deadlock; streamed output is bounded before
    # allocation. Providers must not daemonize beyond this request's group.
    with tempfile.TemporaryFile() as source:
        source.write(payload); source.seek(0)
        with subprocess.Popen(argv, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              start_new_session=True, cwd=Path.home()) as process:
            data = bytearray(); received = 0
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    selector.register(process.stderr, selectors.EVENT_READ)
                    deadline = time.monotonic() + timeout
                    while selector.get_map():
                        if cancel_event and cancel_event.is_set():
                            raise ValueError('The bridge request was cancelled.')
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(argv, timeout)
                        for key, _ in selector.select(min(remaining, .2)):
                            chunk = os.read(key.fileobj.fileno(), 16384)
                            if not chunk:
                                selector.unregister(key.fileobj); continue
                            received += len(chunk)
                            if received > LIMIT:
                                raise ValueError('The bridge response is too large.')
                            if key.fileobj is process.stdout:
                                data.extend(chunk)
                    process.wait(timeout=max(.1, deadline-time.monotonic()))
                if process.returncode:
                    raise RuntimeError('The configured bridge failed. Check it from a terminal; provider output is not logged here.')
            finally:
                # Also retire an orphaned child holding a pipe after the parent
                # exited, on timeout or output rejection.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
    value = json.loads(data)
    if not isinstance(value, dict) or type(value.get('protocol')) is not int or value.get('protocol') != PROTOCOL:
        raise ValueError('The bridge must return a protocol 1 JSON object.')
    return value
