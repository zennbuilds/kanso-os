"""Native Settings page for Voice Input (STT) and Voice Output (TTS)."""
from __future__ import annotations

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk, Pango

from speech_to_text import CURATED_LOCAL_MODELS, send_daemon_command

STORE_MODEL_CATALOG_IDS = {
    'base.en': 'whisper-base-en',
    'distil-large-v3': 'whisper-distil-large-v3',
    'base': 'whisper-base',
    'large-v3-turbo': 'whisper-large-v3-turbo',
    'kokoro': 'kokoro-82m-tts',
    'phonon': 'phonon-31m-tts',
}

STT_MODEL_GROUPS = {
    'english': (
        ('base.en', 'Low latency', 'Whisper Base · 145 MB'),
        ('distil-large-v3', 'High quality', 'Distil-Whisper Large v3 · 1.5 GB'),
    ),
    'multilingual': (
        ('base', 'Low latency', 'Whisper Base · 145 MB · 99 languages'),
        ('large-v3-turbo', 'High quality', 'Whisper Large v3 Turbo · 1.6 GB · 99 languages'),
    ),
}


def launch_store_model_action(model_id: str, action: str = 'install') -> bool:
    """Open Kanso Store directly on the Models view to install or remove a synced voice model."""
    if action not in {'install', 'remove'}:
        raise ValueError(f'Unsupported Kanso Store model action: {action}')
    catalog_id = STORE_MODEL_CATALOG_IDS.get(model_id)
    if not catalog_id:
        return False
    import shutil
    import sys
    from pathlib import Path
    from desktop_launch import launch as launch_app

    flag = '--install' if action == 'install' else '--remove'
    store_bin = shutil.which('kanso-store')
    if store_bin:
        argv = [store_bin, '--view', 'models', flag, catalog_id]
    else:
        script = Path(__file__).resolve().with_name('kanso_store.py')
        if not script.is_file():
            return False
        argv = [sys.executable, str(script), '--view', 'models', flag, catalog_id]
    launch_app(argv)
    return True


def _launch_store_model_download(model_id: str) -> bool:
    """Open Kanso Store directly on the Models view and auto-start downloading the model."""
    return launch_store_model_action(model_id, 'install')


def _launch_store_model_remove(model_id: str) -> bool:
    """Open Kanso Store directly on the Models view to remove the model."""
    return launch_store_model_action(model_id, 'remove')


