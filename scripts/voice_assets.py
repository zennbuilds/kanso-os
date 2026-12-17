"""Download a pinned voice asset into staging and verify it before publication."""
from __future__ import annotations

import hashlib
from urllib.request import urlopen


def fetch(url, path, item, progress, stage, completed=0, total=None, opener=urlopen):
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with opener(url, timeout=60) as response, path.open('wb') as output:
        while chunk := response.read(128 * 1024):
            size += len(chunk)
            if size > item['size']:
                raise ValueError('The voice download has an unexpected size.')
            digest.update(chunk)
            output.write(chunk)
            progress(stage, completed + size, total or item['size'])
    if size != item['size'] or digest.hexdigest() != item['sha256']:
        raise ValueError('Voice download verification failed. Try downloading again.')
    return size
