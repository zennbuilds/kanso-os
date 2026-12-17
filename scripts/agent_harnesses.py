"""Discover local agent harnesses without installing or signing into anything."""
import os
import shutil

HARNESSES = {'codex': 'Codex', 'claude': 'Claude Code', 'opencode': 'OpenCode', 'agy': 'Antigravity CLI'}


def available():
    return [(command, name) for command, name in HARNESSES.items() if shutil.which(command)]


def launch(command):
    if command not in HARNESSES or not shutil.which(command):
        raise RuntimeError('This agent harness is not installed.')
    terminal = os.environ.get('KANSO_TERMINAL', 'kitty')
    from desktop_launch import launch as launch_app
    launch_app([terminal, '--', command], cwd=os.path.expanduser('~'))
