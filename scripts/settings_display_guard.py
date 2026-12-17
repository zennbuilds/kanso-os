#!/usr/bin/env python3
"""Revert an unconfirmed display mode even if the Settings window crashes."""
import json
import sys
import time
from pathlib import Path
from settings_backend import Backend


def guard(path: Path, delay: float = 20):
    time.sleep(delay)
    try:
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            return
        if not state.get('confirmed'):
            Backend().display_apply_many(state['original'] if isinstance(state['original'], list) else [state['original']])
    finally:
        path.unlink(missing_ok=True)


if __name__ == '__main__':
    guard(Path(sys.argv[1]))
