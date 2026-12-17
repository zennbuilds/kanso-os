"""Native key dispatch wrapper IPC and standalone binary fallback."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from gi.repository import GLib

ROOT = Path(__file__).resolve().parents[1]


class FeedbackDispatchTests(unittest.TestCase):
    def test_native_entry_sends_valid_ipc_and_falls_back_to_kanso_shell(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            home = directory / 'home'
            home.mkdir()
            native_log, fallback_log = directory / 'ipc', directory / 'fallback'
            for name, content in {
                'gapplication': '#!/bin/sh\nprintf "%s\\n" "$@" > "$IPC_LOG"\nexit "$IPC_RESULT"\n',
                'kanso-shell': '#!/bin/sh\nprintf "%s\\n" "$@" > "$FALLBACK_LOG"\n',
            }.items():
                path = directory / name
                path.write_text(content)
                path.chmod(0o755)
            env = {
                **os.environ,
                'HOME': str(home),
                'PATH': str(directory),
                'IPC_LOG': str(native_log),
                'FALLBACK_LOG': str(fallback_log),
                'IPC_RESULT': '0',
            }
            command = ['/bin/sh', str(ROOT / 'scripts/shell_feedback.sh'), 'output', 'up', '--limit']
            subprocess.run(command, env=env, check=True)
            self.assertFalse(fallback_log.exists())
            args = native_log.read_text().splitlines()
            self.assertEqual(args[:3], ['action', 'org.kanso_os.Shell', 'feedback-command'])
            payload = GLib.Variant.parse(GLib.VariantType.new('s'), args[3], None, None)
            self.assertEqual(
                json.loads(payload.get_string()),
                {'device': 'output', 'action': 'up', 'limit': True},
            )

            env['IPC_RESULT'] = '1'
            subprocess.run(command, env=env, check=True)
            fallback_args = fallback_log.read_text().splitlines()
            self.assertEqual(fallback_args[0], '--feedback-command')
            self.assertEqual(
                json.loads(fallback_args[1]),
                {'device': 'output', 'action': 'up', 'limit': True},
            )

            subprocess.run(['/bin/sh', str(ROOT / 'scripts/shell_feedback.sh'), '--demo'], env=env, check=True)
            self.assertEqual(fallback_log.read_text().splitlines(), ['--feedback-demo'])


if __name__ == '__main__':
    unittest.main()
