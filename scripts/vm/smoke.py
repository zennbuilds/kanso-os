#!/usr/bin/env python3
"""Run real desktop integration checks in the disposable VM and retain evidence."""
import json
from pathlib import Path
import time
import shlex
import subprocess
import lab

REPORT = {'checks': [], 'pages': {}}


def command(text):
    try:
        return lab.ssh(text, capture_output=True).stdout.decode().strip()
    except subprocess.CalledProcessError as error:
        raise RuntimeError((error.stderr or error.stdout).decode().strip()) from error


def settled():
    state = lab.wait_ui()
    if state['notice']:
        raise AssertionError(state['notice'])
    return state


def action(kind, **data):
    lab.ui({'action': kind, **data})
    time.sleep(.4)
    return settled()


def page(name):
    return action('page', page=name)


def widgets(ui, kind):
    return [w for w in ui['widgets'] if w['mapped'] and w['type'] == kind]


def button(ui, text):
    found = [w for w in widgets(ui, 'Button') if w['text'] == text]
    assert len(found) == 1, (text, found)
    return found[0]


def control(ui, label, kind):
    labels = [w for w in widgets(ui, 'Label') if w['text'] == label]
    named_rows = [w for w in labels if 'row-name' in w['classes']]
    labels = named_rows or labels
    assert len(labels) == 1, (label, labels)
    parts = labels[0]['path'].split('.')
    candidates = widgets(ui, kind)
    def distance(widget):
        common = 0
        for a,b in zip(parts, widget['path'].split('.')):
            if a != b:
                break
            common += 1
        return common
    ordered = sorted(candidates, key=distance, reverse=True)
    assert ordered and (len(ordered)==1 or distance(ordered[0])>distance(ordered[1])), (label, ordered[:2])
    return ordered[0]


def change(ui, label, kind, value):
    return action({'Switch':'toggle','DropDown':'select','Scale':'scale'}[kind], target={'row':label,'type':kind}, value=value)


def passed(name):
    REPORT['checks'].append({'name':name, 'result':'passed'})
    print('PASS:', name, flush=True)


