"""Speech-to-text hardware selection, model catalog, API secrets, and active-window paste."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import settings_shortcuts
import shortcuts
import speech_to_text as stt


class SpeechToTextTests(unittest.TestCase):
    def test_hardware_tier_selects_small_en_and_four_threads_on_alder_lake_hybrid(self):
        cpuinfo = '\n'.join(
            f'processor\t: {i}\nmodel name\t: 12th Gen Intel(R) Core(TM) i5-1245U\ncpu cores\t: 10\nflags\t\t: fpu avx2 avx_vnni\n'
            for i in range(12)
        )
        meminfo = 'MemTotal:       16084000 kB\n'

        def fake_read(self, *args, **kwargs):
            if str(self) == '/proc/cpuinfo':
                return cpuinfo
            if str(self) == '/proc/meminfo':
                return meminfo
            raise FileNotFoundError(str(self))

        with patch.object(Path, 'read_text', fake_read), patch('speech_to_text.shutil.which', return_value=None):
            hw = stt.detect_hardware()

        self.assertEqual(hw['cpu'], '12th Gen Intel(R) Core(TM) i5-1245U')
        self.assertEqual(hw['cores'], 10)
        self.assertIn('AVX2', hw['features'])
        self.assertIn('AVX-VNNI', hw['features'])
        self.assertEqual(hw['tier'], 'mid')
        self.assertEqual(hw['recommended_model'], 'small.en')
        self.assertEqual(hw['optimal_threads'], 4)

    def test_hardware_tier_scales_for_low_end_and_workstation_systems(self):
        low_cpu = 'processor\t: 0\nmodel name\t: Intel Celeron N4020\ncpu cores\t: 2\nflags\t\t: fpu sse4_2\n' * 2
        low_mem = 'MemTotal:        4096000 kB\n'

        def read_low(self, *args, **kwargs):
            return low_cpu if str(self) == '/proc/cpuinfo' else low_mem

        with patch.object(Path, 'read_text', read_low), patch('speech_to_text.shutil.which', return_value=None):
            low = stt.detect_hardware()
        self.assertEqual(low['tier'], 'low')
        self.assertEqual(low['recommended_model'], 'base.en')

        high_cpu = 'processor\t: 0\nmodel name\t: AMD Ryzen 9 7950X\ncpu cores\t: 16\nflags\t\t: fpu avx2\n' * 32
        high_mem = 'MemTotal:       65536000 kB\n'

        def read_high(self, *args, **kwargs):
            return high_cpu if str(self) == '/proc/cpuinfo' else high_mem

        with patch.object(Path, 'read_text', read_high), patch('speech_to_text.shutil.which', return_value=None):
            high = stt.detect_hardware()
        self.assertEqual(high['tier'], 'high')
        self.assertEqual(high['recommended_model'], 'distil-large-v3')

    def test_validate_preserves_valid_choices_and_rejects_bad_inputs(self):
        valid = stt.validate({
            'mode': 'api',
            'local_model': 'small.en',
            'language': 'en',
            'technical_mode': True,
            'custom_vocabulary': 'Hyprland, Wayland, faster-whisper',
            'auto_paste': False,
            'api_provider': 'groq',
            'api_model': 'whisper-large-v3-turbo',
            'api_url': 'https://api.groq.com/openai/v1/audio/transcriptions',
        })
        self.assertEqual(valid['mode'], 'api')
        self.assertFalse(valid['auto_paste'])

        for invalid in (
            {'mode': 'cloud'},
            {'local_model': '../../etc/passwd'},
            {'language': 'klingon'},
            {'technical_mode': 'yes'},
            {'auto_paste': 1},
            {'api_provider': 'anthropic'},
            {'api_url': 'ftp://example.com/v1'},
            {'api_model': 'bad model; rm -rf'},
            {'custom_vocabulary': 'x' * 700},
        ):
            with self.assertRaises(ValueError):
                stt.validate(invalid)

    def test_api_keys_are_stored_privately_outside_tracked_preferences(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home'
            home.mkdir()
            repo = Path(tmp) / 'repo'
            (repo / 'settings').mkdir(parents=True)
            prefs_path = repo / 'settings/preferences.json'
            prefs_path.write_text(json.dumps({'schema_version': 9, 'speech': dict(stt.DEFAULTS)}))

            self.assertFalse(stt.has_api_key('groq', home)['configured'])
            stt.save_api_key('groq', 'gsk_test_secret_12345', home)
            self.assertTrue(stt.has_api_key('groq', home)['configured'])
            self.assertEqual(stt.resolve_api_key('groq', home), 'gsk_test_secret_12345')
            secrets_file = stt.secrets_path(home)
            self.assertEqual(secrets_file.stat().st_mode & 0o777, 0o600)
            self.assertNotIn('gsk_test_secret_12345', prefs_path.read_text())

            stt.save_api_key('groq', '', home)
            self.assertFalse(stt.has_api_key('groq', home)['configured'])

    def test_custom_vocabulary_prompt_uses_only_user_terms(self):
        prompt = stt.build_prompt({'technical_mode': True, 'custom_vocabulary': 'kanso, Ghostty'})
        self.assertEqual(prompt, 'Custom terms: kanso, Ghostty')
        only_custom = stt.build_prompt({'technical_mode': False, 'custom_vocabulary': 'PyTorch'})
        self.assertEqual(only_custom, 'Custom terms: PyTorch')
        self.assertEqual(stt.build_prompt({'technical_mode': True, 'custom_vocabulary': ''}), '')

    def test_pcm_to_wav_bytes_writes_valid_16khz_mono_wave_header(self):
        pcm = struct.pack('<4h', 0, 1024, -1024, 32000)
        wav_bytes = stt.pcm_to_wav_bytes(pcm)
        with wave.open(io.BytesIO(wav_bytes), 'rb') as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getnframes(), 4)

    def test_api_transcription_builds_multipart_request_and_parses_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            pcm = b'\x00\x08' * 4000

            class FakeResponse:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return json.dumps({'text': '  git commit -m "Add speech to text"  '}).encode()

            captured = {}

            def fake_urlopen(req, timeout=0):
                captured['url'] = req.full_url
                captured['auth'] = req.get_header('Authorization')
                captured['body'] = req.data
                return FakeResponse()

            stt.save_api_key('groq', 'gsk_live_token', home)
            with patch('speech_to_text.urllib.request.urlopen', side_effect=fake_urlopen):
                text = stt.transcribe_api(pcm, {
                    'api_provider': 'groq',
                    'api_model': 'whisper-large-v3-turbo',
                    'language': 'en',
                    'technical_mode': True,
                    'custom_vocabulary': 'Hyprland',
                }, home=home)

            self.assertEqual(text, 'git commit -m "Add speech to text"')
            self.assertEqual(captured['url'], 'https://api.groq.com/openai/v1/audio/transcriptions')
            self.assertEqual(captured['auth'], 'Bearer gsk_live_token')
            self.assertIn(b'whisper-large-v3-turbo', captured['body'])
            self.assertIn(b'Hyprland', captured['body'])

    def test_deliver_text_copies_to_clipboard_and_uses_ctrl_shift_v_for_terminals(self):
        run_calls = []
        popen_calls = []

        def fake_run(argv, **kwargs):
            run_calls.append(argv)
            if argv[:2] == ['hyprctl', 'activewindow']:
                return MagicMock(returncode=0, stdout=json.dumps({'address': '0x99a', 'class': 'kitty'}))
            return MagicMock(returncode=0, stdout='ok')

        def fake_popen(argv, **kwargs):
            popen_calls.append(argv)
            proc = MagicMock()
            proc.wait.return_value = 0
            return proc

        with patch('speech_to_text.shutil.which', return_value='/usr/bin/tool'), \
                patch('speech_to_text.subprocess.run', side_effect=fake_run), \
                patch('speech_to_text.subprocess.Popen', side_effect=fake_popen), \
                patch('speech_to_text.time.sleep'):
            result = stt.deliver_text('uv run pytest', auto_paste=True)

        self.assertTrue(result['copied'])
        self.assertTrue(result['pasted'])
        self.assertIn(['wl-copy', '--type', 'text/plain;charset=utf-8', '--', 'uv run pytest'], popen_calls)
        self.assertIn(['hyprctl', 'dispatch', 'hl.dsp.send_shortcut({ ["mods"] = "CTRL SHIFT", ["key"] = "v", ["window"] = "address:0x99a" })'], run_calls)

    def test_deliver_text_uses_ctrl_v_for_gui_windows_and_respects_auto_paste_off(self):
        run_calls = []

        def fake_run(argv, **kwargs):
            run_calls.append(argv)
            if argv[:2] == ['hyprctl', 'activewindow']:
                return MagicMock(returncode=0, stdout=json.dumps({'address': '0x123', 'class': 'firefox'}))
            return MagicMock(returncode=0, stdout='ok')

        with patch('speech_to_text.shutil.which', return_value='/usr/bin/tool'), \
                patch('speech_to_text.subprocess.run', side_effect=fake_run), \
                patch('speech_to_text.subprocess.Popen') as popen_mock, \
                patch('speech_to_text.time.sleep'):
            popen_mock.return_value.wait.return_value = 0
            gui_result = stt.deliver_text('Hello world', auto_paste=True)
            copy_only = stt.deliver_text('Clipboard only', auto_paste=False)

        self.assertTrue(gui_result['pasted'])
        self.assertIn(['hyprctl', 'dispatch', 'hl.dsp.send_shortcut({ ["mods"] = "CTRL", ["key"] = "v", ["window"] = "address:0x123" })'], run_calls)
        self.assertTrue(copy_only['copied'])
        self.assertFalse(copy_only['pasted'])

    def test_dictation_shortcuts_are_discovered_and_compound_editable(self):
        entries = shortcuts.load_shortcuts(ROOT)
        actions = {entry.name: (entry.shortcut, entry.binding_id) for entry in entries}
        self.assertEqual(actions.get('Dictate (hold)'), ('Super + Space', '789798f7866bcf30'))
        self.assertEqual(actions.get('Dictate (toggle)'), ('Super + Shift + Space', '2211b82a95c8f1c9'))

        _, groups = settings_shortcuts.bindings(ROOT)
        self.assertIn('789798f7866bcf30', groups)
        self.assertEqual(len(groups['789798f7866bcf30']), 2)
        self.assertIn('2211b82a95c8f1c9', groups)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            conf = repo / 'configs/hypr/.config/hypr/hyprland.lua'
            conf.parent.mkdir(parents=True)
            conf.write_text((ROOT / 'configs/hypr/.config/hypr/hyprland.lua').read_text())
            updated = settings_shortcuts.replace_chords(repo, {'789798f7866bcf30': ('SUPER', 'F9')})
            self.assertIn('hl.bind("SUPER + F9", hl.dsp.exec_cmd("$HOME/.local/share/kanso/source/scripts/speech_to_text.sh hold-start")', updated)
            self.assertIn('hl.bind("SUPER + F9", hl.dsp.exec_cmd("$HOME/.local/share/kanso/source/scripts/speech_to_text.sh hold-stop")', updated)

    def test_groq_label_decluttered_status_and_auto_select_sole_local_model(self):
        self.assertEqual(stt.API_PROVIDERS['groq']['name'], 'Groq')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            # Install only base.en while preference still points to uninstalled small.en
            snap = stt.model_cache_dir('base.en', home) / 'snapshots' / 'rev1'
            snap.mkdir(parents=True)
            (snap / 'config.json').write_text('{}', encoding='utf-8')
            (snap / 'model.bin').write_bytes(b'\x00' * (1024 * 1024 + 16))
            with patch('speech_to_text.runtime_ready', return_value=True), \
                    patch('speech_to_text.send_daemon_command', return_value=None):
                st = stt.status({'mode': 'local', 'local_model': 'small.en'}, home=home)
            self.assertEqual(st['preferences']['local_model'], 'base.en')
            self.assertTrue(st['ready'])
            self.assertEqual(st['summary_title'], 'Whisper Base (English)')
            self.assertEqual(st['summary_detail'], '')
            selected_ids = [m['id'] for m in st['models'] if m['selected']]
            self.assertEqual(selected_ids, ['base.en'])

            # Cloud/API ready summary shows clean "Groq · <model>" with no Ready prefix or gray subtitle
            stt.save_api_key('groq', 'gsk_clean_key', home)
            with patch('speech_to_text.send_daemon_command', return_value=None):
                api_st = stt.status({'mode': 'api', 'api_provider': 'groq', 'api_model': 'whisper-large-v3-turbo'}, home=home)
            self.assertTrue(api_st['ready'])
            self.assertEqual(api_st['summary_title'], 'Groq · whisper-large-v3-turbo')
            self.assertEqual(api_st['summary_detail'], '')

    def test_store_model_catalog_ids_and_handoff_install_and_remove(self):
        import settings_speech

        self.assertEqual(
            settings_speech.STORE_MODEL_CATALOG_IDS,
            {
                'base.en': 'whisper-base-en',
                'distil-large-v3': 'whisper-distil-large-v3',
                'base': 'whisper-base',
                'large-v3-turbo': 'whisper-large-v3-turbo',
                'kokoro': 'kokoro-82m-tts',
                'phonon': 'phonon-31m-tts',
            },
        )
        launched = []
        with patch('shutil.which', return_value='/usr/bin/kanso-store'), \
                patch('desktop_launch.launch', side_effect=lambda argv: launched.append(argv)):
            self.assertTrue(settings_speech.launch_store_model_action('distil-large-v3', 'install'))
            self.assertTrue(settings_speech.launch_store_model_action('large-v3-turbo', 'remove'))
            self.assertTrue(settings_speech.launch_store_model_action('kokoro', 'install'))
            self.assertTrue(settings_speech.launch_store_model_action('phonon', 'remove'))
            self.assertFalse(settings_speech.launch_store_model_action('unknown-model', 'install'))

        self.assertEqual(
            launched,
            [
                ['/usr/bin/kanso-store', '--view', 'models', '--install', 'whisper-distil-large-v3'],
                ['/usr/bin/kanso-store', '--view', 'models', '--remove', 'whisper-large-v3-turbo'],
                ['/usr/bin/kanso-store', '--view', 'models', '--install', 'kokoro-82m-tts'],
                ['/usr/bin/kanso-store', '--view', 'models', '--remove', 'phonon-31m-tts'],
            ],
        )

        fallback_launched = []
        with patch('shutil.which', return_value=None), \
                patch('desktop_launch.launch', side_effect=lambda argv: fallback_launched.append(argv)):
            self.assertTrue(settings_speech._launch_store_model_download('base.en'))
            self.assertTrue(settings_speech._launch_store_model_remove('base'))
        self.assertEqual(len(fallback_launched), 2)
        self.assertEqual(fallback_launched[0][0], sys.executable)
        self.assertTrue(fallback_launched[0][1].endswith('kanso_store.py'))
        self.assertEqual(fallback_launched[0][2:], ['--view', 'models', '--install', 'whisper-base-en'])
        self.assertEqual(fallback_launched[1][2:], ['--view', 'models', '--remove', 'whisper-base'])

        with self.assertRaises(ValueError):
            settings_speech.launch_store_model_action('base.en', 'purge')

    def test_unified_stt_model_groups_and_sidebar_symbolic_icons(self):
        import xml.etree.ElementTree as ET
        import settings_app
        import settings_speech

        self.assertEqual(list(settings_speech.STT_MODEL_GROUPS.keys()), ['english', 'multilingual'])
        for lang_key, expected_ids in (('english', ['base.en', 'distil-large-v3']), ('multilingual', ['base', 'large-v3-turbo'])):
            group = settings_speech.STT_MODEL_GROUPS[lang_key]
            self.assertEqual([item[0] for item in group], expected_ids)
            self.assertEqual([item[1] for item in group], ['Low latency', 'High quality'])

        pages_by_key = {item[0]: item[2] for item in settings_app.PAGES}
        self.assertEqual(pages_by_key['speech'], 'kanso-microphone-symbolic')
        self.assertEqual(pages_by_key['plugins'], 'kanso-plugins-symbolic')

        for icon_name in ('kanso-microphone-symbolic.svg', 'kanso-plugins-symbolic.svg'):
            svg_path = ROOT / 'assets/shell/icons' / icon_name
            self.assertTrue(svg_path.is_file(), f'Missing {svg_path}')
            svg_text = svg_path.read_text(encoding='utf-8')
            root_el = ET.fromstring(svg_text)
            self.assertEqual(root_el.attrib.get('width'), '16')
            self.assertEqual(root_el.attrib.get('height'), '16')
            self.assertEqual(root_el.attrib.get('viewBox'), '0 0 16 16')
            self.assertIn('currentColor', svg_text)

        app_src = (ROOT / 'scripts/settings_app.py').read_text(encoding='utf-8')
        self.assertIn('border-bottom-left-radius: 0; border-bottom-right-radius: 0;', app_src)


if __name__ == '__main__':
    unittest.main()
