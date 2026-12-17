#!/usr/bin/env python3
"""Opt-in Kokoro-82M / Phonon / Cloud TTS and warm cancellable voice playback."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import urlopen

from companion_voice_config import private_write, read_config
import kanso_paths

REPO = kanso_paths.share_root()
ROOT = Path.home() / '.local/share/kanso/voice'
KOKORO_STARTUP_TIMEOUT = 300
VOICE_RESPONSE_TIMEOUT = 120
VOICE_SAMPLE_TEXT = 'Hi! Ready whenever you are. Let’s build something great together.'
SAMPLE_CACHE_DIR = Path.home() / '.cache/kanso/voice-samples'


def clean_for_speech(text: str) -> str:
    """Strip fenced code blocks, raw URLs, and Markdown punctuation so TTS sounds natural."""
    cleaned = re.sub(r'```[\s\S]*?```', ' ', text)
    cleaned = re.sub(r'\[([^\]]+)\]\((?:https?://[^)\s]+)\)', r'\1', cleaned)
    cleaned = re.sub(r'<https?://[^>\s]+>', ' ', cleaned)
    cleaned = re.sub(r'https?://\S+', ' ', cleaned)
    cleaned = re.sub(r'`([^`]+)`', r'\1', cleaned)
    cleaned = re.sub(r'(?m)^\s{0,3}#{1,6}\s+', '', cleaned)
    cleaned = re.sub(r'(?m)^\s*[-*+•]\s+', '', cleaned)
    cleaned = re.sub(r'\*{1,3}([^*]+)\*{1,3}', r'\1', cleaned)
    cleaned = re.sub(r'[ \t]+', ' ', cleaned)
    cleaned = re.sub(r'\n{2,}', '\n', cleaned)
    return cleaned.strip()


def sample_cache_path(output: dict, text: str = VOICE_SAMPLE_TEXT, cache_dir: Path = SAMPLE_CACHE_DIR) -> Path:
    key = json.dumps(
        {
            'provider': output.get('output_provider', ''),
            'model': output.get('output_model', ''),
            'voice': output.get('output_voice', ''),
            'text': text.strip(),
        },
        sort_keys=True,
    )
    digest = hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]
    return cache_dir / f'{digest}.wav'


def manifest() -> dict:
    return json.loads(kanso_paths.manifest_file('phonon.json', repo=REPO).read_text(encoding='utf-8'))


def status(root: Path = ROOT) -> dict:
    spec = manifest()
    ready = (root / 'venv/bin/python').is_file() and (root / 'installed.json').is_file()
    ready = ready and all(
        (root / 'model' / name).is_file() and (root / 'model' / name).stat().st_size == item['size']
        for name, item in spec['files'].items()
    )
    return {'installed': bool(ready), 'name': 'Phonon · Performance · English', 'download_mb': 65}


def install(root: Path = ROOT, progress=None) -> dict:
    progress = progress or (lambda *args: None)
    progress('Preparing voice runtime…')
    if root.is_symlink():
        raise ValueError('The voice folder must be a real directory.')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not shutil.which('uv'):
        raise ValueError('Install uv through your package manager to download the local voice.')
    if os.uname().machine in {'x86_64', 'amd64'}:
        flags = Path('/proc/cpuinfo').read_text(encoding='utf-8')
        if not all(flag in flags.split() for flag in ('avx2', 'fma', 'f16c')):
            raise ValueError('Phonon’s prebuilt runtime needs AVX2, FMA and F16C on this CPU.')
    with (root / 'install.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        spec = manifest()
        commands = [] if (root / 'venv/bin/python').is_file() else [['uv', 'venv', str(root / 'venv')]]
        commands.append(['uv', 'pip', 'install', '--python', str(root / 'venv/bin/python'), '--only-binary', ':all:', spec['runtime']])
        for argv in commands:
            result = subprocess.run(argv, capture_output=True, timeout=300)
            if result.returncode:
                raise ValueError('The voice runtime could not be installed. Check your connection and try again.')
        total = sum(item['size'] for item in spec['files'].values())
        completed = 0
        progress('Downloading Phonon', completed, total)
        with tempfile.TemporaryDirectory(prefix='model-', dir=root) as staging:
            target = Path(staging)
            for name, item in spec['files'].items():
                url = f'https://huggingface.co/{spec["model"]}/resolve/{spec["revision"]}/{name}'
                from voice_assets import fetch
                size = fetch(url, target / name, item, progress, 'Downloading Phonon', completed, total, opener=urlopen)
                completed += size
            progress('Verifying voice…', total, total)
            model = root / 'model'
            if model.is_symlink():
                raise ValueError('The model folder must be a real directory.')
            model.mkdir(exist_ok=True)
            for name in spec['files']:
                os.replace(target / name, model / name)
        private_write(root / 'installed.json', spec)
    return status(root)


def local_status(model: str, root: Path = ROOT, voice: str = 'af_heart') -> dict:
    if model == 'kokoro':
        from companion_kokoro import status as kokoro_status
        return kokoro_status(root / 'kokoro', voice)
    return status(root)


def install_local(model: str, root: Path = ROOT, progress=None) -> dict:
    if model == 'kokoro':
        from companion_kokoro import install as kokoro_install
        return kokoro_install(root / 'kokoro', progress=progress)
    if model == 'phonon':
        return install(root, progress=progress)
    raise ValueError('Choose kokoro or phonon.')


class Player:
    def __init__(self, root: Path = ROOT):
        self.root = root
        self.process = None
        self.worker = None
        self.lock = threading.Lock()

    def stop(self) -> None:
        process = self.process
        self.process = None
        self.worker = None
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

            def reap():
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
                for stream in (process.stdin, process.stdout):
                    if stream:
                        stream.close()

            threading.Thread(target=reap, daemon=True).start()

    def _play_cached_wav(self, wav_path: Path, cancel=None, on_playback_start=None) -> bool:
        if not wav_path.is_file() or wav_path.is_symlink() or wav_path.stat().st_size < 44:
            return False
        with self.lock:
            if cancel and cancel.is_set():
                return True
            self.stop()
            process = subprocess.Popen(
                ['pw-cat', '--playback', str(wav_path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.process = process
            self.worker = 'cache'
            if on_playback_start:
                on_playback_start()
            deadline = time.monotonic() + 30.0
            try:
                while time.monotonic() < deadline:
                    if cancel and cancel.is_set():
                        self.stop()
                        return True
                    code = process.poll()
                    if code is not None:
                        self.process = None
                        self.worker = None
                        return code == 0
                    time.sleep(0.05)
                self.stop()
                return False
            except OSError:
                self.stop()
                return False

    def speak(self, text: str, cancel=None, connection=None, on_playback_start=None, use_cache: bool = False) -> None:
        from cloud_audio import output_settings
        output = output_settings(connection if connection is not None else read_config())
        local = output['output_provider'] == 'local'
        model = output['output_model'] if local else 'cloud'
        if not isinstance(text, str) or not text.strip() or len(text) > 16000:
            raise ValueError('There is no reply to speak.')
        spoken_text = text.strip() if use_cache else clean_for_speech(text)
        if not spoken_text:
            raise ValueError('There is no spoken text in this reply.')
        if cancel and cancel.is_set():
            return
        if not shutil.which('pw-cat'):
            raise ValueError('PipeWire playback is unavailable.')
        cache_path = sample_cache_path(output, text) if use_cache else None
        if cache_path and self._play_cached_wav(cache_path, cancel=cancel, on_playback_start=on_playback_start):
            return
        if local and not local_status(model, self.root, output['output_voice'])['installed']:
            raise ValueError('Download the local voice in Settings → Voice & Speech to hear replies.')
        with self.lock:
            if cancel and cancel.is_set():
                return
            if not local or (self.process and self.worker != model):
                self.stop()
            process = self.process
            if process is None or process.poll() is not None:
                if local and model == 'kokoro':
                    root = self.root / 'kokoro'
                    argv = [str(root / 'venv/bin/python'), '-u', str(kanso_paths.script_path('companion_kokoro_worker.py', repo=REPO)), str(root / 'model'), output['output_voice']]
                elif local:
                    argv = [str(self.root / 'venv/bin/python'), '-u', str(kanso_paths.script_path('companion_voice_worker.py', repo=REPO)), str(self.root / 'model')]
                else:
                    argv = [sys.executable, '-u', str(kanso_paths.script_path('cloud_audio.py', repo=REPO))]
                process = subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    env={**os.environ, 'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1'},
                )
                self.process = process
                self.worker = model
            req_body = {'text': spoken_text, 'output': output}
            if cache_path:
                req_body['cache_path'] = str(cache_path)
            payload = json.dumps(req_body) + '\n'
            try:
                process.stdin.write(payload.encode())
                process.stdin.flush()
                deadline = time.monotonic() + (KOKORO_STARTUP_TIMEOUT if local and model == 'kokoro' else VOICE_RESPONSE_TIMEOUT)
                buffer = bytearray()
                playback_started = False
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    while time.monotonic() < deadline:
                        if cancel and cancel.is_set():
                            self.stop()
                            return
                        if self.process is not process:
                            return
                        for event, _ in selector.select(0.1):
                            chunk = os.read(event.fileobj.fileno(), 4096)
                            if not chunk:
                                raise ValueError('The voice stopped. Check your selected provider in Settings → Companion.')
                            buffer.extend(chunk)
                            if len(buffer) > 8192:
                                raise ValueError('The local voice returned an invalid response.')
                            while b'\n' in buffer:
                                line, _, tail = buffer.partition(b'\n')
                                buffer = bytearray(tail)
                                value = json.loads(line)
                                if value.get('ready') is True:
                                    deadline = time.monotonic() + VOICE_RESPONSE_TIMEOUT
                                    continue
                                if value.get('playing') is True:
                                    playback_started = True
                                    if on_playback_start:
                                        on_playback_start()
                                    continue
                                if value.get('done'):
                                    if not playback_started:
                                        raise ValueError('The voice returned no playable audio.')
                                    return
                                if value.get('error'):
                                    raise ValueError('The local voice could not speak this reply.' if local else value['error'])
                raise ValueError('The voice took too long. Try a shorter reply.')
            except (OSError, ValueError):
                self.stop()
                raise
            finally:
                if self.process is not process:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        pass


def _speak_cli() -> int:
    """One-shot streaming helper for kanso-shell: emits {"playing": true} / {"done": true}."""
    cancel = threading.Event()

    def _on_signal(_signum, _frame):
        cancel.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    player = Player()
    try:
        raw = sys.stdin.read(64 * 1024)
        req = json.loads(raw)
        text = req.get('text', '')
        player.speak(
            text,
            cancel=cancel,
            connection=req.get('output'),
            on_playback_start=lambda: print(json.dumps({'playing': True}), flush=True),
        )
        print(json.dumps({'done': True}), flush=True)
        return 0
    except Exception as error:
        print(json.dumps({'error': str(error)[:240]}), flush=True)
        return 1
    finally:
        player.stop()


if __name__ == '__main__':
    if sys.argv[1:] == ['speak']:
        raise SystemExit(_speak_cli())