def run(pages_only=False):
    assert command('cat /etc/hostname') == 'desktop-lab'
    assert command('hyprctl --instance 0 configerrors') == ''
    from agent import driver
    driver()
    for name in ('about','updates','applications','backup','network','bluetooth','sound','displays','appearance','shell','input','speech','power','notifications','companion','plugins','agent_access'):
        ui = page(name)
        labels = [w['text'] for w in widgets(ui, 'Label')]
        REPORT['pages'][name] = {'available':ui['available'], 'labels':labels}
        assert ui['available'], (name, labels)
        assert not any('Traceback' in text for text in labels)
        lab.capture('qa-'+name,desktop=True)
    passed('All seventeen Settings pages load against real guest services')
    assert 'No Bluetooth adapter found' in REPORT['pages']['bluetooth']['labels']
    assert not {'Battery', 'Charging', 'Charging limit', 'Charging mode'}.intersection(REPORT['pages']['power']['labels'])
    assert 'Keep this display on' in REPORT['pages']['displays']['labels']
    passed('Missing Bluetooth, battery and single-display states are explained safely')

    if pages_only:
        return

    ui = page('input')
    us_index = control(ui, 'Layout', 'DropDown')['options'].index('English (US)')
    ui = change(ui, 'Layout', 'DropDown', us_index)
    assert json.loads(command('hyprctl --instance 0 -j getoption input.kb_layout'))['str'] == 'us'
    for value in (5, 200, 100):
        ui = change(ui, 'Pointer speed', 'Scale', value)
        prefs = json.loads(command('cat ~/.local/share/kanso/source/settings/preferences.json'))
        assert prefs['pointer']['speed'] == value
        expected = f'custom 1 0 {2*value/100:g}'
        assert prefs['hyprland']['input:accel_profile'] == expected
        assert json.loads(command('hyprctl --instance 0 -j getoption input.accel_profile'))['str'] == expected
    passed('Keyboard layout and 5–200% pointer speed change tracked config and live Hyprland')

    shortcut = button(ui, 'Super + Enter')
    ui = action('click', path=shortcut['path'])
    lab.key('ctrl','alt','t')
    time.sleep(.4)
    ui = settled()
    save = button(ui, 'Save shortcut')
    assert save['sensitive']
    ui = action('click', path=save['path'])
    binds = json.loads(command('hyprctl --instance 0 binds -j'))
    assert any(b['modmask']==12 and b['key'].upper()=='T' and b.get('description')=='kanso:ae5748e4cf49d2ef' for b in binds)
    shortcut = next(w for w in widgets(ui, 'Button') if w['text'].lower() == 'ctrl + alt + t')
    ui = action('click', path=shortcut['path'])
    lab.key('meta_l','ret')
    time.sleep(.4)
    ui = settled()
    ui = action('click', path=button(ui, 'Save shortcut')['path'])
    assert any(b['modmask']==64 and b['key']=='Return' and b.get('description')=='kanso:ae5748e4cf49d2ef' for b in json.loads(command('hyprctl --instance 0 binds -j')))
    passed('Record, save and restore a terminal shortcut through real VM keyboard input')

    ui = page('sound')
    volume = control(ui, 'Volume', 'Scale')
    original = volume['value']
    ui = change(ui, 'Volume', 'Scale', 65)
    assert '0.65' in command('XDG_RUNTIME_DIR=/run/user/1000 wpctl get-volume @DEFAULT_AUDIO_SINK@')
    mute = control(ui, 'Mute', 'Switch')
    original_mute = mute['active']
    ui = change(ui, 'Mute', 'Switch', True)
    assert '[MUTED]' in command('XDG_RUNTIME_DIR=/run/user/1000 wpctl get-volume @DEFAULT_AUDIO_SINK@')
    ui = change(ui, 'Mute', 'Switch', original_mute)
    change(ui, 'Volume', 'Scale', original)
    passed('Volume and mute control the actual PipeWire sink')

    ui = page('power')
    original = control(ui, 'Power profile', 'DropDown')['selected']
    ui = change(ui, 'Power profile', 'DropDown', 0)
    assert command('python3 -c \'import os, sys; sys.path.insert(0, os.path.expanduser("~/.local/share/kanso/source/scripts")); from power_policy import get_active_power_profile; print(get_active_power_profile() or "")\'') == 'power-saver'
    change(ui, 'Power profile', 'DropDown', original)
    passed('Power mode switches the real power profile service (tuned-ppd / PPD)')

    ui = change(ui, 'Hibernate directly', 'DropDown', 4)
    prefs = json.loads(command('cat ~/.local/share/kanso/source/settings/preferences.json'))
    assert prefs['idle']['hibernate'] == 900 and prefs['idle']['sleep'] == 0
    ui = change(ui, 'Suspend, then hibernate', 'DropDown', 5)
    prefs = json.loads(command('cat ~/.local/share/kanso/source/settings/preferences.json'))
    assert prefs['idle']['sleep'] == 1800 and prefs['idle']['hibernate'] == 0
    passed('Inactive hibernation and suspend replace each other and persist tracked settings')
    ui = change(ui, 'Lock screen', 'DropDown', 4)
    ui = action('click', path=button(ui, 'Restore page defaults')['path'])
    ui = action('click', path=button(ui, 'Restore')['path'])
    prefs = json.loads(command('cat ~/.local/share/kanso/source/settings/preferences.json'))
    assert prefs['idle'] == {'lock':600, 'screen':600, 'sleep':1800, 'hibernate':0, 'screensaver':300}
    assert json.loads(command('hyprctl --instance 0 -j getoption input.kb_layout'))['str'] == 'us'
    passed('Restore defaults resets the selected page while preserving keyboard settings')

    ui = page('notifications')
    original = control(ui, 'Do Not Disturb', 'Switch')['active']
    ui = change(ui, 'Do Not Disturb', 'Switch', not original)
    ui = page('notifications')
    assert control(ui, 'Do Not Disturb', 'Switch')['active'] is not original
    change(ui, 'Do Not Disturb', 'Switch', original)
    passed('Do Not Disturb state is read back from the notification service')

    ui = page('appearance')
    original = control(ui, 'Appearance', 'DropDown')['selected']
    ui = change(ui, 'Appearance', 'DropDown', 0)
    assert command('gsettings get org.gnome.desktop.interface color-scheme') == "'prefer-light'"
    lab.capture('qa-light',desktop=True)
    ui = change(ui, 'Appearance', 'DropDown', 1)
    assert command('gsettings get org.gnome.desktop.interface color-scheme') == "'prefer-dark'"
    lab.capture('qa-dark',desktop=True)
    change(ui, 'Appearance', 'DropDown', original)
    passed('Light/dark appearance persists through the UI')

    ui = page('displays')
    ui = change(ui, 'Scale', 'DropDown', 0)
    ui = action('click', path=button(ui, 'Apply')['path'])
    assert json.loads(command('hyprctl --instance 0 monitors -j'))[0]['scale']==.5
    lab.capture('qa-display-confirmation',desktop=True)
    time.sleep(21)
    ui = settled()
    assert json.loads(command('hyprctl --instance 0 monitors -j'))[0]['scale']==1
    passed('Unconfirmed 50% display scaling automatically reverts after 20 seconds')
    ui = change(ui, 'Scale', 'DropDown', 1)
    ui = action('click', path=button(ui, 'Apply')['path'])
    ui = action('click', path=button(ui, 'Keep changes')['path'])
    actual = json.loads(command('hyprctl --instance 0 monitors -j'))[0]['scale']
    prefs = json.loads(command('cat ~/.local/share/kanso/source/settings/preferences.json'))
    assert float(prefs['monitors']['Virtual-1'].split(',')[3]) == actual
    if actual != .75:
        assert any(w.get('text') == f'{actual*100:g}%' for w in widgets(ui, 'Label'))
    ui = change(ui, 'Scale', 'DropDown', 2)
    ui = action('click', path=button(ui, 'Apply')['path'])
    action('click', path=button(ui, 'Keep changes')['path'])
    passed('Confirmed display scaling saves and shows the actual supported scale, then restores 100%')

    assert command('hyprctl --instance 0 configerrors') == ''
    assert 'Traceback' not in command('cat ~/lab-settings.log')
    if command('pgrep -x awww-daemon || true').strip():
        assert 'current-wallpaper' in command('awww query')
    else:
        assert command('pgrep -x hyprpaper')
        signature = json.loads(command('hyprctl instances -j'))[0]['instance']
        assert 'current-wallpaper' in command('HYPRLAND_INSTANCE_SIGNATURE='+shlex.quote(signature)+' hyprctl hyprpaper listactive')
    passed('No Settings exceptions or compositor config errors; wallpaper renderer stays alive')


if __name__ == '__main__':
    # Standalone compatibility entry; use the shared workflow for ownership and evidence.
    from agent import main
    import sys
    sys.argv = [sys.argv[0], 'check', 'smoke', *sys.argv[1:]]
    raise SystemExit(main())
