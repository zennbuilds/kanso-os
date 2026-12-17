#!/usr/bin/env python3
"""Exercise the real Settings UI in the guest; no fake system adapters."""
import json
import os
from pathlib import Path
import sys

if Path('/etc/hostname').read_text().strip() != 'desktop-lab' or os.environ.get('USER') != 'tester':
    raise SystemExit('This UI driver only runs inside the desktop-lab VM.')

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from settings_app import Settings, PAGES
from ui_selectors import resolve
from gi.repository import GLib, Gtk

ROOT = Path.home() / '.local/state/dotfiles-vm-driver'
ROOT.mkdir(parents=True, exist_ok=True)
app = Settings()


def children(widget):
    child = widget.get_first_child()
    while child:
        yield child
        child = child.get_next_sibling()


def walk(widget, path=''):
    yield path, widget
    for i, child in enumerate(children(widget)):
        yield from walk(child, f'{path}.{i}' if path else str(i))


def tree():
    result = []
    for window_index, window in enumerate(Gtk.Window.get_toplevels()):
        for path, widget in walk(window):
            entry = {'path': str(window_index)+':'+path, 'type': type(widget).__name__,
                     'visible': widget.get_visible(), 'mapped': widget.get_mapped(),
                     'sensitive': widget.is_sensitive(), 'width': widget.get_width(),
                     'height': widget.get_height(), 'classes': widget.get_css_classes()}
            if isinstance(widget, Gtk.Label):
                entry['text'] = widget.get_text()
            elif isinstance(widget, Gtk.Button):
                entry['text'] = widget.get_label() or ' '.join(child.get_text() for _,child in walk(widget) if isinstance(child, Gtk.Label))
            elif isinstance(widget, Gtk.Editable):
                entry['text'] = widget.get_text()
                entry['placeholder'] = widget.get_placeholder_text() if hasattr(widget, 'get_placeholder_text') else ''
            elif isinstance(widget, Gtk.Switch):
                entry['active'] = widget.get_active()
            elif isinstance(widget, Gtk.DropDown):
                entry['selected'] = widget.get_selected()
                model = widget.get_model()
                entry['options'] = [model.get_item(i).get_string() for i in range(model.get_n_items())] if model else []
            elif isinstance(widget, Gtk.Scale):
                entry['value'] = widget.get_value()
            result.append(entry)
    return {'protocol':1, 'driver_pid':os.getpid(), 'page': app.page, 'busy': app.busy, 'pending': len(app.debounces), 'available': getattr(app, 'page_available', False),
            'notice': app.message.get_text() if app.message.get_visible() else '', 'widgets': result}


def widget_at(path):
    index, path = path.split(':', 1)
    widget = Gtk.Window.get_toplevels().get_item(int(index))
    if path:
        for part in path.split('.'):
            widget = list(children(widget))[int(part)]
    return widget


def reveal(widget):
    parent = widget.get_parent()
    while parent:
        if isinstance(parent, Gtk.ScrolledWindow):
            content = parent.get_child()
            valid, bounds = widget.compute_bounds(content)
            if not valid:
                raise ValueError('Cannot locate the control inside its scroll area')
            for adjustment, origin, size in [(parent.get_vadjustment(), bounds.get_y(), bounds.get_height()),
                                              (parent.get_hadjustment(), bounds.get_x(), bounds.get_width())]:
                maximum = max(adjustment.get_lower(), adjustment.get_upper()-adjustment.get_page_size())
                value = origin + size/2 - adjustment.get_page_size()/2
                adjustment.set_value(max(adjustment.get_lower(), min(maximum, value)))
        parent = parent.get_parent()


def tick():
    request = ROOT / 'request.json'
    if not request.exists() or not app.window:
        return GLib.SOURCE_CONTINUE
    data = {}
    try:
        data = json.loads(request.read_text())
        request.unlink()
        action = data['action']
        if action == 'page':
            if data['page'] not in [item[0] for item in PAGES]:
                raise ValueError('Unknown settings page')
            app.show_page(data['page'])
        elif action == 'dump':
            pass
        elif action == 'close':
            app.window.close()
        else:
            path = resolve(tree()['widgets'], data['target'])['path'] if 'target' in data else data['path']
            widget = widget_at(path)
            if action != 'reveal' and not widget.is_sensitive():
                raise ValueError('Control is disabled')
            if action == 'reveal':
                reveal(widget)
            elif action == 'click' and isinstance(widget, Gtk.Button):
                widget.emit('clicked')
            elif action == 'toggle' and isinstance(widget, Gtk.Switch):
                widget.set_active(data['value'])
            elif action == 'select' and isinstance(widget, Gtk.DropDown):
                widget.set_selected(data['value'])
            elif action == 'scale' and isinstance(widget, Gtk.Scale):
                widget.set_value(data['value'])
            elif action == 'text' and isinstance(widget, Gtk.Editable):
                widget.set_text(data['value'])
            else:
                raise ValueError('Unsupported control action')
        reply = {'id': data.get('id'), 'ok': True, 'ui': tree()}
    except Exception as error:
        reply = {'id': data.get('id'), 'ok': False, 'error': str(error)}
    target = ROOT / 'response.json'
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(reply))
    temporary.replace(target)
    return GLib.SOURCE_CONTINUE


GLib.timeout_add(100, tick)
app.run([sys.argv[0]])
