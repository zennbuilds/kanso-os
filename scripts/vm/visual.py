"""Repeatable native visual scenarios and compact review artifacts."""
import hashlib
import json
import math
from pathlib import Path
import shlex
import shutil
import subprocess

from PIL import Image, ImageChops, ImageDraw, ImageStat


def validate(spec):
    if not isinstance(spec, dict) or spec.get('schema') != 1:
        raise ValueError('Visual scenario needs schema 1.')
    allowed = {'schema', 'name', 'duration', 'fps', 'region', 'setup', 'steps', 'cleanup', 'expect_change'}
    if spec.keys()-allowed:
        raise ValueError('Unknown visual scenario fields: '+', '.join(sorted(spec.keys()-allowed)))
    if not isinstance(spec.get('name'), str) or not 1 <= len(spec['name']) <= 100:
        raise ValueError('A short scenario name is required.')
    duration = spec.get('duration', 5)
    if isinstance(duration, bool) or not isinstance(duration, (float, int)) or not math.isfinite(duration) or not 1 <= duration <= 15:
        raise ValueError('Scenario duration must be between 1 and 15 seconds.')
    fps = spec.get('fps', 30)
    if type(fps) is not int or not 10 <= fps <= 60:
        raise ValueError('Capture rate must be an integer between 10 and 60.')
    for key in ('setup', 'cleanup'):
        values = spec.get(key, [])
        if not isinstance(values, list) or len(values) > 10 or any(not isinstance(v, str) or not 0 < len(v) <= 4000 for v in values):
            raise ValueError(f'{key} must contain up to ten bounded shell commands.')
    steps = spec.get('steps')
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise ValueError('A scenario needs between one and twenty steps.')
    previous = -1
    for step in steps:
        at = step.get('at') if isinstance(step, dict) else None
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at) or not previous <= at < duration or at < 0:
            raise ValueError('Step times must be finite, ordered and inside the scenario duration.')
        previous = at
        if not isinstance(step.get('command'), str) or not 0 < len(step['command']) <= 4000:
            raise ValueError('Each step requires a bounded guest shell command.')
        if not isinstance(step.get('label'), str) or not 0 < len(step['label']) <= 120:
            raise ValueError('Each step requires a short label.')
    if 'region' in spec:
        region = spec['region']
        if not isinstance(region, list) or len(region) != 4 or any(type(v) is not int or v < 0 for v in region) or not all(region[2:]):
            raise ValueError('Region must be [x, y, positive width, positive height].')
    if type(spec.get('expect_change', False)) is not bool:
        raise ValueError('expect_change must be Boolean.')
    return {**spec, 'duration': duration, 'fps': fps, 'setup': spec.get('setup', []), 'cleanup': spec.get('cleanup', [])}


def review_frames(paths, timestamps, output, expect_change=False):
    """Image evidence flags are separate from a judgment of design quality."""
    frames = [Image.open(p).convert('RGB') for p in paths]
    if not frames or len(frames) != len(timestamps):
        raise ValueError('Missing frames or timestamps.')
    if any(frame.size != frames[0].size for frame in frames):
        raise ValueError('Frame dimensions changed during capture.')
    spatial = [sum(ImageStat.Stat(f).stddev) for f in frames]
    deltas = [sum(ImageStat.Stat(ImageChops.difference(a, b)).mean)/3 for a, b in zip(frames, frames[1:])]
    hashes = [hashlib.sha256(f.tobytes()).hexdigest() for f in frames]
    blank = max(spatial) < 1
    changed = len(set(hashes)) > 1
    valid = not blank and (changed or not expect_change)
    sheet = Image.new('RGB', (4*320, math.ceil(len(frames)/4)*220), '#181818')
    draw = ImageDraw.Draw(sheet)
    for i, (frame, timestamp) in enumerate(zip(frames, timestamps)):
        frame.thumbnail((310, 190))
        x, y = i % 4*320, i//4*220
        sheet.paste(frame, (x, y))
        draw.text((x+6, y+196), f'{timestamp:.3f}s', fill='white')
    sheet.save(output)
    return dict(valid=valid, blank=blank, sampled_change=changed, frame_count=len(frames),
                mean_pixel_deltas=deltas, quality='not_scored',
                note='Sampled pixel changes are not a smoothness, clipping or presented-frame guarantee.')


