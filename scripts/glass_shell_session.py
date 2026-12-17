#!/usr/bin/env python3
"""Run a reversible glass-shell preview session."""
import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys
from kanso_shell_bin import resolve_binary


def run(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=10,
                          env={**os.environ, 'LC_ALL': 'C'}, check=True).stdout.strip()


def session(reserve=False):
    child = None
    handlers = {}
    try:
        args = [str(resolve_binary(Path(__file__).resolve().parents[1]))]
        if reserve:
            args += ['--reserve-space', '--notifications']
        child = subprocess.Popen(args, env={**os.environ, 'KANSO_NATIVE_GLASS': '1'},
                                 start_new_session=True)
        def stop(signum, frame):
            if child.poll() is None:
                child.send_signal(signum)
        for sig in (signal.SIGINT, signal.SIGTERM):
            handlers[sig] = signal.signal(sig, stop)
        return child.wait()
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        if child and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reserve', action='store_true',
        help='Reserve bar space and own notifications for this run.')
    args = parser.parse_args()
    try:
        return session(args.reserve)
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        print('Glass shell: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
