#!/usr/bin/env python3
"""Session-owned, silent video wallpapers with a still-image fallback."""
import argparse
from pathlib import Path
import os
import shutil
import subprocess
import tempfile

DEFAULTS = {'enabled': False, 'path': '', 'pause_on_battery': True}
VIDEO_TYPES = {'.mp4', '.webm', '.mkv', '.mov'}


def validate(value):
    if not isinstance(value, dict):
        raise ValueError('Invalid live wallpaper settings.')
    result = {**DEFAULTS, **value}
    if any(type(result[key]) is not bool for key in ('enabled', 'pause_on_battery')):
        raise ValueError('Choose whether to enable video wallpapers and pause on battery.')
    path = result['path']
    if not isinstance(path, str) or len(path) > 4096 or '\0' in path or (path and (not Path(path).is_absolute() or Path(path).suffix.lower() not in VIDEO_TYPES)):
        raise ValueError('Choose a local MP4, WebM, MKV or MOV video.')
    if result['enabled'] and not path:
        raise ValueError('Choose a video before enabling live wallpaper.')
    return result


def poster(video, destination):
    """Decode one local frame; never feed a video into lock/login image loaders."""
    from PIL import Image
    video = Path(video).expanduser().resolve(strict=True)
    if video.suffix.lower() not in VIDEO_TYPES:
        raise ValueError('Choose a supported local video file.')
    with tempfile.TemporaryDirectory(prefix='kanso-wallpaper-') as directory:
        frame = Path(directory) / 'frame.png'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file,pipe', '-i', str(video),
                        '-frames:v', '1', '-vf', 'scale=1920:1080:force_original_aspect_ratio=decrease', str(frame)],
                       check=True, capture_output=True, timeout=30)
        with Image.open(frame) as image:
            image.convert('RGB').save(destination, format='PNG')


def on_battery():
    for path in Path('/sys/class/power_supply').glob('*'):
        try:
            if (path / 'type').read_text().strip() == 'Battery' and (path / 'status').read_text().strip() == 'Discharging':
                return True
        except OSError:
            continue
    return False


def status(value):
    settings = validate(value)
    if not settings['enabled']:
        return 'Off'
    if not Path(settings['path']).is_file():
        return 'Video file is unavailable. The still background remains active.'
    if not shutil.which('mpvpaper'):
        return 'mpvpaper is unavailable. Install the optional live wallpaper packages.'
    try:
        result = subprocess.run(['systemctl', '--user', 'show', 'kanso-live-wallpaper.service', '--property=LoadState,ActiveState,Result'],
                                capture_output=True, text=True, timeout=3)
        if result.returncode:
            return 'Playback status is unavailable. The still background remains available.'
        state = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        if state.get('LoadState') != 'loaded':
            return 'Reinstall the desktop user links to enable video playback.'
        if state.get('ActiveState') != 'active':
            return 'Video is stopped or failed. Choose it again to retry; the still background remains active.'
        if settings['pause_on_battery'] and on_battery():
            return 'Paused on battery · resumes on AC'
        return ''
    except (OSError, subprocess.SubprocessError):
        return 'Playback status is unavailable. The still background remains available.'


def playback_command(path):
    return ['mpvpaper', '-o', 'no-audio loop-file=inf hwdec=auto terminal=no input-default-bindings=no input-vo-keyboard=no', 'ALL', str(path)]


def run():
    import signal
    import threading
    from settings_backend import Preferences
    settings = validate(Preferences().read().get('wallpaper', {}))
    if not settings['enabled']:
        return
    path = Path(settings['path']).resolve(strict=True)
    if not shutil.which('mpvpaper'):
        raise RuntimeError('Install mpvpaper to play live wallpapers. Your still background remains available.')
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    player = None
    def retire():
        nonlocal player
        if player:
            if player.poll() is None:
                player.terminate()
                try:
                    player.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    player.kill()
                    player.wait()
            else:
                player.wait()
        player = None
    try:
        while not stopping.is_set():
            paused = settings['pause_on_battery'] and on_battery()
            if paused:
                retire()  # Expose the still image while on battery.
            elif player is None:
                player = subprocess.Popen(playback_command(path))
            elif player.poll() is not None:
                raise RuntimeError(f'Video wallpaper exited ({player.returncode}). The still image remains active.')
            stopping.wait(5)
    finally:
        retire()


def apply(video, backend):
    from settings_backend import run as command, atomic_write
    if not shutil.which('mpvpaper') or not shutil.which('ffmpeg'):
        raise RuntimeError('Install the optional mpvpaper and ffmpeg packages first.')
    video = Path(video).expanduser().resolve(strict=True)
    settings = validate({**backend.preferences.read().get('wallpaper', {}), 'enabled': True, 'path': str(video)})
    backend.preferences.validate(backend.preferences.read())
    backend.state.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix='.video-poster-', suffix='.png', dir=backend.state)
    os.close(descriptor)
    try:
        poster(video, name)
        # The ordinary switcher updates the still fallback and handles Flex.
        command(str(Path(__file__).with_name('switch_wallpaper.sh')), name, timeout=60)
        active_theme = backend.state / 'active-theme'
        if active_theme.is_file() and active_theme.read_text().strip() == 'flex':
            import json
            source = backend.state / 'themes/flex/theme.json'
            if source.is_file():
                document = json.loads(source.read_text())
                document['source'].update(wallpaper=str(video), poster='First video frame')
                atomic_write(source, json.dumps(document, indent=2) + '\n')
        backend.record('wallpaper', settings)
        atomic_write(backend.state / 'wallpaper-source', str(video) + '\n')
        command('systemctl', '--user', 'restart', 'kanso-live-wallpaper.service')
    finally:
        Path(name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('run', 'set', 'stop'))
    parser.add_argument('video', nargs='?')
    args = parser.parse_args()
    try:
        if args.action == 'run':
            run()
        else:
            from settings_backend import Backend, run as command
            backend = Backend()
            if args.action == 'set':
                if not args.video:
                    parser.error('set requires a local video')
                apply(args.video, backend)
            else:
                try:
                    command('systemctl', '--user', 'stop', 'kanso-live-wallpaper.service')
                except Exception:
                    pass
                backend.record('wallpaper', {**validate(backend.preferences.read().get('wallpaper', {})), 'enabled': False})
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
