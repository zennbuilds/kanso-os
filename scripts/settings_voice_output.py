"""Local (Kokoro-82M / Phonon) or cloud voice output controls inside Settings → Voice & Speech."""
from __future__ import annotations

import threading

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk, Pango

from cloud_audio import (
    KOKORO_VOICE_LABELS,
    OUTPUTS,
    default_voices_for_provider,
    filter_provider_suggestions,
    format_endpoint_spec,
    output_settings,
    parse_endpoint_spec,
    poll_cloud_voices,
)
from companion_voice import VOICE_SAMPLE_TEXT, Player, local_status
from companion_voice_config import read_config, read_key, save_key, save_output
from settings_speech import build_local_model_row, launch_store_model_action

LOCAL_TTS_MODELS = (
    ('phonon', 'Low latency', 'Phonon · 65 MB · English'),
    ('kokoro', 'High quality', 'Kokoro-82M · 330 MB · English'),
)


class VoiceSamplePreview:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.cancel = None
        self.button = None

    def stop(self):
        with self.lock:
            cancel, self.cancel = self.cancel, None
            self.button = None
        if cancel:
            cancel.set()

    @staticmethod
    def _set_spinner(button, text):
        box = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        spinner = Gtk.Spinner(spinning=True)
        spinner.set_size_request(14, 14)
        box.append(spinner)
        box.append(Gtk.Label(label=text))
        button.set_child(box)

    def play(self, button):
        with self.lock:
            active = self.cancel is not None
        if active:
            self.cancel_sample()
            return
        cancel = threading.Event()
        with self.lock:
            if self.cancel is not None:
                return
            self.cancel = cancel
            self.button = button
        self._set_spinner(button, 'Preparing…')
        button.set_sensitive(True)
        self.app.change(
            lambda: self._speak(cancel),
            refresh=False,
            busy=False,
            callback=lambda _: self._retire(cancel, ''),
            on_error=lambda error: self._retire(cancel, str(error)),
        )

    def cancel_sample(self):
        with self.lock:
            cancel, button = self.cancel, self.button
        if not cancel:
            return
        cancel.set()
        if button:
            self._set_spinner(button, 'Stopping…')
            button.set_sensitive(False)

    def _playback_started(self, cancel):
        def _mark():
            if cancel.is_set():
                return GLib.SOURCE_REMOVE
            with self.lock:
                if self.cancel is not cancel:
                    return GLib.SOURCE_REMOVE
                button = self.button
            if button:
                button.set_label('Stop sample')
                button.set_sensitive(True)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(_mark)

    def _retire(self, cancel, error_message):
        with self.lock:
            if self.cancel is not cancel:
                return
            self.cancel = None
            button = self.button
            self.button = None
        if button:
            button.set_label('Play sample')
            button.set_sensitive(True)
        if error_message:
            self.app.notice(error_message, error=True)

    def _speak(self, cancel):
        if cancel.is_set():
            return
        player = Player()
        try:
            if not cancel.is_set():
                player.speak(
                    VOICE_SAMPLE_TEXT,
                    cancel=cancel,
                    connection=read_config(),
                    on_playback_start=lambda: self._playback_started(cancel),
                    use_cache=True,
                )
        finally:
            player.stop()


def _local_installed_map(saved_config: dict, fallback_status: dict) -> dict[str, bool]:
    chosen = saved_config.get('output_model', 'kokoro')
    result: dict[str, bool] = {}
    for model_id, _tier, _sub in LOCAL_TTS_MODELS:
        try:
            voice = saved_config.get('output_voice', 'af_heart') if model_id == 'kokoro' else ''
            result[model_id] = bool(local_status(model_id, voice=voice).get('installed'))
        except Exception:
            result[model_id] = bool(fallback_status.get('installed')) if model_id == chosen else False
    return result


