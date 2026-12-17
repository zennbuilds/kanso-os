"""Private machine-local configuration and API keys for companion voice output (TTS)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from urllib.request import HTTPRedirectHandler

VOICE_CONFIG = Path.home() / '.config/kanso/companion-voice.json'
SECRETS_FILE = Path.home() / '.config/kanso/companion-secrets.json'

DEFAULTS = {
    'output_provider': 'local',
    'output_model': 'kokoro',
    'output_voice': 'af_heart',
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Voice provider redirects are refused for safety.')


def private_write(path: Path, value: dict) -> None:
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError('Voice configuration must be stored in a private regular directory.')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(value, handle, indent=2)
            handle.write('\n')
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def read_config(path: Path = VOICE_CONFIG) -> dict:
    from cloud_audio import output_settings
    if path.is_symlink():
        raise ValueError('Voice configuration must be an ordinary file.')
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return dict(DEFAULTS)
    if not isinstance(raw, dict):
        raise ValueError('Invalid voice configuration file.')
    return output_settings(raw)


def save_output(changes: dict, path: Path = VOICE_CONFIG) -> dict:
    from cloud_audio import output_settings
    current = read_config(path)
    merged = {**current, **changes}
    if changes.get('output_provider') and changes['output_provider'] != current['output_provider']:
        if 'output_model' not in changes:
            merged['output_model'] = ''
        if 'output_voice' not in changes:
            merged['output_voice'] = ''
        if 'output_url' not in changes:
            merged['output_url'] = ''
    validated = output_settings(merged)
    private_write(path, validated)
    return validated


def read_key(provider: str, path: Path = SECRETS_FILE) -> str:
    env_map = {
        'groq': 'GROQ_API_KEY',
        'openai': 'OPENAI_API_KEY',
        'google': 'GEMINI_API_KEY',
        'elevenlabs': 'ELEVENLABS_API_KEY',
        'custom': 'TTS_API_KEY',
    }
    if path.is_file() and not path.is_symlink():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, dict) and isinstance(data.get(provider), str) and data[provider].strip():
                return data[provider].strip()
        except (OSError, ValueError):
            pass
    # Share saved Voice Input keys for Groq / OpenAI so users never have to paste the same key twice.
    if provider in {'groq', 'openai'}:
        try:
            import speech_to_text
            shared = speech_to_text.resolve_api_key(provider)
            if shared:
                return shared
        except Exception:
            pass
    env_name = env_map.get(provider)
    return os.environ.get(env_name, '').strip() if env_name else ''


def save_key(provider: str, secret: str, path: Path = SECRETS_FILE) -> None:
    if provider not in {'groq', 'openai', 'google', 'elevenlabs', 'custom'}:
        raise ValueError('Unsupported cloud voice provider.')
    if not isinstance(secret, str) or len(secret) > 512 or any(ord(c) < 32 for c in secret):
        raise ValueError('Enter a valid API key.')
    data = {}
    if path.is_file() and not path.is_symlink():
        try:
            parsed = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(parsed, dict):
                data = parsed
        except (OSError, ValueError):
            data = {}
    cleaned = secret.strip()
    if cleaned:
        data[provider] = cleaned
    else:
        data.pop(provider, None)
    private_write(path, data)
