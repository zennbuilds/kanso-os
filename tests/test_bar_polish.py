"""Preference upgrades, shared surfaces, quiet queries and saver ownership."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import battery_saver
from settings_backend import Preferences
from settings_schema import CURRENT_SCHEMA
from shell_preferences import validate
from surface_effects import publish
from system_updates import execute

ROOT = Path(__file__).resolve().parents[1]


class BarPolishTests(unittest.TestCase):
    def test_schema_five_backup_preserves_choices_and_adds_visible_edge_controls(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);repo=root/'repo';(repo/'settings').mkdir(parents=True)
            original=json.dumps({'schema_version':5,'appearance':{'theme':'sea_glass'},'shell':{'style':'sea_glass','font':'Monospace 12','contour':False},'extra':[1]},indent=4).encode()
            path=repo/'settings/preferences.json';path.write_bytes(original)
            prefs=Preferences(root/'state',repo);prefs.initialize();data=prefs.read()
            self.assertEqual(next((root/'state/settings-migrations').glob('schema-5-*')).read_bytes(),original)
            self.assertEqual(data['shell']['font'],'Monospace 12');self.assertFalse(data['shell']['contour'])
            self.assertEqual(data['shell']['outline_width'],2);self.assertTrue(data['shell']['translucent'])
            self.assertEqual(data['extra'],[1]);self.assertEqual(data['schema_version'],CURRENT_SCHEMA)

    def test_one_setting_updates_terminal_and_shell_without_fading_foreground(self):
        with tempfile.TemporaryDirectory() as directory:
            state=Path(directory)
            palette={'surface':'#abcdef','elevated':'#112233','fg':'#ffffff','material':'sea_glass'}
            (state/'gtk-apps-theme.json').write_text(json.dumps(palette))
            (state/'hyprshell.css').write_text('/* keep existing theme */\n')
            publish({'translucent':True,'transparency':40},state)
            self.assertIn('background_opacity 0.60',(state/'kitty-opacity.conf').read_text())
            self.assertEqual(json.loads((state/'gtk-apps-theme.json').read_text())['surface_opacity'],.6)
            self.assertIn('rgba(171,205,239,0.6)',(state/'hyprshell.css').read_text())
            publish({'translucent':False,'transparency':40},state)
            self.assertIn('background_opacity 1.00',(state/'kitty-opacity.conf').read_text())
            self.assertEqual(json.loads((state/'gtk-apps-theme.json').read_text())['surface_opacity'],1)
            self.assertEqual((state/'hyprshell.css').read_text().count('Shared surface effects'),1)
            self.assertEqual(json.loads((state/'gtk-apps-theme.json').read_text())['fg'],'#ffffff')

    def test_appearance_bounds_are_validated(self):
        for bad in ({'outline_width':0},{'outline_strength':101},{'transparency':71},{'translucent':1}):
            with self.assertRaises(ValueError):validate(bad)

    def test_schema_six_keeps_existing_opacity_and_exact_backup(self):
        for translucent in (False, True):
            with self.subTest(translucent=translucent), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); repo=root/'repo'; (repo/'settings').mkdir(parents=True)
                previous={'schema_version':6,'shell':{'transparency':57,'translucent':translucent,'font':'Monospace 13','launcher_icon':'spark'},'unknown':{'keep':1}}
                original=json.dumps(previous,indent=4).encode(); (repo/'settings/preferences.json').write_bytes(original)
                prefs=Preferences(root/'state',repo);prefs.initialize(); data=prefs.read()
                self.assertEqual(next((root/'state/settings-migrations').glob('schema-6-*')).read_bytes(),original)
                self.assertEqual({key:data['shell'][key] for key in previous['shell']},previous['shell'])
                self.assertEqual(data['shell']['bar_transparency'],57)
                self.assertEqual(data['shell']['icon_size'],22)
                self.assertEqual(data['shell']['launcher_icon_size'],28)
                self.assertEqual(data['unknown'],previous['unknown'])
                prefs.initialize(); self.assertEqual(prefs.read(),data)

    def test_bar_opacity_is_independent_from_shell_and_terminal(self):
        from surface_effects import opacity
        settings=validate({'bar_transparency':60,'transparency':15})
        self.assertAlmostEqual(opacity(settings,'bar'),.4)
        self.assertAlmostEqual(opacity(settings),.85)
        settings['translucent']=False
        self.assertEqual(opacity(settings,'bar'),1)
        self.assertEqual(opacity(settings),1)
        from shell_preferences import effective, has_custom_tuning
        custom = validate({'pill_padding': 5, 'pill_padding_h': 20, 'icon_size': 18, 'fine_tune': False})
        self.assertTrue(has_custom_tuning(custom))
        self.assertEqual(effective(custom)['pill_padding'], 7)
        self.assertEqual(effective(custom)['pill_padding_h'], 14)
        self.assertEqual(effective(custom)['icon_size'], 22)
        tuned = validate({**custom, 'fine_tune': True})
        self.assertEqual(effective(tuned)['pill_padding'], 5)
        self.assertEqual(effective(tuned)['pill_padding_h'], 20)
        self.assertEqual(effective(tuned)['icon_size'], 18)
        for bad in ({'bar_transparency':71},{'icon_size':True},{'icon_size':33},{'launcher_icon_size':19},{'pill_padding':1},{'pill_padding':17},{'pill_padding':True},{'pill_padding_h':3},{'pill_padding_h':33},{'pill_padding_h':True},{'fine_tune':'yes'}):
            with self.assertRaises(ValueError):validate(bad)

    def test_selected_launcher_artwork_is_shared_with_navigation(self):
        from shell_preferences import launcher_gicon
        self.assertEqual(launcher_gicon(validate({'launcher_icon':'spark'})).get_names()[0],'kanso-spark-symbolic')
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'personal.svg';path.write_text('<svg/>')
            icon=launcher_gicon(validate({'launcher_custom_icon':str(path)}))
            self.assertEqual(icon.get_file().get_path(),str(path))

    def test_modern_gtk_requests_background_blur_and_opaque_surfaces_remove_it(self):
        from surface_effects import backdrop_css
        from gi.repository import Gtk
        with patch.object(Gtk,'get_major_version',return_value=4), patch.object(Gtk,'get_minor_version',return_value=24):
            self.assertIn('backdrop-filter: blur(20px)',backdrop_css({'surface_opacity':.7},'.owned'))
            self.assertIn('backdrop-filter: none',backdrop_css({'surface_opacity':1},'.owned'))
            self.assertIn('backdrop-filter: none',backdrop_css({'surface_opacity':.7,'blur_size':0},'.owned'))
            for strength in (1,3,20):
                self.assertIn('backdrop-filter: blur(20px)',backdrop_css({'surface_opacity':.7,'blur_size':strength},'.owned'))
        with patch.object(Gtk,'get_major_version',return_value=4), patch.object(Gtk,'get_minor_version',return_value=22):
            self.assertEqual(backdrop_css({'surface_opacity':.7},'.owned'),'')

    def test_empty_yay_query_is_current_but_failures_keep_diagnostics(self):
        with patch('system_updates.subprocess.run',return_value=Mock(returncode=1,stdout='',stderr='')):
            self.assertEqual(execute(['yay','-Qua'],empty_is_current=True),'')
            with self.assertRaisesRegex(RuntimeError,'code 1'):execute(['yay','-Qua'])
        with patch('system_updates.subprocess.run',return_value=Mock(returncode=1,stdout='',stderr='AUR network unavailable')):
            with self.assertRaisesRegex(RuntimeError,'network unavailable'):execute(['yay','-Qua'],empty_is_current=True)

    def test_saver_restores_only_its_own_profile_and_does_not_repeat_user_override(self):
        with tempfile.TemporaryDirectory() as directory:
            state=Path(directory)/'state.json';current=['performance'];calls=[]
            def profile(*args):
                if args==('get',):return current[0]
                calls.append(args);current[0]=args[1];return ''
            with patch('battery_saver.profile',side_effect=profile):
                battery_saver.sync('emergency',state);self.assertEqual(current[0],'power-saver')
                current[0]='balanced';battery_saver.sync('emergency',state)
                self.assertEqual(current[0],'balanced');battery_saver.sync('laptop',state)
                self.assertEqual(current[0],'balanced');self.assertFalse(state.exists())
                battery_saver.sync('emergency',state);battery_saver.sync('desk',state)
                self.assertEqual(current[0],'balanced')
            self.assertEqual(calls,[('set','power-saver'),('set','power-saver'),('set','balanced')])

    def test_automatic_saver_works_without_charge_threshold_support(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);scripts=root/'scripts';scripts.mkdir();runtime=root/'runtime';runtime.mkdir();binaries=root/'bin';binaries.mkdir()
            battery=root/'supplies/BAT0';battery.mkdir(parents=True);(battery/'capacity').write_text('14\n');(battery/'status').write_text('Discharging\n')
            backlight=root/'backlight/panel';backlight.mkdir(parents=True)
            for name in ('device_mode.sh','battery_mode_controller.sh','battery_saver.py'):shutil.copy(ROOT/'scripts'/name,scripts/name)
            def executable(name,body):
                path=binaries/name;path.write_text('#!/bin/sh\n'+body);path.chmod(0o755)
            profile=root/'profile';profile.write_text('balanced')
            executable('powerprofilesctl','if [ "$1" = get ]; then cat "$TEST_PROFILE"; else printf "%s" "$2" > "$TEST_PROFILE"; fi\n')
            executable('brightnessctl','printf "%s\\n" "$*" >> "$TEST_BRIGHTNESS"\n')
            executable('notify-send','exit 0\n');executable('logger','exit 0\n')
            env={**os.environ,'PATH':str(binaries)+':'+os.environ['PATH'],'XDG_RUNTIME_DIR':str(runtime),'PYTHONPATH':str(ROOT/'scripts'),'DOTFILES_POWER_SUPPLY_ROOT':str(root/'supplies'),'DOTFILES_BACKLIGHT_ROOT':str(root/'backlight'),'DOTFILES_BATTERY_MODE_ONCE':'1','TEST_PROFILE':str(profile),'TEST_BRIGHTNESS':str(root/'brightness.log')}
            subprocess.run(['bash',str(scripts/'battery_mode_controller.sh')],env=env,check=True,timeout=10)
            self.assertEqual((runtime/'battery-mode.state').read_text().strip(),'emergency')
            self.assertEqual(profile.read_text(),'power-saver');self.assertIn('set 20%',(root/'brightness.log').read_text())
            (battery/'capacity').write_text('70\n')
            subprocess.run(['bash',str(scripts/'battery_mode_controller.sh')],env=env,check=True,timeout=10)
            self.assertEqual(profile.read_text(),'balanced')

    def test_battery_saver_handles_corrupt_state(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / 'state.json'
            state.write_text('{invalid-json')
            current = ['power-saver']
            def profile(*args):
                if args == ('get',): return current[0]
                current[0] = args[1]; return ''
            with patch('battery_saver.profile', side_effect=profile):
                # Should not raise exception and should unlink corrupted state
                battery_saver.sync('laptop', state)
                self.assertFalse(state.exists())

    def test_bar_settings_advanced_expander_and_navigation_order(self):
        import settings_app
        import settings_shell
        from gi.repository import Gtk

        keys = [item[0] for item in settings_app.PAGES]
        self.assertEqual(keys[0], 'about')
        self.assertNotIn('welcome', keys)
        self.assertFalse(hasattr(settings_app.Settings, 'fine_tune'))
        self.assertEqual(settings_app.Settings().page, 'about')

        def render_rows(data):
            rows, sections, advanced_sections = [], [], []
            slider_callbacks, button_callbacks = [], {}
            class FakeApp:
                palette = {'theme': 'violet'}
                backend = Mock()
                def section(self, box, title):
                    sections.append(title)
                    return ('section', title)
                def advanced(self, container, title='More options', expanded=False, standalone=True, meta=''):
                    advanced_sections.append((title, standalone))
                    return ('advanced', title)
                def row(self, card, label, detail, control, aliases=''):
                    rows.append((card, label, detail))
                def dropdown(self, *args, **kwargs): return Gtk.Box()
                def toggle(self, *args, **kwargs): return Gtk.Box()
                def slider(self, value, callback, *args, **kwargs):
                    slider_callbacks.append(callback)
                    return Gtk.Box()
                def segmented(self, *args, **kwargs): return Gtk.Box()
                def button(self, label, callback, *args, **kwargs):
                    button_callbacks[label] = callback
                    return Gtk.Button(label=label)
                def change(self, fn, **kwargs):
                    fn()
            with patch.object(settings_shell, '_display_controls'):
                settings_shell.build(FakeApp(), Gtk.Box(), validate(data))
            return {(label): (card, detail) for card, label, detail in rows}, sections, advanced_sections, slider_callbacks, button_callbacks, FakeApp

        rows, sections, advanced_sections, _, _, _ = render_rows({'fine_tune': False})
        self.assertEqual(sections, [None, 'Indicators', 'Customize actions'])
        self.assertEqual(advanced_sections, [
            ('Typography, transparency & spacing', False),
            ('Custom launcher icon & size', False),
        ])
        self.assertNotIn('Fine-tune proportions', rows)
        self.assertNotIn('Appearance', rows)
        for core_label in ('Layout', 'Corners', 'Outlines', 'Drop shadow'):
            self.assertEqual(rows[core_label][0], ('section', None))
        for style_label in (
            'Use theme font', 'Font', 'Bar transparency',
            'Pill padding across the bar', 'Pill padding along the bar',
            'Status icon size', 'Outline thickness', 'Outline contrast',
            'Screen edge margin', 'Default proportions',
        ):
            self.assertEqual(rows[style_label][0], ('advanced', 'Typography, transparency & spacing'))
        for launcher_label in ('Launcher icon size', 'Your own launcher icon'):
            self.assertEqual(rows[launcher_label][0], ('advanced', 'Custom launcher icon & size'))
        self.assertEqual(rows['Bar actions'][0], ('section', 'Customize actions'))
        self.assertNotIn('Provider', rows)

        locked_rows, _, _, _, _, _ = render_rows({'translucent': False})
        self.assertIn('Translucent backgrounds in Appearance', locked_rows['Bar transparency'][1])

        # Editing an advanced proportion slider enables fine_tune; resetting clears it.
        backend = Mock()
        class LiveFakeApp:
            palette = {'theme': 'violet'}
            def __init__(self):
                self.backend = backend
                self.slider_cbs = {}
                self.reset_cb = None
            def section(self, box, title): return title
            def advanced(self, container, title='More options', expanded=False, standalone=True, meta=''): return title
            def row(self, card, label, detail, control, aliases=''):
                if control in self.slider_cbs:
                    self.slider_cbs[label] = self.slider_cbs.pop(control)
            def dropdown(self, *args, **kwargs): return Gtk.Box()
            def toggle(self, *args, **kwargs): return Gtk.Box()
            def slider(self, value, callback, *args, **kwargs):
                box = Gtk.Box()
                self.slider_cbs[box] = callback
                return box
            def segmented(self, *args, **kwargs): return Gtk.Box()
            def button(self, label, callback, *args, **kwargs):
                if label == 'Reset sliders':
                    self.reset_cb = callback
                return Gtk.Button(label=label)
            def change(self, fn, **kwargs): fn()
        live_app = LiveFakeApp()
        with patch.object(settings_shell, '_display_controls'):
            settings_shell.build(live_app, Gtk.Box(), validate({'pill_padding': 5, 'fine_tune': True}))
        live_app.slider_cbs['Pill padding across the bar'](9)
        backend.shell_change.assert_called_with(pill_padding=9, fine_tune=True)
        live_app.reset_cb()
        self.assertFalse(backend.shell_change.call_args.kwargs['fine_tune'])

    def test_bar_display_widgets_follow_topology_and_saved_positions(self):
        from settings_app import Settings
        import settings_shell
        from gi.repository import Gtk

        app = Settings()
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        backend = Mock()
        built_in = Mock(get_connector=Mock(return_value='eDP-1'), get_model=Mock(return_value='Laptop'))
        external = Mock(get_connector=Mock(return_value='HDMI-A-1'), get_model=Mock(return_value='External monitor'))
        monitors = [built_in, external]
        model = Mock(get_n_items=lambda: len(monitors), get_item=lambda index: monitors[index])
        display = Mock()
        display.Display.get_default.return_value.get_monitors.return_value = model

        def row(title):
            def find(box):
                child = box.get_first_child()
                while child is not None:
                    if child.has_css_class('setting-row'):
                        if child.get_first_child().get_first_child().get_label() == title:
                            return child
                    elif isinstance(child, Gtk.Box):
                        found = find(child)
                        if found is not None:
                            return found
                    child = child.get_next_sibling()
                return None
            return find(card)

        prefs = validate({'display_positions': {'HDMI-A-1': 'bottom'}})
        with patch.object(settings_shell, 'Gdk', display), \
             patch.object(app, 'watch_bar_displays') as watch, \
             patch.object(app, 'change', side_effect=lambda fn, **_: fn()), \
             patch.object(app, 'backend', backend):
            settings_shell._display_controls(app, card, prefs)
            _, rebuild, update = watch.call_args.args
            self.assertFalse(row('Displays').get_visible())
            self.assertIs(row('Position').get_next_sibling(), row('Built-in display'))
            self.assertIs(row('Built-in display').get_next_sibling(), row('External monitor'))
            self.assertEqual(row('External monitor').get_last_child().get_selected(), 2)
            row('Built-in display').get_last_child().set_selected(1)
            backend.shell_change.assert_called_once_with(display_position=('eDP-1', 'left'))

            row('Show bar on all displays').get_last_child().set_active(False)
            backend.shell_change.assert_called_with(
                show_on_all_displays=False, connected_displays=('eDP-1', 'HDMI-A-1'))
            self.assertTrue(row('Displays').get_visible())
            picker = row('Displays').get_last_child()
            check = picker.get_popover().get_child().get_last_child()
            check.set_active(False)
            backend.shell_change.assert_called_with(display_visibility=('HDMI-A-1', False),
                                                  connected_displays=('eDP-1', 'HDMI-A-1'))
            update({**prefs, 'display_positions': {'eDP-1': 'right', 'HDMI-A-1': 'bottom'}})
            self.assertEqual(row('Built-in display').get_last_child().get_selected(), 3)
            self.assertFalse(row('Displays').get_visible())

            monitors.remove(external)
            rebuild()
            self.assertIsNone(row('External monitor'))
            self.assertEqual(row('Position').get_last_child().get_selected(), 3)

    def test_settings_row_alignment_wrap_and_slider_readout_width(self):
        from gi.repository import Gtk, Pango
        from settings_app import Settings

        app = Settings()
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        control = Gtk.Switch()
        row = app.row(card, 'Title', 'VeryLongPathWithoutSpaces/' * 4, control)
        labels = row.get_first_child()
        self.assertEqual(labels.get_valign(), Gtk.Align.CENTER)
        subtitle = labels.get_first_child().get_next_sibling()
        self.assertEqual(subtitle.get_wrap_mode(), Pango.WrapMode.WORD_CHAR)

        slider = app.slider(14, lambda *_: None, minimum=0, maximum=100, suffix=' px')
        readout = slider.get_last_child()
        self.assertGreaterEqual(readout.get_width_chars(), len('100 px'))

        # Value controls sync row dimming automatically; plain action buttons do not.
        font_btn = Gtk.FontButton()
        font_btn.set_sensitive(False)
        font_row = app.row(card, 'Font', '', font_btn)
        self.assertTrue(font_row.has_css_class('dimmed-row'))
        font_btn.set_sensitive(True)
        self.assertFalse(font_row.has_css_class('dimmed-row'))

        action_btn = Gtk.Button(label='Selected')
        action_btn.set_sensitive(False)
        action_row = app.row(card, 'Theme', '', action_btn)
        self.assertFalse(action_row.has_css_class('dimmed-row'))

        box = app.new_page('shell')
        advanced = app.advanced(box, 'Typography, transparency & spacing')
        hidden_row = app.row(advanced, 'Vertical pill padding', '', Gtk.Box(), aliases='padding')
        match, expanders = Settings._find_search_match(box, ['padding'])
        self.assertIs(match, hidden_row)
        self.assertEqual(len(expanders), 1)
        self.assertFalse(expanders[0].get_expanded())
        expanders[0].set_expanded(True)
        self.assertTrue(expanders[0].get_expanded())

    def test_shell_change_uses_live_reload_action_and_skips_unneeded_hyprctl(self):
        from settings_backend import Backend

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / 'repo'
            (repo / 'settings').mkdir(parents=True)
            shutil.copy2(ROOT / 'settings/defaults.json', repo / 'settings/preferences.json')
            prefs = Preferences(root / 'state', repo)
            prefs.initialize()
            backend = Backend(root / 'state')
            backend.preferences = prefs
            commands = []
            def fake_run(*args, **kwargs):
                commands.append(args)
                return subprocess.CompletedProcess(list(args), 0, '', '')
            with patch('settings_backend.run', side_effect=fake_run), \
                 patch('surface_effects.publish'):
                backend.shell_change(pill_padding=10, pill_padding_h=22, fine_tune=True)

            # Should invoke gapplication reload-preferences instead of restarting kanso-shell.service,
            # and should not run hyprctl reload or pkill kitty when blur/translucent/transparency did not change.
            self.assertIn(('gapplication', 'action', 'org.kanso_os.Shell', 'reload-preferences'), commands)
            self.assertFalse(any(cmd[:3] == ('systemctl', '--user', 'restart') for cmd in commands))
            self.assertNotIn(('hyprctl', 'reload'), commands)
            self.assertFalse(any(cmd[0] == 'pkill' for cmd in commands))

    def test_system_profile_picture_hyprlock_and_about_layout(self):
        from PIL import Image
        import render_hyprlock
        from settings_app import Settings
        from settings_backend import Backend
        from gi.repository import Gtk

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / 'state'
            state.mkdir()
            (state / 'active-theme').write_text('sea_glass\n')
            (state / 'appearance-mode').write_text('dark\n')
            backend = Backend(state)
            backend.preferences = Preferences(state, ROOT)

            toml = ROOT / 'themes/sea_glass/palette.toml'
            without_avatar = render_hyprlock.render(toml, 'dark', None)
            self.assertNotIn('size = 176', without_avatar)
            self.assertIn('size = 420, 290', without_avatar)

            src = root / 'avatar.jpg'
            Image.new('RGB', (320, 180), (40, 120, 210)).save(src)
            saved = Path(backend.set_profile_picture(str(src)))
            self.assertTrue(saved.is_file())
            with Image.open(saved) as out:
                self.assertEqual(out.size, (512, 512))

            hyprlock_text = (state / 'hyprlock.conf').read_text()
            self.assertIn(f'path = {saved.resolve()}', hyprlock_text)
            self.assertIn('size = 176\n    rounding = -1', hyprlock_text)
            self.assertIn('size = 420, 480', hyprlock_text)

            app = Settings(backend=backend)
            box = app.new_page('about')
            app.build_about(box, backend.about())
            hero_card = box.get_first_child().get_next_sibling()
            self.assertTrue(hero_card.has_css_class('system-hero-card'))

            def walk(w):
                yield w
                c = w.get_first_child()
                while c:
                    yield from walk(c)
                    c = c.get_next_sibling()

            buttons = [w for w in walk(box) if isinstance(w, Gtk.Button)]
            self.assertTrue(any(b.has_css_class('avatar-button') for b in buttons))
            action_buttons = [b for b in buttons if b.has_css_class('avatar-action-btn')]
            self.assertEqual(len(action_buttons), 2)
            self.assertTrue(all(b.is_sensitive() for b in action_buttons))
            images = [w.get_icon_name() for w in walk(box) if isinstance(w, Gtk.Image)]
            self.assertNotIn('camera-photo-symbolic', images)
            labels = [w.get_text() for w in walk(box) if isinstance(w, Gtk.Label)]
            self.assertTrue(any(w.has_css_class('system-os-name') for w in walk(box)))
            self.assertTrue(any(w.has_css_class('system-os-version') for w in walk(box)))
            self.assertIn(f"v{backend.about()['desktop_version']}", labels)
            hero = hero_card.get_first_child()
            right_col = hero.get_last_child()
            self.assertEqual(right_col.get_orientation(), Gtk.Orientation.VERTICAL)
            self.assertEqual(right_col.get_halign(), Gtk.Align.END)
            os_block = right_col.get_first_child()
            self.assertEqual(os_block.get_valign(), Gtk.Align.START)
            self.assertTrue(any(w.has_css_class('system-os-name') for w in walk(os_block)))
            copy_btn = right_col.get_last_child()
            self.assertIsInstance(copy_btn, Gtk.Button)
            self.assertEqual(copy_btn.get_label(), 'Copy specs')
            self.assertEqual(copy_btn.get_halign(), Gtk.Align.END)
            self.assertEqual(copy_btn.get_valign(), Gtk.Align.END)
            rename_btn = next(b for b in buttons if b.get_label() == 'Rename')
            rename_controls = rename_btn.get_parent()
            rename_row = rename_controls.get_parent()
            self.assertIs(rename_row.get_last_child(), rename_controls)
            self.assertIs(rename_controls.get_first_child(), rename_btn)
            self.assertIsInstance(rename_controls.get_last_child(), Gtk.Label)
            self.assertTrue(rename_controls.get_last_child().has_css_class('kv-value'))
            self.assertEqual(backend.about()['desktop_version'], '0.1.3')

            backend.clear_profile_picture()
            self.assertFalse(saved.exists())
            self.assertNotIn('size = 176', (state / 'hyprlock.conf').read_text())

            cleared_box = app.new_page('about')
            app.build_about(cleared_box, backend.about())
            cleared_actions = [b for b in walk(cleared_box) if isinstance(b, Gtk.Button) and b.has_css_class('avatar-action-btn')]
            self.assertEqual(len(cleared_actions), 2)
            self.assertTrue(cleared_actions[0].is_sensitive())
            self.assertFalse(cleared_actions[1].is_sensitive())

    def test_xkb_layouts_loads_all_system_layouts_with_searchable_dropdown(self):
        from gi.repository import Gtk
        from settings_app import Settings
        from settings_backend import xkb_layouts

        layouts = xkb_layouts()
        codes = {code for code, _ in layouts}
        self.assertGreater(len(layouts), 20)
        self.assertIn('us', codes)
        self.assertIn('de', codes)

        app = Settings()
        box = app.new_page('input')
        app.build_input(box, {
            'values': {
                'input:kb_layout': 'de',
                'input:repeat_delay': 250,
                'input:repeat_rate': 25,
                'input:left_handed': False,
                'input:touchpad:natural_scroll': True,
                'input:touchpad:tap-to-click': True,
                'input:touchpad:disable_while_typing': True,
            },
            'pointer': {'speed': 100, 'acceleration': False},
            'shortcuts': [],
        })

        def walk(w):
            yield w
            c = w.get_first_child()
            while c:
                yield from walk(c)
                c = c.get_next_sibling()

        dropdown = next(w for w in walk(box) if isinstance(w, Gtk.DropDown))
        self.assertTrue(dropdown.get_enable_search())
        self.assertEqual(dropdown.get_model().get_n_items(), len(layouts))

