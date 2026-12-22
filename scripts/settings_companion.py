"""Personal Companion settings backed by local headless OpenClaw."""
from __future__ import annotations

import time

from gi.repository import GLib, Gtk

from companion import PERSONALITIES
from companion_avatars import AVATARS as COMPANION_AVATARS, draw as draw_companion_avatar
from desktop_appearance import rgb
from thinking_orbs import STYLES as THINKING_ORB_STYLES, draw as draw_thinking_orb


def _open_store_openclaw() -> bool:
    """Open Kanso Store on AI & Agents → OpenClaw and start its install.

    Mirrors the voice-model deep-link in settings_speech.py. Returns False
    when the Store cannot be launched (caller surfaces a notice).
    """
    import shutil
    import sys
    from pathlib import Path

    from desktop_launch import launch as launch_app

    argv_tail = ['--view', 'apps', '--install', 'openclaw:cli']
    store_bin = shutil.which('kanso-store')
    if store_bin:
        argv = [store_bin, *argv_tail]
    else:
        script = Path(__file__).resolve().with_name('kanso_store.py')
        if not script.is_file():
            return False
        argv = [sys.executable, str(script), *argv_tail]
    launch_app(argv)
    return True


def _engine_summary(oc: dict) -> tuple[str, str]:
    if not oc.get('installed'):
        return (
            'OpenClaw not installed',
            f"Version {oc['version']} · get the verified runtime in Kanso Store (AI & Agents).",
        )
    if oc.get('reachable'):
        return (
            'Running',
            f"OpenClaw {oc['version']} · local loopback :{oc['port']}",
        )
    if oc.get('running'):
        return (
            'Starting',
            f"OpenClaw {oc['version']} · local loopback :{oc['port']}",
        )
    return (
        'Stopped',
        f"OpenClaw {oc['version']} installed and ready to start.",
    )


def _open_log_dialog(app) -> None:
    log_view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
    log_view.get_buffer().set_text('Loading troubleshooting log…')
    scroll = Gtk.ScrolledWindow(min_content_height=260, max_content_height=420, propagate_natural_height=True)
    scroll.set_child(log_view)
    dialog = Gtk.Dialog(title='Troubleshooting log', transient_for=app.window, modal=True)
    dialog.set_default_size(640, 400)
    dialog.add_button('Close', Gtk.ResponseType.CLOSE)
    content = dialog.get_content_area()
    content.set_margin_start(18)
    content.set_margin_end(18)
    content.set_margin_top(14)
    content.set_margin_bottom(14)
    content.append(scroll)
    dialog.connect('response', lambda d, *_: d.destroy())
    dialog.present()
    app.submit(
        app.backend.companion_gateway_log,
        lambda log: log_view.get_buffer().set_text(log[-8000:] or 'No log entries yet.'),
        lambda err: log_view.get_buffer().set_text(str(err)),
    )


