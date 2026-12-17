from __future__ import annotations
import importlib.util
import os
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('greeter_launch', Path(__file__).resolve().parents[1] / 'system/greeter/launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)

spec_auth = importlib.util.spec_from_file_location('greeter_auth', Path(__file__).resolve().parents[1] / 'system/greeter/auth.py')
auth = importlib.util.module_from_spec(spec_auth)
spec_auth.loader.exec_module(auth)


class SessionTests(unittest.TestCase):
    def test_missing_runtime_is_rejected_before_launching_the_compositor(self):
        with tempfile.TemporaryDirectory() as temporary:
            env = {**os.environ, 'HOME': temporary, 'XDG_STATE_HOME': str(Path(temporary)/'state')}
            env.pop('XDG_RUNTIME_DIR', None)
            script = Path(__file__).resolve().parents[1] / 'system/greeter/start-hyprland.sh'
            result = subprocess.run(['bash', str(script)], env=env, capture_output=True, text=True, timeout=5)
            self.assertEqual(1, result.returncode)
            self.assertIn('Login session registration failed', (Path(temporary)/'state/dotfiles/hyprland-session.log').read_text())
            self.assertEqual('', result.stdout)

    def test_missing_program_is_hidden_without_changing_package_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / 'system/wayland-sessions'
            directory.mkdir(parents=True)
            good = directory / 'hyprland.desktop'
            good.write_text('[Desktop Entry]\nName=Hyprland\nExec=start-hyprland\n')
            broken = directory / 'hyprland-uwsm.desktop'
            original = '[Desktop Entry]\nName=Hyprland (uwsm-managed)\nExec=uwsm start hyprland.desktop\nTryExec=uwsm\n'
            broken.write_text(original)
            with patch.object(launch.shutil, 'which', return_value=None):
                self.assertEqual({'Hyprland'}, launch.sessions([root / 'system'], root / 'overrides'))
            self.assertEqual(original, broken.read_text())
            self.assertIn('Hidden=true', (root / 'overrides/wayland-sessions/hyprland-uwsm.desktop').read_text())

    def test_cached_unavailable_session_falls_back_to_native_hyprland(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / 'state.toml'
            cache.write_text('last_user = "alice"\n[user_to_last_sess]\nalice = "Hyprland (uwsm-managed)"\nbob = "Another desktop"\n')
            launch.prepare_selection(cache, {'Hyprland'}, ['alice', 'bob'])
            state = tomllib.loads(cache.read_text())
            self.assertEqual('Hyprland', state['user_to_last_sess']['alice'])
            self.assertEqual('Another desktop', state['user_to_last_sess']['bob'])

    def test_one_user_gets_password_screen_but_multi_user_is_not_guessed(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / 'state.toml'
            launch.prepare_selection(cache, {'Hyprland'}, ['alice', 'bob'])
            self.assertFalse(cache.exists())
            launch.prepare_selection(cache, {'Hyprland'}, ['alice'])
            self.assertEqual('alice', tomllib.loads(cache.read_text())['last_user'])

    def test_client_close_handles_oserror(self):
        client = auth.Client('/nonexistent/sock')
        class FakeSocket:
            def close(self):
                raise OSError('Simulated socket close failure')
        client.socket = FakeSocket()
        client.close()
        self.assertIsNone(client.socket)

    def test_client_exchange_resets_socket_on_error(self):
        client = auth.Client('/nonexistent/sock')
        with patch.object(auth.socket, 'socket') as mock_sock:
            instance = mock_sock.return_value
            instance.connect.side_effect = ConnectionRefusedError('Simulated refusal')
            with self.assertRaises(ConnectionRefusedError):
                client.exchange({'type': 'cancel_session'})
            self.assertIsNone(client.socket)

    def test_launch_filters_all_nologin_shell_paths(self):
        from collections import namedtuple
        User = namedtuple('User', ['pw_name', 'pw_uid', 'pw_shell'])
        fake_users = [
            User('valid_user', 1000, '/bin/bash'),
            User('nologin_usr_sbin', 1001, '/usr/sbin/nologin'),
            User('nologin_sbin', 1002, '/sbin/nologin'),
            User('false_usr_bin', 1003, '/usr/bin/false'),
            User('false_bin', 1004, '/bin/false'),
            User('system_daemon', 999, '/bin/bash'),
        ]
        with patch.object(launch.pwd, 'getpwall', return_value=fake_users), \
             patch.object(launch, 'sessions', return_value={'Hyprland'}), \
             patch.object(launch, 'prepare_selection') as mock_prepare, \
             patch.object(launch.Path, 'is_file', autospec=True,
                          side_effect=lambda p: str(p) == '/usr/local/lib/kanso-greeter/login.py'), \
             patch.object(launch.subprocess, 'run') as mock_run:
            mock_run.return_value.returncode = 0
            launch.main()
            mock_prepare.assert_called_once()
            passed_users = mock_prepare.call_args[0][2]
            self.assertEqual(['valid_user'], passed_users)

    def test_sessions_prefers_kanso_start_hyprland_before_stock_hyprland(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sessions_dir = root / 'wayland-sessions'
            sessions_dir.mkdir(parents=True)
            (sessions_dir / 'hyprland.desktop').write_text(
                '[Desktop Entry]\nName=Hyprland\nExec=start-hyprland\nTryExec=start-hyprland\n'
            )
            (sessions_dir / 'kanso-hyprland.desktop').write_text(
                '[Desktop Entry]\nName=Hyprland (Kanso)\nExec=/usr/lib/kanso/libexec/kanso-start-hyprland\nTryExec=/usr/lib/kanso/libexec/kanso-start-hyprland\n'
            )
            with patch.object(auth.shutil, 'which', return_value='/usr/bin/true'):
                discovered = auth.sessions([root])
            self.assertEqual(2, len(discovered))
            self.assertEqual(['/usr/lib/kanso/libexec/kanso-start-hyprland'], discovered[0]['cmd'])
            self.assertEqual('Hyprland (Kanso)', discovered[0]['name'])
