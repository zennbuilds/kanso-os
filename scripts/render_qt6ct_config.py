#!/usr/bin/env python3
"""Render a portable qt6ct config with an absolute runtime palette path."""

from __future__ import annotations

import re
import sys
from pathlib import Path

args = list(sys.argv[1:])
icon_theme = "WhiteSur"
if "--icon-theme" in args:
    idx = args.index("--icon-theme")
    if idx + 1 >= len(args):
        raise SystemExit("usage: render_qt6ct_config.py STATE_DIR [dark|light] [--icon-theme NAME]")
    icon_theme = args[idx + 1]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", icon_theme):
        raise SystemExit(f"render_qt6ct_config.py: invalid icon theme: {icon_theme!r}")
    del args[idx : idx + 2]

if len(args) not in {1, 2} or (len(args) == 2 and args[1] not in {"dark", "light"}):
    raise SystemExit("usage: render_qt6ct_config.py STATE_DIR [dark|light] [--icon-theme NAME]")

state_dir = Path(args[0]).expanduser()
if not state_dir.is_absolute():
    raise SystemExit("render_qt6ct_config.py: STATE_DIR must be absolute")

palette = state_dir / "qt6ct-colors.conf"
stylesheet = state_dir / "qt6ct.css"
stylesheet_setting = str(stylesheet) if len(args) == 2 and args[1] == "dark" else "@Invalid()"

print(
    f"""[Appearance]
color_scheme_path={palette}
custom_palette=true
icon_theme={icon_theme}
standard_dialogs=default
style=Fusion

[Fonts]
fixed=\"Noto Sans,12,-1,5,400,0,0,0,0,0,0,0,0,0,0,1\"
general=\"Noto Sans,12,-1,5,400,0,0,0,0,0,0,0,0,0,0,1\"

[Interface]
activate_item_on_single_click=1
buttonbox_layout=0
cursor_flash_time=1000
dialog_buttons_have_icons=1
double_click_interval=400
keyboard_scheme=2
menus_have_icons=true
show_shortcuts_in_context_menus=true
stylesheets={stylesheet_setting}
toolbutton_style=4
underline_shortcut=1
wheel_scroll_lines=3

[Troubleshooting]
force_raster_widgets=1
ignored_applications=@Invalid()
""",
    end="",
)
