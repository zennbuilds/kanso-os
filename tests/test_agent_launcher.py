"""Installed harness discovery and launcher success/failure boundaries."""
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from gtk_menu import KansoMenu, load_applications


class AgentLauncherTests(unittest.TestCase):
    def entries(self):
        with patch('gtk_menu.Gio.AppInfo.get_all', return_value=[]), \
                patch('gtk_menu.Gio.DesktopAppInfo.new_from_filename', return_value=None), \
                patch('agent_harnesses.available', return_value=[('codex', 'Codex'), ('claude', 'Claude Code')]):
            return load_applications()

    def test_harnesses_include_antigravity_and_drop_gemini(self):
        import agent_harnesses
        self.assertEqual(agent_harnesses.HARNESSES.get('agy'), 'Antigravity CLI')
        self.assertEqual(agent_harnesses.HARNESSES.get('claude'), 'Claude Code')
        self.assertEqual(agent_harnesses.HARNESSES.get('codex'), 'Codex')
        self.assertEqual(agent_harnesses.HARNESSES.get('opencode'), 'OpenCode')
        self.assertNotIn('gemini', agent_harnesses.HARNESSES)

    def test_launcher_excludes_cli_agents_and_noisy_system_utilities(self):
        def fake_app(app_id: str, name: str, *, terminal: bool = False):
            app = Mock()
            app.get_id.return_value = app_id
            app.get_display_name.return_value = name
            app.get_name.return_value = name
            app.should_show.return_value = True
            app.get_description.return_value = ""
            app.get_boolean.return_value = terminal
            app.get_commandline.return_value = app_id
            app.get_executable.return_value = app_id
            return app

        sample_apps = [
            fake_app("firefox.desktop", "Mozilla Firefox"),
            fake_app("org.kde.dolphin.desktop", "Dolphin"),
            fake_app("org.neovim.nvim.desktop", "Neovim", terminal=True),
            fake_app("qv4l2.desktop", "Qt V4L2 test Utility"),
            fake_app("qvidcap.desktop", "Qt V4L2 video capture utility"),
            fake_app("qt6ct.desktop", "Qt6 Settings"),
            fake_app("kvantummanager.desktop", "Kvantum Manager"),
            fake_app("blueman-manager.desktop", "Bluetooth Manager"),
            fake_app("nm-connection-editor.desktop", "Advanced Network Configuration"),
            fake_app("pavucontrol.desktop", "Volume Control"),
            fake_app("org.pulseaudio.pavucontrol.desktop", "Volume Control"),
            fake_app("tuned-gui.desktop", "Tuned GUI"),
            fake_app("htop.desktop", "Htop", terminal=True),
            fake_app("vim.desktop", "Vim", terminal=True),
            fake_app("r.desktop", "R", terminal=True),
            fake_app("jconsole-java21-openjdk.desktop", "OpenJDK Java 21 Console"),
            fake_app("jshell-java-openjdk.desktop", "OpenJDK Java 27 Shell", terminal=True),
        ]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"XDG_DATA_HOME": tmp}), \
                patch('gtk_menu.Gio.AppInfo.get_all', return_value=sample_apps), \
                patch('gtk_menu.Gio.DesktopAppInfo.new_from_filename', return_value=None):
            entries = load_applications()

        ids = {entry.app_id for entry in entries}
        self.assertEqual(ids, {"firefox.desktop", "org.kde.dolphin.desktop", "org.neovim.nvim.desktop"})
        self.assertFalse(any(entry.app_id.startswith("kanso-agent:") for entry in entries))

        with tempfile.TemporaryDirectory() as tmp:
            override_dir = Path(tmp) / "applications"
            override_dir.mkdir(parents=True)
            (override_dir / "pavucontrol.desktop").write_text("[Desktop Entry]\nName=Volume Control\n", encoding="utf-8")
            with patch.dict(os.environ, {"XDG_DATA_HOME": tmp}), \
                    patch('gtk_menu.Gio.AppInfo.get_all', return_value=sample_apps), \
                    patch('gtk_menu.Gio.DesktopAppInfo.new_from_filename', return_value=None):
                overridden_ids = {entry.app_id for entry in load_applications()}
        self.assertIn("pavucontrol.desktop", overridden_ids)

    def test_preview_discovers_packaged_backup_without_installing_launcher_files(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch('gtk_menu.Gio.AppInfo.get_all', return_value=[]), \
                patch.dict(os.environ, {
                    'PATH': str(Path(__file__).resolve().parents[1] / 'configs/kanso/.local/bin'),
                    'XDG_DATA_HOME': tmp,
                }):
            backup = next(entry for entry in load_applications() if entry.name == 'Backup')
        self.assertEqual(backup.app_id, 'org.kanso_os.Backup.desktop')
        self.assertIn('--page backup', backup.commandline)
        self.assertIn('org.kanso_os.Backup', backup.app.get_icon().get_names())

    def test_launcher_uses_the_existing_harness_launch_boundary(self):
        from gtk_menu import ApplicationEntry
        entry = ApplicationEntry(
            app=None, app_id='kanso-agent:claude', name='Claude Code · agent',
            detail='Terminal agent', searchable='claude agent', terminal=True,
            commandline='claude', harness='claude',
        )
        row = object()
        menu = Mock(rows={row: entry})
        with patch('agent_harnesses.launch') as launch:
            KansoMenu.activate_row(menu, None, row)
        launch.assert_called_once_with(entry.harness)
        menu.record_application_launch.assert_called_once_with(entry)
        menu.dismiss.assert_called_once()

    def test_removed_harness_reports_failure_without_dismissal_or_history(self):
        from gtk_menu import ApplicationEntry
        entry = ApplicationEntry(
            app=None, app_id='kanso-agent:claude', name='Claude Code · agent',
            detail='Terminal agent', searchable='claude agent', terminal=True,
            commandline='claude', harness='claude',
        )
        row = object()
        menu = Mock(rows={row: entry})
        with patch('agent_harnesses.shutil.which', return_value=None):
            KansoMenu.activate_row(menu, None, row)
        self.assertIn('not installed', menu.status.set_text.call_args.args[0])
        menu.record_application_launch.assert_not_called()
        menu.dismiss.assert_not_called()

    def test_command_navigation_selects_without_stealing_search_focus(self):
        row0, row1 = Mock(), Mock()
        menu = Mock()
        menu.arguments.menu = "commands"
        menu.visible_rows.return_value = [row0, row1]
        menu.listbox.get_selected_row.return_value = row0
        KansoMenu.move_selection(menu, 1)
        menu.listbox.select_row.assert_called_once_with(row1)
        menu._ensure_command_row_visible.assert_called_once_with(row1)
        row1.grab_focus.assert_not_called()

        menu.arguments.menu = "applications"
        menu.listbox.reset_mock()
        KansoMenu.move_selection(menu, 1)
        menu.listbox.select_row.assert_called_with(row1)
        row1.grab_focus.assert_called_once_with()

    def test_reset_scroll_restores_adjustments_and_cancels_animation(self):
        menu = Mock()
        v_adj = Mock()
        v_adj.get_lower.return_value = 0.0
        h_adj = Mock()
        h_adj.get_lower.return_value = 0.0
        menu.scroller.get_vadjustment.return_value = v_adj
        menu.scroller.get_hadjustment.return_value = h_adj
        controller = Mock(spec=['reset'])
        menu.scroller.observe_controllers.return_value = [controller]
        menu._scroll_anim_id = 99

        with patch('gtk_menu.GLib.source_remove') as mock_remove:
            KansoMenu.reset_scroll(menu)
            mock_remove.assert_called_once_with(99)

        self.assertIsNone(menu._scroll_anim_id)
        menu.scroller.set_kinetic_scrolling.assert_any_call(False)
        menu.scroller.set_kinetic_scrolling.assert_called_with(True)
        controller.reset.assert_called_once()
        v_adj.set_value.assert_called_once_with(0.0)
        h_adj.set_value.assert_called_once_with(0.0)

    def test_on_vadjustment_changed_suppresses_scroll(self):
        menu = Mock()
        menu._suppress_scroll = True
        adj = Mock()
        adj.get_value.return_value = 250.0
        adj.get_lower.return_value = 0.0
        KansoMenu.on_vadjustment_changed(menu, adj)
        adj.set_value.assert_called_once_with(0.0)

        # When not suppressed, it should not force lower
        menu._suppress_scroll = False
        adj.reset_mock()
        KansoMenu.on_vadjustment_changed(menu, adj)
        adj.set_value.assert_not_called()

    def test_present_window_resets_scroll_and_clears_search(self):
        menu = Mock()
        menu.window = Mock()
        menu.arguments.menu = "applications"
        menu.arguments.theme = "/dev/null"
        menu.palette = {}
        menu.search = Mock()
        menu.visible_rows.return_value = [Mock()]

        with patch('gtk_menu.load_palette', return_value={}), \
             patch('gtk_menu.GLib.idle_add') as mock_idle, \
             patch('gtk_menu.GLib.timeout_add') as mock_timeout:
            KansoMenu.present_window(menu)

        self.assertTrue(menu._suppress_scroll)
        menu.search.set_text.assert_called_once_with("")
        menu.reset_scroll.assert_called_once()
        menu.window.present.assert_called_once()
        menu.window.set_focus.assert_called_once_with(None)
        menu.search.grab_focus.assert_not_called()
        mock_idle.assert_called_once_with(menu.reset_scroll)
        self.assertEqual(mock_timeout.call_count, 2)
        mock_timeout.assert_any_call(40, menu.position_cursor)
        mock_timeout.assert_any_call(150, menu._unsuppress_scroll)

    def test_dismiss_resets_scroll_state(self):
        menu = Mock()
        menu.arguments.menu = "applications"
        menu.window = Mock()

        KansoMenu.dismiss(menu)

        self.assertTrue(menu._suppress_scroll)
        menu.reset_scroll.assert_called_once()
        menu.window.set_visible.assert_called_once_with(False)

    def test_position_cursor_waits_if_row_out_of_bounds(self):
        menu = Mock()
        menu.cursor_attempts = 0
        menu.window = Mock()

        # Row 0 bounds: y=20 (above scroller viewport y=60)
        row0 = Mock()
        rect0 = Mock()
        rect0.get_width.return_value = 200
        rect0.get_height.return_value = 30
        rect0.get_x.return_value = 10
        rect0.get_y.return_value = 20
        row0.compute_bounds.return_value = (True, rect0)

        menu.visible_rows.return_value = [row0]

        scroller = Mock()
        scroller_rect = Mock()
        scroller_rect.get_y.return_value = 60
        scroller_rect.get_height.return_value = 240
        scroller.compute_bounds.return_value = (True, scroller_rect)
        menu.scroller = scroller

        clients_json = json.dumps([{"pid": os.getpid(), "at": [100, 100]}])
        with patch('subprocess.run') as mock_run:
            mock_run.return_value = Mock(returncode=0, stdout=clients_json)
            from gi.repository import GLib
            res = KansoMenu.position_cursor(menu)

        # Out of bounds -> continue without moving cursor out of bounds
        self.assertEqual(res, GLib.SOURCE_CONTINUE)
        self.assertEqual(mock_run.call_count, 1)  # only hyprctl clients -j, no dispatch

    def test_position_cursor_dispatches_when_row_in_bounds(self):
        menu = Mock()
        menu.cursor_attempts = 0
        menu.window = Mock()

        row0 = Mock()
        rect0 = Mock()
        rect0.get_width.return_value = 200
        rect0.get_height.return_value = 30
        rect0.get_x.return_value = 10
        rect0.get_y.return_value = 70
        row0.compute_bounds.return_value = (True, rect0)

        menu.visible_rows.return_value = [row0]

        scroller = Mock()
        scroller_rect = Mock()
        scroller_rect.get_y.return_value = 60
        scroller_rect.get_height.return_value = 240
        scroller.compute_bounds.return_value = (True, scroller_rect)
        menu.scroller = scroller

        clients_json = json.dumps([{"pid": os.getpid(), "at": [100, 100]}])
        with patch('subprocess.run') as mock_run:
            mock_run.side_effect = [
                Mock(returncode=0, stdout=clients_json),
                Mock(returncode=0),
            ]
            from gi.repository import GLib
            res = KansoMenu.position_cursor(menu)

        self.assertEqual(res, GLib.SOURCE_REMOVE)
        self.assertFalse(menu._suppress_scroll)
        dispatch_cmd = mock_run.call_args_list[1][0][0]
        self.assertIn("185", dispatch_cmd[2])

