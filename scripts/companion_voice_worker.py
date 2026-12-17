"""Isolated Phonon runtime. Speech text travels over stdin, never argv or logs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import wave


def _write_f32_wav(path_str: str, chunks: list[bytes], rate: int) -> None:
    import numpy as np
    dst = Path(path_str)
    dst.parent.mkdir(parents=True, exist_ok=True)
    pcm_f32 = np.frombuffer(b''.join(chunks), dtype='<f4')
    pcm_s16 = np.clip(pcm_f32 * 32767.0, -32768.0, 32767.0).astype('<i2').tobytes()
    tmp = dst.with_suffix('.tmp')
    try:
        with wave.open(str(tmp), 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(pcm_s16)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


def main():
    import ptts
    tts = ptts.TTS(sys.argv[1], lang='en', device='cpu', quant='q8')
    for line in sys.stdin:
        try:
            req = json.loads(line)
            text = req['text']
            cache_path = req.get('cache_path') or ''
            if not isinstance(text, str) or not 1 <= len(text) <= 16000:
                raise ValueError('Invalid utterance')
            captured = [] if cache_path else None
            with subprocess.Popen(
                ['pw-cat', '--playback', '--raw', '--rate', str(tts.sample_rate), '--channels', '1', '--format', 'f32', '-'],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as player:
                playing = False
                with tts.stream(text) as audio:
                    for chunk in audio:
                        data = chunk.astype('<f4', copy=False).tobytes()
                        if data:
                            if captured is not None:
                                captured.append(data)
                            player.stdin.write(data)
                            if not playing:
                                player.stdin.flush()
                                playing = True
                                print(json.dumps({'playing': True}), flush=True)
                player.stdin.close()
                if player.wait(timeout=10):
                    raise ValueError('Playback failed')
            if captured:
                try:
                    _write_f32_wav(cache_path, captured, int(tts.sample_rate))
                except Exception:
                    pass
            print(json.dumps({'done': True}), flush=True)
        except Exception:
            print(json.dumps({'error': True}), flush=True)


if __name__ == '__main__':
    main()
