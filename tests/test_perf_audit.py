"""Regression cases found in the performance audit's independent review."""
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gi.repository import GLib
import keep_awake
from settings_backend import Backend, audio_ports
import shell_media
import system_updates

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('review_material_control', ROOT / 'native/material/control.py')
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)


class AuditRegressionTests(unittest.TestCase):
    def test_failed_renderer_query_preserves_receipt_and_blocks_build(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / 'native-material.so'
            artifact.write_bytes(b'fixture')
            receipt = root / 'build.json'
            receipt.write_text(json.dumps({'files': {artifact.name: control.sha(artifact)}}))
            with patch.object(control, 'run', side_effect=subprocess.CalledProcessError(1, 'hyprctl')):
                with self.assertRaises(subprocess.CalledProcessError):
                    control.remove(root)
                self.assertTrue(artifact.exists())
                self.assertTrue(receipt.exists())
                with patch.dict(os.environ, {'HYPRLAND_INSTANCE_SIGNATURE': 'test'}), patch.object(control.subprocess, 'run') as build:
                    with self.assertRaises(SystemExit):
                        control.main(['build', '--build-dir', directory])
                    build.assert_not_called()

    def test_lid_retries_topology_and_does_not_restore_on_unknown_lid_state(self):
        samples = [True, True, GLib.Error('logind unavailable'), True, False]
        stop = []
        query_count = []
        actions = []
        def register(number, callback):
            if number == signal.SIGTERM:
                stop.append(callback)
        def lid(*args, **kwargs):
            value = samples.pop(0)
            if isinstance(value, Exception):
                raise value
            return SimpleNamespace(unpack=lambda: (value,))
        def run(*args, **kwargs):
            if args[1] == 'monitors':
                query_count.append(1)
                if len(query_count) == 1:
                    raise subprocess.TimeoutExpired('hyprctl', 1)
                return SimpleNamespace(stdout='[{"name":"eDP-1","dpmsStatus":true}]')
            actions.append((len(samples), args[-1]))
            return SimpleNamespace(stdout='ok')
        def sleep(_):
            if not samples:
                stop[0]()
        with patch('signal.signal', register), patch('gi.repository.Gio.bus_get_sync') as bus, patch.object(keep_awake, 'run', run), patch.object(keep_awake.time, 'sleep', sleep):
            bus.return_value.call_sync.side_effect = lid
            keep_awake.watch_lid(True)
        self.assertEqual(len(actions), 2)
        self.assertIn('disable', actions[0][1])
        self.assertIn('enable', actions[1][1])
        self.assertEqual(actions[1][0], 0)  # Only an actual opened-lid sample restores it.

    def test_failed_dpms_does_not_claim_or_forget_output_ownership(self):
        display = keep_awake.LidDisplay()
        monitors = [{'name': 'eDP-1'}]
        display.update(True, monitors, lambda *_: False)
        self.assertFalse(display.off)
        display.update(True, monitors, lambda *_: True)
        self.assertEqual(display.off, {'eDP-1'})
        display.update(False, monitors, lambda *_: False)
        self.assertEqual(display.off, {'eDP-1'})
        display.update(False, monitors, lambda *_: True)
        self.assertFalse(display.off)

    def test_mapping_audio_ports_preserve_connector_ids(self):
        expected = [{'name': 'speaker', 'description': 'Speakers'}, {'name': 'headphone', 'description': 'headphone'}]
        self.assertEqual(audio_ports({'speaker': {'description': 'Speakers'}, 'headphone': None}), expected)
        def run(*args, **kwargs):
            return json.dumps([{'name': 'sink', 'ports': {'speaker': {'description': 'Speakers'}, 'headphone': None}}]) if args[-1] == 'sinks' else '[]'
        with patch('settings_backend.run', run):
            self.assertEqual(Backend().sound()['outputs'][0]['ports'], expected)

    def test_package_queries_preserve_independent_results_and_cached_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            state.joinpath('updates.json').write_text(json.dumps({'checked': None, 'repository': [], 'aur': [], 'error': 'AUR offline'}))
            with patch.object(system_updates.shutil, 'which', return_value='/bin/fake'), patch.object(system_updates, 'execute', side_effect=['one 1\ntwo 2', RuntimeError('database failed')]):
                data = system_updates.status(state)
            self.assertEqual(data['installed'], 2)
            self.assertIsNone(data['foreign'])
            self.assertIn('database failed', data['error'])
            self.assertIn('AUR offline', data['error'])

    def test_media_batches_metadata_and_preserves_delimiter_collisions(self):
        for title in ('Song', 'odd\x1ftitle'):
            with self.subTest(title=title):
                def call(*args):
                    if args == ('-l',): return 'active'
                    if args[-1] == 'status': return 'Playing'
                    if '\x1f' in args[-1]: return '[\x1f' + title + '\x1fArtist\x1f\x1f]'
                    if args[-1] == '{{title}}': return title
                    if args[-1] == '{{artist}}': return 'Artist'
                    return ''
                with patch.object(shell_media, 'playerctl', side_effect=call) as cli:
                    data = shell_media.snapshot()
                self.assertEqual(data['title'], title)
                self.assertEqual(data['artist'], 'Artist')
                self.assertEqual(data['art'], '')
                self.assertEqual(cli.call_count, 3 if '\x1f' not in title else 6)

    def test_wallpaper_picker_launches_before_enumerating_or_classifying_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / 'scripts'
            scripts.mkdir()
            switcher = scripts / 'switch_wallpaper.sh'
            switcher.write_bytes((ROOT / 'scripts/switch_wallpaper.sh').read_bytes())
            (scripts / 'wallpaper_picker.py').touch()
            (scripts / 'wallpaper_colors.py').touch()
            gallery = root / 'assets/wallpapers'
            gallery.mkdir(parents=True)
            wallpaper = gallery / 'cloud.png'
            wallpaper.touch()
            saved = root / 'empty gallery'
            saved.mkdir()
            state = root / '.local/state/kanso'
            state.mkdir(parents=True)
            (state / 'wallpaper-directory').write_text(str(saved))
            tools = root / 'bin'
            tools.mkdir()
            executables = {
                'gdbus': 'exit 1',
                'find': 'exit 3',
                'magick': 'exit 3',
                'python': 'if [ "$1" = -c ]; then exit 0; fi\ncase "$1" in *wallpaper_colors.py) exit 3;; esac\nprintf "%s\\n" "$@"',
            }
            for name, body in executables.items():
                tool = tools / name
                tool.write_text('#!/bin/sh\n' + body + '\n')
                tool.chmod(0o755)
            env = {**os.environ, 'HOME': str(root), 'PATH': str(tools) + os.pathsep + os.environ['PATH']}
            recovered = subprocess.run(['bash', str(switcher)], env=env, check=True, capture_output=True, text=True)
            arguments = recovered.stdout.splitlines()
            self.assertEqual(arguments[arguments.index('--directory') + 1], str(saved))
            self.assertEqual(arguments[0], str(scripts / "wallpaper_picker.py"))
            self.assertNotIn(str(wallpaper), arguments)
            self.assertNotIn("--classification", arguments)
            self.assertEqual((state / 'wallpaper-directory').read_text(), str(saved))

    def test_wallpaper_fallback_preserves_empty_monitor_field_and_absolute_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tools = root / 'bin'; tools.mkdir()
            (tools / 'python').write_text('#!/bin/sh\nexit 0\n')
            (tools / 'hyprctl').write_text('#!/bin/bash\nif [[ "$1" == monitors ]]; then echo "[]"; else printf "%s\\n" "$*" >> "$CALL_LOG"; fi\n')
            for tool in tools.iterdir(): tool.chmod(0o755)
            image = root / 'image.png'; image.write_bytes(b'fixture')
            env = {**os.environ, 'HOME': str(root), 'PATH': str(tools) + ':' + os.environ['PATH'], 'CALL_LOG': str(root/'calls'), 'KANSO_WALLPAPER_BACKEND': 'hyprpaper'}
            subprocess.run(['bash', str(ROOT/'scripts/switch_wallpaper.sh'), 'image.png'], cwd=root, env=env, check=True, capture_output=True)
            target = root / '.local/state/kanso/current-wallpaper'
            self.assertEqual((root/'calls').read_text().strip(), 'hyprpaper wallpaper ,' + str(target))
            self.assertEqual(target.with_name('wallpaper-source').read_text().strip(), str(image))

    def test_wallpaper_uses_awww_with_transition_when_available(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tools = root / 'bin'; tools.mkdir()
            (tools / 'python').write_text('#!/bin/sh\nexit 0\n')
            (tools / 'awww').write_text('#!/bin/bash\nif [[ "$1" == query ]]; then exit 0; fi\nprintf "%s\\n" "$*" >> "$CALL_LOG"\n')
            for tool in tools.iterdir(): tool.chmod(0o755)
            image = root / 'anim.gif'; image.write_bytes(b'GIF89a')
            env = {**os.environ, 'HOME': str(root), 'PATH': str(tools) + ':' + os.environ['PATH'], 'CALL_LOG': str(root/'calls')}
            subprocess.run(['bash', str(ROOT/'scripts/switch_wallpaper.sh'), 'anim.gif'], cwd=root, env=env, check=True, capture_output=True)
            target = root / '.local/state/kanso/current-wallpaper'
            call = (root/'calls').read_text().strip()
            self.assertTrue(call.startswith('img ' + str(target)))
            self.assertIn('--transition-type grow --transition-pos center', call)
            self.assertEqual(target.with_name('wallpaper-source').read_text().strip(), str(image))
            target.with_name('wallpaper-transition').write_text('wave\n')
            image2 = root / 'still.png'; image2.write_bytes(b'PNG')
            subprocess.run(['bash', str(ROOT/'scripts/switch_wallpaper.sh'), 'still.png'], cwd=root, env=env, check=True, capture_output=True)
            second_call = (root/'calls').read_text().splitlines()[-1]
            self.assertIn('--transition-type wave', second_call)
