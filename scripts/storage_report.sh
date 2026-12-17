#!/usr/bin/env bash

set -u

printf 'Storage overview\n\n'
df -hT / /home 2>/dev/null | awk 'NR == 1 || !seen[$7]++'

printf '\nLargest home directories\n'
du -x -h --max-depth=1 "$HOME" 2>/dev/null | sort -h | tail -n 12 | tac

printf '\nLargest cache directories\n'
if [[ -d "$HOME/.cache" ]]; then
    du -x -h --max-depth=1 "$HOME/.cache" 2>/dev/null | sort -h | tail -n 10 | tac
fi

printf '\nThis report is read-only. Nothing was deleted.\n'
if [[ -t 0 ]]; then
    printf 'Press Enter to close.'
    read -r _
fi
