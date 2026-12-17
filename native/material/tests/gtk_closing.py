#!/usr/bin/env python3
"""Exercise GTK layer and ordinary-window closing in an already opted-in native test session."""
from __future__ import annotations

import argparse
import ctypes
import gc
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import control


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-dir', type=Path, default=Path.home()/'.cache/native-material-build')
    parser.add_argument('--cycles', type=int, default=12)
    parser.add_argument('--surface', choices=('layer', 'tiled', 'floating'), default='layer')
    parser.add_argument('--material', choices=('glass', 'opaque', 'translucent'), default='glass')
    parser.add_argument('--close-delay-ms', type=int, default=100)
    parser.add_argument('--expect-native', action='store_true', help='Assert ordinary fallback creates no closing glass')
    parser.add_argument('--contrast', choices=('normal', 'more'), default='normal')
    args = parser.parse_args()
    if not 10 <= args.close_delay_ms <= 2000:
        parser.error('--close-delay-ms must be between 10 and 2000')
    if args.contrast == 'more' and (args.material != 'glass' or not args.expect_native):
        parser.error('Increased contrast requires --material glass --expect-native')
    if args.surface == 'layer' and args.material != 'glass':
        parser.error('The layer fixture requires explicit glass')
    if not 1 <= args.cycles <= 64:
        parser.error('--cycles must be between 1 and 64')
    build = args.build_dir.expanduser().resolve()
    control.preflight(build)
    if not control.loaded(build):
        parser.error('Enable the renderer explicitly in the intended native test session first')
    receipt = json.loads((build/'build.json').read_text())
    library = build/'libnative-material-client.so'
    if receipt['files'].get(library.name) != control.sha(library):
        parser.error('GTK library differs from its build receipt')

    ctypes.CDLL('libgtk4-layer-shell.so')
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Gtk4LayerShell', '1.0')
    from gi.repository import Gtk, Gdk, GLib, Gtk4LayerShell as Layer
    client = ctypes.CDLL(str(library))
    client.native_glass_attach.argtypes = [ctypes.c_void_p] + [ctypes.c_uint] * 4
    client.native_glass_attach.restype = ctypes.c_int
    client.native_glass_prepare.argtypes = [ctypes.c_void_p, ctypes.c_int]
    client.native_glass_prepare.restype = ctypes.c_int
    app = Gtk.Application(application_id='dev.native_material.ClosingFixture')
    windows, errors, observations = [], [], []
    baseline = json.loads(control.run('hyprctl', 'materialstatus'))
    if args.surface != 'layer' and not baseline['window_frames'] and not args.expect_native and args.material != 'glass':
        parser.error('Window tests require explicitly enabled glass frames')
    state = dict(cycle=0, deadline=0, before=0, clients=int(baseline['surfaces']))

    def status():
        return json.loads(subprocess.check_output(['hyprctl', 'materialstatus'], text=True, timeout=3))

    def guarded(callback):
        def run():
            try:
                return callback()
            except Exception as error:
                errors.append(str(error))
                app.quit()
                return GLib.SOURCE_REMOVE
        return run

    def open_window():
        win = Gtk.ApplicationWindow(application=app, decorated=False, title='Native glass closing fixture')
        win.set_default_size(360, 260)
        win.add_css_class('closing-fixture')
        win.set_child(Gtk.Label(label='Native foreground\nLive glass during closing'))
        if args.surface == 'layer':
            Layer.init_for_window(win)
            Layer.set_namespace(win, 'native-material-closing-fixture')
            Layer.set_layer(win, Layer.Layer.TOP)
            Layer.set_keyboard_mode(win, Layer.KeyboardMode.NONE)
            Layer.set_exclusive_zone(win, -1)
        if args.material == 'glass':
            assert client.native_glass_attach(hash(win), 24, 24, 9, 80)
            assert client.native_glass_prepare(hash(win), 1), 'Preparation API rejected the capable attachment'
            assert win.has_css_class('native-glass-pending') == (args.contrast != 'more'), 'Unexpected pending/contrast style'
        windows.append(win)
        win.present()
        state['deadline'] = time.monotonic() + 4
        GLib.timeout_add(20, guarded(activated))
        return GLib.SOURCE_REMOVE

    def activated():
        if args.material == 'glass' and not args.expect_native and not windows[0].has_css_class('native-glass-live'):
            assert time.monotonic() < state['deadline'], 'Glass activation deadline'
            return GLib.SOURCE_CONTINUE
        if args.surface != 'layer':
            clients = json.loads(control.run('hyprctl', 'clients', '-j'))
            own = [item for item in clients if item['pid'] == os.getpid() and item['title'] == 'Native glass closing fixture']
            if not own:
                assert time.monotonic() < state['deadline'], 'Native window mapping deadline'
                return GLib.SOURCE_CONTINUE
            address = own[0]['address']
            for command in [('setfloating' if args.surface == 'floating' else 'settiled', f'address:{address}')]:
                assert control.run('hyprctl', 'dispatch', *command).strip() == 'ok'
            if args.surface == 'floating':
                assert control.run('hyprctl', 'dispatch', 'resizewindowpixel', f'exact 360 260,address:{address}').strip() == 'ok'
                assert control.run('hyprctl', 'dispatch', 'movewindowpixel', f'exact 1000 250,address:{address}').strip() == 'ok'
        GLib.timeout_add(args.close_delay_ms, guarded(close_window))
        return GLib.SOURCE_REMOVE

    def close_window():
        before = status()
        state['before'] = before['closing_snapshots']
        state['passes'] = before['closing_passes']
        state['window_passes'] = before.get('closing_window_passes', 0)
        windows.pop().destroy()
        gc.collect()
        state['deadline'] = time.monotonic() + 4
        GLib.timeout_add(20, guarded(closed))
        return GLib.SOURCE_REMOVE

    def closed():
        current = status()
        assert current['closing_snapshots'] == state['before'] + (0 if args.expect_native else 1), current
        if current['closing_cache']:
            assert time.monotonic() < state['deadline'], 'Native closing animation deadline'
            return GLib.SOURCE_CONTINUE
        if args.expect_native:
            assert current['closing_passes'] == state['passes'], 'Fallback retained closing glass'
        else:
            assert current['closing_passes'] > state['passes'], 'Closing lens was not queued'
        if args.surface != 'layer' and not args.expect_native:
            assert current['closing_window_passes'] > state['window_passes'], 'Ordinary window lens was not queued'
        assert current['surfaces'] == state['clients'], 'Closed client material remained attached'
        observations.append(current['closing_passes'] - state['passes'])
        state['cycle'] += 1
        if state['cycle'] < args.cycles:
            GLib.idle_add(guarded(open_window))
        else:
            print(json.dumps(dict(native_closing_cycles=state['cycle'], surface=args.surface, material=args.material,
                                  close_delay_ms=args.close_delay_ms, expect_native=args.expect_native, contrast=args.contrast, closing_passes=observations,
                                  final_closing_cache=current['closing_cache'], live_clients=current['surfaces'])), flush=True)
            app.quit()
        return GLib.SOURCE_REMOVE

    def activate(_):
        app.hold()
        settings = Gtk.Settings.get_default()
        settings.set_property('gtk-interface-contrast', Gtk.InterfaceContrast.MORE if args.contrast == 'more' else Gtk.InterfaceContrast.NO_PREFERENCE)
        provider = Gtk.CssProvider()
        background = '#202735' if args.material != 'translucent' else 'rgba(32,39,53,0.35)'
        provider.load_from_string(f'window.closing-fixture {{ background: {background}; color: white; }} '
            'window.closing-fixture.native-glass-live, window.closing-fixture.native-glass-pending { background: transparent; }')
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        open_window()

    app.connect('activate', lambda current: guarded(lambda: activate(current))())
    try:
        app.run([sys.argv[0]])
    finally:
        for win in windows:
            win.destroy()
    if errors:
        raise RuntimeError(errors)
    if state['cycle'] != args.cycles:
        raise RuntimeError('Native closing fixture ended before completion')


if __name__ == '__main__':
    main()
