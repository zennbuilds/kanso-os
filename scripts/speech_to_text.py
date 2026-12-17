#!/usr/bin/env python3
"""Local (Faster-Whisper) and API-driven speech-to-text engine and model manager."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import io
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave

import kanso_paths

REPO = kanso_paths.share_root()


class SpeechError(RuntimeError):
    pass


TIERS = {
    'low': 'Low-end · Lightweight CPU & minimal RAM',
    'mid': 'Mid-range · Modern multi-core CPU (AVX2 / VNNI)',
    'high': 'High-end · Workstation CPU or discrete GPU',
}

MODELS = (
    {
        'id': 'tiny.en',
        'name': 'Whisper Tiny (English)',
        'tier': 'low',
        'repo': 'Systran/faster-whisper-tiny.en',
        'size_label': '75 MB',
        'ram_label': '~120 MB RAM',
        'language': 'en',
        'description': 'Smallest footprint for older dual-core laptops and quick voice notes.',
    },
    {
        'id': 'base.en',
        'name': 'Whisper Base (English)',
        'tier': 'low',
        'repo': 'Systran/faster-whisper-base.en',
        'size_label': '145 MB',
        'ram_label': '~200 MB RAM',
        'language': 'en',
        'description': 'Ultra-fast everyday dictation (~0.16x RTF even in Battery Saver mode).',
    },
    {
        'id': 'base',
        'name': 'Whisper Base (Multilingual)',
        'tier': 'low',
        'repo': 'Systran/faster-whisper-base',
        'size_label': '145 MB',
        'ram_label': '~200 MB RAM',
        'language': 'auto',
        'description': 'Lightweight 99-language transcription for low-power hardware.',
    },
    {
        'id': 'small.en',
        'name': 'Whisper Small (English)',
        'tier': 'mid',
        'repo': 'Systran/faster-whisper-small.en',
        'size_label': '485 MB',
        'ram_label': '~450 MB RAM',
        'language': 'en',
        'description': 'Full 12-layer encoder & decoder with strong vibe-coding prompt conditioning and fast Intel AVX-VNNI int8 inference, even in Battery Saver mode.',
    },
    {
        'id': 'distil-small.en',
        'name': 'Distil-Whisper Small (English)',
        'tier': 'mid',
        'repo': 'Systran/faster-distil-whisper-small.en',
        'size_label': '335 MB',
        'ram_label': '~380 MB RAM',
        'language': 'en',
        'description': 'Distilled 4-layer decoder variant for longer continuous dictation paragraphs.',
    },
    {
        'id': 'distil-medium.en',
        'name': 'Distil-Whisper Medium (English)',
        'tier': 'mid',
        'repo': 'Systran/faster-distil-whisper-medium.en',
        'size_label': '790 MB',
        'ram_label': '~850 MB RAM',
        'language': 'en',
        'description': '24-layer Medium encoder with a 2-layer distilled decoder for extra acoustic accuracy on Balanced or Performance power profiles.',
    },
    {
        'id': 'small',
        'name': 'Whisper Small (Multilingual)',
        'tier': 'mid',
        'repo': 'Systran/faster-whisper-small',
        'size_label': '485 MB',
        'ram_label': '~450 MB RAM',
        'language': 'auto',
        'description': 'Balanced multilingual accuracy across English, German and 97 other languages.',
    },
    {
        'id': 'distil-large-v3',
        'name': 'Distil-Whisper Large v3 (English)',
        'tier': 'high',
        'repo': 'Systran/faster-distil-whisper-large-v3',
        'size_label': '1.5 GB',
        'ram_label': '~1.6 GB RAM',
        'language': 'en',
        'description': '32-layer Large-v3 encoder for high-core workstation CPUs or discrete GPUs.',
    },
    {
        'id': 'large-v3-turbo',
        'name': 'Whisper Large v3 Turbo (Multilingual)',
        'tier': 'high',
        'repo': 'mobiuslabsgmbh/faster-whisper-large-v3-turbo',
        'size_label': '1.6 GB',
        'ram_label': '~1.7 GB RAM',
        'language': 'auto',
        'description': 'Flagship 809M-parameter turbo model for high-end multilingual and technical speech.',
    },
)

MODEL_BY_ID = {item['id']: item for item in MODELS}

# Four curated local recognition models: Low-end & High-end for English and Multilingual.
CURATED_LOCAL_MODELS = (
    ('base.en', 'English · Fast', 'Low-end · 145 MB'),
    ('distil-large-v3', 'English · High accuracy', 'High-end · 1.5 GB'),
    ('base', 'Multilingual · Fast', 'Low-end · 145 MB · 99 languages'),
    ('large-v3-turbo', 'Multilingual · High accuracy', 'High-end · 1.6 GB · 99 languages'),
)

API_PROVIDERS = {
    'groq': {
        'name': 'Groq',
        'url': 'https://api.groq.com/openai/v1/audio/transcriptions',
        'env': 'GROQ_API_KEY',
        'models': ('whisper-large-v3-turbo', 'whisper-large-v3', 'distil-whisper-large-v3-en'),
        'default_model': 'whisper-large-v3-turbo',
    },
    'openai': {
        'name': 'OpenAI',
        'url': 'https://api.openai.com/v1/audio/transcriptions',
        'env': 'OPENAI_API_KEY',
        'models': ('gpt-4o-mini-transcribe', 'gpt-4o-transcribe', 'whisper-1'),
        'default_model': 'gpt-4o-mini-transcribe',
    },
    'custom': {
        'name': 'Custom (OpenAI-compatible)',
        'url': 'http://127.0.0.1:8000/v1/audio/transcriptions',
        'env': 'SPEECH_API_KEY',
        'models': ('whisper-1', 'Systran/faster-whisper-small.en', 'whisper-large-v3-turbo'),
        'default_model': 'whisper-1',
    },
}

LANGUAGES = {
    'en': 'English (Technical & vibe coding)',
    'auto': 'Auto-detect (Multilingual)',
    'de': 'German (Deutsch)',
    'fr': 'French (Français)',
    'es': 'Spanish (Español)',
}

DEFAULTS = {
    'mode': 'local',
    'local_model': 'small.en',
    'language': 'en',
    'auto_paste': True,
    'technical_mode': True,
    'custom_vocabulary': '',
    'api_provider': 'groq',
    'api_model': 'whisper-large-v3-turbo',
    'api_url': '',
}

VIBE_CODING_PROMPT = (
    'Technical software engineering, Linux desktop, and agentic vibe coding dictation. '
    'Vocabulary: Python, TypeScript, JavaScript, Rust, Go, C++, Bash, Zsh, SQL, '
    'Git, worktree, rebase, commit, branch, pull request, CLI, API, REST, GraphQL, '
    'JSON, YAML, TOML, Markdown, Docker, Dockerfile, Kubernetes, systemd, PipeWire, '
    'Wayland, Hyprland, hyprctl, GTK4, libadwaita, Arch Linux, pacman, yay, uv, '
    'pytest, unittest, ruff, shellcheck, async, await, camelCase, snake_case, '
    'LLM, OpenAI, Groq, Whisper, MCP, Cua, subagent, prompt, refactor, endpoint, '
    'schema, migration, regex, stdout, stderr, stdin, keybind, compositor.'
)

TERMINAL_CLASSES = {
    'kitty',
    'kitty-scratchpad',
    'alacritty',
    'foot',
    'wezterm',
    'org.wezfurlong.wezterm',
    'org.kde.konsole',
    'com.mitchellh.ghostty',
}


def validate(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ValueError('Speech settings must be an object.')
    merged = {**DEFAULTS, **value}
    if merged['mode'] not in {'local', 'api'}:
        raise ValueError('Choose local or API speech recognition.')
    if merged['local_model'] not in MODEL_BY_ID:
        raise ValueError('Choose a supported local speech model.')
    if merged['language'] not in LANGUAGES:
        raise ValueError('Choose a supported recognition language.')
    if type(merged['auto_paste']) is not bool or type(merged['technical_mode']) is not bool:
        raise ValueError('Speech toggles must be true or false.')
    vocab = merged['custom_vocabulary']
    if not isinstance(vocab, str) or len(vocab) > 500 or any(ord(c) < 32 for c in vocab):
        raise ValueError('Custom vocabulary must be up to 500 characters without line breaks.')
    if merged['api_provider'] not in API_PROVIDERS:
        raise ValueError('Choose a supported speech API provider.')
    api_model = merged['api_model']
    if not isinstance(api_model, str) or not re.fullmatch(r'[A-Za-z0-9._:/-]{1,120}', api_model.strip()):
        raise ValueError('Enter a valid API model identifier.')
    merged['api_model'] = api_model.strip()
    api_url = merged['api_url']
    if not isinstance(api_url, str) or len(api_url) > 300 or any(ord(c) <= 32 for c in api_url):
        raise ValueError('Enter a valid API endpoint URL.')
    if api_url:
        parsed = urllib.parse.urlparse(api_url)
        if parsed.scheme not in {'http', 'https'} or not parsed.netloc:
            raise ValueError('API endpoint URL must start with http:// or https://.')
    return merged


def detect_hardware() -> dict:
    cpu_model = platform.machine()
    flags: set[str] = set()
    logical_cpus = os.cpu_count() or 2
    physical_cores = logical_cpus
    try:
        cpuinfo = Path('/proc/cpuinfo').read_text(encoding='utf-8', errors='ignore')
        for line in cpuinfo.splitlines():
            if line.startswith('model name') and ':' in line and cpu_model == platform.machine():
                cpu_model = line.split(':', 1)[1].strip()
            elif line.startswith('flags') and ':' in line and not flags:
                flags = set(line.split(':', 1)[1].strip().split())
            elif line.startswith('cpu cores') and ':' in line:
                try:
                    physical_cores = max(1, int(line.split(':', 1)[1].strip()))
                except ValueError:
                    pass
    except OSError:
        pass

    memory_gb = 8.0
    try:
        for line in Path('/proc/meminfo').read_text(encoding='utf-8', errors='ignore').splitlines():
            if line.startswith('MemTotal:'):
                memory_gb = round(int(line.split()[1]) / (1024 * 1024), 1)
                break
    except (OSError, ValueError, IndexError):
        pass

    has_nvidia = bool(shutil.which('nvidia-smi')) and Path('/dev/nvidiactl').exists()
    has_avx2 = 'avx2' in flags
    has_vnni = 'avx_vnni' in flags or 'avx512_vnni' in flags

    if has_nvidia or (memory_gb >= 28.0 and physical_cores >= 14 and has_avx2):
        tier = 'high'
        recommended = 'distil-large-v3'
    elif memory_gb >= 7.5 and physical_cores >= 4 and has_avx2:
        tier = 'mid'
        recommended = 'small.en'
    else:
        tier = 'low'
        recommended = 'base.en'

    # On hybrid Intel Alder/Raptor Lake CPUs (e.g. i5-1245U with 2 P-cores / 4 threads
    # and 8 E-cores), binding CTranslate2 to 4 threads keeps compute on the high-clock
    # P-cores and avoids waiting on slower E-cores, improving latency even in Battery Saver.
    if '12th Gen Intel' in cpu_model or '13th Gen Intel' in cpu_model or '14th Gen Intel' in cpu_model:
        optimal_threads = 4
    else:
        optimal_threads = max(2, min(8, physical_cores))

    features = [name for ok, name in ((has_avx2, 'AVX2'), (has_vnni, 'AVX-VNNI'), (has_nvidia, 'NVIDIA CUDA')) if ok]
    return {
        'cpu': cpu_model,
        'cores': physical_cores,
        'threads': logical_cpus,
        'optimal_threads': optimal_threads,
        'memory_gb': memory_gb,
        'features': features,
        'tier': tier,
        'tier_label': TIERS[tier],
        'recommended_model': recommended,
    }


def speech_root(home: Path | None = None) -> Path:
    return (home or Path.home()) / '.local/share/kanso/speech'


def models_root(home: Path | None = None) -> Path:
    return speech_root(home) / 'models'


def venv_dir(home: Path | None = None) -> Path:
    return speech_root(home) / 'venv'


def venv_python(home: Path | None = None) -> Path:
    return venv_dir(home) / 'bin/python'


def secrets_path(home: Path | None = None) -> Path:
    base = Path(os.environ.get('XDG_CONFIG_HOME', str((home or Path.home()) / '.config')))
    if home is not None:
        base = home / '.config'
    return base / 'kanso/speech-secrets.json'


def private_directory(path: Path) -> None:
    if path.resolve().is_relative_to(REPO):
        raise SpeechError('Private speech files must stay outside the desktop repository.')
    if path.is_symlink():
        raise SpeechError(f'Refusing a symlinked private directory: {path}')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.stat().st_uid != os.getuid():
        raise SpeechError(f'Directory belongs to another user: {path}')
    path.chmod(0o700)


def write_private_json(path: Path, value: dict) -> None:
    private_directory(path.parent)
    if path.is_symlink():
        raise SpeechError('Refusing to write to a symlinked private file.')
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(value, handle, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_secrets(home: Path | None = None) -> dict:
    path = secrets_path(home)
    if path.is_symlink():
        raise SpeechError('The speech API key store must be an ordinary private file.')
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise SpeechError('The saved speech API keys could not be read.') from error
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def save_api_key(provider: str, key: str, home: Path | None = None) -> None:
    if provider not in API_PROVIDERS:
        raise SpeechError('Choose a supported API provider.')
    cleaned = key.strip()
    if '\n' in cleaned or '\r' in cleaned or len(cleaned) > 400:
        raise SpeechError('Enter a single-line API key of up to 400 characters.')
    secrets = read_secrets(home)
    if cleaned:
        secrets[provider] = cleaned
    else:
        secrets.pop(provider, None)
    write_private_json(secrets_path(home), secrets)


def resolve_api_key(provider: str, home: Path | None = None) -> str:
    if provider not in API_PROVIDERS:
        return ''
    saved = read_secrets(home).get(provider, '').strip()
    if saved:
        return saved
    env_name = API_PROVIDERS[provider]['env']
    return os.environ.get(env_name, '').strip()


def has_api_key(provider: str, home: Path | None = None) -> dict:
    if provider not in API_PROVIDERS:
        return {'configured': False, 'source': 'none'}
    saved = read_secrets(home).get(provider, '').strip()
    if saved:
        return {'configured': True, 'source': 'saved'}
    env_name = API_PROVIDERS[provider]['env']
    if os.environ.get(env_name, '').strip():
        return {'configured': True, 'source': f'env ({env_name})'}
    return {'configured': False, 'source': 'none'}


@contextmanager
def speech_lock(home: Path | None = None):
    root = speech_root(home)
    private_directory(root)
    with (root / 'speech.lock').open('a', encoding='utf-8') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def model_cache_dir(model_id: str, home: Path | None = None) -> Path:
    info = MODEL_BY_ID.get(model_id)
    if not info:
        raise SpeechError(f'Unknown model: {model_id}')
    folder = 'models--' + info['repo'].replace('/', '--')
    return models_root(home) / folder


def model_snapshot_path(model_id: str, home: Path | None = None) -> Path | None:
    cache = model_cache_dir(model_id, home)
    snapshots = cache / 'snapshots'
    if not snapshots.is_dir() or snapshots.is_symlink():
        return None
    for candidate in sorted(snapshots.iterdir(), reverse=True):
        model_bin = candidate / 'model.bin'
        config_json = candidate / 'config.json'
        if (model_bin.is_file() or model_bin.is_symlink() and model_bin.resolve().is_file()) and config_json.exists():
            try:
                if model_bin.resolve().stat().st_size > 1024 * 1024:
                    return candidate
            except OSError:
                continue
    return None


def is_model_installed(model_id: str, home: Path | None = None) -> bool:
    return model_snapshot_path(model_id, home) is not None


def resolve_local_model(preferences: dict, home: Path | None = None) -> tuple[str, bool]:
    """Ensure an installed local model is active whenever at least one is installed.

    Returns ``(model_id, changed)``. Keeps the configured ``local_model`` when it is
    installed (or when no local models are installed yet); otherwise promotes the first
    installed curated model (falling back to any installed model).
    """
    current = preferences.get('local_model', DEFAULTS['local_model'])
    if current in MODEL_BY_ID and is_model_installed(current, home):
        return current, False
    curated_ids = [item[0] for item in CURATED_LOCAL_MODELS]
    candidate_ids = curated_ids + [item['id'] for item in MODELS if item['id'] not in curated_ids]
    for model_id in candidate_ids:
        if is_model_installed(model_id, home):
            return model_id, model_id != current
    return current, False


def installed_size_bytes(model_id: str, home: Path | None = None) -> int:
    cache = model_cache_dir(model_id, home)
    blobs = cache / 'blobs'
    if not blobs.is_dir():
        return 0
    total = 0
    for item in blobs.iterdir():
        try:
            if item.is_symlink():
                target = item.resolve()
                if target.is_file():
                    total += target.stat().st_size
            elif item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def runtime_ready(home: Path | None = None) -> bool:
    python = venv_python(home)
    if not python.exists() or not os.access(python, os.X_OK):
        return False
    result = subprocess.run(
        [str(python), '-c', 'import faster_whisper, ctranslate2, numpy'],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.returncode == 0


def ensure_runtime(home: Path | None = None) -> Path:
    with speech_lock(home):
        if runtime_ready(home):
            return venv_python(home)
        uv = shutil.which('uv')
        if not uv:
            raise SpeechError('uv is required to manage the local speech runtime. Install uv with pacman.')
        venv = venv_dir(home)
        private_directory(speech_root(home))
        private_directory(models_root(home))
        create = subprocess.run(
            [uv, 'venv', '--system-site-packages', str(venv)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if create.returncode != 0:
            raise SpeechError((create.stderr or create.stdout).strip()[:300] or 'Could not create speech virtual environment.')
        python = venv_python(home)
        install = subprocess.run(
            [uv, 'pip', 'install', '--python', str(python), 'faster-whisper'],
            capture_output=True,
            text=True,
            timeout=240,
        )
        if install.returncode != 0:
            raise SpeechError((install.stderr or install.stdout).strip()[:300] or 'Could not install faster-whisper.')
        return python


def download_model(model_id: str, home: Path | None = None) -> dict:
    if model_id not in MODEL_BY_ID:
        raise SpeechError('Choose a supported local speech model.')
    python = ensure_runtime(home)
    with speech_lock(home):
        target = models_root(home)
        private_directory(target)
        script = (
            'import sys, faster_whisper\n'
            'faster_whisper.download_model(sys.argv[1], cache_dir=sys.argv[2])\n'
        )
        result = subprocess.run(
            [str(python), '-c', script, model_id, str(target)],
            capture_output=True,
            text=True,
            timeout=600,
        )
        if result.returncode != 0 or not is_model_installed(model_id, home):
            detail = (result.stderr or result.stdout).strip()[:300]
            raise SpeechError(detail or f'Could not download {model_id}. Check your network connection.')
    notify_daemon_reload()
    return {'id': model_id, 'installed': True, 'size_bytes': installed_size_bytes(model_id, home)}


def remove_model(model_id: str, home: Path | None = None) -> None:
    if model_id not in MODEL_BY_ID:
        raise SpeechError('Choose a supported local speech model.')
    with speech_lock(home):
        cache = model_cache_dir(model_id, home)
        if not cache.exists():
            return
        if cache.is_symlink():
            raise SpeechError('Refusing to modify a symlinked model cache.')
        # Unlink model files without deleting directories.
        for path in sorted(cache.rglob('*'), reverse=True):
            if path.is_symlink() or path.is_file():
                try:
                    if path.is_symlink():
                        target = path.resolve()
                        if target.is_file() and target.is_relative_to(models_root(home).resolve()):
                            target.unlink(missing_ok=True)
                except OSError:
                    pass
                path.unlink(missing_ok=True)
    notify_daemon_reload()


def build_prompt(preferences: dict) -> str:
    custom = preferences.get('custom_vocabulary', '').strip()
    if custom:
        return f'Custom terms: {custom}'
    return ''


def pcm_rms(pcm_s16le: bytes) -> float:
    count = len(pcm_s16le) // 2
    if count == 0:
        return 0.0
    samples = struct.unpack(f'<{count}h', pcm_s16le[: count * 2])
    mean_sq = sum(s * s for s in samples) / count
    return math.sqrt(mean_sq) / 32768.0


def pcm_to_wav_bytes(pcm_s16le: bytes, sample_rate: int = 16000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm_s16le)
    return buffer.getvalue()


def clean_transcript(text: str) -> str:
    cleaned = ' '.join(text.strip().split())
    # Suppress common Whisper silence hallucinations when background hum is present.
    hallucinations = {
        'you',
        'thank you.',
        'thank you',
        'thanks for watching!',
        'thanks for watching.',
        'subtitles by the amara.org community',
        '.',
    }
    if cleaned.casefold() in hallucinations:
        return ''
    return cleaned


def transcribe_api(pcm_s16le: bytes, preferences: dict, home: Path | None = None) -> str:
    provider = preferences.get('api_provider', 'groq')
    provider_info = API_PROVIDERS.get(provider, API_PROVIDERS['groq'])
    endpoint = preferences.get('api_url', '').strip() or provider_info['url']
    model = preferences.get('api_model', '').strip() or provider_info['default_model']
    api_key = resolve_api_key(provider, home)
    if not api_key and provider != 'custom':
        raise SpeechError(f"Set your {provider_info['name']} API key in Settings → Speech first.")

    wav_bytes = pcm_to_wav_bytes(pcm_s16le)
    boundary = '----KansoSpeechBoundary' + uuid.uuid4().hex
    body = bytearray()

    def add_field(name: str, value: str) -> None:
        body.extend(f'--{boundary}\r\n'.encode('utf-8'))
        body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode('utf-8'))
        body.extend(f'{value}\r\n'.encode('utf-8'))

    add_field('model', model)
    add_field('response_format', 'json')
    language = preferences.get('language', 'en')
    if language and language != 'auto':
        add_field('language', language)
    prompt = build_prompt(preferences)
    if prompt:
        add_field('prompt', prompt)

    body.extend(f'--{boundary}\r\n'.encode('utf-8'))
    body.extend(b'Content-Disposition: form-data; name="file"; filename="speech.wav"\r\n')
    body.extend(b'Content-Type: audio/wav\r\n\r\n')
    body.extend(wav_bytes)
    body.extend(f'\r\n--{boundary}--\r\n'.encode('utf-8'))

    headers = {
        'Content-Type': f'multipart/form-data; boundary={boundary}',
        'Accept': 'application/json',
        'User-Agent': 'kanso-speech/1.0',
    }
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'

    request = urllib.request.Request(endpoint, data=bytes(body), headers=headers, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as error:
        detail = ''
        try:
            err_json = json.loads(error.read().decode('utf-8', errors='ignore'))
            detail = err_json.get('error', {}).get('message', '') if isinstance(err_json, dict) else ''
        except ValueError:
            pass
        if error.code == 401:
            raise SpeechError(f"Authentication failed for {provider_info['name']}. Check your API key in Settings → Speech.") from None
        if error.code == 429:
            raise SpeechError(f"{provider_info['name']} rate limit reached. Try again or switch to local mode.") from None
        raise SpeechError(detail or f'API request failed ({error.code}).') from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise SpeechError(f'Could not reach {endpoint}: {error}') from None

    if not isinstance(payload, dict) or 'text' not in payload:
        raise SpeechError('The speech API returned an unexpected response format.')
    return clean_transcript(str(payload['text']))


def transcribe_local(pcm_s16le: bytes, preferences: dict, home: Path | None = None) -> str:
    model_id, _ = resolve_local_model(preferences, home)
    snapshot = model_snapshot_path(model_id, home)
    if snapshot is None:
        info = MODEL_BY_ID.get(model_id, {'name': model_id})
        raise SpeechError(f"{info['name']} is not downloaded yet. Open Settings → Speech and click Download.")
    python = venv_python(home)
    if not python.exists():
        raise SpeechError('Local speech runtime is not installed. Open Settings → Speech and click Download.')

    hw = detect_hardware()
    if MODEL_BY_ID.get(model_id, {}).get('language') == 'en':
        language = 'en'
    else:
        language = ''
    prompt = build_prompt(preferences)

    script = """
