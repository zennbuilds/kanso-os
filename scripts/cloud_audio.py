"""Groq, OpenAI, ElevenLabs, Google AI, and OpenAI-compatible voice output adapters; keys never travel in argv."""
from __future__ import annotations

import base64
import binascii
import io
import json
import re
import subprocess
import sys
import urllib.parse
import wave
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from companion_voice_config import NoRedirect, read_key

OUTPUTS = {
    'local': ('Local (Offline)', 'kokoro', 'af_heart'),
    'groq': ('Groq', 'canopylabs/orpheus-v1-english', 'autumn'),
    'openai': ('OpenAI', 'gpt-4o-mini-tts', 'coral'),
    'elevenlabs': ('ElevenLabs', 'eleven_multilingual_v2', '21m00Tcm4TlvDq8ikWAM'),
    'google': ('Google AI', 'gemini-2.5-flash-preview-tts', 'Kore'),
    'custom': ('Custom Endpoint', 'tts-1', 'alloy'),
}

KOKORO_VOICES = {'af_heart', 'af_bella', 'am_michael', 'bf_emma'}
KOKORO_VOICE_LABELS = (
    ('af_heart', 'Heart · US'),
    ('af_bella', 'Bella · US'),
    ('am_michael', 'Michael · US'),
    ('bf_emma', 'Emma · UK'),
)
OPENAI_VOICES = ('alloy', 'ash', 'ballad', 'coral', 'echo', 'fable', 'nova', 'onyx', 'sage', 'shimmer', 'verse')
GROQ_VOICES = ('autumn', 'diana', 'hannah', 'austin', 'daniel', 'troy')
GOOGLE_VOICES = ('Kore', 'Puck', 'Charon', 'Fenrir', 'Aoede', 'Zephyr')

GOOGLE = 'https://generativelanguage.googleapis.com/v1beta/interactions'
ELEVENLABS_BASE = 'https://api.elevenlabs.io/v1/text-to-speech'
DEFAULT_CUSTOM_URL = 'http://127.0.0.1:8880/v1/audio/speech'
LIMIT = 24 * 1024 * 1024
POLL_LIMIT = 2 * 1024 * 1024

CLOUD_PROVIDER_PRESETS = (
    {
        'id': 'openai',
        'label': 'OpenAI',
        'endpoint': 'https://api.openai.com/v1/audio/speech',
        'default_model': 'gpt-4o-mini-tts',
        'default_voice': 'coral',
        'spec': 'openai / gpt-4o-mini-tts',
        'keywords': ('openai', 'gpt', 'tts-1', 'api.openai.com'),
    },
    {
        'id': 'groq',
        'label': 'Groq',
        'endpoint': 'https://api.groq.com/openai/v1/audio/speech',
        'default_model': 'canopylabs/orpheus-v1-english',
        'default_voice': 'autumn',
        'spec': 'groq / canopylabs/orpheus-v1-english',
        'keywords': ('groq', 'orpheus', 'canopylabs', 'api.groq.com'),
    },
    {
        'id': 'elevenlabs',
        'label': 'ElevenLabs',
        'endpoint': ELEVENLABS_BASE,
        'default_model': 'eleven_multilingual_v2',
        'default_voice': '21m00Tcm4TlvDq8ikWAM',
        'spec': 'elevenlabs / eleven_multilingual_v2',
        'keywords': ('elevenlabs', 'eleven', 'api.elevenlabs.io'),
    },
    {
        'id': 'google',
        'label': 'Google AI',
        'endpoint': GOOGLE,
        'default_model': 'gemini-2.5-flash-preview-tts',
        'default_voice': 'Kore',
        'spec': 'google / gemini-2.5-flash-preview-tts',
        'keywords': ('google', 'google ai', 'gemini', 'generativelanguage.googleapis.com'),
    },
)

PRESET_BY_ID = {item['id']: item for item in CLOUD_PROVIDER_PRESETS}
_HOST_TO_PROVIDER = {
    'api.openai.com': 'openai',
    'api.groq.com': 'groq',
    'api.elevenlabs.io': 'elevenlabs',
    'generativelanguage.googleapis.com': 'google',
}
_PROVIDER_ALIASES = {
    'openai': 'openai',
    'groq': 'groq',
    'elevenlabs': 'elevenlabs',
    'eleven': 'elevenlabs',
    'google': 'google',
    'google ai': 'google',
    'google-ai': 'google',
    'gemini': 'google',
}
_MODEL_OR_VOICE_RE = re.compile(r'[A-Za-z0-9_.:/-]{1,160}')