def build_local_model_row(
    app,
    title: str,
    detail: str,
    *,
    is_installed: bool,
    is_selected: bool,
    on_use,
    on_download,
    on_remove,
    remove_tooltip: str,
) -> Gtk.Box:
    """Create a unified single-column model row shared by Voice Input (STT) and Voice Output (TTS)."""
    row = Gtk.Box(spacing=16)
    row.add_css_class('setting-row')
    row._search_text = f'{title} {detail}'.casefold()

    labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
    labels.set_valign(Gtk.Align.CENTER)
    name_lbl = Gtk.Label(label=title, xalign=0, wrap=True)
    name_lbl.add_css_class('row-name')
    labels.append(name_lbl)
    if detail:
        detail_lbl = Gtk.Label(label=detail, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        detail_lbl.add_css_class('detail')
        labels.append(detail_lbl)
    row.append(labels)

    actions = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
    if not is_installed:
        dl_btn = app.button('Download', on_download, suggested=is_selected)
        dl_btn.add_css_class('compact-btn')
        actions.append(dl_btn)
    else:
        if is_selected:
            badge = Gtk.Label(label='Active')
            badge.add_css_class('model-active-pill')
            actions.append(badge)
        else:
            use_btn = app.button('Use', on_use, suggested=True)
            use_btn.add_css_class('compact-btn')
            actions.append(use_btn)
        rm_btn = Gtk.Button.new_from_icon_name('user-trash-symbolic')
        rm_btn.set_tooltip_text(remove_tooltip)
        rm_btn.add_css_class('model-icon-btn')
        rm_btn.connect('clicked', lambda _b: on_remove())
        actions.append(rm_btn)

    row.append(actions)
    return row


def _open_test_dictation_dialog(app) -> None:
    """Open a themed focused text window, start dictation, and sync Stop/Record with the daemon."""
    dialog = Gtk.Window(
        transient_for=app.window,
        modal=True,
        title='Test dictation',
        default_width=440,
        default_height=220,
    )
    dialog.add_css_class('kanso-dialog')
    dialog.add_css_class('test-dictation-dialog')

    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    outer.set_margin_top(18)
    outer.set_margin_bottom(16)
    outer.set_margin_start(18)
    outer.set_margin_end(18)

    hint = Gtk.Label(
        label='Speak now — click Stop when finished and your text will appear below.',
        xalign=0,
        wrap=True,
    )
    hint.add_css_class('detail')
    outer.append(hint)

    text_view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
    text_view.add_css_class('test-dictation-view')
    text_view.set_top_margin(10)
    text_view.set_bottom_margin(10)
    text_view.set_left_margin(12)
    text_view.set_right_margin(12)
    scroller = Gtk.ScrolledWindow(
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
        min_content_height=100,
        vexpand=True,
        child=text_view,
    )
    scroller.add_css_class('test-dictation-scroll')
    outer.append(scroller)

    state = {'recording': True, 'started': False, 'closed': False, 'poll_id': None}
    buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)

    toggle_btn = Gtk.Button(label='Stop')
    toggle_btn.add_css_class('suggested-action')

    def _set_recording_ui(recording: bool, detail: str | None = None):
        state['recording'] = recording
        if recording:
            toggle_btn.set_label('Stop')
            toggle_btn.add_css_class('suggested-action')
            hint.set_label(detail or 'Speak now — click Stop when finished and your text will appear below.')
        else:
            toggle_btn.set_label('Record again')
            toggle_btn.remove_css_class('suggested-action')
            hint.set_label(detail or 'Done — click Record again to test another phrase, or OK to close.')

    def on_toggle(_btn):
        text_view.grab_focus()
        if state['recording']:
            _set_recording_ui(False, 'Transcribing into the box below…')
            app.change(lambda: app.backend.speech_trigger('toggle'), refresh=False, busy=False)
        else:
            state['started'] = False
            _set_recording_ui(True)
            app.change(lambda: app.backend.speech_trigger('toggle'), refresh=False, busy=False)

    toggle_btn.connect('clicked', on_toggle)
    buttons.append(toggle_btn)

    ok_btn = Gtk.Button(label='OK')

    def on_close(*_args):
        state['closed'] = True
        if state['poll_id'] is not None:
            GLib.source_remove(state['poll_id'])
            state['poll_id'] = None
        if state['recording']:
            state['recording'] = False
            app.change(lambda: app.backend.speech_trigger('cancel'), refresh=False, busy=False)
        dialog.destroy()

    ok_btn.connect('clicked', on_close)
    dialog.connect('close-request', lambda *_: (on_close(), False)[1])
    buttons.append(ok_btn)
    outer.append(buttons)

    dialog.set_child(outer)
    dialog.present()
    text_view.grab_focus()

    def _poll_daemon():
        if state['closed']:
            state['poll_id'] = None
            return GLib.SOURCE_REMOVE
        info = send_daemon_command({'action': 'status'}, timeout=0.15) or {}
        d_state = info.get('state', 'idle')
        if d_state == 'recording':
            state['started'] = True
            if not state['recording']:
                _set_recording_ui(True)
        elif state['started']:
            if d_state == 'transcribing':
                if state['recording']:
                    _set_recording_ui(False, 'Transcribing into the box below…')
            elif d_state in {'idle', 'done', 'error'}:
                if state['recording'] or 'Transcribing' in hint.get_label():
                    _set_recording_ui(False)
        return GLib.SOURCE_CONTINUE

    # Start recording once the dialog & text box have focus so auto-paste lands right inside it.
    def _begin():
        if state['closed']:
            return GLib.SOURCE_REMOVE
        text_view.grab_focus()
        app.change(lambda: app.backend.speech_trigger('toggle'), refresh=False, busy=False)
        state['poll_id'] = GLib.timeout_add(300, _poll_daemon)
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(120, _begin)