import json, sys, numpy as np
from faster_whisper import WhisperModel

model_dir, threads, lang, prompt = sys.argv[1], int(sys.argv[2]), sys.argv[3] or None, sys.argv[4] or None
raw = sys.stdin.buffer.read()
audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
model = WhisperModel(model_dir, device="cpu", compute_type="int8", cpu_threads=threads)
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
print(json.dumps({"text": " ".join(s.text.strip() for s in segments if s.text.strip())}))
"""
    result = subprocess.run(
        [str(python), '-c', script, str(snapshot), str(hw['optimal_threads']), language, prompt],
        input=pcm_s16le,
        capture_output=True,
        timeout=90,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).decode('utf-8', errors='ignore').strip()[:300]
        raise SpeechError(detail or 'Local transcription failed.')
    lines = [line for line in result.stdout.decode('utf-8', errors='ignore').splitlines() if line.strip()]
    if not lines:
        return ''
    data = json.loads(lines[-1])
    return clean_transcript(data.get('text', ''))


def transcribe(pcm_s16le: bytes, preferences: dict, home: Path | None = None) -> str:
    # Require at least 0.22s of 16kHz 16-bit mono audio and non-silent signal.
    if len(pcm_s16le) < int(16000 * 2 * 0.22):
        return ''
    if pcm_rms(pcm_s16le) < 0.0012:
        return ''
    settings = validate(preferences)
    if settings['mode'] == 'api':
        return transcribe_api(pcm_s16le, settings, home)
    return transcribe_local(pcm_s16le, settings, home)


def copy_to_clipboard(text: str) -> None:
    if not text:
        return
    if not shutil.which('wl-copy'):
        raise SpeechError('wl-copy is not installed.')
    # Close stdout/stderr so wl-copy's background clipboard owner does not hold pipes open.
    process = subprocess.Popen(
        ['wl-copy', '--type', 'text/plain;charset=utf-8', '--', text],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


def active_window_info() -> dict | None:
    if not shutil.which('hyprctl'):
        return None
    try:
        result = subprocess.run(
            ['hyprctl', 'activewindow', '-j'],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return None
        info = json.loads(result.stdout)
        if not isinstance(info, dict) or not info.get('address'):
            return None
        return info
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def paste_into_active_window(text: str) -> bool:
    window = active_window_info()
    if not window:
        return False
    wm_class = str(window.get('class') or window.get('initialClass') or '').casefold()
    address = str(window.get('address', ''))
    # Brief settle delay so any released modifier chord (such as Super + Space) is clear.
    time.sleep(0.06)
    if shutil.which('hyprctl'):
        mods = 'CTRL SHIFT' if wm_class in TERMINAL_CLASSES else 'CTRL'
        target = f'address:{address}' if address else 'activewindow'
        from hyprland_lua_config import dispatcher
        result = subprocess.run(
            ['hyprctl', 'dispatch', dispatcher('send_shortcut', {'mods': mods, 'key': 'v', 'window': target})],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if result.returncode == 0 and result.stdout.strip() == 'ok':
            return True
    if shutil.which('wtype') and text:
        result = subprocess.run(
            ['wtype', '--', text],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return result.returncode == 0
    return False


def deliver_text(text: str, auto_paste: bool = True) -> dict:
    cleaned = text.strip()
    if not cleaned:
        return {'copied': False, 'pasted': False, 'text': ''}
    copy_to_clipboard(cleaned)
    pasted = False
    if auto_paste:
        pasted = paste_into_active_window(cleaned)
    return {'copied': True, 'pasted': pasted, 'text': cleaned}


def socket_path() -> Path:
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    return runtime / 'kanso-speech.sock'


def send_daemon_command(payload: dict, timeout: float = 2.5) -> dict | None:
    import socket as sock_mod
    path = socket_path()
    if not path.exists():
        return None
    try:
        with sock_mod.socket(sock_mod.AF_UNIX, sock_mod.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(path))
            client.sendall((json.dumps(payload) + '\n').encode('utf-8'))
            response = b''
            while not response.endswith(b'\n'):
                chunk = client.recv(4096)
                if not chunk:
                    break
                response += chunk
            return json.loads(response.decode('utf-8')) if response else None
    except (OSError, ValueError):
        return None


def notify_daemon_reload() -> None:
    send_daemon_command({'action': 'reload'}, timeout=1.0)


def status(preferences: dict | None = None, home: Path | None = None) -> dict:
    from settings_backend import Preferences
    prefs = validate(preferences if preferences is not None else Preferences().read().get('speech', {}))
    effective_model, auto_selected = resolve_local_model(prefs, home)
    if auto_selected:
        prefs = {**prefs, 'local_model': effective_model}
        if preferences is None and home is None:
            try:
                store = Preferences()
                with store.transaction():
                    doc = store.read()
                    doc['speech'] = validate({**doc.get('speech', {}), 'local_model': effective_model})
                    store.save(doc)
                notify_daemon_reload()
            except Exception:
                pass
    hw = detect_hardware()
    runtime_installed = runtime_ready(home) if home is not None else venv_python(home).exists()

    catalog = []
    for item in MODELS:
        installed = is_model_installed(item['id'], home)
        size_bytes = installed_size_bytes(item['id'], home) if installed else 0
        catalog.append({
            **item,
            'tier_label': TIERS[item['tier']],
            'recommended': item['id'] == hw['recommended_model'],
            'selected': item['id'] == prefs['local_model'],
            'installed': installed,
            'installed_mb': round(size_bytes / (1024 * 1024), 1) if size_bytes else 0,
        })

    providers = {}
    for key, info in API_PROVIDERS.items():
        key_state = has_api_key(key, home)
        providers[key] = {
            **info,
            'models': list(info['models']),
            'key_configured': key_state['configured'],
            'key_source': key_state['source'],
        }

    daemon = send_daemon_command({'action': 'status'}, timeout=0.8) or {'state': 'idle', 'running': False}
    selected_model = next((m for m in catalog if m['id'] == prefs['local_model']), catalog[3])
    active_provider = providers[prefs['api_provider']]

    if prefs['mode'] == 'local':
        ready = selected_model['installed'] and runtime_installed
        summary_title = selected_model['name']
        summary_detail = (
            ''
            if ready
            else f"Download {selected_model['name']} below to enable offline speech recognition."
        )
    else:
        ready = active_provider['key_configured'] or prefs['api_provider'] == 'custom'
        summary_title = f"{active_provider['name']} · {prefs['api_model']}"
        summary_detail = (
            ''
            if ready
            else f"Add your {active_provider['name']} API key below to transcribe with {prefs['api_model']}."
        )

    return {
        'preferences': prefs,
        'hardware': hw,
        'runtime_installed': runtime_installed,
        'models': catalog,
        'tiers': TIERS,
        'providers': providers,
        'languages': LANGUAGES,
        'daemon': daemon,
        'ready': ready,
        'summary_title': summary_title,
        'summary_detail': summary_detail,
    }


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('status', 'hardware', 'download', 'remove'), nargs='?', default='status')
    parser.add_argument('--model', default=DEFAULTS['local_model'])
    args = parser.parse_args()
    if args.command == 'hardware':
        print(json.dumps(detect_hardware(), indent=2))
    elif args.command == 'download':
        print(json.dumps(download_model(args.model), indent=2))
    elif args.command == 'remove':
        remove_model(args.model)
        print(json.dumps({'id': args.model, 'installed': False}, indent=2))
    else:
        print(json.dumps(status(), indent=2))
