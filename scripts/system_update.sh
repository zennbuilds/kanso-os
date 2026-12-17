#!/usr/bin/env bash
# Keep review, authentication, package prompts and failure output in a terminal.
set -u
printf 'Full system update\nRepository and AUR packages are reviewed here before installation.\n\n'
if command -v yay >/dev/null 2>&1; then
    yay -Syu
    result=$?
else
    sudo pacman -Syu
    result=$?
fi
if (( result == 0 )); then
    printf '\nUpdate completed. Reopen Settings and check again to refresh the overview.\n'
else
    printf '\nUpdate failed (exit %s). The package manager output above contains the reason.\n' "$result"
fi
read -r -p 'Press Enter to close… ' _
exit "$result"
