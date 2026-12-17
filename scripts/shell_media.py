"""Bounded MPRIS reads and album-cover caching, outside GTK's UI thread."""
import hashlib
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlparse, unquote
from urllib.request import urlopen, Request


def playerctl(*args):
    try:
        result = subprocess.run(['playerctl', *args], capture_output=True, text=True,
                                timeout=1, env={**os.environ, 'LC_ALL': 'C.UTF-8'})
        return result.stdout.strip() if result.returncode == 0 else ''
    except (OSError, subprocess.TimeoutExpired):
        return ''


def snapshot(preferred=None, include_paused=False):
    players = playerctl('-l').splitlines()[:10]
    selected = next((p for p in players if playerctl('--player', p, 'status') == 'Playing'), None)
    status = 'Playing' if selected else 'Stopped'
    if not selected and include_paused and preferred in players:
        selected = preferred
        status = playerctl('--player', selected, 'status')
    if not selected:
        return {'playing': False, 'title': '', 'artist': '', 'player': '', 'art': '', 'status': 'Stopped'}
    # One snapshot avoids three separate MPRIS/CLI round trips. Sentinels keep
    # empty leading/trailing fields intact despite playerctl() stripping output.
    separator = '\x1f'
    fields = playerctl('--player', selected, 'metadata', '--format',
                       '[' + separator + '{{title}}' + separator + '{{artist}}' + separator + '{{mpris:artUrl}}' + separator + ']')
    parts = fields.split(separator)
    if len(parts) == 5 and parts[0] == '[' and parts[-1] == ']':
        title, artist, art = (part.strip() for part in parts[1:-1])
    else:
        # Missing metadata, unsupported formatting, or delimiter in metadata:
        # retain the original behavior without truncating user content.
        title = playerctl('--player', selected, 'metadata', '--format', '{{title}}')
        artist = playerctl('--player', selected, 'metadata', '--format', '{{artist}}')
        art = playerctl('--player', selected, 'metadata', 'mpris:artUrl')
    return {'playing': status == 'Playing', 'status': status, 'player': selected,
            'title': title, 'artist': artist, 'art': art}


def cached_art(uri):
    parsed = urlparse(uri)
    local = None
    key = uri
    if parsed.scheme == 'file' and parsed.netloc in {'', 'localhost'}:
        local = Path(unquote(parsed.path))
        try:
            info = local.stat()
            if not local.is_file() or info.st_size > 8 * 1024 * 1024:
                return None
            key += f':{info.st_mtime_ns}:{info.st_size}'
        except OSError:
            return None
    elif parsed.scheme not in {'https', 'http'} or not parsed.hostname or parsed.username or parsed.password:
        return None
    root = Path.home() / '.cache/kanso/album-art'
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / (hashlib.sha256(key.encode()).hexdigest() + '.png')
    if path.is_file():
        return path
    try:
        import gi
        gi.require_version('GdkPixbuf', '2.0')
        from gi.repository import GdkPixbuf
        if local:
            picture = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(local), 360, 360, True)
        else:
            with urlopen(Request(uri, headers={'User-Agent': 'Desktop album art'}), timeout=2) as response:
                deadline = time.monotonic() + 2
                chunks, size = [], 0
                while size <= 8 * 1024 * 1024:
                    if time.monotonic() > deadline:
                        return None
                    chunk = response.read1(min(65536, 8 * 1024 * 1024 + 1 - size))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                data = b''.join(chunks)
            if len(data) > 8 * 1024 * 1024:
                return None
            loader = GdkPixbuf.PixbufLoader()
            loader.connect('size-prepared', lambda obj, width, height: obj.set_size(max(1, round(width * min(360/width, 360/height, 1))), max(1, round(height * min(360/width, 360/height, 1)))))
            loader.write(data)
            loader.close()
            picture = loader.get_pixbuf()
        if not picture:
            return None
        temporary = path.with_suffix('.tmp')
        picture.savev(str(temporary), 'png', [], [])
        temporary.replace(path)
        try:
            entries = []
            for item in root.glob('*.png'):
                try:
                    entries.append((item.stat().st_mtime, item))
                except OSError:
                    pass
            entries.sort(key=lambda pair: pair[0])
            for _, old in entries[:-32]:
                old.unlink(missing_ok=True)
        except Exception:
            pass
        return path
    except Exception:
        return None
