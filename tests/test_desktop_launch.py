"""Launch lifetime, literal argv and explicit startup failures."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import desktop_launch


class DesktopLaunchTests(unittest.TestCase):
    def test_application_is_detached_before_fork_and_tracks_all_children(self):
        with patch('desktop_launch.shutil.which', return_value='/bin/example'), patch('desktop_launch.subprocess.run', return_value=Mock(returncode=0)) as command, patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-test'}):
            unit = desktop_launch.launch(['example', '$HOME', 'space in argument', '100%'], cwd='/tmp')
        argv = command.call_args.args[0]
        for option in ('--user', '--collect', '--property=Type=exec', '--property=ExitType=cgroup', '--property=PartOf=kanso-desktop-session.target', '--expand-environment=no', '--working-directory=/tmp', '--setenv=WAYLAND_DISPLAY=wayland-test'):
            self.assertIn(option, argv)
        self.assertEqual(argv[argv.index('--')+1:], ['/bin/example', '$HOME', 'space in argument', '100%'])
        self.assertTrue(unit.startswith('app-kanso-'))
        self.assertTrue(unit.endswith('.service'))

    def test_failed_isolation_never_falls_back_into_the_launcher(self):
        with patch('desktop_launch.shutil.which', return_value='/bin/example'), patch('desktop_launch.subprocess.run', return_value=Mock(returncode=1, stderr='User manager unavailable')) as command:
            with self.assertRaisesRegex(RuntimeError, 'User manager unavailable'):
                desktop_launch.launch(['example'])
        self.assertEqual(command.call_count, 1)

    def test_missing_executable_does_not_start_a_unit(self):
        with patch('desktop_launch.shutil.which', return_value=None), patch('desktop_launch.subprocess.run') as command:
            with self.assertRaisesRegex(RuntimeError, 'not installed'):
                desktop_launch.launch(['absent'])
            command.assert_not_called()

    def test_desktop_entry_uses_gio_semantics_inside_independent_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'application with spaces.desktop';path.touch()
            with patch('desktop_launch.launch') as launch:
                desktop_launch.desktop_file(path)
            launch.assert_called_once_with(['gio', 'launch', str(path)])
        with self.assertRaisesRegex(RuntimeError, 'unavailable'):
            desktop_launch.desktop_file(path)

    def test_nonexistent_working_directory_falls_back_to_home(self):
        with patch('desktop_launch.shutil.which', return_value='/bin/example'), patch('desktop_launch.subprocess.run', return_value=Mock(returncode=0)) as command:
            desktop_launch.launch(['example'], cwd='/nonexistent/directory/path/that/does/not/exist')
        argv = command.call_args.args[0]
        self.assertIn(f'--working-directory={Path.home()}', argv)