def _validate_endpoint_url(url: str) -> str:
    if not isinstance(url, str):
        raise ValueError('Enter a valid http:// or https:// endpoint URL.')
    cleaned = url.strip()
    if not cleaned or len(cleaned) > 512 or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ValueError('Enter a valid http:// or https:// endpoint URL.')
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in {'http', 'https'} or not parsed.netloc or not parsed.hostname:
        raise ValueError('Enter a valid http:// or https:// endpoint URL.')
    return cleaned


def parse_endpoint_spec(spec: str) -> dict:
    """Parse 'provider / model' or 'https://host/path#model' into validated provider, model, and URL."""
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError('Enter a provider & model (e.g. openai / gpt-4o-mini-tts) or endpoint URL.')
    raw = spec.strip()
    if '://' in raw:
        url_part, _sep, frag = raw.partition('#')
        cleaned_url = _validate_endpoint_url(url_part)
        parsed = urllib.parse.urlparse(cleaned_url)
        host = (parsed.hostname or '').lower()
        provider = _HOST_TO_PROVIDER.get(host, 'custom')
        model = frag.strip() or OUTPUTS[provider][1]
        if not _MODEL_OR_VOICE_RE.fullmatch(model):
            raise ValueError('Enter a valid voice or model identifier.')
        return {
            'output_provider': provider,
            'output_model': model,
            'output_url': cleaned_url if provider == 'custom' else PRESET_BY_ID[provider]['endpoint'],
        }

    left, sep, right = raw.partition('/')
    if not sep and ':' in raw:
        left, sep, right = raw.partition(':')
    alias_key = re.sub(r'\s+', ' ', left.strip().lower())
    provider = _PROVIDER_ALIASES.get(alias_key)
    if not provider:
        raise ValueError('Enter a preset like "openai / gpt-4o-mini-tts" or a full http(s):// endpoint URL.')
    model = right.strip() if sep else OUTPUTS[provider][1]
    if not model:
        model = OUTPUTS[provider][1]
    if not _MODEL_OR_VOICE_RE.fullmatch(model):
        raise ValueError('Enter a valid voice or model identifier.')
    return {
        'output_provider': provider,
        'output_model': model,
        'output_url': PRESET_BY_ID[provider]['endpoint'],
    }


def format_endpoint_spec(settings: dict) -> str:
    """Render saved cloud voice settings into the unified Endpoint & Model entry text."""
    provider = settings.get('output_provider', 'openai')
    if provider == 'local' or provider not in OUTPUTS:
        provider = 'openai'
    model = (settings.get('output_model') or OUTPUTS[provider][1]).strip()
    if provider == 'custom':
        url = (settings.get('output_url') or DEFAULT_CUSTOM_URL).strip()
        return f'{url}#{model}' if model else url
    return f'{provider} / {model}'


def filter_provider_suggestions(query: str, current_spec: str = '') -> list[dict]:
    """Dynamically filter popular cloud provider chips as the user types in Endpoint & Model."""
    q = (query or '').strip().lower()
    preset_specs = {item['spec'].lower() for item in CLOUD_PROVIDER_PRESETS}
    if not q or q in preset_specs:
        return list(CLOUD_PROVIDER_PRESETS)
    if current_spec and q == current_spec.strip().lower():
        if any(q.startswith(item['id'] + ' /') for item in CLOUD_PROVIDER_PRESETS):
            return list(CLOUD_PROVIDER_PRESETS)

    head = q.split('/', 1)[0].strip()
    matches = []
    for item in CLOUD_PROVIDER_PRESETS:
        haystack = (
            item['id'],
            item['label'].lower(),
            item['endpoint'].lower(),
            item['default_model'].lower(),
            item['spec'].lower(),
            *item['keywords'],
        )
        if any(q in field or field.startswith(q) for field in haystack) or (
            head and head in _PROVIDER_ALIASES and _PROVIDER_ALIASES[head] == item['id']
        ):
            matches.append(item)
    return matches


