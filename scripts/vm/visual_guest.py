"""Bounded visual scenario executor. Transmitted to the owned guest by visual.py."""
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import tempfile
import time


def command(text, timeout=5):
    """Scenario commands are trusted developer-authored shell, like agent exec."""
    with tempfile.TemporaryFile() as output:
        child = subprocess.Popen(text, shell=True, stdout=output, stderr=output,
                                 start_new_session=True)
        try:
            child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            raise
        output.seek(0)
        detail = output.read(4096).decode(errors='replace')
    if child.returncode:
        raise RuntimeError(f'Scenario command exited {child.returncode}: {detail}')
    return detail


def service_sample():
    try:
        pid = int(command('systemctl --user show kanso-shell.service -p MainPID --value').strip())
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return dict(pid=pid, ticks=int(fields[11])+int(fields[12]), start=fields[19])
    except (OSError, ValueError, RuntimeError):
        return None


def run(spec, mode):
    directory = Path(tempfile.mkdtemp(prefix='kanso-visual-'))
    result = dict(directory=str(directory), mode=mode, events=[], cleanup=[], error=None)
    recorder = None
    started = time.monotonic()
    try:
        result['monitors'] = json.loads(command('hyprctl monitors -j'))
        if not result['monitors']:
            raise RuntimeError('No active guest monitor.')
        for text in spec['setup']:
            command(text)
        if mode == 'capture':
            monitor = next((m for m in result['monitors'] if m.get('focused')), result['monitors'][0])
            args = ['wf-recorder', '--no-damage', '-r', str(spec['fps']), '-o', monitor['name'],
                    '-f', str(directory/'clip.mp4')]
            if spec.get('region'):
                x, y, width, height = spec['region']
                args += ['-g', f'{x},{y} {width}x{height}']
            with (directory/'recorder.log').open('w') as log:
                recorder = subprocess.Popen(args, stdout=log, stderr=log)
            time.sleep(.4)
            if recorder.poll() is not None:
                raise RuntimeError('Recorder failed: '+(directory/'recorder.log').read_text()[-2000:])
        before = service_sample() if mode == 'observe' else None
        children_before = resource.getrusage(resource.RUSAGE_CHILDREN)
        epoch = time.monotonic()
        result['scenario_epoch_monotonic'] = epoch
        result['capture_note'] = 'Event times measure command dispatch, not presentation latency.'
        for step in spec['steps']:
            time.sleep(max(0, epoch+step['at']-time.monotonic()))
            event = dict(label=step['label'], planned=step['at'], start=time.monotonic()-epoch)
            result['events'].append(event)
            event['output'] = command(step['command'])
            event['end'] = time.monotonic()-epoch
        time.sleep(max(0, epoch+spec['duration']-time.monotonic()))
        if mode == 'observe':
            children_after = resource.getrusage(resource.RUSAGE_CHILDREN)
            result['scenario_child_cpu_seconds'] = (children_after.ru_utime+children_after.ru_stime
                -children_before.ru_utime-children_before.ru_stime)
            result['scenario_child_cpu_note'] = 'Completed scenario children including command overhead; excludes detached/live services.'
            after = service_sample()
            seconds = time.monotonic()-epoch
            same = before and after and (before['pid'], before['start']) == (after['pid'], after['start'])
            result['shell_cpu'] = dict(valid=bool(same), elapsed_seconds=seconds,
                core_percent=(100*(after['ticks']-before['ticks'])/os.sysconf('SC_CLK_TCK')/seconds) if same else None,
                scope='kanso-shell main-process CPU only; not presentation cadence or whole-desktop cost')
    except Exception as error:
        result['error'] = str(error)
    finally:
        if recorder is not None and recorder.poll() is None:
            recorder.send_signal(signal.SIGINT)
            try:
                recorder.wait(timeout=8)
            except subprocess.TimeoutExpired:
                recorder.kill()
                recorder.wait()
                result['error'] = result['error'] or 'Recorder did not finalize normally.'
        if recorder is not None and recorder.returncode not in (0, -signal.SIGINT):
            result['error'] = result['error'] or f'Recorder exited {recorder.returncode}.'
        for text in spec['cleanup']:
            try:
                command(text)
                result['cleanup'].append(dict(command=text, result='passed'))
            except Exception as error:
                result['cleanup'].append(dict(command=text, result='failed', error=str(error)))
                result['error'] = result['error'] or 'Scenario cleanup failed.'
        result['elapsed_seconds'] = time.monotonic()-started
    return result


if __name__ == '__main__':
    import sys
    if Path('/etc/hostname').read_text().strip() != 'desktop-lab' or os.environ.get('USER') != 'tester':
        raise SystemExit('Visual scenarios may only execute in the desktop-lab tester guest.')
    request = json.load(sys.stdin)
    print(json.dumps(run(request['scenario'], request['mode'])))