def build(app, box, data):
    box.add_css_class('agent-page')
    prefs = data['settings']
    oc = data['openclaw']
    core_enabled = bool(data.get('core_enabled', prefs['enabled']))

    if not core_enabled:
        gate = app.section(box, None)
        row = app.row(
            gate,
            'Personal Companion is off',
            'Enable the plugin to add your companion to the bar.',
            app.button(
                'Enable',
                lambda: app.change(
                    lambda: app.backend.core_plugin_change('companion', True),
                    callback=lambda _: (
                        app.sync_core_plugin_navigation() if hasattr(app, 'sync_core_plugin_navigation') else None,
                        app.show_page('companion', preserve_scroll=True),
                    ),
                ),
                suggested=True,
            ),
        )
        row.add_css_class('agent-status')

    engine = app.section(box, 'Companion engine')
    status_title, status_detail = _engine_summary(oc)
    status_controls = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
    if not oc['installed']:
        def _get_openclaw_in_store() -> None:
            if not _open_store_openclaw():
                app.notice('Kanso Store could not be opened. Install OpenClaw from the Store app (AI & Agents → OpenClaw).', error=True)

        status_controls.append(
            app.button(
                'Get in Kanso Store…',
                _get_openclaw_in_store,
                suggested=True,
            )
        )
    else:
        if oc.get('reachable'):
            status_controls.append(
                app.loading_button(
                    'Restart',
                    'Restarting…',
                    lambda: app.backend.companion_gateway_action('restart'),
                )
            )
            status_controls.append(
                app.loading_button(
                    'Stop',
                    'Stopping…',
                    lambda: app.backend.companion_gateway_action('stop'),
                )
            )
        elif oc.get('running'):
            # Gateway process is up but not yet reachable: it is already
            # starting, so Start must look and behave disabled (greyed) —
            # offering another Start would restart it mid-boot. Stop stays
            # available to cancel the startup.
            starting_button = app.button('Starting…', lambda: None, suggested=True)
            starting_button.set_sensitive(False)
            status_controls.append(starting_button)
            status_controls.append(
                app.loading_button(
                    'Stop',
                    'Stopping…',
                    lambda: app.backend.companion_gateway_action('stop'),
                )
            )
        else:
            status_controls.append(
                app.loading_button(
                    'Start',
                    'Starting…',
                    lambda: app.backend.companion_gateway_action('start'),
                    suggested=True,
                )
            )
    status_row = app.row(engine, status_title, status_detail, status_controls)
    status_row.add_css_class('agent-status')

    if oc.get('error'):
        err_row = app.row(engine, 'Needs attention', oc['error'])
        err_row.add_css_class('error')

    if oc['installed']:
        app.row(
            engine,
            'OpenClaw app',
            'Manage chats, providers, channels, and tools in the OpenClaw window.',
            app.loading_button(
                'Open OpenClaw',
                'Opening…',
                app.backend.companion_open_control_ui,
                suggested=True,
            ),
        )
        oc_models = data.get('openclaw_models') or {}
        model_list = list(oc_models.get('models') or [])
        default_key = oc_models.get('default') or ''
        model_keys = [m['key'] for m in model_list]
        model_labels = [m['name'] if m['name'] != m['key'] else m['key'] for m in model_list]
        active_idx = model_keys.index(default_key) if default_key in model_keys else 0
        model_dropdown = app.dropdown(
            model_labels or ['Loading models…'],
            active_idx if model_labels else 0,
            lambda idx: app.change(
                lambda: app.backend.companion_set_model(model_keys[idx]),
                refresh=False,
            ) if idx < len(model_keys) else None,
        )
        model_dropdown.set_sensitive(bool(model_keys))
        model_row = app.row(
            engine,
            'Default model',
            'Used for new companion conversations.',
            model_dropdown,
        )
        if not model_keys:
            model_row.set_visible(False)

        if oc_models.get('stale'):
            models_token = object()
            app._companion_models_token = models_token

            def _apply_models(loaded: dict) -> None:
                if getattr(app, '_companion_models_token', None) is not models_token or app.page != 'companion':
                    return
                fresh = list((loaded or {}).get('models') or [])
                if not fresh:
                    return
                fresh_default = (loaded or {}).get('default') or ''
                fresh_keys = [m['key'] for m in fresh]
                fresh_labels = [m['name'] if m['name'] != m['key'] else m['key'] for m in fresh]
                fresh_idx = fresh_keys.index(fresh_default) if fresh_default in fresh_keys else 0
                handler = getattr(model_dropdown, '_selection_handler', None)
                if handler is not None:
                    model_dropdown.handler_block(handler)
                try:
                    model_keys[:] = fresh_keys
                    model_dropdown.set_model(Gtk.StringList.new(fresh_labels))
                    model_dropdown.set_selected(fresh_idx)
                    model_dropdown.set_sensitive(True)
                    model_row.set_visible(True)
                finally:
                    if handler is not None:
                        model_dropdown.handler_unblock(handler)

            app.submit(app.backend.companion_list_models, _apply_models, lambda _: None, busy=False)

        import openclaw_runtime
        thinking_choices = list(openclaw_runtime.THINKING_LEVELS)
        current_thinking = str(data.get('thinking_default') or '').strip().lower()
        thinking_keys = [k for k, _ in thinking_choices]
        thinking_labels = [lbl for _, lbl in thinking_choices]
        if current_thinking and current_thinking not in thinking_keys:
            thinking_keys.append(current_thinking)
            thinking_labels.append(current_thinking.capitalize())
        thinking_idx = thinking_keys.index(current_thinking) if current_thinking in thinking_keys else 0
        app.row(
            engine,
            'Reasoning',
            'Thinking depth for replies. Unsupported levels adjust automatically per model.',
            app.dropdown(
                thinking_labels,
                thinking_idx,
                lambda idx: app.change(
                    lambda: app.backend.companion_set_thinking(thinking_keys[idx]),
                    refresh=False,
                ) if idx < len(thinking_keys) else None,
            ),
            aliases='thinking reasoning effort depth openclaw',
        )

    app.row(
        engine,
        'Desktop tools',
        'Apps, Settings, audio, mic, brightness, Do Not Disturb, animations, and themes.',
    )

    identity = app.section(box, 'Companion')

    def rename():
        entry = Gtk.Entry(text=prefs['name'], max_length=32)
        app.dialog(
            'Companion name',
            'Save',
            [entry],
            lambda dialog: (
                dialog.destroy(),
                app.change(lambda: app.backend.companion_change(name=entry.get_text())),
            ),
        )

    app.row(identity, 'Name', prefs['name'], app.button('Rename…', rename))
    keys = list(PERSONALITIES)
    app.row(
        identity,
        'Style',
        '',
        app.dropdown(
            list(PERSONALITIES.values()),
            keys.index(prefs['personality']),
            lambda idx: app.change(lambda: app.backend.companion_change(personality=keys[idx]), refresh=False),
        ),
    )

    voice_controls = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER)
    voice_controls.append(app.button('Voice & Speech…', lambda: app.show_page('speech')))
    voice_controls.append(
        app.toggle(
            prefs.get('spoken_replies', False),
            lambda value: app.change(lambda: app.backend.companion_change(spoken_replies=value), refresh=False),
        )
    )
    app.row(
        identity,
        'Spoken replies',
        'Read replies aloud using your selected voice.',
        voice_controls,
    )

    avatar_choices = Gtk.Box(spacing=10, homogeneous=True)
    avatar_choices.add_css_class('animation-options')
    avatar_previews = []
    avatar_buttons = {}
    selected_avatar = prefs.get('avatar', 'mochi')
    if selected_avatar not in COMPANION_AVATARS:
        selected_avatar = 'mochi'

    def select_avatar(avatar_key: str) -> None:
        prefs['avatar'] = avatar_key
        for k, btn in avatar_buttons.items():
            if k == avatar_key:
                btn.add_css_class('selected')
            else:
                btn.remove_css_class('selected')
        app.change(lambda: app.backend.companion_change(avatar=avatar_key), refresh=False)

    for key, label in COMPANION_AVATARS.items():
        button = Gtk.Button()
        button.add_css_class('animation-choice')
        if key == selected_avatar:
            button.add_css_class('selected')
        button.update_property([Gtk.AccessibleProperty.LABEL], [label + ' companion look'])
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preview = Gtk.DrawingArea(content_width=112, content_height=82)
        preview.set_draw_func(
            lambda _, context, width, height, look=key: draw_companion_avatar(
                context,
                width,
                height,
                time.monotonic(),
                look,
                rgb(app.palette['primary']),
                is_air=(app.palette.get('material') == 'y2k_air' or app.palette.get('theme') == 'y2k_air'),
                is_light=(sum(rgb(app.palette['bg'])) > 1.5),
                is_cloud=(
                    app.palette.get('theme') in {'cloud', 'cloud_ink'}
                    or app.palette.get('material') in {'cloud', 'cloud_ink'}
                ),
            )
        )
        avatar_previews.append(preview)
        content.append(preview)
        content.append(Gtk.Label(label=label))
        button.set_child(content)
        button.connect('clicked', lambda _, look=key: select_avatar(look))
        avatar_buttons[key] = button
        avatar_choices.append(button)

    app.row(identity, 'Avatar', '', aliases='companion look character appearance mochi mug coffee bot')
    identity.append(avatar_choices)

    orb_choices = Gtk.Box(spacing=10, homogeneous=True)
    orb_choices.add_css_class('animation-options')
    orb_previews = []
    orb_buttons = {}
    selected_orb = prefs.get('thinking_orb', 'ribbon')
    if selected_orb not in THINKING_ORB_STYLES:
        selected_orb = 'ribbon'

    def select_thinking_orb(orb_key: str) -> None:
        prefs['thinking_orb'] = orb_key
        for k, btn in orb_buttons.items():
            if k == orb_key:
                btn.add_css_class('selected')
            else:
                btn.remove_css_class('selected')
        app.change(lambda: app.backend.companion_change(thinking_orb=orb_key), refresh=False)

    for key, label in THINKING_ORB_STYLES.items():
        button = Gtk.Button()
        button.add_css_class('animation-choice')
        if key == selected_orb:
            button.add_css_class('selected')
        button.update_property([Gtk.AccessibleProperty.LABEL], [label + ' thinking orb'])
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preview = Gtk.DrawingArea(content_width=112, content_height=82)
        preview.set_draw_func(
            lambda _, context, width, height, style=key: draw_thinking_orb(
                context,
                width,
                height,
                time.monotonic(),
                style,
                rgb(app.palette['fg']),
                rgb(app.palette['bg']),
            )
        )
        orb_previews.append(preview)
        content.append(preview)
        content.append(Gtk.Label(label=label))
        button.set_child(content)
        button.connect('clicked', lambda _, style=key: select_thinking_orb(style))
        orb_buttons[key] = button
        orb_choices.append(button)

    app.row(identity, 'Thinking orb', '', aliases='thinking animation orb indicator')
    identity.append(orb_choices)

    token = object()
    app._companion_orb_token = token

    def animate_previews() -> bool:
        if getattr(app, '_companion_orb_token', None) is not token or app.page != 'companion':
            return GLib.SOURCE_REMOVE
        for preview in avatar_previews:
            preview.queue_draw()
        for preview in orb_previews:
            preview.queue_draw()
        return GLib.SOURCE_CONTINUE

    GLib.timeout_add(17, animate_previews)

    workspace = app.section(box, 'Memory & files')
    ws_controls = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
    ws_controls.append(app.button('Open folder', lambda: app.submit(app.backend.companion_open_workspace)))
    ws_controls.append(
        app.button(
            'Reset persona',
            lambda: app.dialog(
                'Reset companion persona?',
                'Reset',
                [],
                lambda dialog: (
                    dialog.destroy(),
                    app.change(
                        app.backend.companion_reset_persona,
                        refresh=False,
                        callback=lambda _: app.notice('SOUL.md restored to default.'),
                    ),
                ),
                'Restores SOUL.md to defaults. USER.md and MEMORY.md remain untouched.',
            ),
        )
    )
    app.row(
        workspace,
        'Workspace files',
        'SOUL.md, IDENTITY.md, USER.md, and MEMORY.md.',
        ws_controls,
    )
    app.row(
        workspace,
        'Memory',
        'Clears MEMORY.md and daily notes while keeping your accounts and persona.',
        app.button(
            'Clear memory…',
            lambda: app.dialog(
                'Clear companion memory?',
                'Clear',
                [],
                lambda dialog: (
                    dialog.destroy(),
                    app.change(
                        app.backend.companion_clear_memory,
                        refresh=False,
                        callback=lambda _: app.notice('Companion memory cleared.'),
                    ),
                ),
            ),
        ),
    )

    diag_controls = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
    diag_controls.append(app.button('View log…', lambda: _open_log_dialog(app)))
    if oc['installed']:
        diag_controls.append(
            app.button(
                'Remove OpenClaw…',
                lambda: app.dialog(
                    'Remove OpenClaw?',
                    'Remove',
                    [],
                    lambda dialog: (dialog.destroy(), app.change(app.backend.companion_remove_openclaw)),
                    'Stops OpenClaw and removes its runtime files. Your workspace Markdown files are preserved.',
                ),
            )
        )
    app.row(workspace, 'Troubleshooting log', '', diag_controls)
