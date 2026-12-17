"""Shortcut discovery without starting a desktop session."""
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from shortcuts import (
    DesktopEntry,
    command_matches,
    command_unavailable_message,
    keycap_parts,
    load_shortcuts,
    palette_hint,
    palette_label,
    pretty_keys,
    rank_commands,
)
from settings_shortcuts import validate_chord


class DesktopEntriesTests(unittest.TestCase):
    def test_recorded_key_names_use_the_same_labels_as_configured_shortcuts(self):
        self.assertEqual('Super + Enter', pretty_keys('SUPER', 'Return'))
        self.assertEqual('Ctrl + Alt + T', pretty_keys('CTRL ALT', 't'))
        self.assertEqual('Super (tap)', pretty_keys('', 'Super_L'))

    def test_help_excludes_disabled_binds_and_combines_scratchpad(self):
        entries = load_shortcuts(REPO)
        shortcuts = [entry.shortcut for entry in entries]
        self.assertNotIn("Super + K", shortcuts)
        self.assertIn("Super + J", shortcuts)
        self.assertIn("Super + Shift + J", shortcuts)
        self.assertEqual(shortcuts.count("Super + Shift + Enter"), 1)
        self.assertIn("Super + ,", shortcuts)
        self.assertIn("Super + P", shortcuts)
        self.assertNotIn("Super + F1", shortcuts)
        self.assertIn("Alt + Tab", shortcuts)
        by_name = {entry.name: entry for entry in entries}
        self.assertEqual(by_name["Terminal"].command[:2], ("hyprctl", "eval"))
        self.assertIn('hl.dsp.exec_cmd("kitty', by_name["Terminal"].command[-1])
        self.assertEqual(by_name["Toggle scratchpad terminal"].command[-1].count("hl.dispatch"), 2)
        self.assertFalse(by_name["Dictate (hold)"].command)
        self.assertTrue(command_matches(by_name["Terminal"], "termnal super"))
        self.assertFalse(command_matches(by_name["Terminal"], "wallpaper"))

    def test_opening_view_lists_every_command_without_a_toggle(self):
        from unittest.mock import Mock
        from gtk_menu import KansoMenu

        entries = load_shortcuts(REPO)
        row = object()
        menu = Mock()
        menu.rows = {row: next(entry for entry in entries if entry.name == "Browser")}
        menu.query = ""
        # Browser is not a suggested command, yet it is listed in the
        # opening view below the suggested block — no disclosure needed.
        self.assertTrue(KansoMenu.filter_row(menu, row))
        menu.query = "browser"
        self.assertTrue(KansoMenu.filter_row(menu, row))
        menu.query = "zzzqq"
        self.assertFalse(KansoMenu.filter_row(menu, row))

    def test_palette_labels_name_outcomes_and_keep_settings_names(self):
        entries = load_shortcuts(REPO)
        by_name = {}
        for entry in entries:
            by_name.setdefault(entry.name, entry)
        expectations = {
            "Desktop controls": "Open Settings",
            "Terminal": "Open terminal",
            "Files": "Open file manager",
            "Clipboard history": "Open clipboard history",
            "Themes": "Open theme picker",
            "Wallpapers": "Pick a wallpaper",
            "Command palette": "Open command palette",
        }
        for name, label in expectations.items():
            self.assertEqual(palette_label(by_name[name]), label)
            # Settings still owns the underlying name; only the palette
            # presentation turns it into an outcome-first label.
            self.assertEqual(by_name[name].name, name)
        screenshots = [entry for entry in entries if entry.name == "Screenshot"]
        self.assertEqual(
            [palette_label(entry) for entry in screenshots],
            [
                "Take a screenshot of a region",
                "Take a screenshot of this display",
                "Take a screenshot of a region to annotate",
            ],
        )
        focus = next(entry for entry in entries if entry.name == "Move focus" and entry.detail == "Left")
        self.assertEqual(palette_label(focus), "Move focus left")
        workspace = next(entry for entry in entries if entry.name == "Switch workspace" and entry.detail == "3")
        self.assertEqual(palette_label(workspace), "Switch to workspace 3")
        send = next(entry for entry in entries if entry.name == "Move to workspace" and entry.detail == "3")
        self.assertEqual(palette_label(send), "Move window to workspace 3")

    def test_palette_hints_only_add_information_and_user_names_win(self):
        entries = load_shortcuts(REPO)
        by_name = {}
        for entry in entries:
            by_name.setdefault(entry.name, entry)
        self.assertEqual(palette_hint(by_name["Switch windows"]), "Hold Alt")
        self.assertEqual(palette_hint(by_name["Dictate (hold)"]), "Hold to speak")
        self.assertEqual(palette_hint(by_name["Dictate (toggle)"]), "Toggle")
        self.assertEqual(palette_hint(by_name["Terminal"]), "")
        custom = DesktopEntry(
            "Files", "Open Dolphin", shortcut="Super + E", reference_label="My files"
        )
        self.assertEqual(palette_label(custom), "My files")
        self.assertEqual(palette_hint(custom), "")

    def test_keycap_parts_split_each_key_in_a_chord(self):
        self.assertEqual(keycap_parts("Super + Shift + Enter"), ("Super", "Shift", "Enter"))
        self.assertEqual(keycap_parts("Super + ,"), ("Super", ","))
        self.assertEqual(keycap_parts("Print"), ("Print",))
        self.assertEqual(keycap_parts("Super (tap)"), ("Super (tap)",))
        self.assertEqual(keycap_parts(""), ())

    def test_search_matches_words_aliases_app_names_and_chords(self):
        entries = load_shortcuts(REPO)
        for query in ("files", "Dolphin", "file manager", "Super+E", "super + e", "super e"):
            self.assertEqual(rank_commands(entries, query)[0].name, "Files", query)
        self.assertEqual(rank_commands(entries, "terminal")[0].name, "Terminal")
        self.assertEqual(rank_commands(entries, "pick a wallpaper")[0].name, "Wallpapers")
        self.assertEqual(rank_commands(entries, "alt tab")[0].name, "Switch windows")
        self.assertEqual(rank_commands(entries, "screenshot region")[0].shortcut, "Print")
        display = rank_commands(entries, "screenshot display")[0]
        self.assertEqual(display.shortcut, "Super + Print")
        by_name = {}
        for entry in entries:
            by_name.setdefault(entry.name, entry)
        self.assertTrue(command_matches(by_name["Terminal"], "super+enter"))
        self.assertFalse(command_matches(by_name["Terminal"], "super+shift+enter"))
        self.assertFalse(command_matches(by_name["Files"], "super+shift+e"))

    def test_ranking_puts_exact_matches_first_and_keeps_stable_order(self):
        entries = load_shortcuts(REPO)
        ranked = rank_commands(entries, "terminal")
        self.assertEqual(ranked[0].name, "Terminal")
        self.assertEqual(ranked[1].name, "Toggle scratchpad terminal")
        self.assertEqual([entry.name for entry in rank_commands(entries, "super+enter")], ["Terminal"])
        workspace = rank_commands(entries, "workspace 3")
        self.assertEqual(
            [palette_label(entry) for entry in workspace[:2]],
            ["Switch to workspace 3", "Move window to workspace 3"],
        )
        self.assertEqual(
            [entry.shortcut for entry in rank_commands(entries, "screenshot")],
            ["Print", "Super + Print", "Shift + Print"],
        )
        self.assertEqual(rank_commands(entries, ""), entries)
        self.assertEqual(rank_commands(entries, "terminal"), ranked)

    def test_modified_binding_and_user_label_follow_the_edited_chord(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            config = repo / "hypr/.config/hypr"
            config.mkdir(parents=True)
            (config / "hyprland.lua").write_text(
                'hl.bind("SUPER + SHIFT + E", hl.dsp.exec_cmd("dolphin"), '
                '{ ["description"] = "kanso:1d792d68a3503aed" }) -- My files\n'
            )
            (config / "hyprshell.toml").write_text("")
            entries = load_shortcuts(repo)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].name, "Files")
        self.assertEqual(entries[0].binding_id, "1d792d68a3503aed")
        self.assertEqual(entries[0].shortcut, "Super + Shift + E")
        self.assertEqual(palette_label(entries[0]), "My files")
        self.assertTrue(command_matches(entries[0], "super+shift+e"))
        self.assertFalse(command_matches(entries[0], "super+e"))
        self.assertTrue(command_matches(entries[0], "dolphin"))

    def test_display_only_entries_are_explicit_and_have_no_command(self):
        entries = load_shortcuts(REPO)
        by_name = {}
        for entry in entries:
            by_name.setdefault(entry.name, entry)
        self.assertEqual(by_name["Command palette"].command, ())
        self.assertEqual(
            command_unavailable_message(by_name["Command palette"]),
            "You are already using the command palette",
        )
        self.assertFalse(by_name["Dictate (hold)"].command)
        self.assertEqual(
            command_unavailable_message(by_name["Dictate (hold)"]),
            "Hold Super + Space on the desktop to dictate",
        )
        self.assertFalse(by_name["Switch windows"].command)
        self.assertIn("Hold Alt + Tab", command_unavailable_message(by_name["Switch windows"]))
        drag = next(entry for entry in entries if entry.shortcut.endswith("drag"))
        self.assertFalse(drag.command)
        self.assertTrue(command_unavailable_message(drag).startswith("Drag on a window"))
        self.assertTrue(by_name["Terminal"].command)

    def test_command_order_uses_suggested_defaults_then_exact_rank(self):
        from unittest.mock import Mock

        from gtk_menu import KansoMenu

        entries = load_shortcuts(REPO)
        terminal = next(entry for entry in entries if entry.name == "Terminal")
        files = next(entry for entry in entries if entry.name == "Files")
        wallpaper = next(entry for entry in entries if entry.name == "Wallpapers")
        switch = next(entry for entry in entries if entry.name == "Switch windows")
        row_terminal, row_files, row_wallpaper, row_switch = object(), object(), object(), object()
        menu = Mock()
        menu.rows = {
            row_terminal: terminal,
            row_files: files,
            row_wallpaper: wallpaper,
            row_switch: switch,
        }
        menu.entries = entries
        menu.query = ""
        self.assertLess(KansoMenu.command_order(menu, row_terminal), KansoMenu.command_order(menu, row_files))
        # The last suggested command sits right before the rest of the list.
        self.assertLess(KansoMenu.command_order(menu, row_wallpaper), KansoMenu.command_order(menu, row_switch))
        menu.query = "super+e"
        self.assertLess(KansoMenu.command_order(menu, row_files), KansoMenu.command_order(menu, row_terminal))

    def test_command_activation_is_single_dispatch_and_never_uses_search_text(self):
        from unittest.mock import Mock, patch

        from gtk_menu import KansoMenu

        entries = load_shortcuts(REPO)
        terminal = next(entry for entry in entries if entry.name == "Terminal")
        palette = next(entry for entry in entries if entry.name == "Command palette")
        row_terminal, row_palette = object(), object()
        menu = Mock()
        menu.rows = {row_terminal: terminal, row_palette: palette}
        menu.arguments.menu = "commands"
        menu.query = "rm -rf /"
        menu._command_executing = False

        KansoMenu.activate_row(menu, None, row_palette)
        menu.status.set_text.assert_called_once_with("You are already using the command palette")
        menu.status.set_visible.assert_called_once_with(True)
        menu.search.grab_focus.assert_called_once()
        self.assertFalse(menu._command_executing)

        with patch('gtk_menu.GLib.timeout_add') as timeout_add, \
                patch('gtk_menu.threading.Thread') as thread_class, \
                patch('gtk_menu.subprocess.run') as run:
            run.return_value = Mock(returncode=0, stdout="ok", stderr="")
            KansoMenu.activate_row(menu, None, row_terminal)
            # A second Enter while the first dispatch is still pending is a no-op.
            KansoMenu.activate_row(menu, None, row_terminal)
            timeout_add.assert_called_once()
            self.assertEqual(timeout_add.call_args.args[0], 100)
            timeout_add.call_args.args[1]()
            thread_class.assert_called_once()
            execute = thread_class.call_args.kwargs["target"]
            execute()
            run.assert_called_once_with(terminal.command, capture_output=True, text=True, timeout=3)

    def test_command_palette_has_no_footer_run_hint_or_disclosure(self):
        source = (REPO / "scripts/gtk_menu.py").read_text(encoding="utf-8")
        self.assertNotIn("Enter to run · Esc to close", source)
        self.assertNotIn("Show all commands", source)
        self.assertNotIn("command_disclosure", source)
        # The application launcher keeps its existing footer hint.
        self.assertIn("Enter to launch · Esc to close", source)

    def test_half_row_gap_follows_the_last_suggested_command(self):
        from unittest.mock import Mock, patch

        from gtk_menu import KansoMenu

        entries = load_shortcuts(REPO)
        wallpaper = next(entry for entry in entries if entry.name == "Wallpapers")
        switch = next(entry for entry in entries if entry.name == "Switch windows")
        terminal = next(entry for entry in entries if entry.name == "Terminal")
        row_wallpaper, row_switch, row_terminal = Mock(), Mock(), Mock()
        menu = Mock()
        menu.rows = {row_wallpaper: wallpaper, row_switch: switch, row_terminal: terminal}
        menu.query = ""
        with patch('gtk_menu.Gtk.Box') as box:
            KansoMenu.command_header_func(menu, row_switch, row_wallpaper)
            box.assert_called_once_with()
            box.return_value.set_size_request.assert_called_once_with(-1, 19)
            row_switch.set_header.assert_called_once_with(box.return_value)
            # No gap inside the suggested block, at the top, or while searching.
            KansoMenu.command_header_func(menu, row_wallpaper, row_terminal)
            row_wallpaper.set_header.assert_called_once_with(None)
            KansoMenu.command_header_func(menu, row_terminal, None)
            row_terminal.set_header.assert_called_once_with(None)
            menu.query = "terminal"
            KansoMenu.command_header_func(menu, row_switch, row_wallpaper)
            self.assertEqual(row_switch.set_header.call_count, 2)
            row_switch.set_header.assert_called_with(None)

    def test_switcher_chord_edit_accounts_for_reverse_and_escape(self):
        entry = next(entry for entry in load_shortcuts(REPO) if entry.name == 'Themes')
        with self.assertRaisesRegex(ValueError, 'used for switching windows'):
            validate_chord(REPO, entry.binding_id, 'ALT SHIFT', 'Tab')
        with self.assertRaisesRegex(ValueError, 'dismiss the window switcher'):
            validate_chord(REPO, 'hyprshell-switch', 'ALT', 'Escape')
        validate_chord(REPO, 'hyprshell-switch', 'CTRL', 'Tab')

    def test_help_lists_passthrough_toggle_once_when_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            config = repo / "hypr/.config/hypr"
            config.mkdir(parents=True)
            (config / "hyprland.conf").write_text(
                "bind = SUPER, Escape, submap, passthrough\n"
                "submap = passthrough\n"
                "bind = SUPER, Escape, submap, reset\n"
                "submap = reset\n"
            )
            (config / "hyprshell.toml").write_text("")
            entries = load_shortcuts(repo)
        self.assertEqual([entry.shortcut for entry in entries], ["Super + Esc"])

    def test_help_follows_edited_config(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            config = repo / "hypr/.config/hypr"
            config.mkdir(parents=True)
            (config / "hyprland.conf").write_text("$mainMod = SUPER\nbind = $mainMod SHIFT, Z, movefocus, l\n# bind = $mainMod, A, killactive,\n")
            (config / "hyprshell.toml").write_text('[windows.switch]\nmodifier="ctrl"\nkey="Tab"\n')
            entries = load_shortcuts(repo)
        self.assertEqual(entries[0].shortcut, "Ctrl + Tab")
        self.assertEqual(entries[1].shortcut, "Super + Shift + Z")
        self.assertEqual(entries[1].detail, "Left")
        self.assertEqual(len(entries), 2)

    def test_lua_shortcuts_handles_single_quoted_or_malformed_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            config = repo / "hypr/.config/hypr"
            config.mkdir(parents=True)
            (config / "hyprland.lua").write_text(
                'hl.bind("SUPER + T", hl.dsp.exec_cmd(\'kitty\'), { ["description"] = "kanso:1234567812345678" })\n'
            )
            (config / "hyprshell.toml").write_text("")
            entries = load_shortcuts(repo)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].shortcut, "Super + T")
        self.assertEqual(entries[0].name, "Terminal")
        self.assertEqual(entries[0].detail, "Open Kitty")


if __name__ == "__main__":
    unittest.main()
