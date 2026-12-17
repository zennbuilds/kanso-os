#!/usr/bin/env python3
"""Check owned layer motion/input in an explicitly opted-in native test session."""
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
    parser.add_argument('--mode', choices=('spring', 'reduced', 'native', 'contrast'), default='spring')
    parser.add_argument('--early-close', action='store_true')
    parser.add_argument('--interactive', action='store_true', help='Wait for a real press/release on the GTK control')
    parser.add_argument('--trace', type=Path)
    args = parser.parse_args()
    if args.interactive and (args.mode != 'spring' or args.early_close): parser.error('Interactive input needs a settled spring pane')
    build = args.build_dir.expanduser().resolve()
    control.preflight(build)
    if not control.loaded(build): parser.error('Explicitly enable the renderer in the intended native test session first')
    library = build/'libnative-material-client.so'
    receipt = json.loads((build/'build.json').read_text())
    if receipt['files'].get(library.name) != control.sha(library): parser.error('GTK library differs from its receipt')
    if args.trace and Path(__file__).resolve().parents[1] in args.trace.expanduser().resolve().parents:
        parser.error('Keep experiment traces outside the source checkout')
    ctypes.CDLL('libgtk4-layer-shell.so')
    import gi
    gi.require_version('Gtk', '4.0'); gi.require_version('Gtk4LayerShell', '1.0')
    from gi.repository import Gtk, Gdk, GLib, Gtk4LayerShell as Layer
    client = ctypes.CDLL(str(library))
    client.native_glass_attach.argtypes = [ctypes.c_void_p] + [ctypes.c_uint]*4
    client.native_glass_attach.restype = ctypes.c_int
    for name in ('native_glass_prepare', 'native_glass_motion'):
        fn = getattr(client, name); fn.argtypes = [ctypes.c_void_p, ctypes.c_int]; fn.restype = ctypes.c_int
    app = Gtk.Application(application_id='dev.native_material.MotionFixture')
    observations, events, errors = [], [], []
    windows = []
    def status():
        return json.loads(control.run('hyprctl', 'materialstatus'))
    baseline = status()
    assert baseline['protocol'] >= 4
    monitor = json.loads(control.run('hyprctl', '-j', 'monitors'))[0]
    point = [monitor['x'] + monitor['width']/monitor['scale']/2 + 120,
             monitor['y'] + monitor['height']/monitor['scale']/2 - 50]
    pointer_before = json.loads(control.run('hyprctl', '-j', 'cursorpos'))
    state = dict(stage='opening', started=0, deadline=0, previous=baseline, resized=False, closed=False, pressed=False, clicks=0)

    def guarded(fn):
        def call():
            try: return fn()
            except Exception as error:
                errors.append(repr(error)); app.quit(); return GLib.SOURCE_REMOVE
        return call
    def motion_event(_, x, y):
        events.append(dict(time=time.monotonic(), local=[x, y], stage=state['stage'], pressed=state['pressed']))
    def tick():
        now = time.monotonic(); current = status()
        regions = [r for r in current['regions'] if r['motion']]
        pane = regions[0] if regions else None
        observations.append(dict(time=now, stage=state['stage'], region=pane,
            opens=current['motion_opens'], resizes=current['motion_resizes'], closes=current['motion_closes'],
            hits=current['motion_hits'], pointer_updates=current['motion_pointer_updates'], leases=current['motion_leases'],
            closing_cache=current['closing_cache'], surfaces=current['surfaces']))
        elapsed = now - state['started']
        assert now < state['deadline'], 'Native motion fixture deadline'
        if state['stage'] == 'opening':
            if not state.get('mapped'):
                mapped = any(r['surface_width'] == 500 and r['surface_height'] == 320 for r in current['regions'])
                if not mapped: return GLib.SOURCE_CONTINUE
                state.update(mapped=True, started=now)
                elapsed = 0
            if args.mode == 'spring' and args.early_close and current['motion_opens'] > baseline['motion_opens'] and pane and .15 < pane['motion']['alpha'] < .95:
                assert pane and pane['motion']['animating'], 'Early close missed native opening'
                state['preclose'] = pane['motion']['box']; close(); return GLib.SOURCE_CONTINUE
            if elapsed < 1.2: return GLib.SOURCE_CONTINUE
            assert not args.early_close, 'Early close missed the partly visible opening'
            if args.mode == 'spring':
                assert pane and not pane['motion']['animating'], 'Spring did not settle'
                assert current['motion_opens'] == baseline['motion_opens'] + 1
                assert current['motion_hits'] > baseline['motion_hits'], 'No native hit testing through moving geometry'
                assert len(events) > 2, 'GTK received no moving local pointer coordinates'
                opening = [o['region']['motion']['box'] for o in observations if o['region'] and o['stage'] == 'opening']
                goal = pane['motion']['goal']
                assert any(box[2] < goal[2]*.98 for box in opening), 'Opening did not expose reduced visible geometry'
                assert any(box[2] > goal[2] + .05 for box in opening), 'No elastic overshoot observed'
                # A stationary off-centre pointer must change local position as
                # the pane scales, rather than remaining at the native goal.
                xs = [e['local'][0] for e in events if e['stage'] == 'opening']
                assert max(xs) - min(xs) > .1, 'Pointer coordinates stayed at the destination box'
                # GTK can begin dispatching pointer events after the fast
                # opening shoulder. Every received off-centre coordinate must
                # still share the inverse scale around the pane's centre;
                # native origin-only subtraction has a different axis ratio.
                for event in events:
                    if event['stage'] != 'opening': continue
                    x, y = event['local']
                    assert abs((x-250)/120 - (y-160)/-50) < .0002, 'GTK coordinates did not share the visible inverse scale'
            else:
                assert current['motion_opens'] == baseline['motion_opens'], 'Fallback/native mode acquired a spring'
                if args.mode == 'reduced':
                    assert pane and not pane['motion']['animating']
                    assert current['motion_hits'] > baseline['motion_hits'], 'Immediate reveal did not refresh stationary input'
            if args.interactive:
                valid, bounds = state['button'].compute_bounds(windows[0]); assert valid
                goal = pane['motion']['goal']
                target = [goal[0] + bounds.get_x() + bounds.get_width()*.8, goal[1] + bounds.get_y() + bounds.get_height()/2]
                state.update(stage='waiting-click', deadline=now+30)
                print(json.dumps(dict(interactive_ready=True, click=[round(v) for v in target])), flush=True)
                return GLib.SOURCE_CONTINUE
            windows[0].set_default_size(620, 410)
            state['stage'] = 'resize'; state['started'] = now
        elif state['stage'] == 'waiting-click': return GLib.SOURCE_CONTINUE
        elif state['stage'] == 'resize':
            if elapsed < 1.2: return GLib.SOURCE_CONTINUE
            if args.mode == 'spring':
                assert current['motion_resizes'] > baseline['motion_resizes'], 'Settled resize warped'
                assert pane and not pane['motion']['animating'], 'Resize did not settle'
                assert pane['motion']['box'][2:] == [620, 320 if args.interactive else 410], pane
            if args.interactive:
                assert state['clicks'] == 1 and not state['pressed'], 'The real GTK button did not complete its click'
                assert current['motion_grab_updates'] > baseline['motion_grab_updates'], 'No native implicit-grab correction'
                assert any(e['pressed'] for e in events), 'GTK received no pointer coordinates while pressed'
            close()
        elif state['stage'] == 'closing':
            if current['closing_cache'] or elapsed < .8: return GLib.SOURCE_CONTINUE
            assert current['surfaces'] == baseline['surfaces'], 'Client attachment did not drain'
            assert current['motion_leases'] == baseline['motion_leases'], 'Motion configuration lease remained'
            if args.mode in ('spring', 'reduced'):
                assert current['motion_closes'] == baseline['motion_closes'] + 1, 'Owned closing path was not used'
            if args.mode == 'spring':
                assert current['closing_snapshots'] == baseline['closing_snapshots'] + 1
                assert current['closing_passes'] > baseline['closing_passes'], 'Native closing did not retain live glass'
            state['closed'] = True
            result = dict(mode=args.mode, early_close=args.early_close, observations=observations, pointer_events=events,
                baseline=baseline, final=current, preclose=state.get('preclose'))
            result.update(interactive=args.interactive, clicks=state['clicks'])
            if args.trace:
                path = args.trace.expanduser().resolve(); path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(result, indent=2)+'\n')
            print(json.dumps(dict(result='PASS', mode=args.mode, early_close=args.early_close,
                samples=len(observations), pointer_events=len(events), opens=current['motion_opens']-baseline['motion_opens'],
                resizes=current['motion_resizes']-baseline['motion_resizes'], closes=current['motion_closes']-baseline['motion_closes'],
                hits=current['motion_hits']-baseline['motion_hits'], final_leases=current['motion_leases'])), flush=True)
            app.quit(); return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE
    def close():
        state['stage'] = 'closing'; state['started'] = time.monotonic()
        windows.pop().destroy(); gc.collect()
    def activate(_):
        app.hold()
        settings = Gtk.Settings.get_default()
        settings.set_property('gtk-enable-animations', args.mode != 'reduced')
        settings.set_property('gtk-interface-contrast', Gtk.InterfaceContrast.MORE if args.mode == 'contrast' else Gtk.InterfaceContrast.NO_PREFERENCE)
        provider = Gtk.CssProvider()
        provider.load_from_string('window.motion-fixture { background: #202735; color: white; } '
            'window.motion-fixture.native-glass-pending, window.motion-fixture.native-glass-live { background: transparent; }')
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        win = Gtk.ApplicationWindow(application=app, decorated=False, title='Native glass motion fixture')
        win.add_css_class('motion-fixture'); win.set_default_size(500, 320)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_top=32, margin_start=32, margin_end=32)
        box.append(Gtk.Label(label='Native elastic glass\nGeometry and input move together'))
        button = Gtk.Button(label='A real GTK control'); box.append(button); win.set_child(box); state['button'] = button
        if args.interactive:
            gesture = Gtk.GestureClick(); gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            def pressed(*_):
                if state['stage'] != 'waiting-click': return
                state.update(pressed=True, stage='resize', started=time.monotonic())
                win.set_default_size(620, 320)
            def released(*_): state['pressed'] = False
            gesture.connect('pressed', pressed); gesture.connect('released', released); button.add_controller(gesture)
            button.connect('clicked', lambda _: state.update(clicks=state['clicks']+1))
        controller = Gtk.EventControllerMotion(); controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect('motion', motion_event); win.add_controller(controller)
        Layer.init_for_window(win); Layer.set_namespace(win, 'native-material-motion-fixture')
        Layer.set_layer(win, Layer.Layer.TOP); Layer.set_keyboard_mode(win, Layer.KeyboardMode.NONE); Layer.set_exclusive_zone(win, -1)
        assert client.native_glass_attach(hash(win), 24, 24, 9, 80)
        assert client.native_glass_prepare(hash(win), 1)
        if args.mode != 'native': assert client.native_glass_motion(hash(win), 1)
        assert control.run('hyprctl', 'dispatch', 'movecursor', str(round(point[0])), str(round(point[1]))).strip() == 'ok'
        windows.append(win); state.update(started=time.monotonic(), deadline=time.monotonic()+8)
        win.present()
        # Synchronous status queries can exceed this interval while recording.
        # Keep observation below GTK's input flush and paint priorities rather
        # than starving the very event delivery this fixture checks.
        GLib.timeout_add(16, guarded(tick), priority=GLib.PRIORITY_LOW)
    app.connect('activate', lambda current: guarded(lambda: activate(current))())
    try: app.run([sys.argv[0]])
    finally:
        for win in windows: win.destroy()
        control.run('hyprctl', 'dispatch', 'movecursor', str(pointer_before['x']), str(pointer_before['y']))
        if args.trace and not state['closed']:
            path = args.trace.expanduser().resolve(); path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(dict(result='failed', mode=args.mode, observations=observations,
                pointer_events=events, errors=errors, baseline=baseline), indent=2)+'\n')
    if errors or not state['closed']: raise RuntimeError(errors or 'Motion fixture ended early')


if __name__ == '__main__': main()
