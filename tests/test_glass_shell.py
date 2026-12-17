"""Glass notification settings backend and shell session lifecycle tests."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from settings_backend import Backend
import glass_shell_session


class GlassNotificationSettingsTests(unittest.TestCase):
    def test_settings_uses_glass_service_and_verifies_dnd(self):
        enabled = False

        def command(*args, **kwargs):
            nonlocal enabled
            if args[-1] == 'GetState':
                return '{"type":"bu","data":[' + ('true' if enabled else 'false') + ',4500]}'
            if args[-3:] == ('SetDnd', 'b', 'true'):
                enabled = True
                return ''
            self.fail(str(args))

        with patch.object(Backend, 'glass_notification_service', return_value=True), \
                patch('settings_backend.run', side_effect=command):
            Backend().dnd_change(True)
            self.assertEqual(Backend().notifications(), {'dnd': True, 'duration': 4500})

    def test_settings_duration_accepts_slider_float_and_preserves_saved_preferences(self):
        import json
        from settings_backend import Preferences
        from settings_schema import CURRENT_SCHEMA
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prefs_path = root / 'settings/preferences.json'
            prefs_path.parent.mkdir(parents=True)
            prefs_path.write_text(json.dumps({
                'schema_version': CURRENT_SCHEMA,
                'shell': {'style': 'sea_glass', 'notification_duration': 4500},
                'extra': {'keep': True},
            }))
            with patch.object(Backend, 'glass_notification_service', return_value=True), \
                    patch('settings_backend.run') as run:
                backend = Backend(root / 'state')
                backend.preferences = Preferences(root / 'state', root)
                backend.notification_duration(6000.0)
                self.assertEqual(run.call_args.args[-3:], ('SetDuration', 'u', '6000'))
            saved = json.loads(prefs_path.read_text())
            self.assertEqual(saved['shell']['notification_duration'], 6000)
            self.assertEqual(saved['extra'], {'keep': True})


class GlassSessionTests(unittest.TestCase):
    def test_preview_launches_shell_without_restarting_services(self):
        child = Mock()
        child.wait.return_value = child.poll.return_value = 0
        with patch.object(glass_shell_session, 'resolve_binary', return_value=Path('/usr/local/bin/kanso-shell')), \
                patch.object(glass_shell_session, 'run') as run, \
                patch.object(glass_shell_session.subprocess, 'Popen', return_value=child) as popen, \
                patch.object(glass_shell_session.signal, 'signal'):
            self.assertEqual(glass_shell_session.session(), 0)
            run.assert_not_called()
            self.assertEqual(popen.call_args.args[0], ['/usr/local/bin/kanso-shell'])

    def test_reserve_session_passes_reserve_and_notifications_flags(self):
        with patch.object(glass_shell_session, 'resolve_binary', return_value=Path('/usr/local/bin/kanso-shell')), \
                patch.object(glass_shell_session.subprocess, 'Popen', side_effect=OSError('fixture')) as popen:
            with self.assertRaises(OSError):
                glass_shell_session.session(reserve=True)
        self.assertEqual(
            popen.call_args.args[0],
            ['/usr/local/bin/kanso-shell', '--reserve-space', '--notifications'],
        )


if __name__ == '__main__':
    unittest.main()