def build(app, box, data):
    prefs = data['preferences']
    providers = data['providers']

    voice_in = app.section(box, 'Voice Input')

    # Compact status + Test dictation modal
    status_controls = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
    status_controls.append(
        app.button(
            'Test dictation',
            lambda: _open_test_dictation_dialog(app),
            suggested=data['ready'],
        )
    )
    status_row = app.row(
        voice_in,
        data['summary_title'],
        data['summary_detail'],
        status_controls,
    )
    status_row.add_css_class('agent-status')
    status_row.add_css_class('connected-header')

    voice_in.append(Gtk.Separator())
    engine_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    engine_wrap.add_css_class('engine-group-wrap')
    engine_group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    engine_group.add_css_class('engine-group')
    engine_wrap.append(engine_group)
    voice_in.append(engine_wrap)

    modes = ['local', 'api']
    mode_labels = ['Local (Offline)', 'Cloud / API']
    toggle_size_group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
    engine_seg = app.segmented(
        mode_labels,
        modes.index(prefs['mode']),
        lambda idx: app.change(lambda: app.backend.speech_change(mode=modes[idx])),
        homogeneous=True,
    )
    engine_seg.set_halign(Gtk.Align.END)
    engine_seg.set_hexpand(False)
    toggle_size_group.add_widget(engine_seg)
    app.row(
        engine_group,
        'Engine',
        'Run offline on this device or use a fast cloud speech-to-text API.',
        engine_seg,
    )

    if prefs['mode'] == 'local':
        models_by_id = {m['id']: m for m in data['models']}
        active_id = prefs.get('local_model', '')
        active_model = models_by_id.get(active_id, {})
        inferred_lang = 'multilingual' if active_model.get('language') == 'auto' or active_id in {'base', 'large-v3-turbo'} else 'english'
        if getattr(app, '_stt_model_lang_active_model', None) == active_id and getattr(app, '_stt_model_lang', None) in STT_MODEL_GROUPS:
            current_lang = app._stt_model_lang
        else:
            current_lang = inferred_lang
            app._stt_model_lang = current_lang
            app._stt_model_lang_active_model = active_id

        lang_keys = ['english', 'multilingual']
        lang_labels = ['English', 'Multilingual']
        rows_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        def populate_models(lang_key: str) -> None:
            child = rows_container.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                rows_container.remove(child)
                child = nxt
            for model_id, tier_label, subtitle in STT_MODEL_GROUPS[lang_key]:
                model = models_by_id.get(model_id)
                if not model:
                    continue
                rows_container.append(Gtk.Separator())
                row = build_local_model_row(
                    app,
                    tier_label,
                    subtitle,
                    is_installed=bool(model['installed']),
                    is_selected=bool(model['selected']),
                    on_use=lambda mid=model_id: app.change(lambda: app.backend.speech_change(local_model=mid)),
                    on_download=lambda mid=model_id: launch_store_model_action(mid, 'install'),
                    on_remove=lambda mid=model_id: launch_store_model_action(mid, 'remove'),
                    remove_tooltip=f'Remove {tier_label} ({model["name"]}) in Kanso Store',
                )
                rows_container.append(row)

        def on_lang_change(idx: int) -> None:
            chosen_lang = lang_keys[idx]
            app._stt_model_lang = chosen_lang
            app._stt_model_lang_active_model = active_id
            populate_models(chosen_lang)

        lang_seg = app.segmented(
            lang_labels,
            lang_keys.index(current_lang),
            on_lang_change,
            homogeneous=True,
        )
        lang_seg.set_halign(Gtk.Align.END)
        lang_seg.set_hexpand(False)
        toggle_size_group.add_widget(lang_seg)
        app.row(
            engine_group,
            'Language',
            '',
            lang_seg,
        )
        populate_models(current_lang)
        engine_group.append(rows_container)

        curated_ids = {item[0] for item in CURATED_LOCAL_MODELS}
        if active_id and active_id in models_by_id and active_id not in curated_ids:
            legacy = models_by_id[active_id]
            rm_legacy = app.button(
                'Remove',
                lambda mid=active_id, label=legacy['name']: app.dialog(
                    f'Remove {label}?',
                    'Remove',
                    [],
                    lambda dialog: (
                        dialog.destroy(),
                        app.change(lambda: app.backend.speech_remove_model(mid)),
                    ),
                    'Removes the downloaded model weights from this machine.',
                ),
            )
            rm_legacy.add_css_class('compact-btn')
            app.row(
                engine_group,
                legacy['name'],
                f"Active legacy model · {legacy['size_label']}",
                rm_legacy,
            )
    else:
        provider_keys = list(providers.keys())
        provider_labels = [providers[k]['name'] for k in provider_keys]
        current_provider = prefs['api_provider'] if prefs['api_provider'] in provider_keys else 'groq'
        provider_info = providers[current_provider]

        app.row(
            engine_group,
            'API provider',
            'Saved Groq and OpenAI keys are also shared with Voice Output.',
            app.dropdown(
                provider_labels,
                provider_keys.index(current_provider),
                lambda idx: app.change(lambda: app.backend.speech_change(api_provider=provider_keys[idx])),
            ),
        )

        preset_models = list(provider_info['models'])
        if prefs['api_model'] not in preset_models:
            preset_models.insert(0, prefs['api_model'])

        model_controls = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        model_controls.append(
            app.dropdown(
                preset_models,
                preset_models.index(prefs['api_model']),
                lambda idx: app.change(lambda: app.backend.speech_change(api_model=preset_models[idx])),
            )
        )

        def custom_api_model_dialog():
            entry = Gtk.Entry(text=prefs['api_model'], placeholder_text='e.g. whisper-large-v3-turbo')

            def save(dialog):
                value = entry.get_text().strip()
                dialog.destroy()
                if value:
                    app.change(lambda: app.backend.speech_change(api_model=value))

            app.dialog('API model identifier', 'Save', [entry], save, 'Enter the model ID expected by your transcription API.')

        model_controls.append(app.button('Custom…', custom_api_model_dialog))
        app.row(engine_group, 'Model', f"Active model: {prefs['api_model']}", model_controls)

        key_status = (
            'Saved privately on this machine.'
            if provider_info['key_configured']
            else f"Not configured. Set a key or export {provider_info['env']}."
        )

        def edit_api_key():
            entry = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text=f"Paste {provider_info['name']} API key")

            def save(dialog):
                secret = entry.get_text().strip()
                dialog.destroy()
                app.change(lambda: app.backend.speech_api_key(current_provider, secret))

            app.dialog(
                f"{provider_info['name']} API key",
                'Save key',
                [entry],
                save,
                'Stored with owner-only permissions in ~/.config/kanso/speech-secrets.json.',
            )

        key_controls = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        key_controls.append(
            app.button(
                'Update key…' if provider_info['key_configured'] else 'Set key…',
                edit_api_key,
                suggested=not provider_info['key_configured'],
            )
        )
        if provider_info['key_configured']:
            key_controls.append(
                app.button(
                    'Clear',
                    lambda: app.change(lambda: app.backend.speech_api_key(current_provider, '')),
                )
            )
        app.row(engine_group, 'API key', key_status, key_controls)

        if current_provider == 'custom' or prefs['api_url']:
            effective_url = prefs['api_url'] or provider_info['url']

            def api_url_dialog():
                entry = Gtk.Entry(text=prefs['api_url'], placeholder_text=provider_info['url'])

                def save(dialog):
                    value = entry.get_text().strip()
                    dialog.destroy()
                    app.change(lambda: app.backend.speech_change(api_url=value))

                app.dialog(
                    'API endpoint URL',
                    'Save',
                    [entry],
                    save,
                    f"Leave blank to use the default endpoint ({provider_info['url']}), or enter an OpenAI-compatible /v1/audio/transcriptions URL.",
                )

            app.row(
                engine_group,
                'Endpoint URL',
                effective_url,
                app.button('Change URL…', api_url_dialog),
            )

    app.row(
        voice_in,
        'Paste into active text area',
        'Automatically paste into the selected input field on release and copy to the clipboard.',
        app.toggle(prefs['auto_paste'], lambda active: app.change(lambda: app.backend.speech_change(auto_paste=active), refresh=False)),
    )

    def edit_vocabulary():
        entry = Gtk.Entry(
            text=prefs['custom_vocabulary'],
            max_length=500,
            placeholder_text='e.g. OpenClaw, Hyprland, FastAPI, worktree',
        )

        def save(dialog):
            value = entry.get_text().strip()
            dialog.destroy()
            app.change(lambda: app.backend.speech_change(custom_vocabulary=value))

        app.dialog(
            'Custom vocabulary',
            'Save',
            [entry],
            save,
            'Comma-separated names, acronyms, or domain terms to help recognition.',
        )

    app.row(
        voice_in,
        'Custom vocabulary',
        prefs['custom_vocabulary'] or 'Optional names, acronyms, or custom terms.',
        app.button('Edit terms…', edit_vocabulary),
    )

    import settings_voice_output
    settings_voice_output.build(app, box, data)
