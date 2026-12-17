"""The pinned hexgrad Kokoro-82M model, CPU-only runtime, and offline English voice."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from companion_voice_config import private_write
import kanso_paths
from voice_assets import fetch

REPO = kanso_paths.share_root()
ROOT = Path.home() / '.local/share/kanso/voice/kokoro'


def manifest() -> dict:
    return json.loads(kanso_paths.manifest_file('kokoro.json', repo=REPO).read_text(encoding='utf-8'))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def status(root: Path = ROOT, voice: str = 'af_heart') -> dict:
    spec = manifest()
    installed = (root / 'venv/bin/python').is_file() and (root / 'installed.json').is_file()
    installed = installed and all(
        (root / 'model' / name).is_file() and (root / 'model' / name).stat().st_size == item['size']
        for name, item in spec['files'].items()
    )
    voice_ready = bool(installed and (root / 'model/voices' / f'{voice}.pt').is_file())
    return {'installed': voice_ready, 'name': 'Kokoro-82M · Quality · English', 'download_mb': 330}


def install(root: Path = ROOT, progress=None) -> dict:
    progress = progress or (lambda *args: None)
    if root.is_symlink():
        raise ValueError('The voice folder must be a real directory.')
    if not shutil.which('uv'):
        raise ValueError('Install uv through your package manager to download the local voice.')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    spec = manifest()
    with (root / 'install.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        progress('Preparing Kokoro · Python and CPU voice runtime…')
        python = root / 'venv/bin/python'
        commands = [] if python.is_file() else [['uv', 'venv', '--python', spec['python'], str(root / 'venv')]]
        commands += [
            ['uv', 'pip', 'install', '--python', str(python), '--index-url', 'https://download.pytorch.org/whl/cpu', 'torch==2.8.0+cpu'],
            ['uv', 'pip', 'install', '--python', str(python), spec['runtime'], 'misaki[en]==0.9.4', 'transformers==4.57.6', 'spacy>=3.8,<3.9'],
        ]
        for argv in commands:
            result = subprocess.run(argv, capture_output=True, timeout=600)
            if result.returncode:
                raise ValueError('Kokoro’s CPU voice runtime could not be installed. Check your connection and try again.')
        with tempfile.TemporaryDirectory(prefix='model-', dir=root) as staging:
            target = Path(staging)
            total = sum(item['size'] for item in spec['files'].values()) + spec['english']['size']
            completed = 0
            english = target / 'en_core_web_sm-3.8.0-py3-none-any.whl'
            completed += fetch(spec['english']['url'], english, spec['english'], progress, 'Downloading Kokoro', completed, total)
            for name, item in spec['files'].items():
                existing = root / 'model' / name
                staged = target / name
                staged.parent.mkdir(parents=True, exist_ok=True)
                if existing.is_file() and existing.stat().st_size == item['size'] and sha256(existing) == item['sha256']:
                    try:
                        os.link(existing, staged)
                    except OSError:
                        shutil.copy2(existing, staged)
                    completed += item['size']
                    progress('Checking existing Kokoro voices', completed, total)
                    continue
                url = f'https://huggingface.co/{spec["model"]}/resolve/{spec["revision"]}/{name}'
                completed += fetch(url, staged, item, progress, 'Downloading Kokoro', completed, total)
            progress('Preparing offline English pronunciation…')
            result = subprocess.run(['uv', 'pip', 'install', '--python', str(python), str(english)], capture_output=True, timeout=180)
            if result.returncode:
                raise ValueError('Kokoro’s English pronunciation model could not be installed. Try again.')
            progress('Checking Kokoro voice…')
            result = subprocess.run(
                [str(python), str(kanso_paths.script_path('companion_kokoro_worker.py', repo=REPO)), str(target), '--check'],
                capture_output=True,
                timeout=180,
                env={**os.environ, 'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1'},
            )
            if result.returncode:
                detail = (result.stderr or b'').decode('utf-8', errors='replace').strip().splitlines()
                tail = f' ({detail[-1][:160]})' if detail else ''
                raise ValueError(f'Kokoro’s offline voice check failed{tail}. Try downloading again.')
            model = root / 'model'
            if model.is_symlink() or (model / 'voices').is_symlink():
                raise ValueError('The model folder must be a real directory.')
            model.mkdir(exist_ok=True)
            (model / 'voices').mkdir(exist_ok=True)
            for name in spec['files']:
                src = target / name
                dst = model / name
                if dst.exists() and os.path.samefile(src, dst):
                    continue
                os.replace(src, dst)
        private_write(root / 'installed.json', spec)
    return status(root)