def default_voices_for_provider(provider: str, saved_voice: str = '') -> list[tuple[str, str]]:
    """Return initial (voice_id, display_label) choices for a cloud provider before polling."""
    if provider == 'openai':
        voices = [(v, v.title()) for v in OPENAI_VOICES]
    elif provider == 'groq':
        voices = [(v, v.title()) for v in GROQ_VOICES]
    elif provider == 'google':
        voices = [(v, v) for v in GOOGLE_VOICES]
    elif provider == 'elevenlabs':
        vid = saved_voice or OUTPUTS['elevenlabs'][2]
        label = 'Rachel (Default)' if vid == '21m00Tcm4TlvDq8ikWAM' else vid
        voices = [(vid, label)]
    else:
        vid = saved_voice or OUTPUTS['custom'][2]
        voices = [(vid, vid)]

    if saved_voice and not any(v_id == saved_voice for v_id, _ in voices):
        voices.insert(0, (saved_voice, saved_voice))
    return voices


def _custom_voice_list_urls(endpoint_url: str) -> list[str]:
    parsed = urllib.parse.urlparse(endpoint_url)
    origin = f'{parsed.scheme}://{parsed.netloc}'
    path = parsed.path.rstrip('/')
    candidates: list[str] = []

    def add(url: str) -> None:
        if url not in candidates:
            candidates.append(url)

    if path.endswith('/audio/speech'):
        prefix = path[:-len('/audio/speech')]
        add(f'{origin}{prefix}/audio/voices')
        add(f'{origin}{prefix}/voices')
    elif path.endswith('/speech'):
        prefix = path[:-len('/speech')]
        add(f'{origin}{prefix}/voices')
        add(f'{origin}{prefix}/audio/voices')
    elif path.endswith('/v1'):
        add(f'{origin}{path}/audio/voices')
        add(f'{origin}{path}/voices')
    elif path:
        add(f'{origin}{path}/v1/audio/voices')
        add(f'{origin}{path}/voices')
    else:
        add(f'{origin}/v1/audio/voices')
        add(f'{origin}/v1/voices')

    add(f'{origin}/v1/audio/voices')
    add(f'{origin}/voices')
    return candidates


def _parse_voice_entries(payload: object) -> list[tuple[str, str]]:
    if isinstance(payload, dict):
        raw_items = payload.get('voices')
        if not isinstance(raw_items, list):
            raw_items = payload.get('data')
    elif isinstance(payload, list):
        raw_items = payload
    else:
        raw_items = None

    if not isinstance(raw_items, list):
        return []

    seen: set[str] = set()
    entries: list[tuple[str, str]] = []
    for item in raw_items:
        voice_id = ''
        label = ''
        if isinstance(item, str):
            voice_id = item.strip()
            label = voice_id
        elif isinstance(item, dict):
            raw_id = item.get('voice_id') or item.get('id') or item.get('voice') or item.get('name') or ''
            raw_name = item.get('name') or item.get('label') or raw_id
            voice_id = str(raw_id).strip()
            label = str(raw_name).strip() or voice_id
        if not voice_id or voice_id in seen or not _MODEL_OR_VOICE_RE.fullmatch(voice_id):
            continue
        seen.add(voice_id)
        entries.append((voice_id, label[:80]))
    return entries


