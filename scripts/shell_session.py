#!/usr/bin/env python3
"""Launch the custom desktop shell or window switcher."""
import os
from pathlib import Path
import sys
from kanso_shell_bin import resolve_binary


def main():
    repo = Path(__file__).resolve().parents[1]
    if sys.argv[1:] == ['--switcher']:
        binary = str(resolve_binary(repo))
        os.execv(binary, [binary, '--window-switcher'])

    binary = str(resolve_binary(repo))
    os.execv(binary, [binary, '--reserve-space', '--notifications'])


if __name__ == '__main__':
    main()
