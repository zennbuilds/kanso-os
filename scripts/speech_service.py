#!/usr/bin/env python3
"""Supervised speech-to-text session daemon and floating Sea Glass HUD."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from ctypes import CDLL
import json
import math
import os
from pathlib import Path
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

# Layer Shell must interpose Wayland functions before GTK loads libwayland.
CDLL('libgtk4-layer-shell.so')
import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk4LayerShell', '1.0')
from gi.repository import Gdk, Gio, GLib, Gtk, Gtk4LayerShell as Layer, Pango

from desktop_appearance import rgb
from gtk_menu import load_palette
from native_material_client import attach
from settings_backend import Preferences, STATE
from speech_to_text import (
    API_PROVIDERS,
    MODEL_BY_ID,
    SpeechError,
    build_prompt,
    clean_transcript,
    deliver_text,
    detect_hardware,
    model_snapshot_path,
    resolve_local_model,
    socket_path,
    transcribe,
    validate,
    venv_python,
)

WORKER_CODE = """
import base64, json, sys, numpy as np
from faster_whisper import WhisperModel

model_dir, threads = sys.argv[1], int(sys.argv[2])
model = WhisperModel(model_dir, device="cpu", compute_type="int8", cpu_threads=threads)
# Warm up encoder with 0.5s silence so first real dictation has zero JIT lag.
list(model.transcribe(np.zeros(8000, dtype=np.float32), language="en", beam_size=1)[0])
print(json.dumps({"ready": True}), flush=True)

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    if req.get("cmd") == "quit":
        break
    raw = base64.b64decode(req["pcm_b64"])
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    lang = req.get("language") or None
    prompt = req.get("prompt") or None
    try:
        segments, _ = model.transcribe(
            audio,
            language=lang,
            initial_prompt=prompt,
            beam_size=1,
            best_of=1,
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=True,
            without_timestamps=True,
        )
        text = " ".join(s.text.strip() for s in segments if s.text.strip())
        print(json.dumps({"ok": True, "text": text}), flush=True)
    except Exception as err:
        print(json.dumps({"ok": False, "error": str(err)}), flush=True)