def poll_cloud_voices(endpoint_spec: str, api_key: str = '') -> dict:
    """Poll live voices for ElevenLabs / OpenAI-compatible endpoints or return verified built-in lists."""
    parsed = parse_endpoint_spec(endpoint_spec)
    provider = parsed['output_provider']
    model = parsed['output_model']
    url = parsed['output_url']

    if provider == 'openai':
        return {
            'provider': provider,
            'model': model,
            'url': url,
            'voices': [(v, v.title()) for v in OPENAI_VOICES],
            'source': 'catalog',
            'note': f'Loaded {len(OPENAI_VOICES)} verified OpenAI voices (OpenAI does not expose a live /voices endpoint).',
        }
    if provider == 'groq':
        return {
            'provider': provider,
            'model': model,
            'url': url,
            'voices': [(v, v.title()) for v in GROQ_VOICES],
            'source': 'catalog',
            'note': f'Loaded {len(GROQ_VOICES)} verified Groq voices (Groq does not expose a live /voices endpoint).',
        }
    if provider == 'google':
        return {
            'provider': provider,
            'model': model,
            'url': url,
            'voices': [(v, v) for v in GOOGLE_VOICES],
            'source': 'catalog',
            'note': f'Loaded {len(GOOGLE_VOICES)} verified Google AI voices (Google AI does not expose a live /voices endpoint).',
        }

    token = (api_key or '').strip() or read_key(provider)
    opener = build_opener(ProxyHandler({}), NoRedirect())

    if provider == 'elevenlabs':
        if not token:
            raise ValueError('Enter your ElevenLabs API key first to load voices.')
        req = Request(
            'https://api.elevenlabs.io/v1/voices',
            headers={'xi-api-key': token, 'Accept': 'application/json'},
            method='GET',
        )
        try:
            with opener.open(req, timeout=15) as resp:
                raw = resp.read(POLL_LIMIT + 1)
        except HTTPError as error:
            detail = {
                401: 'Check your ElevenLabs API key.',
                403: 'This ElevenLabs key cannot list voices.',
                429: 'ElevenLabs rate limit reached. Try again shortly.',
            }.get(error.code, 'Try again later.')
            raise ValueError(f'ElevenLabs voice lookup failed ({error.code}). {detail}') from None
        except (URLError, OSError, TimeoutError):
            raise ValueError('Could not reach ElevenLabs to load voices. Check your connection.') from None
        if len(raw) > POLL_LIMIT:
            raise ValueError('ElevenLabs returned an unexpectedly large voice list.')
        try:
            payload = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            raise ValueError('ElevenLabs returned an invalid voice list.') from None
        voices = _parse_voice_entries(payload)
        if not voices:
            raise ValueError('ElevenLabs returned no available voices for this API key.')
        return {
            'provider': provider,
            'model': model,
            'url': url,
            'voices': voices,
            'source': 'live',
            'note': f'Loaded {len(voices)} voices from ElevenLabs.',
        }

    # Custom OpenAI-compatible / local TTS endpoint
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    parsed_url = urllib.parse.urlparse(url)
    host_label = parsed_url.netloc or url
    last_network_error = False
    for candidate in _custom_voice_list_urls(url):
        req = Request(candidate, headers=headers, method='GET')
        try:
            with opener.open(req, timeout=12) as resp:
                raw = resp.read(POLL_LIMIT + 1)
        except HTTPError as error:
            if error.code in {401, 403}:
                raise ValueError(f'Endpoint rejected the API key ({error.code}). Check your key and try again.') from None
            continue
        except (URLError, OSError, TimeoutError):
            last_network_error = True
            continue
        if len(raw) > POLL_LIMIT:
            continue
        try:
            payload = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            continue
        voices = _parse_voice_entries(payload)
        if voices:
            return {
                'provider': provider,
                'model': model,
                'url': url,
                'voices': voices,
                'source': 'live',
                'note': f'Loaded {len(voices)} voices from {host_label}.',
            }

    if last_network_error:
        raise ValueError(f'Could not reach {host_label}. Check the URL and server status.')
    raise ValueError(f'No /v1/audio/voices or /voices list found at {host_label}.')


def output_settings(value: dict) -> dict:
    provider = value.get('output_provider', 'local')
    if provider not in OUTPUTS:
        raise ValueError('Choose a supported voice output provider.')
    model = value.get('output_model', '') or OUTPUTS[provider][1]
    voice = value.get('output_voice', '') or OUTPUTS[provider][2]
    if provider == 'local':
        if model == 'hexgrad/Kokoro-82M':
            model = 'kokoro'
        if model not in {'kokoro', 'phonon'}:
            raise ValueError('Choose Kokoro Quality or Phonon Performance for local voice.')
        if model == 'kokoro' and voice not in KOKORO_VOICES:
            voice = 'af_heart'
        if model == 'phonon':
            voice = ''
    for item in (model, voice):
        if not isinstance(item, str) or (item and not _MODEL_OR_VOICE_RE.fullmatch(item)):
            raise ValueError('Enter a valid voice or model identifier.')
    result = {'output_provider': provider, 'output_model': model, 'output_voice': voice}
    raw_url = value.get('output_url', '')
    if provider == 'custom':
        result['output_url'] = _validate_endpoint_url(raw_url or DEFAULT_CUSTOM_URL)
    elif raw_url:
        result['output_url'] = _validate_endpoint_url(raw_url)
    return result


