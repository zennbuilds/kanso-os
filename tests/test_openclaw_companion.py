"""Tests for Core Plugins, pinned OpenClaw installer/runtime, Kanso OS MCP, and voice pipeline."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import agent_skills
import cloud_audio
import companion_kokoro
import companion_voice
import companion_voice_config
import core_plugins
import openclaw_install
import openclaw_runtime
import kanso_desktop_mcp
from settings_backend import Backend, Preferences
from settings_schema import CURRENT_SCHEMA, migrate


class ManifestTests(unittest.TestCase):
    def test_openclaw_kokoro_phonon_manifests_pin_sha256_and_licenses(self):
        oc = openclaw_install.manifest()
        self.assertEqual(oc['license'], 'MIT')
        self.assertEqual(len(oc['archive']['sha256']), 64)
        self.assertEqual(len(oc['notice']['sha256']), 64)
        self.assertEqual(oc['dependencies'], ['nodejs', 'npm'])
        self.assertGreaterEqual(oc['node_min_major'], 24)

        kokoro = companion_kokoro.manifest()
        self.assertEqual(kokoro['license'], 'Apache-2.0')
        self.assertIn('kokoro-v1_0.pth', kokoro['files'])
        self.assertEqual(len(kokoro['english']['sha256']), 64)

        phonon = companion_voice.manifest()
        self.assertEqual(phonon['license'], 'Apache-2.0')
        self.assertIn('model.q8.gguf', phonon['files'])

    def test_kanso_os_skill_passes_portable_skill_validation(self):
        validated = agent_skills.validate(ROOT / '.agents/skills/kanso-os')
        self.assertEqual(validated.name, 'kanso-os')


class OpenClawInstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'openclaw-root'
        self.pin = openclaw_install.manifest()

    def _fake_download(self, artifact, target, max_bytes=250_000_000):
        target.write_bytes(b'fixture-archive-bytes' if 'tgz' in artifact['url'] else b'MIT License\n')

    def _fake_npm_install(self, archive, payload):
        pkg = payload / 'node_modules/openclaw'
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / 'openclaw.mjs').write_text('console.log("openclaw");\n', encoding='utf-8')
        (pkg / 'package.json').write_text(json.dumps({'name': 'openclaw', 'version': self.pin['version']}), encoding='utf-8')

    def test_install_verifies_receipt_detects_tampering_and_removes_cleanly(self):
        version_ok = MagicMock(returncode=0, stdout=f"openclaw {self.pin['version']}\n", stderr='')
        with patch.object(openclaw_install, 'check_dependencies'), \
             patch.object(openclaw_install, 'download', side_effect=self._fake_download), \
             patch.object(openclaw_install, '_install_from_archive', side_effect=self._fake_npm_install), \
             patch('openclaw_install.subprocess.run', return_value=version_ok):
            first = openclaw_install.install(self.root)
            self.assertEqual(first, {'version': self.pin['version'], 'result': 'installed'})
            second = openclaw_install.install(self.root)
            self.assertEqual(second, {'version': self.pin['version'], 'result': 'already-installed'})

        entry = openclaw_install.installed_entrypoint(self.root)
        self.assertTrue(entry.is_file())
        self.assertEqual((self.root / 'receipt.json').stat().st_mode & 0o777, 0o600)

        # Tampering with an owned file must be rejected!
        original_bytes = entry.read_bytes()
        entry.write_text('// tampered\n', encoding='utf-8')
        with self.assertRaisesRegex(openclaw_install.OpenClawError, 'missing or changed'):
            openclaw_install.installed_entrypoint(self.root)
        with self.assertRaisesRegex(openclaw_install.OpenClawError, 'missing or changed'):
            openclaw_install.remove(self.root)

        # Restoring exact owned bytes permits clean removal.
        entry.write_bytes(original_bytes)
        removed = openclaw_install.remove(self.root)
        self.assertEqual(removed['result'], 'removed')
        self.assertEqual(removed['version'], self.pin['version'])
        self.assertFalse((self.root / 'receipt.json').exists())

    def test_user_pin_override_installs_and_remove_restores_repo_pin(self):
        override = {
            **self.pin,
            'version': '2026.12.10',
            'tag': 'v2026.12.10',
            'revision': '',
            'archive': {**self.pin['archive'], 'url': 'https://registry.npmjs.org/openclaw/-/openclaw-2026.12.10.tgz'},
        }
        version_ok = MagicMock(returncode=0, stdout='openclaw 2026.12.10\n', stderr='')
        with patch.object(openclaw_install, 'check_dependencies'), \
             patch.object(openclaw_install, 'download', side_effect=self._fake_download), \
             patch.object(openclaw_install, '_install_from_archive', side_effect=self._fake_npm_install), \
             patch('openclaw_install.subprocess.run', return_value=version_ok):
            result = openclaw_install.install(self.root, pin=override)
        self.assertEqual(result, {'version': '2026.12.10', 'result': 'installed'})
        # Without the recorded override the receipt no longer matches the repo pin.
        with self.assertRaisesRegex(openclaw_install.OpenClawError, 'needs an update'):
            openclaw_install.installed_entrypoint(self.root)
        openclaw_install.write_user_pin(override, root=self.root)
        self.assertEqual(openclaw_install.manifest(self.root)['version'], '2026.12.10')
        self.assertTrue(openclaw_install.installed_entrypoint(self.root).is_file())
        removed = openclaw_install.remove(self.root)
        self.assertEqual(removed['result'], 'removed')
        self.assertFalse((self.root / 'pin.json').exists())
        self.assertEqual(openclaw_install.manifest(self.root)['version'], self.pin['version'])

    def test_update_prunes_superseded_versions_and_sweeps_stale_stages(self):
        override = {
            **self.pin,
            'version': '2026.12.10',
            'tag': 'v2026.12.10',
            'revision': '',
            'archive': {**self.pin['archive'], 'url': 'https://registry.npmjs.org/openclaw/-/openclaw-2026.12.10.tgz'},
        }
        v1_ok = MagicMock(returncode=0, stdout=f"openclaw {self.pin['version']}\n", stderr='')
        v2_ok = MagicMock(returncode=0, stdout='openclaw 2026.12.10\n', stderr='')
        with patch.object(openclaw_install, 'check_dependencies'), \
             patch.object(openclaw_install, 'download', side_effect=self._fake_download), \
             patch.object(openclaw_install, '_install_from_archive', side_effect=self._fake_npm_install):
            with patch('openclaw_install.subprocess.run', return_value=v1_ok):
                openclaw_install.install(self.root)
            stale_stage = self.root / '.install-crashed123'
            stale_stage.mkdir()
            (stale_stage / 'partial.tgz').write_bytes(b'junk')
            with patch('openclaw_install.subprocess.run', return_value=v2_ok):
                openclaw_install.install(self.root, pin=override)

        self.assertFalse(stale_stage.exists(), 'Orphaned .install-* stage dir must be swept under lock')
        self.assertFalse((self.root / self.pin['version']).exists(), 'Old OpenClaw version dir must be pruned')
        self.assertTrue((self.root / '2026.12.10').is_dir())
        receipt = openclaw_install.read_receipt(self.root)
        self.assertEqual(receipt['version'], '2026.12.10')
        self.assertTrue(all(k.startswith('2026.12.10/') for k in receipt['files']))

    def test_legacy_cleanup_removes_only_legacy_runtime_tree(self):
        home = self.root.parent / 'legacy-home'
        legacy_runtime = home / '.local/share/zen-desktop/openclaw/2026.11.6'
        legacy_runtime.mkdir(parents=True)
        (legacy_runtime / 'openclaw.mjs').write_text('duplicate\n', encoding='utf-8')
        legacy_state = home / '.local/state/zen-desktop/openclaw/workspace'
        legacy_state.mkdir(parents=True)
        (legacy_state / 'SOUL.md').write_text('keep me\n', encoding='utf-8')
        removed = openclaw_install._remove_legacy_installs(home)
        self.assertEqual(removed, [str(home / '.local/share/zen-desktop/openclaw')])
        self.assertFalse((home / '.local/share/zen-desktop/openclaw').exists())
        self.assertTrue((legacy_state / 'SOUL.md').is_file())

    def test_download_rejects_sha256_mismatch(self):
        target = self.root / 'bad.tgz'
        self.root.mkdir(parents=True)

        class FakeResp:
            def __init__(self, data):
                self._data = [data, b'']
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, _n):
                return self._data.pop(0)

        artifact = {'url': 'https://example.invalid/openclaw.tgz', 'sha256': '0' * 64, 'size': 5}
        with patch('openclaw_install.urllib.request.urlopen', return_value=FakeResp(b'hello')):
            with self.assertRaisesRegex(openclaw_install.OpenClawError, 'SHA-256'):
                openclaw_install.download(artifact, target)

    def test_private_directory_rejects_symlink(self):
        link = self.root.parent / 'linked'
        link.symlink_to('/tmp')
        with self.assertRaisesRegex(openclaw_install.OpenClawError, 'linked private directory'):
            openclaw_install.private_directory(link)


class OpenClawRuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / 'home'
        self.home.mkdir()
        self.state = self.home / '.local/state/kanso/openclaw'

    def test_sync_workspace_seeds_preserves_user_edits_and_syncs_static_skills(self):
        ws = openclaw_runtime.sync_workspace(
            preferences={'name': 'Mochi', 'personality': 'playful'},
            state_dir=self.state,
        )
        self.assertIn('Mochi', (ws / 'SOUL.md').read_text(encoding='utf-8'))
        self.assertIn('Playful', (ws / 'IDENTITY.md').read_text(encoding='utf-8'))
        self.assertTrue((ws / 'USER.md').is_file())
        self.assertTrue((ws / 'MEMORY.md').is_file())
        self.assertTrue((ws / 'skills/kanso-os/SKILL.md').is_file())
        self.assertEqual((ws / 'skills/kanso-os/SKILL.md').stat().st_mode & 0o777, 0o444)

        # User customizations to SOUL.md, USER.md, MEMORY.md, and custom skills must survive resync!
        (ws / 'SOUL.md').write_text('# Custom Soul\nKeep me.\n', encoding='utf-8')
        (ws / 'USER.md').write_text('# User\nPrefers Helix.\n', encoding='utf-8')
        (ws / 'MEMORY.md').write_text('# Memory\nRemembered fact.\n', encoding='utf-8')
        custom_skill = ws / 'skills/my-custom-skill'
        custom_skill.mkdir(parents=True)
        (custom_skill / 'SKILL.md').write_text('# Mine\n', encoding='utf-8')

        openclaw_runtime.sync_workspace(
            preferences={'name': 'Nova', 'personality': 'concise'},
            state_dir=self.state,
        )
        self.assertEqual((ws / 'SOUL.md').read_text(encoding='utf-8'), '# Custom Soul\nKeep me.\n')
        self.assertIn('Prefers Helix.', (ws / 'USER.md').read_text(encoding='utf-8'))
        self.assertIn('Nova', (ws / 'IDENTITY.md').read_text(encoding='utf-8'))
        self.assertIn('Concise', (ws / 'IDENTITY.md').read_text(encoding='utf-8'))
        self.assertTrue((custom_skill / 'SKILL.md').is_file())

        # Clear memory removes MEMORY.md entries & daily dir but preserves SOUL.md and USER.md.
        daily = ws / 'memory'
        daily.mkdir()
        (daily / '2026-11-19.md').write_text('daily note\n', encoding='utf-8')
        openclaw_runtime.clear_memory(self.state)
        self.assertFalse(daily.exists())
        self.assertNotIn('Remembered fact.', (ws / 'MEMORY.md').read_text(encoding='utf-8'))
        self.assertIn('Prefers Helix.', (ws / 'USER.md').read_text(encoding='utf-8'))

        # Explicit reset_persona restores default SOUL.md.
        openclaw_runtime.reset_persona({'name': 'Nova', 'personality': 'concise'}, state_dir=self.state)
        self.assertIn('Nova', (ws / 'SOUL.md').read_text(encoding='utf-8'))

    def test_sync_config_preserves_user_models_enforces_loopback_and_wires_mcps(self):
        self.state.mkdir(parents=True)
        (self.state / 'openclaw.json').write_text(
            json.dumps({
                'models': {'primary': 'openai/gpt-5'},
                'channels': {'custom': True},
                'skills': {'allowAutoInstall': False},
            }),
            encoding='utf-8',
        )
        cfg = openclaw_runtime.sync_config(
            preferences={'name': 'Mochi', 'personality': 'playful'},
            state_dir=self.state,
            home=self.home,
            include_cua=False,
        )
        self.assertEqual(cfg['models']['primary'], 'openai/gpt-5')
        self.assertEqual(cfg['channels']['custom'], True)
        self.assertNotIn('skills', cfg)
        self.assertEqual(cfg['gateway']['bind'], 'loopback')
        self.assertTrue(cfg['gateway']['http']['endpoints']['chatCompletions']['enabled'])
        self.assertIn('kanso-os', cfg['mcp']['servers'])
        self.assertNotIn('desktop-cua', cfg['mcp']['servers'])
        self.assertEqual((self.state / 'gateway-token').stat().st_mode & 0o777, 0o600)

        cfg_cua = openclaw_runtime.sync_config(
            preferences={'name': 'Mochi', 'personality': 'playful'},
            state_dir=self.state,
            home=self.home,
            include_cua=True,
        )
        self.assertIn('desktop-cua', cfg_cua['mcp']['servers'])

    def test_session_keys_are_persisted_and_validated(self):
        key1 = openclaw_runtime.get_session_key(self.state)
        self.assertTrue(key1.startswith('agent:main:co-'))
        self.assertEqual(openclaw_runtime.get_session_key(self.state), key1)
        key2 = openclaw_runtime.new_session_key(self.state)
        self.assertNotEqual(key1, key2)
        self.assertFalse(openclaw_runtime._valid_session_key('agent:main:subagent:bad'))
        self.assertFalse(openclaw_runtime._valid_session_key('agent:main:cron:bad'))

    def test_ensure_user_service_auto_provisions_unit_cli_and_desktop_entry(self):
        openclaw_runtime.ensure_user_service(home=self.home, repo=ROOT)
        unit = self.home / '.config/systemd/user/kanso-openclaw-gateway.service'
        cli = self.home / '.local/bin/kanso-openclaw'
        desktop = self.home / '.local/share/applications/openclaw.desktop'
        icon = self.home / '.local/share/icons/hicolor/scalable/apps/openclaw.svg'
        self.assertTrue(unit.is_file())
        self.assertIn('openclaw_runtime.py', unit.read_text(encoding='utf-8'))
        self.assertTrue(cli.is_file())
        self.assertTrue(os.access(cli, os.X_OK))
        self.assertTrue(desktop.is_file())
        self.assertTrue(icon.is_file())
        desktop_text = desktop.read_text(encoding='utf-8')
        self.assertIn('Name=OpenClaw', desktop_text)
        self.assertIn('kanso-openclaw app', desktop_text)
        self.assertIn('openclaw.svg', desktop_text)
        self.assertIn('StartupWMClass=ai.openclaw.Desktop', desktop_text)
        self.assertNotIn('zen', desktop.name.casefold())
        self.assertNotIn('kanso-openclaw tui', desktop_text)
        self.assertEqual(openclaw_runtime.setup_error(self.home), '')
        openclaw_runtime.remove_user_desktop_entry(home=self.home)
        self.assertFalse(desktop.exists())
        self.assertFalse(icon.exists())

    def test_open_control_ui_launches_native_desktop_app_when_webkit_available(self):
        launched = []
        with (
            patch.object(openclaw_runtime, 'installed_entrypoint', return_value=Path('/tmp/openclaw.mjs')),
            patch.object(openclaw_runtime, 'ensure_user_service'),
            patch.object(openclaw_runtime, 'sync_config'),
            patch.object(openclaw_runtime, '_has_webkit_desktop_app', return_value=True),
            patch('desktop_launch.launch', side_effect=lambda argv, **kw: launched.append(argv)),
        ):
            openclaw_runtime.open_control_ui('agent:main:test')
        self.assertEqual(len(launched), 1)
        self.assertTrue(launched[0][1].endswith('scripts/openclaw_app.py'))
        self.assertEqual(launched[0][2:], ['--session', 'agent:main:test'])

        # Ensure private webview dirs helper works without missing attributes.
        import importlib.util
        spec = importlib.util.spec_from_file_location('openclaw_app_mod', ROOT / 'scripts/openclaw_app.py')
        self.assertIsNotNone(spec)
        with patch.object(openclaw_runtime, 'state_root', return_value=self.state):
            res = subprocess.run(
                [
                    sys.executable,
                    '-c',
                    f'import sys; sys.path.insert(0, {str(ROOT / "scripts")!r}); '
                    f'from pathlib import Path; import openclaw_runtime, openclaw_app; '
                    f'openclaw_runtime.state_root = lambda home=None: Path({str(self.state)!r}); '
                    f'd, c = openclaw_app._webview_data_dirs(); '
                    f'assert d.is_dir() and c.is_dir()',
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_open_web_ui_starts_gateway_when_needed_and_launches_browser(self):
        launched = []
        with (
            patch.object(openclaw_runtime, 'installed_entrypoint', return_value=Path('/tmp/openclaw.mjs')),
            patch.object(openclaw_runtime, 'ensure_user_service'),
            patch.object(openclaw_runtime, 'sync_config'),
            patch.object(openclaw_runtime, 'read_port', return_value=18789),
            patch.object(openclaw_runtime, 'read_gateway_token', return_value='tok'),
            patch.object(openclaw_runtime, 'probe_gateway', return_value=False) as probe_mock,
            patch.object(openclaw_runtime, 'start_gateway') as start_mock,
            patch.object(
                openclaw_runtime,
                '_dashboard_browser_url',
                return_value='http://127.0.0.1:18789/openclaw/?session=agent:main:test#bootstrapToken=abc',
            ),
            patch('shutil.which', side_effect=lambda cmd: '/usr/bin/xdg-open' if cmd == 'xdg-open' else None),
            patch('desktop_launch.launch', side_effect=lambda argv, **kw: launched.append(argv)),
        ):
            openclaw_runtime.open_web_ui('agent:main:test')
        probe_mock.assert_called_once_with(18789, 'tok')
        start_mock.assert_called_once_with(wait_ready=True)
        self.assertEqual(
            launched,
            [['xdg-open', 'http://127.0.0.1:18789/openclaw/?session=agent:main:test#bootstrapToken=abc']],
        )

    def test_serve_never_seeds_exec_policy_before_gateway_start(self):
        # Regression: seeding spawned ~45 cold Node CLIs inside serve() and
        # delayed first gateway starts by minutes. Seeding is install-time.
        entry = self.home / 'openclaw.mjs'
        exec_calls: list[tuple] = []
        with (
            patch.object(openclaw_runtime, 'installed_entrypoint', return_value=entry),
            patch.object(openclaw_runtime, 'sync_config'),
            patch.object(openclaw_runtime, 'ensure_cautious_exec_policy') as seed_mock,
            patch.object(openclaw_runtime, 'read_port', return_value=18789),
            patch.object(openclaw_runtime, 'runtime_env', return_value={}),
            patch.object(openclaw_runtime.os, 'execvpe', side_effect=lambda *a: exec_calls.append(a)),
        ):
            openclaw_runtime.serve()
        seed_mock.assert_not_called()
        self.assertEqual(exec_calls[0][1], ['node', str(entry), 'gateway', '--port', '18789', '--bind', 'loopback'])

    def test_ensure_cautious_exec_policy_seeds_marker_once(self):
        entry = self.home / 'openclaw.mjs'
        calls: list[list[str]] = []

        def fake_run(argv, **_kw):
            calls.append(list(argv))
            return MagicMock(returncode=0, stdout='', stderr='')

        with (
            patch.object(openclaw_runtime, 'installed_entrypoint', return_value=entry),
            patch.object(openclaw_runtime, 'runtime_env', return_value={}),
            patch.object(openclaw_runtime.subprocess, 'run', side_effect=fake_run),
            patch.object(openclaw_runtime.shutil, 'which', side_effect=lambda name: f'/usr/bin/{name}'),
        ):
            self.assertTrue(openclaw_runtime.ensure_cautious_exec_policy(state_dir=self.state, home=self.home))
            seeded = len(calls)
            self.assertEqual(calls[0], ['node', str(entry), 'exec-policy', 'preset', 'cautious'])
            adds = [c for c in calls if 'allowlist' in c]
            self.assertGreaterEqual(len(adds), 20)
            self.assertEqual(seeded, 1 + len(adds))
            # Marker short-circuits later calls.
            self.assertFalse(openclaw_runtime.ensure_cautious_exec_policy(state_dir=self.state, home=self.home))
            self.assertEqual(len(calls), seeded)

    def test_companion_engine_summary_points_to_store_and_store_launcher(self):
        import settings_companion

        oc = {'installed': False, 'version': '2026.11.6', 'port': 18789}
        title, detail = settings_companion._engine_summary(oc)
        self.assertEqual(title, 'OpenClaw not installed')
        self.assertIn('Kanso Store', detail)

        launched: list[list[str]] = []
        with (
            patch('shutil.which', return_value='/usr/bin/kanso-store'),
            patch('desktop_launch.launch', side_effect=lambda argv, **kw: launched.append(argv)),
        ):
            self.assertTrue(settings_companion._open_store_openclaw())
        self.assertEqual(launched, [['/usr/bin/kanso-store', '--view', 'apps', '--install', 'openclaw:cli']])

    def test_list_and_set_default_model(self):
        cfg = openclaw_runtime.config_path(self.state)
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({'agents': {'defaults': {'model': 'google/gemini-4-hydrogen'}}}), encoding='utf-8')
        fake_list = MagicMock(
            returncode=0,
            stdout=json.dumps(
                {
                    'models': [
                        {'key': 'google/gemini-4-hydrogen', 'name': 'Gemini 4 Hydrogen', 'available': True, 'tags': ['default']},
                        {'key': 'google/gemini-3.5-flash-lite', 'name': 'Gemini 3.5 Flash Lite', 'available': True, 'tags': []},
                        {'key': 'disabled/model', 'name': 'Unavailable', 'available': False, 'tags': []},
                    ]
                }
            ),
            stderr='',
        )
        fake_set = MagicMock(returncode=0, stdout='', stderr='')
        fake_home = self.state.parent
        fake_entry = fake_home / 'openclaw.mjs'
        with (
            patch.object(openclaw_runtime, 'installed_entrypoint', return_value=fake_entry) as entry_mock,
            patch.object(openclaw_runtime.subprocess, 'run', side_effect=[fake_list, fake_set]) as run_mock,
        ):
            info = openclaw_runtime.list_models(state_dir=self.state, home=fake_home)
            self.assertEqual(info['default'], 'google/gemini-4-hydrogen')
            self.assertEqual([m['key'] for m in info['models']], ['google/gemini-4-hydrogen', 'google/gemini-3.5-flash-lite'])
            updated = openclaw_runtime.set_default_model('google/gemini-3.5-flash-lite', state_dir=self.state, home=fake_home)
            self.assertEqual(updated, 'google/gemini-3.5-flash-lite')
        self.assertEqual(entry_mock.call_count, 2)
        self.assertEqual(run_mock.call_args_list[1].args[0], ['node', str(fake_entry), 'models', 'set', 'google/gemini-3.5-flash-lite'])
        with self.assertRaises(openclaw_runtime.OpenClawError):
            openclaw_runtime.set_default_model('bad model with spaces', state_dir=self.state, home=fake_home)


class KansoDesktopMcpTests(unittest.TestCase):
    def _mock_backend(self):
        backend = MagicMock()
        state = {'volume': 45, 'mute': False, 'brightness': 70, 'dnd': False, 'theme': 'sea_glass', 'mode': 'dark'}

        def sound():
            return {'outputs': [{'id': 'sink-1', 'name': 'Speakers', 'default': True, 'volume': state['volume'], 'mute': state['mute']}]}

        def audio_change(_kind, op, _target, value):
            state[op] = value

        def brightness_change(value):
            state['brightness'] = value

        def dnd_change(value):
            state['dnd'] = value

        def theme_change(theme, mode):
            state['theme'] = theme
            state['mode'] = mode

        backend.sound.side_effect = sound
        backend.audio_change.side_effect = audio_change
        backend.displays.side_effect = lambda: {'brightness': state['brightness']}
        backend.brightness_change.side_effect = brightness_change
        backend.notifications.side_effect = lambda: {'dnd': state['dnd']}
        backend.dnd_change.side_effect = dnd_change
        backend.appearance.side_effect = lambda: {'theme': state['theme'], 'mode': state['mode']}
        backend.theme_change.side_effect = theme_change
        backend.power.return_value = {'profile': 'balanced'}
        return backend

    def test_jsonrpc_handshake_list_and_verified_controls(self):
        backend = self._mock_backend()
        init = kanso_desktop_mcp.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-03-26'}})
        self.assertEqual(init['result']['serverInfo']['name'], 'kanso-os')
        self.assertIsNone(kanso_desktop_mcp.handle_message({'jsonrpc': '2.0', 'method': 'notifications/initialized'}))

        listed = kanso_desktop_mcp.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        names = {t['name'] for t in listed['result']['tools']}
        self.assertTrue({'find_applications', 'open_application', 'open_settings', 'read_desktop_controls',
                         'set_output_volume', 'set_output_mute', 'set_brightness', 'set_do_not_disturb',
                         'set_theme_mode', 'list_plugins', 'run_plugin_action', 'desktop_state'} <= names)

        vol = kanso_desktop_mcp.handle_message(
            {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'set_output_volume', 'arguments': {'percent': 30}}},
            backend=backend,
        )
        self.assertFalse(vol['result']['isError'])
        self.assertEqual(json.loads(vol['result']['content'][0]['text'])['volume'], 30)

        dnd = kanso_desktop_mcp.handle_message(
            {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'set_do_not_disturb', 'arguments': {'enabled': True}}},
            backend=backend,
        )
        self.assertFalse(dnd['result']['isError'])
        self.assertTrue(json.loads(dnd['result']['content'][0]['text'])['do_not_disturb'])

        mode = kanso_desktop_mcp.handle_message(
            {'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call', 'params': {'name': 'set_theme_mode', 'arguments': {'mode': 'light'}}},
            backend=backend,
        )
        self.assertFalse(mode['result']['isError'])
        self.assertEqual(json.loads(mode['result']['content'][0]['text'])['mode'], 'light')

    def test_desktop_state_returns_active_window(self):
        fake_proc = MagicMock(stdout=json.dumps({'class': 'kitty', 'title': 'Terminal', 'workspace': {'id': 2}}))
        with patch('kanso_desktop_mcp.subprocess.run', return_value=fake_proc):
            allowed = kanso_desktop_mcp.handle_message(
                {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'desktop_state', 'arguments': {}}},
            )
        self.assertFalse(allowed['result']['isError'])
        self.assertEqual(json.loads(allowed['result']['content'][0]['text'])['class'], 'kitty')


class CorePluginsAndSchemaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / 'repo'
        (self.repo / 'settings').mkdir(parents=True)
        for name in ('defaults.json', 'preferences.json'):
            shutil.copy(ROOT / 'settings/defaults.json', self.repo / 'settings' / name)

    def test_core_plugin_defaults_and_hidden_pages(self):
        self.assertFalse(core_plugins.DEFAULTS['companion'])
        self.assertNotIn('agent_access', core_plugins.DEFAULTS)
        self.assertTrue(core_plugins.DEFAULTS['speech'])
        hidden = core_plugins.hidden_pages({'core_plugins': core_plugins.DEFAULTS})
        self.assertEqual(hidden, {'companion', 'agent_access'})

    def test_schema_twelve_migration_preserves_enabled_companion_and_is_idempotent(self):
        legacy = {
            'schema_version': 12,
            'companion': {'enabled': True, 'name': 'Pip', 'personality': 'calm'},
            'shell': {'style': 'sea_glass', 'status_led': True},
            'unknown_keep': {'x': 1},
        }
        migrated = migrate(legacy)
        self.assertEqual(migrated['schema_version'], CURRENT_SCHEMA)
        self.assertTrue(migrated['core_plugins']['companion'])
        self.assertNotIn('agent_access', migrated['core_plugins'])
        self.assertTrue(migrated['core_plugins']['speech'])
        self.assertFalse(migrated['companion']['spoken_replies'])
        self.assertEqual(migrated['companion']['name'], 'Pip')
        self.assertEqual(migrated['unknown_keep'], {'x': 1})
        self.assertEqual(migrate(migrated), migrated)

    def test_backend_core_plugin_change_syncs_companion_enabled(self):
        backend = Backend()
        backend.preferences = Preferences(self.root / 'state', self.repo)
        with patch('core_plugins.apply_side_effects') as side_effects:
            backend.core_plugin_change('companion', True)
            side_effects.assert_called_once_with('companion', True)
        prefs = backend.preferences.read()
        self.assertTrue(prefs['core_plugins']['companion'])
        self.assertTrue(prefs['companion']['enabled'])

        with patch('core_plugins.apply_side_effects') as side_effects:
            backend.core_plugin_change('companion', False)
            side_effects.assert_called_once_with('companion', False)
        prefs = backend.preferences.read()
        self.assertFalse(prefs['core_plugins']['companion'])
        self.assertFalse(prefs['companion']['enabled'])


class VoiceConfigTests(unittest.TestCase):
    def test_private_voice_config_and_secrets_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'voice.json'
            sec_path = Path(tmp) / 'secrets.json'
            saved = companion_voice_config.save_output({'output_provider': 'local', 'output_model': 'kokoro', 'output_voice': 'bf_emma'}, path=cfg_path)
            self.assertEqual(saved['output_voice'], 'bf_emma')
            self.assertEqual(cfg_path.stat().st_mode & 0o777, 0o600)

            companion_voice_config.save_key('openai', 'sk-fixture-123', path=sec_path)
            companion_voice_config.save_key('groq', 'gsk-fixture-456', path=sec_path)
            self.assertEqual(sec_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(companion_voice_config.read_key('openai', path=sec_path), 'sk-fixture-123')
            self.assertEqual(companion_voice_config.read_key('groq', path=sec_path), 'gsk-fixture-456')
            req = cloud_audio.speech_request('Hello world', {'output_provider': 'groq'}, 'gsk-fixture-456')
            self.assertEqual(req.full_url, 'https://api.groq.com/openai/v1/audio/speech')
            self.assertIn(b'canopylabs/orpheus-v1-english', req.data)
            companion_voice_config.save_key('openai', '', path=sec_path)
            with patch.dict(os.environ, {'OPENAI_API_KEY': ''}, clear=False), patch('speech_to_text.resolve_api_key', return_value=''):
                self.assertEqual(companion_voice_config.read_key('openai', path=sec_path), '')

            with self.assertRaises(ValueError):
                cloud_audio.output_settings({'output_provider': 'invalid'})

    def test_kokoro_bundled_voices_match_manifest_and_phonon_single_voice(self):
        kokoro_manifest = companion_kokoro.manifest()
        manifest_voices = {
            Path(name).stem
            for name in kokoro_manifest['files']
            if name.startswith('voices/') and name.endswith('.pt')
        }
        self.assertEqual(manifest_voices, {'af_heart', 'af_bella', 'am_michael', 'bf_emma'})
        self.assertEqual(cloud_audio.KOKORO_VOICES, manifest_voices)
        self.assertEqual({vid for vid, _lbl in cloud_audio.KOKORO_VOICE_LABELS}, manifest_voices)

        phonon_manifest = companion_voice.manifest()
        self.assertIn('default-voice.safetensors', phonon_manifest['files'])
        phonon_cfg = cloud_audio.output_settings({'output_provider': 'local', 'output_model': 'phonon', 'output_voice': 'af_heart'})
        self.assertEqual(phonon_cfg, {'output_provider': 'local', 'output_model': 'phonon', 'output_voice': ''})

    def test_endpoint_spec_parsing_formatting_and_suggestion_filtering(self):
        self.assertEqual(
            cloud_audio.parse_endpoint_spec('openai / gpt-4o-mini-tts'),
            {
                'output_provider': 'openai',
                'output_model': 'gpt-4o-mini-tts',
                'output_url': 'https://api.openai.com/v1/audio/speech',
            },
        )
        self.assertEqual(
            cloud_audio.parse_endpoint_spec('groq / canopylabs/orpheus-v1-english'),
            {
                'output_provider': 'groq',
                'output_model': 'canopylabs/orpheus-v1-english',
                'output_url': 'https://api.groq.com/openai/v1/audio/speech',
            },
        )
        self.assertEqual(
            cloud_audio.parse_endpoint_spec('https://api.openai.com/v1/audio/speech#tts-1-hd'),
            {
                'output_provider': 'openai',
                'output_model': 'tts-1-hd',
                'output_url': 'https://api.openai.com/v1/audio/speech',
            },
        )
        self.assertEqual(
            cloud_audio.parse_endpoint_spec('https://api.elevenlabs.io/v1/text-to-speech#eleven_multilingual_v2'),
            {
                'output_provider': 'elevenlabs',
                'output_model': 'eleven_multilingual_v2',
                'output_url': 'https://api.elevenlabs.io/v1/text-to-speech',
            },
        )
        self.assertEqual(
            cloud_audio.parse_endpoint_spec('google ai / gemini-2.5-flash-preview-tts'),
            {
                'output_provider': 'google',
                'output_model': 'gemini-2.5-flash-preview-tts',
                'output_url': cloud_audio.GOOGLE,
            },
        )
        self.assertEqual(
            cloud_audio.parse_endpoint_spec('http://127.0.0.1:8880/v1/audio/speech#kokoro'),
            {
                'output_provider': 'custom',
                'output_model': 'kokoro',
                'output_url': 'http://127.0.0.1:8880/v1/audio/speech',
            },
        )
        self.assertEqual(
            cloud_audio.parse_endpoint_spec('https://tts.example.com/v1/audio/speech'),
            {
                'output_provider': 'custom',
                'output_model': 'tts-1',
                'output_url': 'https://tts.example.com/v1/audio/speech',
            },
        )
        for bad in ('', 'ftp://example.com/speech', 'unknown / model', 'openai / bad model; rm -rf'):
            with self.assertRaises(ValueError):
                cloud_audio.parse_endpoint_spec(bad)

        self.assertEqual(
            cloud_audio.format_endpoint_spec({'output_provider': 'openai', 'output_model': 'gpt-4o-mini-tts'}),
            'openai / gpt-4o-mini-tts',
        )
        self.assertEqual(
            cloud_audio.format_endpoint_spec({
                'output_provider': 'custom',
                'output_model': 'kokoro',
                'output_url': 'http://127.0.0.1:8880/v1/audio/speech',
            }),
            'http://127.0.0.1:8880/v1/audio/speech#kokoro',
        )

        self.assertEqual(len(cloud_audio.filter_provider_suggestions('')), 4)
        self.assertEqual(len(cloud_audio.filter_provider_suggestions('openai / gpt-4o-mini-tts')), 4)
        self.assertEqual([p['id'] for p in cloud_audio.filter_provider_suggestions('elev')], ['elevenlabs'])
        self.assertEqual([p['id'] for p in cloud_audio.filter_provider_suggestions('gr')], ['groq'])
        self.assertEqual([p['id'] for p in cloud_audio.filter_provider_suggestions('gem')], ['google'])
        self.assertEqual(cloud_audio.filter_provider_suggestions('http://127.0.0.1:8880'), [])

    def test_poll_cloud_voices_catalog_elevenlabs_and_custom_endpoints(self):
        from urllib.error import HTTPError

        openai_res = cloud_audio.poll_cloud_voices('openai / gpt-4o-mini-tts')
        self.assertEqual(openai_res['provider'], 'openai')
        self.assertEqual(openai_res['source'], 'catalog')
        self.assertEqual(tuple(v for v, _ in openai_res['voices']), cloud_audio.OPENAI_VOICES)
        self.assertIn('OpenAI', openai_res['note'])

        groq_res = cloud_audio.poll_cloud_voices('groq / canopylabs/orpheus-v1-english')
        self.assertEqual(tuple(v for v, _ in groq_res['voices']), cloud_audio.GROQ_VOICES)
        self.assertEqual(groq_res['source'], 'catalog')

        google_res = cloud_audio.poll_cloud_voices('google / gemini-2.5-flash-preview-tts')
        self.assertEqual(tuple(v for v, _ in google_res['voices']), cloud_audio.GOOGLE_VOICES)
        self.assertEqual(google_res['source'], 'catalog')

        class FakeResp:
            def __init__(self, payload: dict):
                self._raw = json.dumps(payload).encode('utf-8')
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, _limit=-1):
                return self._raw

        # ElevenLabs requires key and polls GET /v1/voices with xi-api-key
        with patch('cloud_audio.read_key', return_value=''):
            with self.assertRaisesRegex(ValueError, 'ElevenLabs API key'):
                cloud_audio.poll_cloud_voices('elevenlabs / eleven_multilingual_v2', '')

        captured_el = {}

        class FakeOpenerEL:
            def open(self, req, timeout=0):
                captured_el['url'] = req.full_url
                captured_el['key'] = req.get_header('Xi-api-key')
                return FakeResp({'voices': [{'voice_id': 'rachel_1', 'name': 'Rachel'}, {'voice_id': 'adam_2', 'name': 'Adam'}]})

        with patch('cloud_audio.build_opener', return_value=FakeOpenerEL()):
            el_res = cloud_audio.poll_cloud_voices('https://api.elevenlabs.io/v1/text-to-speech#eleven_multilingual_v2', 'el_secret_key')
        self.assertEqual(captured_el['url'], 'https://api.elevenlabs.io/v1/voices')
        self.assertEqual(captured_el['key'], 'el_secret_key')
        self.assertEqual(el_res['source'], 'live')
        self.assertEqual(el_res['voices'], [('rachel_1', 'Rachel'), ('adam_2', 'Adam')])

        # Custom OpenAI-compatible endpoint: tries /v1/audio/voices then falls back to /v1/voices parsing `data`
        seen_urls = []

        class FakeOpenerCustom:
            def open(self, req, timeout=0):
                seen_urls.append((req.full_url, req.get_header('Authorization')))
                if req.full_url.endswith('/v1/audio/voices'):
                    raise HTTPError(req.full_url, 404, 'Not Found', {}, None)
                return FakeResp({'data': [{'id': 'af_heart', 'name': 'Heart'}, {'id': 'bf_emma', 'name': 'Emma'}]})

        with patch('cloud_audio.build_opener', return_value=FakeOpenerCustom()):
            custom_res = cloud_audio.poll_cloud_voices('http://127.0.0.1:8880/v1/audio/speech#kokoro', 'local-token')
        self.assertEqual(seen_urls[0], ('http://127.0.0.1:8880/v1/audio/voices', 'Bearer local-token'))
        self.assertEqual(seen_urls[1], ('http://127.0.0.1:8880/v1/voices', 'Bearer local-token'))
        self.assertEqual(custom_res['source'], 'live')
        self.assertEqual(custom_res['voices'], [('af_heart', 'Heart'), ('bf_emma', 'Emma')])

        # 401 on custom endpoint fails immediately with key message
        class FakeOpener401:
            def open(self, req, timeout=0):
                raise HTTPError(req.full_url, 401, 'Unauthorized', {}, None)

        with patch('cloud_audio.build_opener', return_value=FakeOpener401()):
            with self.assertRaisesRegex(ValueError, '401'):
                cloud_audio.poll_cloud_voices('https://tts.example.com/v1/audio/speech#tts-1', 'bad-key')

    def test_backward_compatible_output_settings_elevenlabs_custom_and_private_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'voice.json'
            sec_path = Path(tmp) / 'secrets.json'

            # Existing providers preserve clean 3-key backward-compatible output_settings shape
            self.assertEqual(
                cloud_audio.output_settings({'output_provider': 'openai'}),
                {'output_provider': 'openai', 'output_model': 'gpt-4o-mini-tts', 'output_voice': 'coral'},
            )
            self.assertEqual(
                cloud_audio.output_settings({'output_provider': 'google'}),
                {'output_provider': 'google', 'output_model': 'gemini-2.5-flash-preview-tts', 'output_voice': 'Kore'},
            )

            # ElevenLabs & custom endpoints round-trip and build valid requests
            el_saved = companion_voice_config.save_output(
                {'output_provider': 'elevenlabs', 'output_model': 'eleven_multilingual_v2', 'output_voice': 'rachel_1'},
                path=cfg_path,
            )
            self.assertEqual(el_saved['output_provider'], 'elevenlabs')
            el_req = cloud_audio.speech_request('Hello there', el_saved, 'el-key-123')
            self.assertEqual(el_req.full_url, 'https://api.elevenlabs.io/v1/text-to-speech/rachel_1?output_format=pcm_24000')
            self.assertEqual(el_req.get_header('Xi-api-key'), 'el-key-123')
            self.assertIn(b'eleven_multilingual_v2', el_req.data)

            custom_saved = companion_voice_config.save_output(
                {
                    'output_provider': 'custom',
                    'output_model': 'kokoro',
                    'output_voice': 'af_heart',
                    'output_url': 'http://127.0.0.1:8880/v1/audio/speech',
                },
                path=cfg_path,
            )
            self.assertEqual(custom_saved['output_url'], 'http://127.0.0.1:8880/v1/audio/speech')
            custom_req = cloud_audio.speech_request('Hello local', custom_saved, '')
            self.assertEqual(custom_req.full_url, 'http://127.0.0.1:8880/v1/audio/speech')
            self.assertIsNone(custom_req.get_header('Authorization'))

            # Switching back from custom to openai clears stale output_url
            switched = companion_voice_config.save_output({'output_provider': 'openai'}, path=cfg_path)
            self.assertNotIn('output_url', switched)

            # ElevenLabs and custom keys are stored with 0600 permissions
            companion_voice_config.save_key('elevenlabs', 'el-secret-999', path=sec_path)
            companion_voice_config.save_key('custom', 'custom-secret-888', path=sec_path)
            self.assertEqual(sec_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(companion_voice_config.read_key('elevenlabs', path=sec_path), 'el-secret-999')
            self.assertEqual(companion_voice_config.read_key('custom', path=sec_path), 'custom-secret-888')

    def test_kokoro_reuses_existing_files_into_staging_before_check(self):
        import companion_kokoro
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'kokoro'
            (root / 'venv/bin').mkdir(parents=True)
            (root / 'venv/bin/python').write_text('#!/bin/sh\n', encoding='utf-8')
            (root / 'model/voices').mkdir(parents=True)
            cfg_bytes = b'{"ok":true}'
            voice_a = b'voice-a'
            voice_b = b'voice-b'
            (root / 'model/config.json').write_bytes(cfg_bytes)
            (root / 'model/voices/af_heart.pt').write_bytes(voice_a)
            fake_spec = {
                'python': '3.12',
                'runtime': 'kokoro==0.9.4',
                'model': 'hexgrad/Kokoro-82M',
                'revision': 'abc',
                'english': {'url': 'https://example.invalid/en.whl', 'size': 4, 'sha256': hashlib.sha256(b'engl').hexdigest()},
                'files': {
                    'config.json': {'size': len(cfg_bytes), 'sha256': hashlib.sha256(cfg_bytes).hexdigest()},
                    'voices/af_heart.pt': {'size': len(voice_a), 'sha256': hashlib.sha256(voice_a).hexdigest()},
                    'voices/af_bella.pt': {'size': len(voice_b), 'sha256': hashlib.sha256(voice_b).hexdigest()},
                },
            }
            seen_staging = []

            def fake_fetch(_url, dest, item, *_args):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b'engl' if dest.name.endswith('.whl') else voice_b)
                return item['size']

            def fake_run(argv, **_kwargs):
                if '--check' in argv:
                    staging = Path(argv[2])
                    seen_staging.append(
                        (
                            (staging / 'config.json').is_file(),
                            (staging / 'voices/af_heart.pt').is_file(),
                            (staging / 'voices/af_bella.pt').is_file(),
                        )
                    )
                return MagicMock(returncode=0, stdout=b'', stderr=b'')

            with (
                patch.object(companion_kokoro, 'manifest', return_value=fake_spec),
                patch.object(companion_kokoro.shutil, 'which', return_value='/usr/bin/uv'),
                patch.object(companion_kokoro, 'fetch', side_effect=fake_fetch),
                patch.object(companion_kokoro.subprocess, 'run', side_effect=fake_run),
            ):
                res = companion_kokoro.install(root=root)
            self.assertEqual(seen_staging, [(True, True, True)])
            self.assertTrue(res['installed'])
            self.assertTrue((root / 'model/voices/af_bella.pt').is_file())

    def test_thinking_orbs_module_and_companion_validation(self):
        import companion
        import companion_avatars
        import thinking_orbs

        self.assertEqual(list(thinking_orbs.STYLES), ['ribbon', 'braid', 'wave', 'ring'])
        for style in thinking_orbs.STYLES:
            for compact in (False, True):
                dots = thinking_orbs.build_frame(style, 42.0 if compact else 64.0, 1.25, compact=compact)
                self.assertTrue(dots, f'{style} compact={compact} produced empty frame')
                zs = [d[2] for d in dots]
                self.assertEqual(zs, sorted(zs), f'{style} dots not z-sorted')
            validated = companion.validate({'thinking_orb': style})
            self.assertEqual(validated['thinking_orb'], style)

        self.assertEqual(companion.validate({})['thinking_orb'], 'ribbon')
        self.assertEqual(companion.validate({'thinking_orb': 'orbits'})['thinking_orb'], 'ribbon')
        with self.assertRaises(ValueError):
            companion.validate({'thinking_orb': 'unknown'})

        self.assertEqual(list(companion_avatars.AVATARS), ['mochi', 'mug', 'bot'])
        for avatar in companion_avatars.AVATARS:
            self.assertEqual(companion.validate({'avatar': avatar})['avatar'], avatar)
        self.assertEqual(companion.validate({})['avatar'], 'mochi')
        self.assertEqual(companion.validate({'avatar': 'neko'})['avatar'], 'mug')
        with self.assertRaises(ValueError):
            companion.validate({'avatar': 'dragon'})

        self.assertEqual(
            companion_avatars.mochi_style((0.13, 0.32, 0.84), is_cloud=True, is_light=True),
            ('white', (0.0, 0.0, 0.0)),
        )
        self.assertEqual(
            companion_avatars.mochi_style((0.48, 0.66, 1.0), is_cloud=True, is_light=False),
            ('black', (1.0, 1.0, 1.0)),
        )
        self.assertEqual(
            companion_avatars.mochi_style((0.48, 0.66, 1.0), is_air=True),
            ('white', (0.0, 0.0, 0.0)),
        )

    def test_thinking_default_round_trip_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            openclaw_runtime.sync_config(state_dir=state, home=Path(tmp), include_cua=False)
            self.assertEqual(openclaw_runtime.read_thinking_default(state_dir=state), '')

            self.assertEqual(openclaw_runtime.set_thinking_default('high', state_dir=state), 'high')
            self.assertEqual(openclaw_runtime.read_thinking_default(state_dir=state), 'high')
            cfg = json.loads((state / 'openclaw.json').read_text(encoding='utf-8'))
            self.assertEqual(cfg['agents']['defaults']['thinkingDefault'], 'high')

            self.assertEqual(openclaw_runtime.set_thinking_default('', state_dir=state), '')
            self.assertEqual(openclaw_runtime.read_thinking_default(state_dir=state), '')
            cfg_cleared = json.loads((state / 'openclaw.json').read_text(encoding='utf-8'))
            self.assertNotIn('thinkingDefault', cfg_cleared['agents']['defaults'])

            with self.assertRaises(openclaw_runtime.OpenClawError):
                openclaw_runtime.set_thinking_default('galaxy-brain', state_dir=state)

    def test_read_last_assistant_reply_from_sqlite(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            db_dir = state / 'agents/main/agent'
            db_dir.mkdir(parents=True)
            db_path = db_dir / 'openclaw-agent.sqlite'
            conn = sqlite3.connect(db_path)
            conn.execute('CREATE TABLE session_nodes (session_key TEXT PRIMARY KEY, current_session_id TEXT NOT NULL)')
            conn.execute('CREATE TABLE transcript_events (session_id TEXT NOT NULL, seq INTEGER NOT NULL, event_json TEXT, created_at INTEGER NOT NULL, message_role TEXT)')
            conn.execute('INSERT INTO session_nodes VALUES (?, ?)', ('agent:main:zen-companion-abc123', 'sess-1'))
            old_ev = {'type': 'message', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Old answer'}]}}
            new_ev = {'type': 'message', 'message': {'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': 'plan'}, {'type': 'text', 'text': 'Final clean answer'}]}}
            conn.execute('INSERT INTO transcript_events VALUES (?, ?, ?, ?, ?)', ('sess-1', 1, json.dumps(old_ev), 1000, 'assistant'))
            conn.execute('INSERT INTO transcript_events VALUES (?, ?, ?, ?, ?)', ('sess-1', 2, json.dumps(new_ev), 5000, 'assistant'))
            conn.commit()
            conn.close()

            self.assertEqual(
                openclaw_runtime.read_last_assistant_reply('agent:main:zen-companion-abc123', min_timestamp_ms=4000, state_dir=state),
                'Final clean answer',
            )
            self.assertEqual(
                openclaw_runtime.read_last_assistant_reply('agent:main:zen-companion-abc123', min_timestamp_ms=9000, state_dir=state),
                '',
            )

    def test_mcp_hydrate_desktop_env_and_enum_error_hint(self):
        import socket as sock_mod
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp)
            bus = runtime / 'bus'
            hypr_dir = runtime / 'hypr' / 'sig-live-123'
            hypr_dir.mkdir(parents=True)
            hypr_sock = hypr_dir / '.socket.sock'
            wayland_sock = runtime / 'wayland-1'

            sockets = []
            try:
                for p in (bus, hypr_sock, wayland_sock):
                    s = sock_mod.socket(sock_mod.AF_UNIX, sock_mod.SOCK_STREAM)
                    s.bind(str(p))
                    sockets.append(s)

                stripped = {
                    'HOME': tmp,
                    'PATH': '/usr/bin',
                    'XDG_RUNTIME_DIR': str(runtime),
                    'HYPRLAND_INSTANCE_SIGNATURE': 'stale-old-sig',
                }
                with mock.patch.object(
                    kanso_desktop_mcp.subprocess,
                    'run',
                    return_value=mock.Mock(
                        returncode=0,
                        stdout='WAYLAND_DISPLAY=wayland-1\nHYPRLAND_INSTANCE_SIGNATURE=sig-live-123\nXDG_CURRENT_DESKTOP=Hyprland\nDISPLAY=:0\n',
                    ),
                ):
                    hydrated = kanso_desktop_mcp.hydrate_desktop_env(stripped)

                self.assertEqual(hydrated['DBUS_SESSION_BUS_ADDRESS'], f'unix:path={bus}')
                self.assertEqual(hydrated['HYPRLAND_INSTANCE_SIGNATURE'], 'sig-live-123')
                self.assertEqual(hydrated['WAYLAND_DISPLAY'], 'wayland-1')
                self.assertEqual(hydrated['XDG_CURRENT_DESKTOP'], 'Hyprland')
                self.assertEqual(hydrated['DISPLAY'], ':0')
            finally:
                for s in sockets:
                    s.close()

        with self.assertRaises(ValueError) as ctx:
            kanso_desktop_mcp._validate_args('open_settings', {'page': 'display'})
        self.assertIn('displays', str(ctx.exception))

    def test_clean_for_speech_strips_code_blocks_and_urls(self):
        import companion_voice

        sample = (
            'Here is the [Arch Wiki](https://wiki.archlinux.org/title/Hyprland#Monitors) '
            'and <https://example.com/raw>:\n\n'
            '```bash\nhyprctl monitors\n```\n'
            '*(Your display is **eDP-1** running at 60Hz).*'
        )
        spoken = companion_voice.clean_for_speech(sample)
        self.assertNotIn('https://', spoken)
        self.assertNotIn('hyprctl monitors', spoken)
        self.assertIn('Arch Wiki', spoken)
        self.assertIn('eDP-1', spoken)

    def test_mcp_set_input_mute_and_co_session_prefix(self):
        class FakeMicBackend:
            def __init__(self):
                self.muted = False

            def sound(self):
                return {
                    'outputs': [{'id': '1', 'name': 'Speakers', 'volume': 40, 'mute': False, 'default': True}],
                    'inputs': [{'id': '9', 'name': 'Built-in Mic', 'volume': 80, 'mute': self.muted, 'default': True}],
                }

            def audio_change(self, kind, action, target, value):
                assert kind == 'source' and action == 'mute' and target == '9'
                self.muted = bool(value)

        backend = FakeMicBackend()
        res = kanso_desktop_mcp.call_tool('set_input_mute', {'muted': True}, backend=backend)
        self.assertEqual(res, {'input': 'Built-in Mic', 'volume': 80, 'muted': True})

        with tempfile.TemporaryDirectory() as tmp:
            key = openclaw_runtime.new_session_key(state_dir=Path(tmp))
            self.assertTrue(key.startswith('agent:main:co-'))
            with self.assertRaises(openclaw_runtime.OpenClawError):
                openclaw_runtime.resolve_exec_approval('ap-1', 'yolo-all', state_dir=Path(tmp))

    def test_mcp_animations_find_settings_hint_and_openclaw_bloat_trim(self):
        from unittest import mock

        class FakeAnimBackend:
            def __init__(self):
                self.anim = True

            def appearance(self):
                return {'theme': 'y2k_air', 'mode': 'dark', 'animations': self.anim}

            def animations(self, enabled):
                self.anim = bool(enabled)

        anim_backend = FakeAnimBackend()
        res = kanso_desktop_mcp.call_tool('set_animations', {'enabled': False}, backend=anim_backend)
        self.assertEqual(res, {'animations': False, 'previous': True})

        with mock.patch(
            'companion.application_actions',
            return_value=[
                {'kind': 'open_app', 'id': 'org.kanso_os.DesktopMenu.desktop', 'label': 'Kanso Settings'},
                {'kind': 'open_app', 'id': 'firefox.desktop', 'label': 'Firefox'},
            ],
        ):
            found = kanso_desktop_mcp.call_tool('find_applications', {'query': 'display settings'}, backend=anim_backend)
        self.assertEqual([a['id'] for a in found['applications']], ['firefox.desktop'])
        self.assertIn('open_settings', found.get('hint', ''))

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            cfg = openclaw_runtime.sync_config(state_dir=state, home=Path(tmp))
            self.assertEqual(cfg['tools']['exec']['backgroundMs'], openclaw_runtime.DEFAULT_EXEC_BACKGROUND_MS)
            self.assertIn('cua-computer', cfg['plugins']['deny'])
            self.assertIn('github-copilot', cfg['plugins']['deny'])
            self.assertIn('canvas', cfg['plugins']['deny'])
            self.assertNotIn('desktop-cua', cfg['mcp']['servers'])


if __name__ == '__main__':
    unittest.main()