"""


class WarmWhisperWorker:
    """Keep the selected CTranslate2 Whisper model warm in a dedicated process."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.process: subprocess.Popen | None = None
        self.model_id: str | None = None

    def ensure(self, model_id: str) -> bool:
        with self.lock:
            if self.process and self.process.poll() is None and self.model_id == model_id:
                return True
            self._stop_locked()
            snapshot = model_snapshot_path(model_id)
            python = venv_python()
            if snapshot is None or not python.exists():
                return False
            hw = detect_hardware()
            try:
                proc = subprocess.Popen(
                    [str(python), '-u', '-c', WORKER_CODE, str(snapshot), str(hw['optimal_threads'])],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                line = proc.stdout.readline() if proc.stdout else ''
                if not line or not json.loads(line).get('ready'):
                    proc.terminate()
                    return False
                self.process = proc
                self.model_id = model_id
                return True
            except Exception:
                return False

    def transcribe(self, pcm_s16le: bytes, preferences: dict) -> str | None:
        import base64
        model_id, _ = resolve_local_model(preferences)
        if not self.ensure(model_id):
            return None
        language = preferences.get('language', 'en')
        if MODEL_BY_ID.get(model_id, {}).get('language') == 'en':
            language = 'en'
        elif language == 'auto':
            language = ''
        prompt = build_prompt(preferences)
        payload = json.dumps({
            'cmd': 'transcribe',
            'pcm_b64': base64.b64encode(pcm_s16le).decode('ascii'),
            'language': language,
            'prompt': prompt,
        })
        with self.lock:
            if not self.process or self.process.poll() is not None or not self.process.stdin or not self.process.stdout:
                return None
            try:
                self.process.stdin.write(payload + '\n')
                self.process.stdin.flush()
                response = json.loads(self.process.stdout.readline())
            except Exception:
                self._stop_locked()
                return None
        if not response.get('ok'):
            raise SpeechError(response.get('error') or 'Local transcription failed.')
        return clean_transcript(response.get('text', ''))

    def _stop_locked(self) -> None:
        if self.process:
            try:
                if self.process.stdin:
                    self.process.stdin.write('{"cmd":"quit"}\n')
                    self.process.stdin.flush()
                self.process.terminate()
                self.process.wait(timeout=2)
            except Exception:
                try:
                    self.process.kill()
                    self.process.wait()
                except Exception:
                    pass
            self.process = None
            self.model_id = None

    def stop(self) -> None:
        with self.lock:
            self._stop_locked()


class AudioRecorder:
    """Stream 16 kHz mono 16-bit PCM from PipeWire and track live audio levels."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.process: subprocess.Popen | None = None
        self.buffer = bytearray()
        self.levels = [0.08, 0.08, 0.08, 0.08, 0.08]
        self.started_at = 0.0
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        with self.lock:
            self._stop_process()
            self.buffer.clear()
            self.levels = [0.08, 0.08, 0.08, 0.08, 0.08]
            if shutil.which('pw-record'):
                cmd = ['pw-record', '--latency=20ms', '--raw', '--rate', '16000', '--channels', '1', '--format', 's16', '-']
            elif shutil.which('parecord'):
                cmd = ['parecord', '--latency-msec=20', '--raw', '--rate=16000', '--channels=1', '--format=s16le']
            else:
                raise SpeechError('Neither pw-record nor parecord is installed.')
            self.process = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self.started_at = time.monotonic()
            proc = self.process
            self.thread = threading.Thread(target=self._reader, args=(proc,), daemon=True)
            self.thread.start()

    def _reader(self, proc: subprocess.Popen) -> None:
        stream = proc.stdout
        if not stream:
            return
        while True:
            chunk = stream.read(640)
            if not chunk:
                break
            count = len(chunk) // 2
            if count:
                samples = struct.unpack(f'<{count}h', chunk[: count * 2])
                rms = math.sqrt(sum(s * s for s in samples) / count) / 32768.0
                level = min(1.0, max(0.08, (rms * 10.5) ** 0.62))
            else:
                level = 0.08
            with self.lock:
                if proc is not self.process:
                    break
                self.buffer.extend(chunk)
                self.levels = self.levels[1:] + [level]

    def _stop_process(self) -> None:
        proc = self.process
        self.process = None
        if proc:
            try:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait()
                except Exception:
                    pass

    def stop(self) -> bytes:
        with self.lock:
            proc = self.process
            self.process = None
        if proc:
            try:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait()
                except Exception:
                    pass
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=0.5)
        with self.lock:
            data = bytes(self.buffer)
            self.buffer.clear()
            return data


class SpeechService(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id='org.kanso_os.SpeechHUD', flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.preferences = Preferences(STATE)
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='speech')
        self.recorder = AudioRecorder()
        self.worker = WarmWhisperWorker()
        self.window: Gtk.Window | None = None
        self.pill: Gtk.Box | None = None
        self.css_provider: Gtk.CssProvider | None = None
        self.state = 'idle'
        self.mode = 'hold'
        self.started_at = 0.0
        self.last_text = ''
        self.last_error = ''
        self.hide_timer: int | None = None
        self.anim_timer: int | None = None
        self.display_levels = [0.10, 0.12, 0.14, 0.12, 0.10]
        self._last_detail_text = ''
        self.destination = 'desktop'
        self.request_id = ''
        self.server_socket: socket.socket | None = None
        self.palette = load_palette(STATE / 'gtk-apps-theme.json')

    def do_activate(self) -> None:
        if self.window:
            return
        window = Gtk.Window(application=self, title='Speech to Text')
        Layer.init_for_window(window)
        Layer.set_namespace(window, 'kanso-speech-hud')
        Layer.set_layer(window, Layer.Layer.OVERLAY)
        Layer.set_anchor(window, Layer.Edge.BOTTOM, True)
        Layer.set_margin(window, Layer.Edge.BOTTOM, 54)
        # Never steal keyboard focus from the active text area in any window.
        Layer.set_keyboard_mode(window, Layer.KeyboardMode.NONE)
        window.add_css_class('glass-shell')
        window.add_css_class('speech-hud-window')
        self.window = window

        pill = Gtk.Box(spacing=12)
        pill.add_css_class('bar-row')
        pill.add_css_class('speech-pill')
        pill.set_valign(Gtk.Align.CENTER)
        self.pill = pill

        self.canvas = Gtk.DrawingArea(content_width=42, content_height=26)
        self.canvas.set_valign(Gtk.Align.CENTER)
        self.canvas.set_draw_func(self.draw_indicator)
        pill.append(self.canvas)

        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        labels.set_valign(Gtk.Align.CENTER)
        self.title_label = Gtk.Label(label='Listening…', xalign=0)
        self.title_label.add_css_class('speech-title')
        self.detail_label = Gtk.Label(label='Release the shortcut to paste', xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=44)
        self.detail_label.add_css_class('speech-detail')
        labels.append(self.title_label)
        labels.append(self.detail_label)
        pill.append(labels)

        self.finish_button = Gtk.Button(label='Paste')
        self.finish_button.add_css_class('speech-action')
        self.finish_button.set_valign(Gtk.Align.CENTER)
        self.finish_button.connect('clicked', lambda *_: self.stop_and_transcribe())
        pill.append(self.finish_button)

        self.settings_button = Gtk.Button(label='Settings')
        self.settings_button.add_css_class('speech-action')
        self.settings_button.set_valign(Gtk.Align.CENTER)
        self.settings_button.set_visible(False)
        self.settings_button.connect('clicked', lambda *_: self.open_speech_settings())
        pill.append(self.settings_button)

        self.cancel_button = Gtk.Button.new_from_icon_name('window-close-symbolic')
        self.cancel_button.add_css_class('speech-cancel')
        self.cancel_button.set_tooltip_text('Cancel dictation')
        self.cancel_button.set_valign(Gtk.Align.CENTER)
        self.cancel_button.connect('clicked', lambda *_: self.cancel_recording())
        pill.append(self.cancel_button)

        window.set_child(pill)
        self.apply_style()
        self.start_socket_server()
        self.warm_local_model()

    def warm_local_model(self) -> None:
        def warm():
            try:
                prefs = validate(self.preferences.read().get('speech', {}))
                if prefs['mode'] == 'local':
                    model_id, _ = resolve_local_model(prefs)
                    self.worker.ensure(model_id)
                else:
                    self.worker.stop()
            except Exception:
                pass
        self.executor.submit(warm)

    def apply_style(self) -> None:
        p = load_palette(STATE / 'gtk-apps-theme.json')
        from theme_engine import CATPPUCCIN_THEMES

        self.palette = p
        opaque_shell = p.get('theme') in CATPPUCCIN_THEMES
        css = f"""
window.speech-hud-window {{ background: transparent; border: none; box-shadow: none; }}
.speech-pill {{
    padding: 10px 16px;
    border-radius: 999px;
    background: linear-gradient(155deg, alpha({p['surface']}, {1 if opaque_shell else 0.94}), alpha({p['bg']}, {1 if opaque_shell else 0.90}));
    border: 1px solid alpha({p['primary']}, 0.45);
    box-shadow: 0 6px 18px alpha(#000, 0.28), inset 0 1px 0 alpha(#fff, 0.28);
}}
.speech-title {{ color: {p['fg']}; font-size: 13.5px; font-weight: 700; }}
.speech-detail {{ color: {p['fg-muted']}; font-size: 11.5px; }}
button.speech-action {{
    background: {p['primary']};
    color: {p['bg']};
    border-radius: 999px;
    padding: 4px 12px;
    font-size: 12px;
    font-weight: 700;
    border: none;
}}
button.speech-cancel {{
    background: alpha({p['elevated']}, 0.75);
    color: {p['fg']};
    border-radius: 999px;
    min-width: 26px;
    min-height: 26px;
    padding: 2px;
    border: none;
}}
"""
        if p.get('material') in {'sea_glass', 'cloud', 'y2k', 'y2k_v2', 'y2k_light', 'y2k_air', 'dot_mono', 'dot_spectrum'}:
            from shell_material import css as material
            css += material(p, '.speech-pill', hue='aqua', compact=p.get('material') in {'cloud', 'dot_mono', 'dot_spectrum'})
            frosted = f"alpha({p['surface']}, 0.72)" if p.get('material') in {'y2k_air', 'y2k_light'} else 'transparent'
            css += f'.speech-pill {{ border-radius: 999px; padding: 10px 16px; background-color: {frosted}; }}\n'
        elif self.window:
            attach(self.window, adaptive_ink=True, prepare=True, follow_session=True, theme=p.get("theme"))
        if self.css_provider:
            Gtk.StyleContext.remove_provider_for_display(Gdk.Display.get_default(), self.css_provider)
        from shell_typography import css as typography_css
        css += typography_css(p)
        provider = Gtk.CssProvider()
        provider.load_from_string(css)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.css_provider = provider

    def draw_indicator(self, _area, context, width: int, height: int) -> None:
        primary = rgb(self.palette.get('primary', '#5ccfe6'))
        red = rgb(self.palette.get('red', '#e34f5f'))
        now = time.monotonic()
        context.set_line_cap(1)

        if self.state == 'recording':
            levels = self.display_levels
            bar_w = 3.6
            gap = 4.0
            total_w = 5 * bar_w + 4 * gap
            start_x = (width - total_w) / 2
            weights = (0.76, 0.94, 1.08, 0.94, 0.76)
            for idx, lvl in enumerate(levels):
                wave = 0.05 * math.sin(now * 6.5 + idx * 0.95)
                amp = max(0.08, min(1.0, lvl * weights[idx] + wave))
                h = max(4.5, min(height - 4.0, amp * (height - 4.0)))
                x = start_x + idx * (bar_w + gap)
                y = (height - h) / 2
                context.set_source_rgba(*primary, 0.94)
                context.set_line_width(bar_w)
                context.move_to(x + bar_w / 2, y)
                context.line_to(x + bar_w / 2, y + h)
                context.stroke()
        elif self.state == 'transcribing':
            cx, cy = width / 2, height / 2
            r = min(width, height) / 2 - 4
            context.set_line_width(2.8)
            context.set_source_rgba(*primary, 0.24)
            context.arc(cx, cy, r, 0, 2 * math.pi)
            context.stroke()
            angle = (now * 4.8) % (2 * math.pi)
            context.set_source_rgba(*primary, 0.95)
            context.arc(cx, cy, r, angle, angle + 1.9)
            context.stroke()
        elif self.state == 'done':
            cx, cy = width / 2, height / 2
            context.set_source_rgba(*primary, 0.95)
            context.set_line_width(2.6)
            context.move_to(cx - 7, cy + 1)
            context.line_to(cx - 2, cy + 6)
            context.line_to(cx + 8, cy - 5)
            context.stroke()
        elif self.state == 'error':
            cx, cy = width / 2, height / 2
            context.set_source_rgba(*red, 0.95)
            context.set_line_width(2.6)
            context.move_to(cx - 6, cy - 6)
            context.line_to(cx + 6, cy + 6)
            context.move_to(cx + 6, cy - 6)
            context.line_to(cx - 6, cy + 6)
            context.stroke()

    def ensure_animation(self) -> None:
        if self.anim_timer is not None:
            return

        def tick():
            if self.state not in {'recording', 'transcribing'} or not self.window or not self.window.get_visible():
                self.anim_timer = None
                return GLib.SOURCE_REMOVE
            if self.state == 'recording':
                with self.recorder.lock:
                    raw_levels = list(self.recorder.levels)
                # Blend neighboring samples and apply responsive attack / silky release smoothing.
                for idx in range(5):
                    target = raw_levels[idx] if idx < len(raw_levels) else 0.08
                    if idx > 0 and idx < 4:
                        target = 0.65 * target + 0.175 * raw_levels[idx - 1] + 0.175 * raw_levels[idx + 1]
                    cur = self.display_levels[idx]
                    alpha = 0.36 if target > cur else 0.14
                    self.display_levels[idx] = cur + (target - cur) * alpha
                elapsed = max(0, int(time.monotonic() - self.started_at))
                mins, secs = divmod(elapsed, 60)
                hint = 'Release the shortcut to paste' if self.mode == 'hold' else 'Use the toggle shortcut or Paste to finish'
                detail_text = f'{hint} · {mins}:{secs:02d}'
                if detail_text != self._last_detail_text:
                    self._last_detail_text = detail_text
                    self.detail_label.set_text(detail_text)
            self.canvas.queue_draw()
            return GLib.SOURCE_CONTINUE

        self.anim_timer = GLib.timeout_add(16, tick)

    def clear_hide_timer(self) -> None:
        if self.hide_timer is not None:
            GLib.source_remove(self.hide_timer)
            self.hide_timer = None

    def schedule_hide(self, delay_ms: int = 1500) -> None:
        self.clear_hide_timer()

        def hide():
            self.hide_timer = None
            if self.state in {'done', 'error', 'idle'} and self.window:
                self.state = 'idle'
                self.window.set_visible(False)
            return GLib.SOURCE_REMOVE

        self.hide_timer = GLib.timeout_add(delay_ms, hide)

    def show_hud(self) -> None:
        if not self.window or self.destination == 'companion':
            return
        self.clear_hide_timer()
        self.window.set_default_size(-1, -1)
        self.window.set_visible(True)
        self.window.present()
        if self.pill:
            self.pill.queue_resize()
            self.pill.queue_draw()
        self.window.queue_draw()
        self.canvas.queue_draw()
        self.ensure_animation()

    def start_recording(self, mode: str) -> dict:
        if self.state == 'transcribing':
            return {'ok': False, 'state': self.state, 'message': 'Currently transcribing previous audio.'}
        if self.state == 'recording':
            if mode == 'toggle' and self.mode == 'hold' and (time.monotonic() - self.started_at) < 0.4:
                self.mode = 'toggle'
                self.title_label.set_text('Listening…')
                self.finish_button.set_visible(True)
                return {'ok': True, 'state': 'recording', 'mode': 'toggle'}
            return {'ok': True, 'state': 'recording', 'mode': self.mode}

        try:
            self.recorder.start()
        except Exception as error:
            self.show_error(str(error))
            return {'ok': False, 'state': 'error', 'error': str(error)}

        self.state = 'recording'
        self.mode = mode
        self.started_at = time.monotonic()
        self.last_error = ''
        self.display_levels = [0.10, 0.12, 0.14, 0.12, 0.10]
        self._last_detail_text = ''
        self.title_label.set_text('Listening…')
        self.detail_label.set_text('Release the shortcut to paste · 0:00' if mode == 'hold' else 'Use the toggle shortcut or Paste to finish · 0:00')
        self.finish_button.set_visible(mode == 'toggle')
        self.settings_button.set_visible(False)
        self.cancel_button.set_visible(True)
        self.show_hud()
        return {'ok': True, 'state': 'recording', 'mode': self.mode}

    def stop_and_transcribe(self, override_pcm: bytes | None = None, simulated_text: str | None = None) -> dict:
        if self.state != 'recording' and override_pcm is None and simulated_text is None:
            return {'ok': False, 'state': self.state}
        duration = time.monotonic() - self.started_at if self.state == 'recording' else 1.0
        pcm = override_pcm if override_pcm is not None else self.recorder.stop()
        if duration < 0.20 and override_pcm is None and simulated_text is None:
            self.state = 'idle'
            if self.window:
                self.window.set_visible(False)
            return {'ok': True, 'state': 'idle', 'text': ''}

        self.state = 'transcribing'
        prefs = validate(self.preferences.read().get('speech', {}))
        local_id, _ = resolve_local_model(prefs)
        provider_name = API_PROVIDERS.get(prefs['api_provider'], {}).get('name', prefs['api_provider'].title())
        badge = MODEL_BY_ID.get(local_id, {}).get('name', local_id) if prefs['mode'] == 'local' else f"{provider_name} · {prefs['api_model']}"
        self.title_label.set_text('Transcribing…')
        self.detail_label.set_text(badge)
        self.finish_button.set_visible(False)
        self.settings_button.set_visible(False)
        self.cancel_button.set_visible(False)
        self.show_hud()

        destination = self.destination
        request_id = self.request_id
        def work():
            if simulated_text is not None:
                text = clean_transcript(simulated_text)
            elif prefs['mode'] == 'local':
                warm_result = self.worker.transcribe(pcm, prefs)
                text = warm_result if warm_result is not None else transcribe(pcm, prefs)
            else:
                text = transcribe(pcm, prefs)
            if not text:
                return {'text': '', 'copied': False, 'pasted': False}
            if destination == 'companion':
                return {'text': text, 'copied': False, 'pasted': False}
            return deliver_text(text, auto_paste=prefs.get('auto_paste', True))

        def done(future):
            def update_ui():
                try:
                    result = future.result()
                except Exception as error:
                    if request_id == self.request_id:
                        self.show_error(str(error))
                    return GLib.SOURCE_REMOVE
                if request_id != self.request_id:
                    return GLib.SOURCE_REMOVE
                text = result.get('text', '')
                if not text:
                    self.state = 'idle'
                    if self.window:
                        self.window.set_visible(False)
                    return GLib.SOURCE_REMOVE
                if request_id != self.request_id:
                    return GLib.SOURCE_REMOVE
                self.state = 'done'
                self.last_text = text
                self.title_label.set_text('Ready for your companion' if destination == 'companion' else 'Pasted & copied' if result.get('pasted') else 'Copied to clipboard')
                self.detail_label.set_text(text)
                self.canvas.queue_draw()
                self.schedule_hide(1400)
                return GLib.SOURCE_REMOVE
            GLib.idle_add(update_ui)

        future = self.executor.submit(work)
        future.add_done_callback(done)
        return {'ok': True, 'state': 'transcribing'}

    def cancel_recording(self) -> dict:
        if self.state == 'recording':
            self.recorder.stop()
        self.state = 'idle'
        if self.window:
            self.window.set_visible(False)
        return {'ok': True, 'state': 'idle'}

    def show_error(self, message: str) -> None:
        self.state = 'error'
        self.last_error = message
        self.title_label.set_text('Speech to text needs attention')
        self.detail_label.set_text(message)
        self.finish_button.set_visible(False)
        self.settings_button.set_visible(True)
        self.cancel_button.set_visible(True)
        self.show_hud()
        self.schedule_hide(5500)

    def open_speech_settings(self) -> None:
        from desktop_launch import launch
        launch([sys.executable, str( Path(__file__).with_name('settings_app.py')), '--page', 'speech'])
        if self.window:
            self.window.set_visible(False)

    def handle_command(self, request: dict) -> dict:
        action = request.get('action', 'status')
        if action == 'companion-start':
            identity = request.get('request_id', '')
            if not isinstance(identity, str) or len(identity) != 32 or any(c not in '0123456789abcdef' for c in identity):
                return {'ok': False, 'error': 'Invalid recording request.'}
            if self.state in {'recording', 'transcribing'}:
                return {'ok': False, 'error': 'Speech is already busy. Finish or cancel that recording first.'}
            self.destination, self.request_id = 'companion', identity
            self.last_text = ''
            result = self.start_recording('companion')
            if result.get('ok'):
                self.detail_label.set_text('Companion only · microphone or Super+Shift+J to finish · max 20 seconds')
                self.finish_button.set_visible(True)
                # The service owns the deadline even if the requesting UI dies.
                def finish():
                    if self.request_id == identity and self.state == 'recording':
                        self.stop_and_transcribe()
                    return GLib.SOURCE_REMOVE
                GLib.timeout_add(20000, finish)
            return result
        if action in {'companion-stop', 'companion-cancel'}:
            if self.destination != 'companion' or request.get('request_id') != self.request_id:
                return {'ok': False, 'error': 'This request does not own the recording.'}
            if action == 'companion-cancel':
                result = self.cancel_recording()
                self.request_id = ''
                return result
            return self.stop_and_transcribe()
        if action in {'hold-start', 'hold-stop', 'toggle', 'simulate'}:
            if self.destination == 'companion' and self.state in {'recording', 'transcribing'}:
                return {'ok': False, 'error': 'Finish the companion recording first.'}
            self.destination, self.request_id = 'desktop', ''
        if action == 'hold-start':
            if self.state == 'recording' and self.mode == 'toggle':
                return self.stop_and_transcribe()
            return self.start_recording('hold')
        if action == 'hold-stop':
            if self.state == 'recording' and self.mode == 'hold':
                return self.stop_and_transcribe()
            return {'ok': True, 'state': self.state, 'mode': self.mode}
        if action == 'toggle':
            if self.state == 'recording':
                if self.mode == 'hold' and (time.monotonic() - self.started_at) < 0.4:
                    return self.start_recording('toggle')
                return self.stop_and_transcribe()
            return self.start_recording('toggle')
        if action == 'cancel':
            self.request_id = ''
            return self.cancel_recording()
        if action == 'reload':
            self.apply_style()
            self.warm_local_model()
            return {'ok': True, 'state': self.state}
        if action == 'simulate':
            text = str(request.get('text', '')).strip()
            self.stop_and_transcribe(simulated_text=text)
            return {'ok': True, 'state': 'transcribing'}
        return {
            'ok': True,
            'running': True,
            'state': self.state,
            'mode': self.mode,
            'last_text': self.last_text,
            'destination': self.destination,
            'request_id': self.request_id,
            'last_error': self.last_error,
        }

    def start_socket_server(self) -> None:
        path = socket_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        os.chmod(path, 0o600)
        server.listen(8)
        self.server_socket = server

        def accept_loop():
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    break
                threading.Thread(target=self._client_handler, args=(conn,), daemon=True).start()

        threading.Thread(target=accept_loop, daemon=True).start()

    def _client_handler(self, conn: socket.socket) -> None:
        with conn:
            try:
                raw = b''
                while not raw.endswith(b'\n'):
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    raw += chunk
                request = json.loads(raw.decode('utf-8')) if raw else {}
                done_event = threading.Event()
                holder: list[dict] = []

                def invoke():
                    try:
                        holder.append(self.handle_command(request))
                    except Exception as err:
                        holder.append({'ok': False, 'error': str(err)})
                    finally:
                        done_event.set()
                    return GLib.SOURCE_REMOVE

                GLib.idle_add(invoke)
                done_event.wait(timeout=4.0)
                reply = holder[0] if holder else {'ok': False, 'error': 'Timed out'}
                conn.sendall((json.dumps(reply) + '\n').encode('utf-8'))
            except Exception:
                pass

    def shutdown_service(self) -> None:
        self.recorder.stop()
        self.worker.stop()
        if self.server_socket:
            try:
                self.server_socket.close()
            except OSError:
                pass
        socket_path().unlink(missing_ok=True)
        self.quit()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    service = SpeechService()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: GLib.idle_add(service.shutdown_service))
    return service.run(sys.argv[:1])


if __name__ == '__main__':
    raise SystemExit(main())
