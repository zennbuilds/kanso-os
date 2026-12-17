"""Warm Kokoro CPU playback. All model/tokenizer assets are already local."""
import json
import os
from pathlib import Path
import subprocess
import sys
import wave


def _write_f32_wav(path_str: str, chunks: list[bytes], rate: int = 24000) -> None:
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
    import torch
    from kokoro import KModel, KPipeline
    torch.set_num_threads(min(4, os.cpu_count() or 2))
    root = Path(sys.argv[1])
    model = KModel(repo_id='hexgrad/Kokoro-82M', config=str(root / 'config.json'), model=str(root / 'kokoro-v1_0.pth')).eval()
    pipeline = KPipeline(lang_code='a', repo_id='hexgrad/Kokoro-82M', model=model, device='cpu')
    voice_name = 'af_heart'
    if len(sys.argv) > 2 and sys.argv[2] in {'af_heart', 'af_bella', 'am_michael', 'bf_emma'}:
        voice_name = sys.argv[2]
    voice = torch.load(root / 'voices' / f'{voice_name}.pt', map_location='cpu', weights_only=True)
    if sys.argv[2:] == ['--check']:
        assert next(iter(pipeline('Hello.', voice=voice))).audio is not None
        return
    print(json.dumps({'ready': True}), flush=True)
    for line in sys.stdin:
        try:
            req = json.loads(line)
            text = req['text']
            cache_path = req.get('cache_path') or ''
            if not isinstance(text, str) or not 1 <= len(text) <= 16000:
                raise ValueError('Invalid utterance')
            captured = [] if cache_path else None
            with subprocess.Popen(
                ['pw-cat', '--playback', '--raw', '--rate', '24000', '--channels', '1', '--format', 'f32', '-'],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as player:
                playing = False
                for result in pipeline(text, voice=voice):
                    if result.audio is not None:
                        data = result.audio.numpy().astype('<f4', copy=False).tobytes()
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
                    _write_f32_wav(cache_path, captured, 24000)
                except Exception:
                    pass
            print(json.dumps({'done': True}), flush=True)
        except Exception:
            print(json.dumps({'error': True}), flush=True)


if __name__ == '__main__':
    main()
