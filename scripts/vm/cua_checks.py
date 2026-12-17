#!/usr/bin/env python3
"""Real Cua CLI/MCP and native application acceptance in the owned desktop lab."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import selectors
import shlex
import subprocess
import sys
import time
import uuid
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hyprland_lua_config import dispatcher

REPORT = {'checks': []}


class Mcp:
    """A protocol test client, without an LLM or a second agent runtime."""
    def __init__(self, command, directory, label='mcp'):
        self.directory = directory
        self.label = label
        self.log = (directory / (label + '-stderr.log')).open('wb')
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=self.log, bufsize=0)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.process.stdout, selectors.EVENT_READ)
        self.buffer = b''
        self.counter = 0
        self.events = []
        try:
            initialized = self.rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                                  'clientInfo': {'name': 'desktop-lab-acceptance', 'version': '1'}})
            self.server = initialized['serverInfo']
            self.notify('notifications/initialized')
        except BaseException:
            self.close()
            raise

    def send(self, request):
        self.events.append({'request': request})
        self.process.stdin.write(json.dumps(request).encode() + b'\n')
        self.process.stdin.flush()

    def notify(self, method):
        self.send({'jsonrpc': '2.0', 'method': method})

    def rpc(self, method, params=None):
        self.counter += 1
        request = {'jsonrpc': '2.0', 'id': self.counter, 'method': method}
        if params is not None:
            request['params'] = params
        self.send(request)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if b'\n' not in self.buffer:
                if not self.selector.select(max(0, deadline - time.monotonic())):
                    break
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError('MCP closed its stream; inspect ' + self.label + '-stderr.log')
                self.buffer += chunk
                continue
            line, self.buffer = self.buffer.split(b'\n', 1)
            response = json.loads(line)
            self.events.append({'response': response})
            if response.get('id') == self.counter:
                if 'error' in response:
                    raise RuntimeError(str(response['error']))
                return response['result']
        raise RuntimeError('MCP response deadline exceeded for ' + method)

    def call(self, name, arguments=None, allow_error=False):
        result = self.rpc('tools/call', {'name': name, 'arguments': arguments or {}})
        if result.get('isError') and not allow_error:
            raise RuntimeError(name + ': ' + json.dumps(result)[:2500])
        data = result.get('structuredContent')
        if data is None:
            texts = [item['text'] for item in result.get('content', []) if item.get('type') == 'text']
            try:
                data = json.loads(texts[0]) if len(texts) == 1 else {'text': '\n'.join(texts)}
            except ValueError:
                data = {'text': '\n'.join(texts)}
        if allow_error:
            return result, data
        return data

    def close(self):
        (self.directory / (self.label + '-exchange.json')).write_text(json.dumps(self.events, indent=2) + '\n')
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=5)
        self.process.stdout.close()
        self.selector.close()
        self.log.close()


def wait_until(predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.2)
    raise RuntimeError('The expected native app state did not appear before the deadline.')


def guest(directory):
    if Path('/etc/hostname').read_text().strip() != 'desktop-lab' or os.environ.get('USER') != 'tester':
        raise RuntimeError('Cua acceptance only runs in the disposable desktop-lab guest.')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import cua_access as access
    from cua_install import manifest, read_receipt, installation_root
    directory.mkdir(parents=True, mode=0o700)
    cli = str(Path.home() / '.local/bin/desktop-cua')
    def command(*arguments, check=True):
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=60)
        if check and result.returncode:
            raise RuntimeError(result.stderr or result.stdout)
        return result
    def passed(name, **evidence):
        REPORT['checks'].append({'name': name, 'result': 'passed', **evidence})
    def observed(mcp, window, label, **extra):
        args = {'pid': window['pid'], 'window_id': window['window_id'], 'timeout_ms': 5000,
                'screenshot_out_file': str(directory / (label + '.png')), **extra}
        result = mcp.call('get_window_state', args)
        (directory / (label + '.json')).write_text(json.dumps(result, indent=2) + '\n')
        assert result.get('screenshot_frame_valid') is True, result
        assert (directory / (label + '.png')).read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
        return result
    REPORT.update(component=manifest(), receipt=read_receipt(installation_root()),
                  hyprland=json.loads(command('hyprctl', 'version', '-j').stdout), initial_status=access.status())
    assert REPORT['initial_status']['running'] and REPORT['initial_status']['atspi'] and REPORT['initial_status']['native_wayland']
    paths = [access.access_file(), access.endpoint().parent, access.endpoint()]
    permissions = {str(p): oct(p.stat().st_mode & 0o777) for p in paths}
    assert list(permissions.values()) == ['0o600', '0o700', '0o600'], permissions
    passed('Managed graphical runtime and private local grant/socket', permissions=permissions)
    cli_windows = json.loads(command(cli, 'call', 'list_windows', '{}').stdout)
    assert any(w['app_name'] == 'org.kanso_os.Settings' for w in cli_windows['windows'])
    passed('Genuine upstream CLI call through the managed socket')
    mcp = Mcp([cli, 'mcp'], directory)
    original_left = json.loads(command('hyprctl', '-j', 'getoption', 'input.left_handed').stdout)['int']
    source = Path.home() / '.local/share/kanso/source'
    preference_bytes = (source / 'settings/preferences.json').read_bytes()
    dolphin_config = Path.home() / '.config/dolphinrc'
    dolphin_bytes = dolphin_config.read_bytes() if dolphin_config.exists() else None
    dolphin = None
    settings = None
    restored_left = True
    try:
        tools = mcp.rpc('tools/list')['tools']
        assert {'list_windows', 'get_window_state', 'click', 'type_text', 'hotkey'} <= {t['name'] for t in tools}
        windows = mcp.call('list_windows')['windows']
        settings = next(w for w in windows if w['app_name'] == 'org.kanso_os.Settings')
        passed('MCP initialize, tools/list and tools/call without a model API', server=mcp.server, tools=len(tools))
        # Let the installed file manager keep foreground focus while GTK Settings
        # is acted upon through a semantic background route.
        prior_windows = {w['window_id'] for w in windows}
        mcp.call('launch_app', {'name': 'dolphin', 'additional_arguments': ['--new-window', str(directory)]})
        dolphin = wait_until(lambda: next((w for w in mcp.call('list_windows')['windows']
                                          if 'dolphin' in w['app_name'].lower() and w['window_id'] not in prior_windows), None))
        wait_until(lambda: json.loads(command('hyprctl', '-j', 'activewindow').stdout).get('pid') == dolphin['pid'])
        before_focus = json.loads(command('hyprctl', '-j', 'activewindow').stdout)['address']
        before_pointer = json.loads(command('hyprctl', '-j', 'cursorpos').stdout)
        tree = observed(mcp, settings, 'gtk-before')
        element = next(e for e in tree['elements'] if e.get('label') == 'Left-handed mouse')
        result = mcp.call('click', {'pid': settings['pid'], 'window_id': settings['window_id'],
                                    'element_token': element['element_token'], 'delivery_mode': 'background'})
        restored_left = False
        assert result['route'] == 'accessibility' and result['delivery']['mode'] == 'background', result
        wait_until(lambda: json.loads(command('hyprctl', '-j', 'getoption', 'input.left_handed').stdout)['int'] != original_left)
        after_focus = json.loads(command('hyprctl', '-j', 'activewindow').stdout)['address']
        after_pointer = json.loads(command('hyprctl', '-j', 'cursorpos').stdout)
        assert before_focus == after_focus and before_pointer == after_pointer
        observed(mcp, settings, 'gtk-after')
        source = Path.home() / '.local/share/kanso/source'
        preferences = json.loads((source / 'settings/preferences.json').read_text())
        assert preferences['hyprland']['input:left_handed'] == ('false' if original_left else 'true'), preferences['hyprland']
        passed('Native GTK task: change handedness in the background with app-owned persistence and unchanged focus/pointer', route=result, active_window=after_focus)
        tree = observed(mcp, settings, 'gtk-restore-before')
        element = next(e for e in tree['elements'] if e.get('label') == 'Left-handed mouse')
        mcp.call('click', {'pid': settings['pid'], 'window_id': settings['window_id'], 'element_token': element['element_token'], 'delivery_mode': 'background'})
        wait_until(lambda: json.loads(command('hyprctl', '-j', 'getoption', 'input.left_handed').stdout)['int'] == original_left)
        restored_left = True

        tree = observed(mcp, settings, 'gtk-text-before')
        search = next(e for e in tree['elements'] if e.get('role') == 'text box')
        typed = mcp.call('type_text', {'pid': settings['pid'], 'window_id': settings['window_id'],
                                     'element_token': search['element_token'], 'text': 'cua', 'delivery_mode': 'background'})
        tree = observed(mcp, settings, 'gtk-text-after')
        search = next(e for e in tree['elements'] if e.get('role') == 'text box' and e.get('value') == 'cua')
        assert sum(e.get('role') == 'list item' for e in tree['elements']) == 1
        assert 'Agent access' in tree['tree_markdown']
        assert json.loads(command('hyprctl', '-j', 'activewindow').stdout)['address'] == before_focus
        assert json.loads(command('hyprctl', '-j', 'cursorpos').stdout) == before_pointer
        passed('Native GTK typing: search consumed targeted background text, verified field value and filtered sidebar without focus/pointer change', typing=typed)
        mcp.call('set_value', {'pid': settings['pid'], 'window_id': settings['window_id'],
                               'element_token': search['element_token'], 'value': '', 'delivery_mode': 'background'})

        tree = observed(mcp, dolphin, 'dolphin-before')
        target = {'pid': dolphin['pid'], 'window_id': dolphin['window_id']}
        refusal, _ = mcp.call('hotkey', {**target, 'keys': ['ctrl', 'l'], 'delivery_mode': 'background'}, allow_error=True)
        assert refusal.get('isError') and 'background_unavailable' in json.dumps(refusal), refusal
        passed('Unavailable raw background input refuses without foreground fallback', refusal=refusal)
        foreground, _ = mcp.call('hotkey', {**target, 'keys': ['ctrl', 'l'], 'delivery_mode': 'foreground'}, allow_error=True)
        assert foreground.get('isError') and 'production Hyprland input plugin is unavailable' in json.dumps(foreground), foreground
        assert json.loads(command('hyprctl', '-j', 'activewindow').stdout)['address'] == before_focus
        passed('Explicit foreground raw input honestly refuses without the ABI-pinned plugin', refusal=foreground)
        # A semantic action on a real Qt button must change the application,
        # rather than merely acknowledge delivery or expose a tree.
        typed, _ = mcp.call('type_text', {**target, 'text': '/Cua-proof', 'delivery_mode': 'background'}, allow_error=True)
        assert typed.get('isError') and 'background_unavailable' in json.dumps(typed), typed
        state = observed(mcp, dolphin, 'dolphin-typed')
        assert '/Cua-proof' not in state['tree_markdown']
        passed('Unaddressed native Qt typing refuses instead of silently taking focus or reporting a consumed edit', refusal=typed)
        if any(e.get('description') == 'Close Right View' for e in state['elements']):
            close = next(e for e in state['elements'] if e.get('description') == 'Close Right View')
            mcp.call('click', {**target, 'element_token': close['element_token'], 'delivery_mode': 'background'})
            state = observed(mcp, dolphin, 'dolphin-single')
        split = next(e for e in state['elements'] if e.get('label') == 'Split')
        splitting = mcp.call('click', {**target, 'element_token': split['element_token'], 'delivery_mode': 'background'})
        state = observed(mcp, dolphin, 'dolphin-split')
        assert any(e.get('description') == 'Close Right View' for e in state['elements']), state
        location = 'in location file://' + str(directory)
        assert sum(e.get('role') == 'list' and e.get('description', '').endswith(location) for e in state['elements']) == 2
        passed('Native Qt task: open split view and verify both native file lists and close-view control', splitting=splitting)

        # Repeat-install does not silently rotate a live grant or restart its daemon.
        previous = (access.access_file().read_bytes(), access.service_properties()['MainPID'])
        assert json.loads(command(cli, 'install').stdout)['result'] == 'already-installed'
        assert previous == (access.access_file().read_bytes(), access.service_properties()['MainPID'])
        passed('Repeat-install preserves the enabled service generation')
        command(cli, 'disable')
        mcp.process.wait(timeout=6)
        assert not access.grant() and not access.endpoint().exists()
        for arguments in [('mcp',), ('call', 'list_windows', '{}')]:
            denied = command(cli, *arguments, check=False)
            assert denied.returncode != 0 and 'access is off' in denied.stderr.lower(), denied
        denied = command('systemctl', '--user', 'start', 'kanso-cua-driver.service', check=False)
        time.sleep(.5)
        assert command('systemctl', '--user', 'is-active', 'kanso-cua-driver.service', check=False).stdout.strip() != 'active'
        command('systemctl', '--user', 'reset-failed', 'kanso-cua-driver.service')
        passed('Disable revokes a connected MCP client, denies new CLI/MCP clients and refuses manual managed service startup')
        command(cli, 'enable')
        newer = Mcp([cli, 'mcp'], directory, 'reenabled')
        try:
            assert newer.call('list_windows')['windows']
        finally:
            newer.close()
        passed('Re-enable creates a working fresh MCP connection')
        REPORT['final_status'] = access.status()
    finally:
        if not restored_left and settings:
            # Restore through the product Backend if a failing Driver path cannot
            # complete cleanup; this is lab cleanup, never task success evidence.
            from settings_backend import Backend
            Backend().preferences.input_change('input:left_handed', 'true' if original_left else 'false')
        # Close only the file-manager instance this test launched, using its own
        # normal WM close route. Existing applications are left alone.
        if dolphin:
            try:
                # WM cleanup is deliberately outside the Driver proof.
                command('hyprctl', 'dispatch', dispatcher('window.close', {'window': 'address:' + hex(dolphin['window_id'])}))
            except Exception as error:
                REPORT['cleanup_note'] = str(error)
        (source / 'settings/preferences.json').write_bytes(preference_bytes)
        if dolphin_bytes is not None:
            dolphin_config.write_bytes(dolphin_bytes)
        else:
            dolphin_config.unlink(missing_ok=True)
        mcp.close()
        (directory / 'result.json').write_text(json.dumps(REPORT, indent=2) + '\n')
    return REPORT


def run():
    import lab
    try:
        run_checks()
    finally:
        try:
            lab.ssh('~/.local/bin/desktop-cua disable', capture_output=True)
        except Exception as error:
            REPORT['cleanup_error'] = str(error)


def run_checks():
    """Called only under agent.py's operation lock and evidence context."""
    import lab
    from agent import driver, ready
    driver()
    lab.ui({'action': 'page', 'page': 'agent_access'})
    ui = lab.wait_ui()
    assert ui['available'], ui.get('notice')
    lab.capture('agent-access-before', desktop=True)
    lab.ui({'action': 'toggle', 'target': {'row': 'Allow agent access', 'type': 'Switch'}, 'value': True})
    ui = lab.wait_ui(timeout=45)
    assert not ui['notice'], ui['notice']
    lab.capture('agent-access-enabled', desktop=True)
    lab.ui({'action': 'page', 'page': 'input'})
    lab.wait_ui()
    guest_directory = '~/.cache/dotfiles-vm/cua-' + uuid.uuid4().hex[:12]
    script = '~/.local/share/kanso/source/scripts/vm/cua_checks.py'
    result = None
    try:
        try:
            result = lab.desktop_command('python ' + script + ' --guest ' + guest_directory, capture_output=True, timeout=300)
        except subprocess.CalledProcessError as error:
            result = error
            raise
        REPORT.update(json.loads(result.stdout))
    finally:
        if result:
            (lab.artifacts() / 'cua-guest-stdout.json').write_bytes(result.stdout)
            (lab.artifacts() / 'cua-guest-stderr.log').write_bytes(result.stderr)
        # Copy only bounded test evidence; never the Driver state or credentials.
        names = lab.ssh('find ' + guest_directory + ' -maxdepth 1 -type f -printf "%f\\n"', capture_output=True).stdout.decode().splitlines()
        target = lab.artifacts() / 'cua'
        target.mkdir(exist_ok=True)
        for name in names:
            if '/' in name or not name.endswith(('.json', '.png', '.log')):
                raise RuntimeError('Unexpected Cua acceptance artifact.')
            content = lab.ssh('cat ' + guest_directory + '/' + shlex.quote(name), capture_output=True, timeout=30).stdout
            if len(content) > 12_000_000:
                raise RuntimeError('Cua evidence exceeds the bounded collection size.')
            (target / name).write_bytes(content)
        if (target / 'result.json').exists():
            REPORT.update(json.loads((target / 'result.json').read_text()))
        if isinstance(result, subprocess.CalledProcessError):
            lab.desktop_command('~/.local/bin/desktop-cua disable', capture_output=True)
    # Verify the real per-user login lifecycle, without enabling host services.
    before = json.loads(lab.desktop_command('~/.local/bin/desktop-cua status', capture_output=True).stdout)
    assert before['running']
    lab.ssh('sudo systemctl reboot --no-block', capture_output=True)
    time.sleep(2)
    ready()
    after = json.loads(lab.desktop_command('~/.local/bin/desktop-cua status', capture_output=True).stdout)
    assert after['running'] and after['runtime_version'] == before['runtime_version'], after
    REPORT['checks'].append({'name': 'Enabled access resumes from the real graphical login after guest reboot', 'result': 'passed'})
    driver()
    lab.ui({'action': 'page', 'page': 'agent_access'})
    lab.wait_ui()
    lab.capture('agent-access-after-login', desktop=True)
    lab.ui({'action': 'click', 'target': {'type': 'Button', 'text': 'Stop access'}})
    lab.wait_ui()
    assert not json.loads(lab.desktop_command('~/.local/bin/desktop-cua status', capture_output=True).stdout)['enabled']
    lab.capture('agent-access-revoked', desktop=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, required=True)
    arguments = parser.parse_args()
    print(json.dumps(guest(arguments.guest), indent=2))
