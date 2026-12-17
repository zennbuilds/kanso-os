#!/usr/bin/env python3
"""Render an Oh My Posh prompt from a Kanso theme palette."""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path
from typing import NoReturn


def fail(message: str) -> "NoReturn":
    raise SystemExit(f"render_oh_my_posh.py: {message}")


if len(sys.argv) != 2:
    fail("usage: render_oh_my_posh.py PALETTE_TOML")

theme_path = Path(sys.argv[1])
with theme_path.open("rb") as handle:
    palette = tomllib.load(handle).get("styling", {}).get("palette", {})

required = ("fg", "fg-muted", "primary")
missing = [key for key in required if key not in palette]
if missing:
    fail(f"missing palette entries: {', '.join(missing)}")
for key in required:
    if not isinstance(palette[key], str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", palette[key]):
        fail(f"invalid palette color for {key}: {palette[key]!r}")

document = {
    "$schema": "https://raw.githubusercontent.com/JanDeDobbeleer/oh-my-posh/main/themes/schema.json",
    "palette": {
        "muted": palette["fg-muted"],
        "accent": palette["primary"],
        "text": palette["fg"],
    },
    "blocks": [
        {
            "alignment": "left",
            "segments": [
                {
                    "foreground": "p:muted",
                    "style": "plain",
                    "template": ">.< ",
                    "type": "os",
                },
                {
                    "foreground": "p:accent",
                    "style": "plain",
                    "template": "{{ .UserName }}@{{ .HostName }} ",
                    "type": "session",
                },
                {
                    "foreground": "p:text",
                    "properties": {"style": "full"},
                    "style": "plain",
                    "template": "{{ .Path }} ",
                    "type": "path",
                },
                {
                    "foreground": "p:accent",
                    "properties": {
                        "branch_icon": "\ue725 ",
                        "cherry_pick_icon": "\ue29b ",
                        "commit_icon": "\uf417 ",
                        "fetch_status": False,
                        "fetch_upstream_icon": False,
                        "merge_icon": "\ue727 ",
                        "no_commits_icon": "\uf0c3 ",
                        "rebase_icon": "\ue728 ",
                        "revert_icon": "\uf0e2 ",
                        "tag_icon": "\uf412 ",
                    },
                    "style": "plain",
                    "template": "{{ .HEAD }} ",
                    "type": "git",
                },
                {
                    "foreground": "p:muted",
                    "style": "plain",
                    "template": "\uf105",
                    "type": "text",
                },
            ],
            "type": "prompt",
        }
    ],
    "final_space": True,
    "version": 3,
}

json.dump(document, sys.stdout, indent=2, ensure_ascii=False)
print()