def analyze(clip, directory, expect_change):
    for tool in ('ffmpeg', 'ffprobe'):
        if not shutil.which(tool):
            raise RuntimeError(f'{tool} is required on the development machine for visual review.')
    raw = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(clip)], timeout=20)
    info = json.loads(raw)
    streams = [s for s in info['streams'] if s['codec_type'] == 'video']
    duration = float(info['format']['duration'])
    if len(streams) != 1 or not math.isfinite(duration) or not .5 <= duration <= 45:
        raise RuntimeError('Recording has invalid streams or duration.')
    rate = 8/duration
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(clip), '-vf', f'fps={rate:.8f}', '-frames:v', '8',
                    str(directory/'frame-%02d.png')], check=True, timeout=30)
    paths = sorted(directory.glob('frame-*.png'))
    timestamps = [(i+.5)/rate for i in range(len(paths))]
    result = review_frames(paths, timestamps, directory/'contact-sheet.png', expect_change)
    result.update(duration_seconds=duration, width=streams[0]['width'], height=streams[0]['height'],
                  timestamp_note='Keyframe times are sample-window centers in video time, not input latency.')
    (directory/'video-probe.json').write_text(json.dumps(info, indent=2)+'\n')
    return result


def run(path, mode, directory):
    import deployment
    import lab
    spec = validate(json.loads(Path(path).read_text()))
    if mode == 'capture':
        for tool in ('ffmpeg', 'ffprobe'):
            if not shutil.which(tool):
                raise RuntimeError(f'Missing host {tool}; install it before capture.')
    deployment.require_checkout(lab.LAB, lab.REPO)
    current = lab.source_manifest()
    published = deployment.read(lab.LAB)
    if published.get('files') != current['files'] or published.get('activation_pending'):
        raise RuntimeError('Source changed or activation is pending. Run ready --deploy before visual verification.')
    (directory/'scenario.json').write_text(json.dumps(spec, indent=2)+'\n')
    program = Path(__file__).with_name('visual_guest.py').read_text()
    request = json.dumps(dict(scenario=spec, mode=mode)).encode()
    response = lab.desktop_command('python -c '+shlex.quote(program), input=request, capture_output=True, timeout=240)
    result = json.loads(response.stdout)
    (directory/'visual.json').write_text(json.dumps(result, indent=2)+'\n')
    guest = result['directory']
    if not guest.startswith('/tmp/kanso-visual-') or '/' in guest[len('/tmp/'):]:
        raise RuntimeError('Unexpected guest capture directory.')
    try:
        if mode == 'capture':
            for name in ('clip.mp4', 'recorder.log'):
                target = guest+'/'+name
                size = lab.ssh('stat -c %s '+shlex.quote(target)+' 2>/dev/null || true', capture_output=True, timeout=10).stdout.strip()
                if size:
                    if int(size) > 32*1024*1024:
                        raise RuntimeError('Capture exceeds the 32 MiB artifact limit.')
                    (directory/name).write_bytes(lab.ssh('cat '+shlex.quote(target), capture_output=True, timeout=30).stdout)
        if not result['error'] and mode == 'capture':
            result['review'] = analyze(directory/'clip.mp4', directory, spec.get('expect_change', False))
            if not result['review']['valid']:
                result['error'] = 'Capture is blank or expected sampled change is absent; inspect the clip.'
        result['source_sha256'] = current['sha256']
        result['scenario_sha256'] = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
        (directory/'visual.json').write_text(json.dumps(result, indent=2)+'\n')
        if result['error']:
            raise RuntimeError(result['error'])
        return dict(mode=mode, name=spec['name'], source_sha256=current['sha256'],
                    scenario_sha256=result['scenario_sha256'], events=len(result['events']),
                    review=result.get('review'), shell_cpu=result.get('shell_cpu'),
                    artifacts=[str(p) for p in sorted(directory.iterdir()) if p.suffix in {'.png', '.mp4', '.json'}])
    finally:
        lab.ssh('rm -rf -- '+shlex.quote(guest), capture_output=True, timeout=15)
