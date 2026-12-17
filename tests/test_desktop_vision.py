"""Portable palettes, private companion state, optional bridges and local plugins."""
from configparser import ConfigParser
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch, MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import agent_bridge
import agent_skills
import companion
import desktop_plugins
import live_wallpaper
import theme_engine as themes
from settings_backend import Preferences, SettingsError
from settings_schema import migrate


class ThemeTests(unittest.TestCase):
    def document(self, seed='#577bc1'):
        return {'schema': 1, 'id': 'aurora', 'name': 'Aurora', 'source': {'author': 'Fixture', 'license': 'Fixture only', 'wallpaper': 'fixture'}, 'palettes': themes.seed_palettes(seed)}

    def test_extreme_accent_colors_produce_readable_modes(self):
        for seed in ('#000000','#ffffff','#ff0000','#00ff00','#0000ff','#808080'):
            themes.validate(self.document(seed))

    def test_invalid_schema_colors_roles_contrast_and_provenance_are_rejected(self):
        for change in [lambda d: d.update(schema=2), lambda d: d.update(id='../escape'), lambda d: d['source'].pop('license'),
                       lambda d: d['palettes']['dark'].update(fg='#00000000'), lambda d: d['palettes']['dark'].update(fg=d['palettes']['dark']['bg']),
                       lambda d: d['palettes']['light'].pop('red')]:
            value = self.document(); change(value)
            with self.assertRaises(ValueError):
                themes.validate(value)

    def test_compilation_uses_existing_renderers_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = themes.compile_theme(self.document(), ROOT/'themes/sea_glass/wp.png', Path(temporary)/'preview')
            for mode, suffix in [('light','-light'),('dark','')]:
                for renderer, args in [('render_hyprlock.py',[mode]),('render_qt6ct.py',[]),('render_kdeglobals.py',[mode]),('render_hyprshell.py',[]),('render_oh_my_posh.py',[])]:
                    result = subprocess.run([sys.executable, str(ROOT/'scripts'/renderer), str(target/f'palette{suffix}.toml'), *args], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(result.stdout.strip())
                    if renderer == 'render_hyprlock.py':
                        self.assertIn('reload_time = 2', result.stdout)
                        self.assertIn('login_clock.py', result.stdout)
            before = (target/'theme.json').read_bytes()
            with self.assertRaises(FileExistsError):
                themes.compile_theme(self.document(), ROOT/'themes/sea_glass/wp.png', target)
            self.assertEqual((target/'theme.json').read_bytes(), before)

    def test_qt_and_kde_selection_use_readable_sidebar_ink_in_both_states(self):
        for path in sorted((ROOT / 'themes').glob('*/palette*.toml')):
            mode = 'light' if path.stem.endswith('-light') else 'dark'
            with self.subTest(theme=path.parent.name, mode=mode):
                palette = tomllib.loads(path.read_text())['styling']['palette']
                qt = ConfigParser()
                kde = ConfigParser()
                command = [sys.executable, str(ROOT / 'scripts/render_qt6ct.py'), str(path)]
                qt.read_string(subprocess.check_output(command, text=True))
                command = [sys.executable, str(ROOT / 'scripts/render_kdeglobals.py'), str(path), mode, '--colorscheme']
                kde.read_string(subprocess.check_output(command, text=True))
                normal = kde['Colors:Selection']
                inactive = kde['Colors:Selection][Inactive']
                for key in ('BackgroundNormal', 'ForegroundNormal'):
                    self.assertEqual(inactive[key], normal[key])
                selected = []
                for key in ('BackgroundNormal', 'ForegroundNormal'):
                    selected.append('#' + ''.join(f'{int(value):02x}' for value in normal[key].split(',')))
                self.assertEqual(selected[1], palette['fg'].lower())
                self.assertGreaterEqual(themes.contrast(*selected), 4.5)
                for state in ('active_colors', 'inactive_colors'):
                    roles = qt['ColorScheme'][state].split(', ')
                    self.assertEqual(roles[12:14], ['#ff' + color[1:] for color in selected])

    def test_install_failure_preserves_previous_and_builtins(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            target = themes.install_theme(self.document(), ROOT/'themes/sea_glass/wp.png', state)
            before = (target/'theme.json').read_bytes()
            value = self.document(); value['palettes']['dark']['fg']='#000000'
            with self.assertRaises(ValueError):
                themes.install_theme(value, ROOT/'themes/sea_glass/wp.png', state)
            self.assertEqual((target/'theme.json').read_bytes(), before)
            self.assertEqual(themes.theme_directory('aurora', state), target)
            value = self.document(); value['id']='sea_glass'
            with self.assertRaises(ValueError):
                themes.install_theme(value, ROOT/'themes/sea_glass/wp.png', state)

    def test_flex_starter_replaces_existing_theme_and_preserves_personal_images(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dark = root / 'flex-onboarding-dark.png'
            light = root / 'flex-onboarding-light.png'
            personal = root / 'personal' / dark.name
            personal.parent.mkdir()
            for path, color in ((dark, 'navy'), (light, 'ivory'), (personal, 'green')):
                Image.new('RGB', (16, 9), color).save(path)

            with patch.object(themes, 'FLEX_STARTER_DARK', dark), patch.object(themes, 'FLEX_STARTER_LIGHT', light):
                state = root / 'state'
                custom = themes.flex_document(personal)
                self.assertNotIn('starter', custom['source'])
                target = themes.install_theme(custom, personal, state)
                self.assertFalse((target / 'wp-light.png').exists())

                starter = themes.flex_document(light)
                self.assertEqual(starter, themes.flex_document(dark))
                themes.install_theme(starter, light, state)
                self.assertEqual((target / 'wp.png').read_bytes(), dark.read_bytes())
                self.assertEqual((target / 'wp-light.png').read_bytes(), light.read_bytes())

                themes.install_theme(custom, personal, state)
                self.assertEqual((target / 'wp.png').read_bytes(), personal.read_bytes())
                self.assertFalse((target / 'wp-light.png').exists())

                (target / 'wp-light.png').write_bytes(personal.read_bytes())
                with self.assertRaisesRegex(ValueError, 'additional or missing files'):
                    themes.install_theme(starter, dark, state)
                self.assertEqual((target / 'wp-light.png').read_bytes(), personal.read_bytes())

    def test_matugen_is_isolated_and_v4_role_layout_is_mapped(self):
        palettes = themes.seed_palettes('#478298')
        roles = {'background':'bg','surface_container_low':'surface','surface_container':'elevated','on_surface':'fg','on_surface_variant':'fg-muted','primary':'primary','error':'red','tertiary':'yellow','secondary':'green'}
        raw = {'colors': {role:{mode:palettes[mode][key] for mode in palettes} for role,key in roles.items()}}
        calls = []
        def run(argv, **kwargs):
            calls.append(argv)
            if '--version' in argv:
                return MagicMock(stdout='matugen 4.2.0')
            config = Path(argv[argv.index('--config')+1])
            self.assertEqual(config.read_text(), '[config]\n[templates]\n')
            return MagicMock(stdout=json.dumps(raw))
        with patch('theme_engine.subprocess.run', side_effect=run):
            themes.validate(themes.flex_document(ROOT/'themes/sea_glass/wp.png', 'matugen'))
        self.assertIn('--dry-run', calls[1]); self.assertIn('--source-color-index', calls[1])


class CompanionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_validate_defaults_and_rejects_invalid_settings(self):
        defaults = companion.validate({})
        self.assertFalse(defaults['enabled'])
        self.assertFalse(defaults['spoken_replies'])
        self.assertEqual(defaults['name'], 'Mochi')
        self.assertEqual(defaults['personality'], 'playful')
        for bad in ({'name': '   '}, {'personality': 'grumpy'}, {'spoken_replies': 'yes'}):
            with self.assertRaises(ValueError):
                companion.validate(bad)

    def test_execute_action_rejects_shell_and_path_traversal(self):
        with self.assertRaises(ValueError):
            companion.execute_action({'kind': 'shell', 'argv': ['rm', '-rf', 'anything']})
        with self.assertRaises(ValueError):
            companion.execute_action({'kind': 'open_app', 'id': '../escape.desktop'})

    def test_usage_keeps_unknown_and_stale_and_requires_zoned_reset(self):
        now = datetime(2026, 10, 22, 12, tzinfo=timezone.utc)
        value = {
            'protocol': 1,
            'providers': [
                {
                    'name': 'Codex',
                    'updated_at': '2026-10-22T10:00:00Z',
                    'windows': [{'label': 'Session', 'used_percent': None, 'resets_at': '2026-10-22T18:00:00Z'}],
                }
            ],
        }
        result = companion.usage_snapshot(value, now)
        self.assertTrue(result[0]['stale'])
        self.assertIsNone(result[0]['windows'][0]['used_percent'])
        value['providers'][0]['windows'][0]['resets_at'] = '2026-10-22T18:00:00'
        with self.assertRaises(ValueError):
            companion.usage_snapshot(value, now)

    def test_bridge_protocol_real_process_literal_arguments_and_output_bounds(self):
        code = 'import json,sys;v=json.load(sys.stdin);print(json.dumps({"protocol":1,"text":sys.argv[1],"op":v["operation"]}))'
        result = agent_bridge.invoke([sys.executable, '-c', code, '$(literal); `literal`'], {'operation': 'chat'})
        self.assertEqual(result['text'], '$(literal); `literal`')
        with self.assertRaisesRegex(ValueError, 'too large'):
            agent_bridge.invoke([sys.executable, '-c', 'print("x"*140000)'], {'operation': 'chat'})
        with self.assertRaises(subprocess.TimeoutExpired):
            agent_bridge.invoke([sys.executable, '-c', 'import time;time.sleep(5)'], {'operation': 'chat'}, timeout=0.1)

    def test_schema_nine_upgrade_preserves_exact_bytes_and_optional_features_off(self):
        repo = self.root / 'repo'
        (repo / 'settings').mkdir(parents=True)
        original = json.dumps(
            {
                'schema_version': 9,
                'speech': {'local_model': 'base.en'},
                'extension': {'keep': [1]},
                'shell': {'style': 'minimal'},
            },
            indent=4,
        ).encode()
        path = repo / 'settings/preferences.json'
        path.write_bytes(original)
        preferences = Preferences(self.root / 'state', repo)
        preferences.initialize()
        data = preferences.read()
        self.assertEqual(data['speech']['local_model'], 'base.en')
        self.assertEqual(data['extension'], {'keep': [1]})
        self.assertFalse(data['companion']['enabled'])
        self.assertFalse(data['core_plugins']['companion'])
        self.assertNotIn('agent_access', data['core_plugins'])
        self.assertTrue(data['core_plugins']['speech'])
        self.assertFalse(data['wallpaper']['enabled'])
        self.assertEqual(next((self.root / 'state/settings-migrations').glob('schema-9-*')).read_bytes(), original)
        self.assertEqual(migrate(data), data)
        for key in ('companion', 'wallpaper', 'core_plugins'):
            with self.assertRaises(SettingsError):
                preferences.save({**data, key: []})


class PluginTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name);self.package=self.root/'fixture';self.package.mkdir()
        self.document={'schema':1,'id':'fixture.example','name':'Fixture','version':'1.0.0','description':'Ephemeral test fixture',
                       'author':'Test','license':'Test fixture','desktop_api':1,'permissions':['launch'],
                       'actions':[{'id':'open','name':'Open fixture','argv':['printf','literal']} ]}
        (self.package/'plugin.json').write_text(json.dumps(self.document));self.registry=desktop_plugins.Registry(self.root/'installed')

    def test_install_does_not_execute_and_enable_is_explicit(self):
        with patch('desktop_launch.launch') as launch:
            self.registry.install(self.package);launch.assert_not_called()
            self.assertEqual(self.registry.actions(),[])
            with self.assertRaises(ValueError):self.registry.enable('fixture.example',True)
            self.registry.enable('fixture.example',True,True)
            self.registry.launch('fixture.example','open');launch.assert_called_once()
            self.registry.enable('fixture.example',False);self.assertEqual(self.registry.actions(),[])
            self.registry.remove('fixture.example');self.assertEqual(self.registry.list(),[])

    def test_tampering_revokes_actions_but_allows_disable_remove(self):
        self.registry.install(self.package);self.registry.enable('fixture.example',True,True)
        installed=self.registry.root/'fixture.example/package/plugin.json'
        installed.write_text('{}')
        self.assertEqual(self.registry.actions(),[])
        with self.assertRaises(ValueError):self.registry.launch('fixture.example','open')
        self.registry.enable('fixture.example',False);self.registry.remove('fixture.example')

    def test_invalid_api_and_symlinks_are_rejected_before_publication(self):
        (self.package/'escape').symlink_to('/etc/passwd')
        with self.assertRaises(ValueError):self.registry.install(self.package)
        self.assertFalse(self.registry.root.exists())
        (self.package/'escape').unlink();self.document['desktop_api']=2
        (self.package/'plugin.json').write_text(json.dumps(self.document))
        with self.assertRaises(ValueError):self.registry.install(self.package)

    def test_receipt_id_traversal_and_duplicate_install_cannot_replace_files(self):
        with self.assertRaises(ValueError):self.registry.remove('../outside')
        self.registry.install(self.package)
        with self.assertRaises(ValueError):self.registry.install(self.package)
        with self.assertRaises(ValueError):self.registry.enable('../outside',True,True)


class SkillTests(unittest.TestCase):
    def test_all_profiles_export_the_same_skill_with_references(self):
        with tempfile.TemporaryDirectory() as temporary:
            project=Path(temporary);(project/'AGENTS.md').write_text('existing instructions')
            paths=agent_skills.export('desktop-theme',project,list(agent_skills.PROFILES))
            self.assertEqual(len(agent_skills.PROFILES),10)
            for path in paths:
                self.assertEqual((path/'SKILL.md').read_bytes(),(agent_skills.SOURCE/'desktop-theme/SKILL.md').read_bytes())
                self.assertTrue((path/'references/theme-contract.md').is_file())
            self.assertEqual((project/'AGENTS.md').read_text(),'existing instructions')
            with self.assertRaises(ValueError):agent_skills.export('desktop-theme',project,['codex'])

    def test_export_preflight_and_dry_run_preserve_existing_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            project=Path(temporary);before=list(project.iterdir())
            self.assertTrue(agent_skills.export('desktop-theme',project,['codex'],dry_run=True))
            self.assertEqual(list(project.iterdir()),before)
            (project/'.agents').symlink_to(project/'elsewhere',target_is_directory=True)
            with self.assertRaises(ValueError):agent_skills.export('desktop-theme',project,['codex'])


class WallpaperTests(unittest.TestCase):
    def test_video_requires_local_path_and_silent_all_output_command(self):
        for path in ('https://example.com/video.mp4','relative.webm','/tmp/image.jpg'):
            with self.assertRaises(ValueError):live_wallpaper.validate({'enabled':True,'path':path})
        value=live_wallpaper.validate({'enabled':True,'path':'/tmp/video.mp4'})
        argv=live_wallpaper.playback_command(value['path'])
        self.assertIn('no-audio',argv[2]);self.assertEqual(argv[-2],'ALL')
        self.assertIn('loop-file=inf',argv[2])

class NativeSpeechDestinationTests(unittest.TestCase):
    def service(self):
        from types import SimpleNamespace
        import speech_service
        service = SimpleNamespace(state='idle', mode='hold', destination='desktop', request_id='', last_text='', last_error='',
            detail_label=MagicMock(), title_label=MagicMock(), finish_button=MagicMock(), settings_button=MagicMock(),
            cancel_button=MagicMock(), recorder=MagicMock(), worker=MagicMock(), canvas=MagicMock(), window=MagicMock(),
            preferences=MagicMock(), show_hud=MagicMock(), schedule_hide=MagicMock(), show_error=MagicMock(), started_at=0)
        def start(mode):
            service.state='recording';service.mode=mode
            return {'ok':True,'state':'recording'}
        service.start_recording=MagicMock(side_effect=start)
        service.stop_and_transcribe=MagicMock()
        service.cancel_recording=MagicMock(return_value={'ok':True,'state':'idle'})
        service.handle_command=lambda request:speech_service.SpeechService.handle_command(service,request)
        return service, speech_service

    def test_recording_ownership_deadline_and_fn_isolation(self):
        service, module=self.service();identity='a'*32
        with patch.object(module.GLib,'timeout_add') as timer:
            self.assertTrue(service.handle_command({'action':'companion-start','request_id':identity})['ok'])
            self.assertEqual(timer.call_args.args[0],20000)
            self.assertFalse(service.handle_command({'action':'toggle'})['ok'])
            self.assertFalse(service.handle_command({'action':'companion-stop','request_id':'b'*32})['ok'])
            service.stop_and_transcribe.assert_not_called()
            timer.call_args.args[1]()
            service.stop_and_transcribe.assert_called_once()
            service.handle_command({'action':'companion-cancel','request_id':identity})
            self.assertEqual(service.request_id,'')

    def test_transcription_result_never_uses_clipboard_delivery(self):
        from concurrent.futures import Future
        service,module=self.service();service.state='recording';service.destination='companion';service.request_id='c'*32
        service.preferences.read.return_value={'speech':{}}
        service.worker.transcribe.return_value='Native companion words'
        def submit(function):
            future=Future();future.set_result(function());return future
        service.executor=MagicMock();service.executor.submit.side_effect=submit
        with patch.object(module,'deliver_text') as delivery, patch.object(module.GLib,'idle_add',side_effect=lambda callback:callback()):
            module.SpeechService.stop_and_transcribe(service,override_pcm=b'fixture')
            delivery.assert_not_called()
        self.assertEqual(service.last_text,'Native companion words');self.assertEqual(service.state,'done')

    def test_cancelled_transcription_cannot_publish_late_text(self):
        from concurrent.futures import Future
        service,module=self.service();service.state='recording';service.destination='companion';service.request_id='d'*32
        service.preferences.read.return_value={'speech':{}}
        future=Future();service.executor=MagicMock();service.executor.submit.return_value=future
        with patch.object(module.GLib,'idle_add',side_effect=lambda callback:callback()):
            module.SpeechService.stop_and_transcribe(service,override_pcm=b'fixture')
            service.handle_command({'action':'companion-cancel','request_id':'d'*32})
            future.set_result({'text':'late words'})
        self.assertEqual(service.last_text,'')

class ThemeTransactionTests(unittest.TestCase):
    def test_mode_change_preserves_background_and_video_until_explicit_reset(self):
        import shutil
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);repo=root/'repo';home=root/'home';home.mkdir();repo.mkdir()
            shutil.copytree(ROOT/'scripts',repo/'scripts',ignore=shutil.ignore_patterns('__pycache__','vm'))
            (repo/'settings').mkdir()
            prefs={'schema_version':10,'wallpaper':{'enabled':True,'path':'/tmp/fixture.mp4','pause_on_battery':True}}
            (repo/'settings/preferences.json').write_text(json.dumps(prefs))
            state=home/'.local/state/kanso'
            document=ThemeTests().document()
            target=themes.install_theme(document,ROOT/'themes/sea_glass/wp.png',state)
            legacy_theme = target / 'hyprland-light.conf'
            legacy_theme.write_text('general {\n    border_size = 3\n}\nlayerrule = blur on, match:namespace ^glass-.*$\n')
            (target / 'hyprland-light.lua').unlink()
            (state/'active-theme').write_text('aurora\n');(state/'appearance-mode').write_text('dark\n')
            custom=(ROOT/'themes/cloud/wp.png').read_bytes()
            (state/'current-wallpaper').write_bytes(custom);(state/'wallpaper-source').write_text('my-custom-background\n')
            tools=root/'bin';tools.mkdir()
            for name,body in [('gsettings','exit 0'),('writer','printf "%s" "${@: -1}" > "$2"'),('reader','cat "$2"')]:
                path=tools/name;path.write_text('#!/bin/bash\n'+body+'\n');path.chmod(0o755)
            env={**os.environ,'HOME':str(home),'XDG_CONFIG_HOME':str(home/'.config'),'XDG_DATA_HOME':str(home/'.local/share'),
                 'PATH':str(tools)+os.pathsep+os.environ['PATH'],'KWRITE_CONFIG_BIN':str(tools/'writer'),'KREAD_CONFIG_BIN':str(tools/'reader')}
            command=['bash',str(repo/'scripts/switch_theme.sh'),'--no-reload','--mode','light','aurora']
            result=subprocess.run(command,env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            generated = (state/'hyprland-theme.lua').read_text()
            self.assertIn('["blur"] = true', generated)
            self.assertIn('["border_size"] = 3', generated)
            self.assertTrue(legacy_theme.is_file())
            self.assertEqual((state/'current-wallpaper').read_bytes(),custom)
            self.assertTrue(json.loads((repo/'settings/preferences.json').read_text())['wallpaper']['enabled'])
            self.assertEqual((state/'wallpaper-source').read_text(),'my-custom-background\n')
            result=subprocess.run([*command[:2],'--reset-wallpaper',*command[2:]],env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual((state/'current-wallpaper').read_bytes(),(target/'wp.png').read_bytes())
            self.assertFalse(json.loads((repo/'settings/preferences.json').read_text())['wallpaper']['enabled'])


class VideoLifecycleTests(unittest.TestCase):
    def test_battery_pause_retires_only_owned_players_and_ac_restarts(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/'fixture.mp4';path.write_bytes(b'fixture')
            class Event:
                count=0
                def is_set(self):return self.count>=4
                def wait(self,seconds):self.count+=1
                def set(self):self.count=4
            first,second=MagicMock(),MagicMock()
            first.poll.return_value=second.poll.return_value=None
            preferences=MagicMock();preferences.read.return_value={'wallpaper':{'enabled':True,'path':str(path),'pause_on_battery':True}}
            with patch('settings_backend.Preferences',return_value=preferences), patch('live_wallpaper.shutil.which',return_value='/usr/bin/mpvpaper'), \
                 patch('signal.signal'),patch('threading.Event',return_value=Event()), \
                 patch('live_wallpaper.on_battery',side_effect=[True,False,True,False]), \
                 patch('live_wallpaper.subprocess.Popen',side_effect=[first,second]) as launch:
                live_wallpaper.run()
            self.assertEqual(launch.call_count,2)
            first.terminate.assert_called_once();second.terminate.assert_called_once()


if __name__ == '__main__':
    unittest.main()