def speech_request(text: str, settings: dict, secret: str) -> Request:
    output = output_settings(settings)
    provider = output['output_provider']
    if provider == 'groq':
        return Request(
            'https://api.groq.com/openai/v1/audio/speech',
            headers={'Authorization': 'Bearer ' + secret, 'Content-Type': 'application/json'},
            data=json.dumps(
                {
                    'model': output['output_model'],
                    'voice': output['output_voice'],
                    'input': text,
                    'response_format': 'wav',
                }
            ).encode(),
        )
    if provider == 'openai':
        return Request(
            'https://api.openai.com/v1/audio/speech',
            headers={'Authorization': 'Bearer ' + secret, 'Content-Type': 'application/json'},
            data=json.dumps(
                {
                    'model': output['output_model'],
                    'voice': output['output_voice'],
                    'input': text,
                    'response_format': 'pcm',
                }
            ).encode(),
        )
    if provider == 'elevenlabs':
        voice_part = urllib.parse.quote(output['output_voice'], safe='')
        return Request(
            f'{ELEVENLABS_BASE}/{voice_part}?output_format=pcm_24000',
            headers={'xi-api-key': secret, 'Content-Type': 'application/json'},
            data=json.dumps(
                {
                    'text': text,
                    'model_id': output['output_model'],
                }
            ).encode(),
        )
    if provider == 'custom':
        headers = {'Content-Type': 'application/json'}
        if secret:
            headers['Authorization'] = 'Bearer ' + secret
        return Request(
            output['output_url'],
            headers=headers,
            data=json.dumps(
                {
                    'model': output['output_model'],
                    'voice': output['output_voice'],
                    'input': text,
                    'response_format': 'pcm',
                }
            ).encode(),
        )
    if provider == 'google':
        return Request(
            GOOGLE,
            headers={'x-goog-api-key': secret, 'Content-Type': 'application/json'},
            data=json.dumps(
                {
                    'model': output['output_model'],
                    'store': False,
                    'stream': True,
                    'input': [{'type': 'text', 'text': text}],
                    'response_format': {'type': 'audio', 'mime_type': 'audio/l16', 'sample_rate': 24000},
                    'generation_config': {'speech_config': [{'voice': output['output_voice']}]},
                }
            ).encode(),
        )
    raise ValueError('Choose a cloud voice provider.')


def decoded_audio(value: str) -> bytes:
    if not isinstance(value, str) or len(value) > LIMIT:
        raise ValueError('Invalid audio response.')
    try:
        return base64.b64decode(value, validate=True)
    except binascii.Error:
        raise ValueError('Invalid audio response.') from None


def chunks(response, provider: str):
    received = 0
    if provider in {'openai', 'elevenlabs', 'custom'}:
        while chunk := response.read(8192):
            received += len(chunk)
            if received > LIMIT:
                raise ValueError('The spoken reply is too long.')
            yield chunk
    else:
        while line := response.readline(4 * 1024 * 1024 + 1):
            received += len(line)
            if received > LIMIT or len(line) > 4 * 1024 * 1024:
                raise ValueError('The spoken reply is too long.')
            if not line.startswith(b'data:'):
                continue
            raw = line[5:].strip()
            if raw == b'[DONE]':
                continue
            event = json.loads(raw)
            if event.get('event_type') == 'error' or event.get('status') in {'failed', 'incomplete', 'cancelled'}:
                raise ValueError('Google could not complete the spoken reply.')
            delta = event.get('delta', {})
            if delta.get('type') == 'audio' and delta.get('data'):
                if (
                    delta.get('mime_type', 'audio/l16') != 'audio/l16'
                    or delta.get('sample_rate', 24000) != 24000
                    or delta.get('channels', 1) != 1
                ):
                    raise ValueError('The voice provider returned an unsupported audio format.')
                yield decoded_audio(delta['data'])


