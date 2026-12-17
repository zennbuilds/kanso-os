"""Core OS plugins (Obsidian-style toggles) and local community plugin packages."""
from __future__ import annotations

import json
from pathlib import Path

from gi.repository import Gtk

from desktop_plugins import Registry, inspect


def build(app, box, data):
    core_card = app.section(box, 'Core plugins')
    for item in data.get('core_plugins', []):
        controls = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER)
        action_slot = Gtk.Stack(
            vhomogeneous=True,
            hhomogeneous=True,
            valign=Gtk.Align.CENTER,
            transition_type=Gtk.StackTransitionType.CROSSFADE,
            transition_duration=140,
        )
        action_slot.add_named(
            app.button(
                'Configure…',
                lambda target=item['page']: app.show_page(target),
            ),
            'button',
        )
        action_slot.add_named(Gtk.Box(), 'empty')
        action_slot.set_visible_child_name('button' if item['enabled'] else 'empty')
        controls.append(action_slot)
        switch = app.toggle(
            item['enabled'],
            lambda active, pid=item['id']: app.change(
                lambda: app.backend.core_plugin_change(pid, active),
                callback=lambda _: (
                    app.sync_core_plugin_navigation() if hasattr(app, 'sync_core_plugin_navigation') else None,
                    app.show_page('plugins', preserve_scroll=True),
                ),
            ),
        )
        controls.append(switch)
        app.row(core_card, item['name'], item['summary'], controls, aliases=f"{item['id']} {item['page']}")

    registry = Registry()
    card = app.section(box, 'Community plugins')

    def choose():
        picker = Gtk.FileChooserNative(
            title='Choose plugin folder',
            transient_for=app.window,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )

        def selected(_, response):
            if response == Gtk.ResponseType.ACCEPT and picker.get_file():
                directory = Path(picker.get_file().get_path())

                def review(value):
                    text = Gtk.Label(label=json.dumps(value, indent=2), xalign=0, selectable=True, wrap=True)
                    scroll = Gtk.ScrolledWindow(
                        min_content_height=180,
                        max_content_height=360,
                        propagate_natural_height=True,
                    )
                    scroll.set_child(text)
                    app.dialog(
                        'Review local plugin',
                        'Install disabled',
                        [scroll],
                        lambda dialog: (dialog.destroy(), app.change(lambda: registry.install(directory))),
                        'Review the author, permissions and commands. Installation copies the package without executing it.',
                    )

                app.submit(lambda: inspect(directory)[0], review)
            picker.destroy()

        picker.connect('response', selected)
        picker.show()

    app.row(
        card,
        'Install a local package',
        'Choose a folder containing plugin.json. Enabled actions appear in Applications and the kanso-os MCP.',
        app.button('Choose folder…', choose),
    )
    if not data.get('plugins'):
        app.row(
            card,
            'No community plugins installed',
            'Community packages use local desktop plugin API 1. No remote store or bundled third-party plugins are included.',
        )
    for item in data.get('plugins', []):
        group = app.section(box, item['name'])
        if item.get('error'):
            app.row(group, 'Package needs attention', item['error'])
        else:
            app.row(group, item['version'], item['description'] + '\n' + item['author'] + ' · ' + item['license'])
            for action in item['actions']:
                app.row(group, action['name'], json.dumps(action['argv']))

        def enable(identity=item['id']):
            app.dialog(
                'Enable this plugin?',
                'Enable',
                [],
                lambda dialog: (dialog.destroy(), app.change(lambda: registry.enable(identity, True, accept_code=True))),
                'Its listed commands can run with your user permissions when you launch an action. Enable only packages you trust.',
            )

        controls = Gtk.Box(spacing=8)
        if not item.get('error') and not item['enabled']:
            controls.append(app.button('Enable…', enable))
        controls.append(app.button('Disable', lambda identity=item['id']: app.change(lambda: registry.enable(identity, False))))

        def remove(identity=item['id']):
            app.dialog(
                'Remove this plugin?',
                'Remove',
                [],
                lambda dialog: (dialog.destroy(), app.change(lambda: registry.remove(identity))),
                'Disable it first. Files outside its installed package remain untouched.',
            )

        controls.append(app.button('Remove…', remove))
        app.row(group, 'Enabled' if item['enabled'] else 'Disabled', '', controls)
