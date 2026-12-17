"""Exercise real greetd wire framing and multiple PAM challenges with a fake peer."""
import json
import socket
import struct
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'system/greeter'))
from auth import Client, session_request


class ProtocolTests(unittest.TestCase):
    def test_fragmented_responses_and_multi_step_authentication(self):
        client_end, server_end = socket.socketpair()
        self.addCleanup(client_end.close)
        self.addCleanup(server_end.close)
        client_end.settimeout(2)
        server_end.settimeout(2)
        client = Client('unused')
        client.socket = client_end
        replies = [
            {'type': 'auth_message', 'auth_message_type': 'secret', 'auth_message': 'Password:'},
            {'type': 'auth_message', 'auth_message_type': 'info', 'auth_message': 'Notice'},
            {'type': 'auth_message', 'auth_message_type': 'visible', 'auth_message': 'Code:'},
            {'type': 'success'}, {'type': 'success'}]
        requests = [{'type': 'create_session', 'username': 'fixture'},
                    {'type': 'post_auth_message_response', 'response': 'test-only'},
                    {'type': 'post_auth_message_response', 'response': None},
                    {'type': 'post_auth_message_response', 'response': '123456'},
                    session_request({'cmd': ['/usr/bin/start-hyprland'], 'type': 'wayland', 'desktop': 'Hyprland', 'name': 'Hyprland'})]
        received, errors = [], []
        def peer():
            try:
                for reply in replies:
                    header = bytearray()
                    while len(header) < 4:
                        header.extend(server_end.recv(4-len(header)))
                    size = struct.unpack('@I', header)[0]
                    data = bytearray()
                    while len(data) < size:
                        data.extend(server_end.recv(size-len(data)))
                    received.append(json.loads(data))
                    payload = json.dumps(reply).encode()
                    for byte in struct.pack('@I', len(payload))+payload:
                        server_end.sendall(bytes([byte]))
            except Exception as error:
                errors.append(error)
        thread = threading.Thread(target=peer)
        thread.start()
        for request, expected in zip(requests, replies):
            self.assertEqual(expected, client.exchange(request))
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual([], errors)
        self.assertEqual(requests, received)
        self.assertNotIn('response', received[-1])

    def test_oversized_message_is_rejected_before_payload_allocation(self):
        client_end, server_end = socket.socketpair()
        self.addCleanup(client_end.close)
        self.addCleanup(server_end.close)
        server_end.sendall(struct.pack('@I', 2**30))
        client = Client('unused')
        client.socket = client_end
        with self.assertRaises(ValueError):
            client.exchange({'type': 'cancel_session'})

    def test_passwordless_pam_still_requires_sign_in(self):
        from login import Login
        app = Login(demo=True)
        app.field, app.entry, app.placeholder, app.start_session = Mock(), Mock(), Mock(), Mock()
        app.auth_response({'type': 'success'})
        app.start_session.assert_not_called()
        app.field.set_visible.assert_called_once_with(True)
        app.entry.set_editable.assert_called_once_with(False)
        app.confirmed = True
        app.auth_response({'type': 'success'})
        app.start_session.assert_called_once()

    def test_authentication_failure_cancels_before_retry(self):
        from login import Login
        app = Login(demo=True)
        app.entry, app.message, app.request = Mock(), Mock(), Mock()
        app.auth_response({'type': 'error', 'error_type': 'auth_error', 'description': 'Failure'})
        self.assertEqual('create', app.stage)
        self.assertEqual({'type': 'cancel_session'}, app.request.call_args.args[0])
        app.entry.set_text.assert_called_once_with('')

    def test_login_loads_wallpaper_surface_and_falls_back_when_missing(self):
        from login import Login
        app = Login(demo=True)
        self.assertIsNotNone(app.background_surface)
        self.assertIsNone(Login._load_background(Path('/nonexistent/kanso-login.png')))

    def test_prepare_selection_tolerates_unwritable_cache_dir(self):
        # Regression: on a fresh install /var/lib/regreet does not exist and
        # /var/lib is root-owned, so the greeter (running as user greeter)
        # crashed with PermissionError before the login screen appeared.
        # The remembered-selection cache is best-effort and must not raise.
        import tempfile
        from launch import prepare_selection
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / 'not-a-directory'
            blocker.write_text('x')
            cache = blocker / 'regreet' / 'state.toml'
            prepare_selection(cache, {'Hyprland'}, ['kanso'])  # must not raise
            good = Path(tmp) / 'regreet' / 'state.toml'
            prepare_selection(good, {'Hyprland'}, ['kanso'])
            self.assertIn('last_user = "kanso"', good.read_text())


if __name__ == '__main__':
    unittest.main()