def _write_s16_wav(path_str: str, pcm: bytes, rate: int, channels: int = 1) -> None:
    import os
    from pathlib import Path
    dst = Path(path_str)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix('.tmp')
    try:
        with wave.open(str(tmp), 'wb') as wf:
            wf.setnchannels(channels)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(pcm)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


def speak(text: str, settings: dict, on_playback_start=None, cache_path: str = '') -> None:
    output = output_settings(settings)
    provider = output['output_provider']
    secret = read_key(provider)
    if not secret and provider != 'custom':
        raise ValueError(f'Add your {OUTPUTS[provider][0]} API key in Settings → Voice & Speech.')
    request = speech_request(text, output, secret)
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=40) as response:
            if provider == 'groq':
                wav_data = response.read(LIMIT + 1)
                if not wav_data or len(wav_data) > LIMIT:
                    raise ValueError('The spoken reply is empty or too long.')
                try:
                    with wave.open(io.BytesIO(wav_data), 'rb') as wf:
                        rate = wf.getframerate()
                        channels = wf.getnchannels()
                        if wf.getsampwidth() != 2 or not (8000 <= rate <= 48000) or channels not in (1, 2):
                            raise ValueError('The voice provider returned an unsupported WAV format.')
                        pcm = wf.readframes(wf.getnframes())
                except wave.Error:
                    raise ValueError('The voice provider returned invalid audio.') from None
                if not pcm:
                    raise ValueError('The voice provider returned no playable audio.')
                if cache_path:
                    try:
                        _write_s16_wav(cache_path, pcm, rate, channels)
                    except Exception:
                        pass
                player = subprocess.Popen(
                    ['pw-cat', '--playback', '--raw', '--rate', str(rate), '--channels', str(channels), '--format', 's16', '-'],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    player.stdin.write(pcm)
                    player.stdin.flush()
                    if on_playback_start:
                        on_playback_start()
                finally:
                    player.stdin.close()
                    try:
                        code = player.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        player.kill()
                        player.wait()
                        code = 1
                if code:
                    raise ValueError('Audio playback failed.')
                return

            player = subprocess.Popen(
                ['pw-cat', '--playback', '--raw', '--rate', '24000', '--channels', '1', '--format', 's16', '-'],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            count = 0
            playback_started = False
            captured = bytearray() if cache_path else None
            try:
                for chunk in chunks(response, provider):
                    count += len(chunk)
                    if captured is not None:
                        captured.extend(chunk)
                    player.stdin.write(chunk)
                    if chunk and not playback_started:
                        player.stdin.flush()
                        playback_started = True
                        if on_playback_start:
                            on_playback_start()
                if count == 0 or count % 2:
                    raise ValueError('The voice provider returned no playable audio.')
            finally:
                player.stdin.close()
                try:
                    code = player.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    player.kill()
                    player.wait()
                    code = 1
            if code:
                raise ValueError('Audio playback failed.')
            if captured:
                try:
                    _write_s16_wav(cache_path, bytes(captured), 24000, 1)
                except Exception:
                    pass
    except HTTPError as error:
        detail = {
            401: 'Check your API key.',
            403: 'This account cannot use that voice model.',
            404: 'Check the voice model name.',
            429: 'Your provider limit was reached.',
        }.get(error.code, 'Try again later.')
        raise ValueError(f'Voice connection failed ({error.code}). {detail}') from None
    except (URLError, OSError, TimeoutError):
        raise ValueError('The voice connection or playback stopped. Try again.') from None


def main() -> None:
    try:
        value = json.loads(sys.stdin.buffer.readline(64 * 1024))
        text = value['text']
        if not isinstance(text, str) or not 1 <= len(text) <= 16000:
            raise ValueError('Invalid utterance.')
        speak(
            text,
            value['output'],
            lambda: print(json.dumps({'playing': True}), flush=True),
            cache_path=str(value.get('cache_path') or ''),
        )
        print(json.dumps({'done': True}), flush=True)
    except Exception as error:
        message = (
            str(error)
            if isinstance(error, ValueError) and not isinstance(error, json.JSONDecodeError)
            else 'The cloud voice could not speak this reply.'
        )
        print(json.dumps({'error': message[:200]}), flush=True)


if __name__ == '__main__':
    main()
