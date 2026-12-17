from dataclasses import replace
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import tempfile

from PIL import Image, ImageChops

from desktop_wallpaper import reconcile_reference
from shortcut_wallpaper import FILENAME, apply_reference, reference_groups, reference_preview, render, safe_bounds, write_active_reference
from shortcuts import load_shortcuts

ROOT = Path(__file__).resolve().parents[1]


class ShortcutWallpaperTests(TestCase):
    def test_reference_uses_edited_bindings_instead_of_default_chords(self):
        bindings = load_shortcuts(ROOT)
        edited = [
            replace(entry, shortcut="Ctrl + Alt + P")
            if entry.name == "Command palette" else entry for entry in bindings
        ]
        self.assertIn(("Command palette", "Ctrl + Alt + P"), reference_groups(edited)[0][1])
        self.assertIsNotNone(ImageChops.difference(render(bindings, (960, 540)),
                                                   render(edited, (960, 540))).getbbox())

    def test_lua_headings_and_custom_bindings_drive_the_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            hypr = repo / "hypr/.config/hypr"
            hypr.mkdir(parents=True)
            (hypr / "hyprshell.toml").write_text('[windows.switch]\nmodifier = "alt"\n')
            (hypr / "hyprland.lua").write_text(
                'hl.bind("Super + G", hl.dsp.exec_cmd("firefox")) -- Firefox\n'
                '-- Shortcuts: Writing\n'
                'hl.bind("Super + N", hl.dsp.exec_cmd("gedit")) -- Notes\n'
                '-- Shortcuts:\n'
                'hl.bind("Super + D", hl.dsp.exec_cmd("dolphin"))\n'
                '-- hl.bind("Super + T", hl.dsp.exec_cmd("kitty"))\n'
            )
            groups = dict(reference_groups(load_shortcuts(repo, for_reference=True)))
            self.assertEqual(list(groups), ["Writing", "Windows", "Extra"])
            self.assertEqual(groups["Writing"], [("Notes", "Super + N")])
            self.assertEqual(groups["Extra"], [("Firefox", "Super + G"), ("File manager", "Super + D")])

    def test_remapped_workspace_breaks_the_condensed_default_range(self):
        entries = load_shortcuts(ROOT)
        workspaces = dict(reference_groups(entries))["Workspaces"]
        self.assertIn(("Switch workspace", "Super + 1–9, 0"), workspaces)
        edited = [replace(entry, shortcut="Ctrl + F4")
                  if entry.name == "Switch workspace" and entry.detail == "4" else entry for entry in entries]
        workspaces = dict(reference_groups(edited))["Workspaces"]
        self.assertIn(("Switch workspace 4", "Ctrl + F4"), workspaces)
        self.assertNotIn(("Switch workspace", "Super + 1–9, 0"), workspaces)

    def test_airplane_firmware_events_share_one_keycap_but_remaps_are_visible(self):
        entries = load_shortcuts(ROOT, for_reference=True)
        extra = dict(reference_groups(entries))["Extra"]
        self.assertIn(("Airplane mode", "Airplane key"), extra)
        edited = [replace(entry, shortcut="Ctrl + F8")
                  if entry.name == "Toggle airplane mode" and entry.shortcut == "RFKill" else entry
                  for entry in entries]
        extra = dict(reference_groups(edited))["Extra"]
        self.assertIn(("Airplane mode", "Ctrl + F8 / Airplane key"), extra)

    def test_preview_is_reused_and_depends_on_theme_colors(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            with patch("shortcut_wallpaper.load_shortcuts") as shortcuts:
                old = reference_preview(ROOT, state / "cache", state)
                self.assertEqual(reference_preview(ROOT, state / "cache", state), old)
                (state / "gtk-apps-theme.json").write_text(json.dumps({"bg": "#eeeeee"}))
                new = reference_preview(ROOT, state / "cache", state)
                self.assertNotEqual(new, old)
                with Image.open(new) as image:
                    self.assertEqual(image.getpixel((0, 0)), (238, 238, 238))
                shortcuts.assert_not_called()

    def test_service_refreshes_only_active_reference_and_reacts_to_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            source = state / "wallpaper-source"
            monitor = {"name": "DP-1", "width": 960, "height": 540, "reserved": [0, 0, 0, 0]}
            with patch("desktop_wallpaper.connected_monitors", return_value=[monitor]), \
                    patch("desktop_wallpaper.apply_reference") as apply:
                apply.return_value.returncode = 0
                self.assertIsNone(reconcile_reference(None, state))
                apply.assert_not_called()
                source.write_text(str(state / FILENAME))
                stamp = reconcile_reference(None, state)
                self.assertTrue(apply.call_args.kwargs["refresh"])
                self.assertEqual(reconcile_reference(stamp, state), stamp)
                apply.assert_called_once()
                monitor["reserved"] = [70, 0, 0, 0]
                self.assertNotEqual(reconcile_reference(stamp, state), stamp)
                self.assertEqual(apply.call_count, 2)

    def test_drawn_content_clears_a_side_bar_and_a_second_outputs_cover_crop(self):
        monitors = [
            {"width": 1600, "height": 1000, "scale": 1.25, "reserved": [135, 0, 0, 0]},
            {"width": 1920, "height": 1080, "scale": 1, "reserved": [0, 0, 0, 94]},
        ]
        size = (1600, 1000)
        bounds = safe_bounds(size, monitors)
        self.assertGreater(bounds[0], 135 * 1.25)
        self.assertLess(bounds[3], 950 - 94 / 1.2)
        image = render(load_shortcuts(ROOT), size, monitors)
        content = ImageChops.difference(image, Image.new("RGB", size, image.getpixel((0, 0)))).getbbox()
        self.assertIsNotNone(content)
        self.assertGreaterEqual(content[0], int(bounds[0]))
        self.assertGreaterEqual(content[1], int(bounds[1]))
        self.assertLessEqual(content[2], int(bounds[2]) + 1)
        self.assertLessEqual(content[3], int(bounds[3]) + 1)

    def test_render_uses_the_staged_palette_and_detected_monitor_size(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "gtk-apps-theme.json").write_text(json.dumps({"bg": "#abcdef"}))
            monitor = {"width": 960, "height": 540, "scale": 1, "focused": True}
            with patch("shortcut_wallpaper.connected_monitors", return_value=[monitor]):
                target = state / FILENAME
                write_active_reference(ROOT, state, target)
            with Image.open(target) as image:
                self.assertEqual(image.size, (960, 540))
                self.assertEqual(image.getpixel((0, 0)), (171, 205, 239))

    def test_selection_and_refresh_delegate_to_the_locked_setter(self):
        switcher = ROOT / "scripts/switch_wallpaper.sh"
        with patch("shortcut_wallpaper.subprocess.run") as run:
            apply_reference(switcher)
            self.assertEqual(run.call_args.args[0], [str(switcher), "--shortcut-reference"])
            apply_reference(switcher, refresh=True)
            self.assertEqual(run.call_args.args[0], [str(switcher), "--refresh-reference"])