def _provider_key_meta(provider: str) -> tuple[str, str]:
    configured = bool(read_key(provider))
    name = OUTPUTS.get(provider, ('Cloud',))[0]
    if configured:
        placeholder = 'Saved key · leave blank to keep'
    elif provider == 'custom':
        placeholder = 'Optional API key (leave blank for local servers)'
    else:
        placeholder = f'Paste {name} API key'

    if provider in {'groq', 'openai'}:
        hint = 'Saved privately on this machine (shared with Voice Input when set).'
    elif provider == 'custom':
        hint = 'Optional · stored privately in ~/.config/kanso/companion-secrets.json.'
    else:
        hint = 'Stored privately in ~/.config/kanso/companion-secrets.json.'
    return placeholder, hint


def build(app, box, data):
    saved_config = output_settings(data.get('voice_config', {}))
    section = app.section(box, 'Voice Output')

    selected = saved_config['output_provider']
    is_local = selected == 'local'
    if not is_local:
        app._last_cloud_voice_provider = selected

    # Label-free, self-explanatory segmented engine toggle.
    toggle_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    toggle_row.add_css_class('setting-row')
    toggle_row._search_text = 'voice output engine local offline cloud api'.casefold()

    def on_engine_toggle(idx: int) -> None:
        if idx == 0 and not is_local:
            app._last_cloud_voice_provider = selected
            app.change(lambda: save_output({'output_provider': 'local'}))
        elif idx == 1 and is_local:
            target = getattr(app, '_last_cloud_voice_provider', 'openai')
            if target == 'local' or target not in OUTPUTS:
                target = 'openai'
            app.change(lambda: save_output({'output_provider': target}))

    engine_toggle = app.segmented(
        ['Local (Offline)', 'Cloud / API'],
        0 if is_local else 1,
        on_engine_toggle,
        homogeneous=True,
    )
    engine_toggle.set_hexpand(True)
    toggle_row.append(engine_toggle)
    section.append(toggle_row)

    feedback = Gtk.Label(xalign=0, wrap=True)
    feedback.add_css_class('detail')

    active_local_installed = False

    if is_local:
        chosen = saved_config['output_model']
        installed_map = _local_installed_map(saved_config, data.get('voice_status', {}))
        active_local_installed = bool(installed_map.get(chosen))

        for model_id, tier_label, subtitle in LOCAL_TTS_MODELS:
            section.append(Gtk.Separator())
            row = build_local_model_row(
                app,
                tier_label,
                subtitle,
                is_installed=installed_map[model_id],
                is_selected=(chosen == model_id),
                on_use=lambda mid=model_id: app.change(
                    lambda: save_output(
                        {
                            'output_provider': 'local',
                            'output_model': mid,
                            'output_voice': saved_config['output_voice'] if mid == 'kokoro' else '',
                        }
                    )
                ),
                on_download=lambda mid=model_id: launch_store_model_action(mid, 'install'),
                on_remove=lambda mid=model_id: launch_store_model_action(mid, 'remove'),
                remove_tooltip=f'Remove {tier_label} ({subtitle.split(" · ")[0]}) in Kanso Store',
            )
            section.append(row)

        if chosen == 'kokoro':
            voice_ids = [vid for vid, _label in KOKORO_VOICE_LABELS]
            voice_labels = [label for _vid, label in KOKORO_VOICE_LABELS]
            voice = saved_config['output_voice'] if saved_config['output_voice'] in voice_ids else voice_ids[0]
            selector = app.dropdown(
                voice_labels,
                voice_ids.index(voice),
                lambda idx: app.change(
                    lambda: save_output(
                        {'output_provider': 'local', 'output_model': 'kokoro', 'output_voice': voice_ids[idx]}
                    )
                ),
                min_width=220,
            )
            app.row(section, 'Voice', '', selector)
        else:
            single_voice = Gtk.Label(label='Default (Single voice)', xalign=1, valign=Gtk.Align.CENTER)
            single_voice.add_css_class('kv-value')
            app.row(section, 'Voice', '', single_voice)
    else:
        initial_spec = format_endpoint_spec(saved_config)
        voice_cache = getattr(app, '_cloud_voice_cache', None)
        if not isinstance(voice_cache, dict):
            voice_cache = {}
            app._cloud_voice_cache = voice_cache

        cached_voices = voice_cache.get(initial_spec.strip().lower())
        initial_voices = (
            list(cached_voices)
            if cached_voices
            else default_voices_for_provider(selected, saved_config['output_voice'])
        )
        state = {
            'provider': selected,
            'voices': initial_voices,
            'selected_voice': saved_config['output_voice'] or initial_voices[0][0],
            'poll_gen': 0,
            'last_poll_failed': False,
        }

        # Unified Endpoint & Model row with Poll button + dynamic clickable provider suggestion chips.
        section.append(Gtk.Separator())
        endpoint_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        endpoint_row.add_css_class('setting-row')
        endpoint_row._search_text = 'endpoint model provider openai groq elevenlabs google url poll voices'.casefold()

        endpoint_title = Gtk.Label(label='Endpoint & Model', xalign=0)
        endpoint_title.add_css_class('row-name')
        endpoint_row.append(endpoint_title)

        input_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        endpoint_entry = Gtk.Entry(
            text=initial_spec,
            placeholder_text='openai / gpt-4o-mini-tts or https://host/v1/audio/speech#model',
            hexpand=True,
        )
        poll_btn = Gtk.Button(label='Poll voices')
        poll_btn.add_css_class('compact-btn')
        poll_btn.add_css_class('suggested-action')
        poll_btn.set_tooltip_text('Press Enter or click to poll available voices from this endpoint')
        input_bar.append(endpoint_entry)
        input_bar.append(poll_btn)
        endpoint_row.append(input_bar)

        chips_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        endpoint_row.append(chips_box)

        poll_note = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        poll_note.add_css_class('detail')
        poll_note.set_visible(False)
        endpoint_row.append(poll_note)
        section.append(endpoint_row)

        # Voice dropdown (live-updated on Poll!)
        def on_voice_selected(idx: int) -> None:
            voices = state['voices']
            if 0 <= idx < len(voices):
                state['selected_voice'] = voices[idx][0]

        initial_idx = next(
            (i for i, (vid, _lbl) in enumerate(state['voices']) if vid == state['selected_voice']),
            0,
        )
        voice_dropdown = app.dropdown(
            [lbl for _vid, lbl in state['voices']],
            initial_idx,
            on_voice_selected,
            enable_search=True,
            min_width=220,
        )
        app.row(section, 'Voice', '', voice_dropdown)

        # API key entry (placeholder & subtitle adapt to detected provider)
        password = Gtk.PasswordEntry(show_peek_icon=True)
        password.set_size_request(285, -1)
        placeholder, hint_text = _provider_key_meta(selected)
        password.set_property('placeholder-text', placeholder)
        key_row = app.row(section, 'API key', hint_text, password)

        def _update_key_row_meta(provider: str) -> None:
            new_placeholder, new_hint = _provider_key_meta(provider)
            password.set_property('placeholder-text', new_placeholder)
            labels_box = key_row.get_first_child()
            if labels_box is not None:
                title_lbl = labels_box.get_first_child()
                detail_lbl = title_lbl.get_next_sibling() if title_lbl is not None else None
                if isinstance(detail_lbl, Gtk.Label):
                    detail_lbl.set_text(new_hint)

        def set_voice_choices(choices: list[tuple[str, str]], preferred: str = '') -> None:
            if not choices:
                return
            state['voices'] = list(choices)
            target_id = preferred or state['selected_voice']
            target_idx = next((i for i, (vid, _lbl) in enumerate(choices) if vid == target_id), 0)
            state['selected_voice'] = choices[target_idx][0]
            handler = getattr(voice_dropdown, '_selection_handler', None)
            if handler is not None:
                voice_dropdown.handler_block(handler)
            try:
                voice_dropdown.set_model(Gtk.StringList.new([lbl for _vid, lbl in choices]))
                voice_dropdown.set_selected(target_idx)
            finally:
                if handler is not None:
                    voice_dropdown.handler_unblock(handler)

        def _apply_detected_provider(spec_text: str, *, reset_voices: bool = False) -> None:
            try:
                parsed = parse_endpoint_spec(spec_text)
                detected = parsed['output_provider']
            except ValueError:
                return
            changed_provider = detected != state['provider']
            state['provider'] = detected
            _update_key_row_meta(detected)
            if reset_voices or changed_provider:
                cached = voice_cache.get(spec_text.strip().lower())
                if cached:
                    set_voice_choices(cached, preferred=state['selected_voice'])
                else:
                    set_voice_choices(default_voices_for_provider(detected, ''), preferred='')

        def refresh_chips(query: str) -> None:
            child = chips_box.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                chips_box.remove(child)
                child = nxt
            suggestions = filter_provider_suggestions(query, initial_spec)
            chips_box.set_visible(bool(suggestions))
            for preset in suggestions:
                chip = Gtk.Button(label=preset['label'])
                chip.add_css_class('shortcut')
                chip.set_tooltip_text(preset['spec'])

                def on_chip(_btn, spec=preset['spec']):
                    endpoint_entry.set_text(spec)
                    endpoint_entry.set_position(-1)
                    _apply_detected_provider(spec, reset_voices=True)
                    poll_btn.set_sensitive(True)
                    state['last_poll_failed'] = False
                    poll_note.set_visible(False)

                chip.connect('clicked', on_chip)
                chips_box.append(chip)

        def trigger_poll(*_args) -> None:
            if not poll_btn.get_sensitive():
                return
            spec_text = endpoint_entry.get_text().strip()
            secret_text = password.get_text().strip()
            # Immediately grey out / disable until the user edits the endpoint/model text again.
            poll_btn.set_sensitive(False)
            state['poll_gen'] += 1
            state['last_poll_failed'] = False
            gen = state['poll_gen']
            poll_note.set_text('Polling voices…')
            poll_note.set_visible(True)

            def on_ok(result: dict) -> None:
                if gen != state['poll_gen']:
                    return
                state['provider'] = result['provider']
                _update_key_row_meta(result['provider'])
                voice_cache[spec_text.lower()] = list(result['voices'])
                set_voice_choices(result['voices'], preferred=state['selected_voice'])
                poll_note.set_text(result['note'])
                poll_note.set_visible(True)

            def on_err(error: Exception) -> None:
                if gen != state['poll_gen']:
                    return
                state['last_poll_failed'] = True
                poll_note.set_text(str(error))
                poll_note.set_visible(True)

            app.submit(
                lambda: poll_cloud_voices(spec_text, secret_text),
                success=on_ok,
                error=on_err,
                busy=False,
            )

        def on_endpoint_changed(entry: Gtk.Entry) -> None:
            text = entry.get_text()
            state['poll_gen'] += 1
            state['last_poll_failed'] = False
            poll_btn.set_sensitive(True)
            refresh_chips(text)
            _apply_detected_provider(text)

        def on_password_changed(_entry) -> None:
            if state['last_poll_failed']:
                state['last_poll_failed'] = False
                poll_btn.set_sensitive(True)

        endpoint_entry.connect('changed', on_endpoint_changed)
        endpoint_entry.connect('activate', trigger_poll)
        poll_btn.connect('clicked', trigger_poll)
        password.connect('changed', on_password_changed)
        refresh_chips(initial_spec)

        def save_cloud():
            spec_text = endpoint_entry.get_text().strip()
            secret = password.get_text().strip()

            def apply():
                parsed = parse_endpoint_spec(spec_text)
                provider = parsed['output_provider']
                val = {
                    'output_provider': provider,
                    'output_model': parsed['output_model'],
                    'output_voice': state['selected_voice'],
                }
                if provider == 'custom':
                    val['output_url'] = parsed['output_url']
                validated = output_settings(val)
                if secret:
                    save_key(provider, secret)
                save_output(validated)

            app.change(
                apply,
                callback=lambda _: (
                    app.show_page('speech', preserve_scroll=True, busy=False),
                    app.notice('Voice Output settings saved.'),
                ),
                on_error=lambda err: app.notice(str(err), error=True),
            )

        app.row(section, '', '', app.button('Save voice settings', save_cloud, suggested=True))

    if not is_local or active_local_installed:
        preview = VoiceSamplePreview(app)
        sample_button = [None]
        sample_button[0] = app.button('Play sample', lambda: preview.play(sample_button[0]))
        app.row(section, 'Preview', '', sample_button[0])

    if data.get('voice_error'):
        feedback.set_text(data['voice_error'])
        section.append(feedback)
    return section
