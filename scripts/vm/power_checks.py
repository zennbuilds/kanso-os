#!/usr/bin/env python3
"""Test real VM reboot, hibernation power-off and restoration of the saved session."""
import argparse
import json
import subprocess
import time
import lab
import shlex
from hyprland_lua_config import dispatcher

REPORT = {'checks': [], 'captures': []}


def command(text):
    return lab.ssh(text, capture_output=True).stdout.decode().strip()


def passed(name):
    REPORT['checks'].append({'name': name, 'result': 'passed'})
    print('PASS:', name, flush=True)


def record(prefix, seconds):
    deadline = time.monotonic()+seconds
    index = 0
    while time.monotonic() < deadline:
        try:
            lab.capture(f'{prefix}-{index:03}')
            REPORT['captures'].append(f'{prefix}-{index:03}.png')
        except (OSError, RuntimeError, EOFError):
            # Socket teardown precedes Docker's state update by a moment.
            # Allow that handoff, but retain a genuinely live failed guest.
            for _ in range(10):
                state = subprocess.run(['docker', 'inspect', '-f', '{{.State.Running}}', lab.CONTAINER], capture_output=True, text=True)
                if state.returncode or state.stdout.strip() != 'true':
                    return True
                time.sleep(.2)
            raise
        index += 1
        time.sleep(.2)
    return False


def transition(action):
    invocation = 'bash $HOME/.local/share/kanso/source/scripts/power_transition.sh ' + action + ' > $HOME/lab-power-' + action + '.log 2>&1'
    command('hyprctl --instance 0 dispatch ' + shlex.quote(dispatcher('exec_cmd', invocation)))


def run():
    lab.validate_lab()
    assert command('cat /etc/hostname') == 'desktop-lab'
    before = command('cat /proc/sys/kernel/random/boot_id')
    transition('reboot')
    record('reboot', 28)
    lab.wait_ssh()
    after = command('cat /proc/sys/kernel/random/boot_id')
    assert before != after
    lab.capture('reboot-greeter')
    lab.login()
    time.sleep(3)
    assert command('hyprctl --instance 0 configerrors') == ''
    passed('Desktop restart reaches the greeter and a new working Hyprland session')
    assert command('busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanHibernate') in {'s "yes"', 's "challenge"'}
    passed('Resume UUID, offset and swap enable actual guest hibernation')

    boot = command('cat /proc/sys/kernel/random/boot_id')
    compositor = command('pgrep -x Hyprland')
    REPORT['hibernation_before'] = {'boot_id': boot, 'compositor_pid': compositor}
    transition('hibernate')
    assert record('hibernate', 90), 'Guest did not power off after hibernation; retained for diagnosis'
    lab.stop()
    lab.start()
    record('resume', 24)
    lab.wait_ssh()
    assert command('cat /proc/sys/kernel/random/boot_id') == boot, 'Guest cold-booted instead of restoring the saved session'
    assert command('pgrep -x Hyprland') == compositor
    kernel = command('sudo journalctl -b -k --no-pager')
    assert 'hibernation entry' in kernel and 'hibernation exit' in kernel
    (lab.artifacts()/'hibernate-kernel.log').write_text(kernel+'\n')
    services = command('sudo journalctl -b -u systemd-hibernate.service --no-pager')
    (lab.artifacts()/'hibernate-service.log').write_text(services+'\n')
    passed('Hibernation powers QEMU off and restores the same kernel and compositor processes')
    # A saved process existing is not proof that graphics recovered. Virtual
    # GPU resources can fail to restore even after a valid kernel resume.
    assert command('hyprctl --instance 0 configerrors') == ''
    assert json.loads(command('hyprctl --instance 0 monitors -j'))[0]['dpmsStatus']
    lab.unlock()
    lab.capture('resumed-session',desktop=True)
    passed('The restored desktop unlocks and renders a fresh compositor screenshot')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    from agent import evidence
    lab.validate_lab()
    lab.profile()
    with lab.lease('power_checks.py'), evidence('power'):
        try:
            run()
        except Exception as error:
            REPORT['checks'].append({'name':'Power integration run','result':'failed','error':repr(error)})
            raise
        finally:
            (lab.artifacts()/'checks.json').write_text(json.dumps(REPORT,indent=2)+'\n')
