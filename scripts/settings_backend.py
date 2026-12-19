#!/usr/bin/env python3
"""System adapters and tracked preference persistence for Kanso OS Settings.

All commands use explicit argument arrays. Reads and writes run outside GTK's
main loop. No passwords enter command arguments or application logs.
"""
from __future__ import annotations

import json
import hashlib
import fcntl
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from settings_schema import DEFAULT_AMBIENT_STYLE, migrate
from hyprland_lua_config import config_call, lua, monitor_call
try:
    import kanso_paths
except ImportError:
    kanso_paths = None

REPO = kanso_paths.share_root() if kanso_paths is not None else Path(__file__).resolve().parent.parent
STATE = Path.home() / '.local/state/kanso'
AMBIENT_STYLES = {
    DEFAULT_AMBIENT_STYLE: 'Blurred desktop + clock',
    'aurora': 'Aurora',
    'clock': 'Clock',
    'clock-dvd': 'Clock + DVD effect',
}

WINDOW_RADIUS_DEFAULT = 12
WINDOW_RADIUS_MAX = 40
WINDOW_DIM_STRENGTH = 0.5


FALLBACK_LAYOUTS = [
    ('en', 'English'),
    ('gb', 'English (UK)'),
    ('us', 'English (US)'),
    ('fr', 'French'),
    ('de', 'German'),
    ('it', 'Italian'),
    ('es', 'Spanish'),
]


def xkb_layouts(rules_path: Path = Path('/usr/share/X11/xkb/rules/base.lst')) -> list[tuple[str, str]]:
    """Return available (code, display name) XKB keyboard layouts sorted by name."""
    layouts: list[tuple[str, str]] = []
    seen: set[str] = set()
    try:
        in_layout = False
        for line in rules_path.read_text(encoding='utf-8').splitlines():
            stripped = line.strip()
            if stripped == '! layout':
                in_layout = True
                continue
            if in_layout and stripped.startswith('!'):
                break
            if in_layout and stripped:
                parts = stripped.split(None, 1)
                if len(parts) == 2:
                    code, name = parts[0].strip(), parts[1].strip()
                    if code == 'custom' and not (rules_path.parent.parent / 'symbols' / 'custom').is_file():
                        continue
                    if code not in seen and re.fullmatch(r'[a-z0-9_,+-]{1,60}', code):
                        seen.add(code)
                        layouts.append((code, name))
    except OSError:
        layouts = []
    if not layouts:
        return list(FALLBACK_LAYOUTS)
    layouts.sort(key=lambda item: item[1].casefold())
    return layouts


class SettingsError(RuntimeError):
    pass


def charging_controller_process(arguments: list[bytes], script: Path) -> bool:
    """Recognize the owned controller through its installed source symlink."""
    if len(arguments) < 2 or Path(os.fsdecode(arguments[0])).name != 'bash':
        return False
    argument = Path(os.fsdecode(arguments[1]))
    return argument.is_absolute() and argument.resolve() == script.resolve()


def run(*argv: str, timeout: int = 12, input: str | None = None) -> str:
    if not shutil.which(argv[0]):
        raise SettingsError(f'{argv[0]} is not installed.')
    try:
        result = subprocess.run(argv, input=input, capture_output=True, text=True, timeout=timeout,
                                env={**os.environ, 'LC_ALL': 'C.UTF-8'})
    except subprocess.TimeoutExpired:
        raise SettingsError('The service did not respond in time. Try again.') from None
    if result.returncode:
        message = result.stderr.strip() or result.stdout.strip() or 'The service could not apply this change.'
        if input:
            message = message.replace(input.rstrip('\n'), '[hidden]')
        raise SettingsError(message[:500])
    return result.stdout.strip()


def atomic_write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w') as handle:
            handle.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def nm_fields(line: str) -> list[str]:
    fields, field, escape = [], '', False
    for char in line:
        if escape:
            field += char
            escape = False
        elif char == '\\':
            escape = True
        elif char == ':':
            fields.append(field)
            field = ''
        else:
            field += char
    fields.append(field)
    return fields


def audio_ports(value):
    if isinstance(value, dict):
        value = [{**(details if isinstance(details, dict) else {}), 'name': name} for name, details in value.items()]
    if not isinstance(value, list):
        return []
    return [{'name': str(port.get('name') or ''),
             'description': str(port.get('description') or port.get('name') or '')}
            for port in value if isinstance(port, dict) and port.get('name')]


def percentage(volume: dict) -> int:
    if not isinstance(volume, dict):
        return 0
    channels = []
    for c in volume.values():
        if isinstance(c, dict) and 'value' in c:
            try:
                channels.append(int(c['value']))
            except (ValueError, TypeError):
                pass
    return round(sum(val / 65536 * 100 for val in channels) / len(channels)) if channels else 0


INPUT_KEYS = {
    'input:kb_layout': r'[a-z0-9_,+-]{1,60}',
    'input:repeat_delay': r'\d{2,4}',
    'input:repeat_rate': r'\d{1,3}',
    'input:sensitivity': r'-?(?:0(?:\.\d+)?|1(?:\.0+)?)',
    'input:left_handed': r'(?:true|false)',
    'input:accel_profile': r'(?:flat|adaptive|custom 1 0(?: [0-9]+(?:\.[0-9]+)?){1,3})',
    'input:touchpad:natural_scroll': r'(?:true|false)',
    'input:touchpad:tap-to-click': r'(?:true|false)',
    'input:touchpad:disable_while_typing': r'(?:true|false)',
    'input:touchpad:scroll_factor': r'(?:0(?:\.\d+)?|[12](?:\.\d+)?)',
    'animations:enabled': r'(?:true|false)',
}


class Preferences:
    def __init__(self, state: Path = STATE, repo: Path | None = None):
        self.state = state
        self.repo = REPO if repo is None else repo
        self.path = kanso_paths.preferences_file(repo=self.repo) if kanso_paths is not None else (self.repo / "settings/preferences.json")

    @contextmanager
    def transaction(self):
        """Serialize preference updates from Settings and the desktop shell."""
        # The directory inode survives atomic replacement of preferences.json.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield
        finally:
            os.close(lock)

    def read(self) -> dict:
        try:
            value = json.loads(self.path.read_text())
        except FileNotFoundError:
            return self.defaults()
        except (OSError, ValueError) as error:
            raise SettingsError('Your saved settings could not be read. They have been left untouched.') from error
        try:
            return migrate(value)
        except ValueError as error:
            raise SettingsError(str(error)) from error

    def save(self, data: dict) -> None:
        try:
            data = migrate(data)
        except ValueError as error:
            raise SettingsError(str(error)) from error
        self.validate(data)
        # Keep the original legacy bytes once, before the first schema write.
        # Backups are local recovery state; preferences remain tracked.
        if self.path.exists():
            original = self.path.read_bytes()
            try:
                previous = json.loads(original)
                migrate(previous)  # Refuse to overwrite unreadable/newer settings.
            except ValueError as error:
                raise SettingsError(str(error)) from error
            if previous.get('schema_version', 0) < data['schema_version']:
                backups = self.state / 'settings-migrations'
                backups.mkdir(parents=True, exist_ok=True, mode=0o700)
                backup = backups / f"schema-{previous.get('schema_version', 0)}-{hashlib.sha256(original).hexdigest()[:16]}.json"
                try:
                    descriptor = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    if backup.is_symlink() or not backup.is_file() or backup.read_bytes() != original:
                        raise SettingsError('The original settings backup is unavailable or damaged. Settings have been left untouched.')
                else:
                    try:
                        with os.fdopen(descriptor, 'wb') as handle:
                            handle.write(original)
                            handle.flush()
                            os.fsync(handle.fileno())
                    except OSError:
                        backup.unlink()
                        raise
        atomic_write(self.path, json.dumps(data, indent=2) + '\n')
        self.render(data)

    @staticmethod
    def validate(data: dict) -> None:
        try:
            migrate(data)
        except ValueError as error:
            raise SettingsError(str(error)) from error
        for key, value in data.get('hyprland', {}).items():
            if key not in INPUT_KEYS or not re.fullmatch(INPUT_KEYS[key], str(value)):
                raise SettingsError('Unsupported keyboard or pointer setting.')
        for name, rule in data.get('monitors', {}).items():
            if not re.fullmatch(r'[\w.-]+', name) or not re.fullmatch(r'[\w.,@+ -]+', rule):
                raise SettingsError('Invalid display setting.')
        if 'pointer' in data:
            pointer = data['pointer']
            if type(pointer.get('speed')) is not int or not 5 <= pointer['speed'] <= 200 or type(pointer.get('acceleration')) is not bool:
                raise SettingsError('Invalid pointer settings.')
        if data.get('switcher', {}).get('layout', 'grid') not in ('grid', 'gallery'):
            raise SettingsError('Choose Grid or Gallery for window switching.')
        if 'charging' in data:
            charging = data['charging']
            if type(charging.get('smart')) is not bool or type(charging.get('limit')) is not int or not 40 <= charging['limit'] <= 100:
                raise SettingsError('Invalid charge limit.')
        background = data.get('appearance', {}).get('system_background')
        if background is not None and (not isinstance(background, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', background)):
            raise SettingsError('Invalid login background color.')
        icon_style = data.get('appearance', {}).get('icon_style')
        if icon_style is not None:
            from render_icon_theme import validate_icon_style
            try:
                if not isinstance(icon_style, dict):
                    raise ValueError('Icon style must be an object.')
                validate_icon_style(icon_style)
            except ValueError as error:
                raise SettingsError(str(error)) from error
        appearance = data.get('appearance', {})
        decorations = appearance.get('window_decorations', {})
        if not isinstance(decorations, dict):
            raise SettingsError('Invalid window decoration settings.')
        rounded, radius = decorations.get('rounded'), decorations.get('radius')
        if type(decorations.get('dim_inactive', False)) is not bool:
            raise SettingsError('Invalid inactive window dimming setting.')
        if rounded is not None and type(rounded) is not bool:
            raise SettingsError('Invalid rounded corners setting.')
        if radius is not None and (type(radius) is not int or not 1 <= radius <= WINDOW_RADIUS_MAX):
            raise SettingsError(f'Choose a corner radius from 1 to {WINDOW_RADIUS_MAX} px.')
        name = appearance.get('distro_name', '')
        if not isinstance(name, str) or len(name) > 40 or any(ord(char) < 32 for char in name):
            raise SettingsError('Use a name of up to 40 characters, without line breaks.')
        from shell_preferences import validate as validate_shell
        from speech_to_text import validate as validate_speech
        try:
            validate_shell(data.get('shell', {}))
            validate_speech(data.get('speech', {}))
        except ValueError as error:
            raise SettingsError(str(error)) from error
        from companion import validate as validate_companion
        from core_plugins import validate as validate_core_plugins
        from live_wallpaper import validate as validate_wallpaper
        from backup_service import validate as validate_backup
        try:
            validate_companion(data.get('companion', {}))
            validate_core_plugins(data.get('core_plugins', {}))
            validate_wallpaper(data.get('wallpaper', {}))
            if 'backup' in data:
                validate_backup(data['backup'])
            if 'power' in data:
                from power_policy import validate_power
                validate_power(data['power'])
            if 'thermal' in data:
                from power_policy import validate_thermal
                validate_thermal(data['thermal'])
            if 'clipboard' in data:
                from clipboard_store import validate_clipboard_settings
                validate_clipboard_settings(data['clipboard'])
        except ValueError as error:
            raise SettingsError(str(error)) from error
        ambient_style = data.get('ambient_style', DEFAULT_AMBIENT_STYLE)
        if not isinstance(ambient_style, str) or ambient_style not in AMBIENT_STYLES:
            raise SettingsError('Choose an available ambient screen style.')
        for key, value in data.get('idle', {}).items():
            if key not in {'lock', 'screen', 'sleep', 'hibernate', 'screensaver'} or type(value) is not int or not 0 <= value <= 86400:
                raise SettingsError('Invalid sleep timeout.')

    def render(self, data: dict) -> None:
        self.validate(data)
        lines = ['-- Managed by Kanso OS Settings. Restore defaults from Settings, or edit preferences.json.']
        lines += [config_call(dict(sorted(data.get('hyprland', {}).items())))]
        lines += [monitor_call(rule) for rule in data.get('monitors', {}).values()]
        from shell_preferences import validate as shell_settings
        shell = shell_settings(data.get('shell', {}))
        from surface_effects import publish
        publish(shell, self.state)
        blur = shell['translucent'] and shell['blur_size'] > 0
        lines += ['hl.layer_rule(' + lua({'name': 'kanso-shell-blur', 'match': {'namespace': '^(glass-.*|kanso-speech-hud)$'}, 'blur': blur, 'ignore_alpha': 0.05}) + ')']
        lines += ['hl.layer_rule(' + lua({'name': 'kanso-shell-popup-anim', 'match': {'namespace': '^glass-(?!bar-|notification$).*$'}, 'no_anim': True}) + ')']
        lines += ['hl.layer_rule(' + lua({'name': 'kanso-bar-position', 'match': {'namespace': '^(glass-bar-(pills|continuous)|kanso-bar-drag)$'}, 'no_anim': True}) + ')']
        lines += ['hl.config(' + lua({'decoration.blur.enabled': blur}) + ')']
        if blur:
            lines += ['hl.config(' + lua({'decoration.blur.size': shell['blur_size']}) + ')']
        decorations = data.get('appearance', {}).get('window_decorations', {})
        lines.append(config_call({
            'decoration:dim_inactive': str(decorations.get('dim_inactive', False)).lower(),
            'decoration:dim_strength': WINDOW_DIM_STRENGTH,
        }))
        if decorations.get('rounded') is not None:
            radius = (decorations.get('radius') or WINDOW_RADIUS_DEFAULT) if decorations['rounded'] else 0
            lines.append(config_call({'decoration:rounding': radius}))
        hypr_dir = kanso_paths.hypr_dir(repo=self.repo) if kanso_paths is not None else (self.repo / 'hypr/.config/hypr')
        prefix = kanso_paths.hypr_script_prefix(repo=self.repo) if kanso_paths is not None else '$HOME/.local/share/kanso/source/scripts/'
        atomic_write(hypr_dir / 'kanso-settings.lua', '\n'.join(lines) + '\n')
        idle = data.get('idle', {'lock': 300, 'screen': 600, 'sleep': 1800})
        allow_lock = not (kanso_paths is not None and kanso_paths.is_live_session())
        locker = f'pidof hyprlock || python {prefix}render_hyprlock.py --lock'
        general_lines = []
        if allow_lock:
            general_lines.append(f'    lock_cmd = {locker}')
            general_lines.append(f'    before_sleep_cmd = {locker}')
        general_lines.append(f'    after_sleep_cmd = python {prefix}desktop_session.py --recover')
        content = 'general {\n' + '\n'.join(general_lines) + '\n}\n'
        for key, action, resume in (
            ('screensaver', f'python {prefix}idle_scene.py', '    on-resume = pkill -u $USER -f \"^python .*[/]scripts/idle_scene.py$\"\n'),
            ('lock', locker, ''),
            ('screen', 'hyprctl dispatch \'hl.dsp.dpms({ action = "disable" })\'', '    on-resume = hyprctl dispatch \'hl.dsp.dpms({ action = "enable" })\'\n'),
            ('sleep', f'{prefix}sleep_laptop.sh suspend-then-hibernate', ''),
            ('hibernate', f'{prefix}power_transition.sh hibernate', ''),
        ):
            if key == 'lock' and not allow_lock:
                continue
            if idle.get(key, 0) and not (key == 'sleep' and idle.get('hibernate', 0)):
                content += f'\nlistener {{\n    timeout = {idle[key]}\n    on-timeout = {action}\n{resume}}}\n'
        atomic_write(hypr_dir / 'hypridle.conf', content)

    def defaults(self) -> dict:
        defaults_path = kanso_paths.defaults_file(repo=self.repo) if kanso_paths is not None else (self.repo / 'settings/defaults.json')
        return migrate(json.loads(defaults_path.read_text()))

    def reset_input(self) -> None:
        defaults = self.defaults()
        input_defaults = {key: value for key, value in defaults['hyprland'].items() if key.startswith('input:')}
        for key, value in input_defaults.items():
            result = run('hyprctl', 'eval', config_call({key: value}))
            if result != 'ok':
                raise SettingsError(result)
        from copy import deepcopy
        with self.transaction():
            data = self.read()
            data.setdefault('hyprland', {}).update(input_defaults)
            data.setdefault('switcher', {}).update(defaults['switcher'])
            data['clipboard'] = deepcopy(defaults['clipboard'])
            data.pop('pointer', None)
            self.save(data)

    def initialize(self) -> None:
        with self.transaction():
            data = self.read()
            if self.path.exists() and json.loads(self.path.read_text()).get('schema_version', 0) != data['schema_version']:
                self.save(data)
            else:
                self.render(data)

    def input_change(self, key: str, value: str) -> None:
        self.validate({'hyprland': {key: value}})
        with self.transaction():
            result = run('hyprctl', 'eval', config_call({key: value}))
            if result != 'ok':
                raise SettingsError(result or 'Hyprland did not accept this setting.')
            data = self.read()
            data.setdefault('hyprland', {})[key] = value
            self.save(data)

    def idle_change(self, key: str, value: int) -> None:
        with self.transaction():
            data = self.read()
            data.setdefault('idle', {'lock': 300, 'screen': 600, 'sleep': 1800})[key] = value
            # Hypridle does not count idle time while the machine is suspended.
            # Pick one sleep action instead of promising an impossible later timer.
            if value and key in {'sleep', 'hibernate'}:
                data['idle']['hibernate' if key == 'sleep' else 'sleep'] = 0
            self.save(data)
            run('pkill', '-u', str(os.getuid()), '-x', 'hypridle') if self.idle_running() else None
            hypridle_cfg = (kanso_paths.hypr_dir(repo=self.repo) if kanso_paths is not None else (self.repo / 'hypr/.config/hypr')) / 'hypridle.conf'
            subprocess.Popen(['hypridle', '--config', str(hypridle_cfg)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    @staticmethod
    def idle_running() -> bool:
        return subprocess.run(['pgrep', '-u', str(os.getuid()), '-x', 'hypridle'], capture_output=True).returncode == 0


class Backend:
    @staticmethod
    def _script(name: str, repo: Path | None = None) -> Path:
        base = REPO if repo is None else repo
        return kanso_paths.script_path(name, repo=base) if kanso_paths is not None else (base / 'scripts' / name)

    @staticmethod
    def _pkexec(helper_name: str, *args: str, repo: Path | None = None) -> list[str]:
        base = REPO if repo is None else repo
        if kanso_paths is not None:
            return kanso_paths.pkexec_argv(helper_name, *args, repo=base)
        if helper_name == 'desktop_setup.sh':
            return ['pkexec', '/usr/bin/bash', str(base / 'scripts/system' / helper_name), *args]
        return ['pkexec', str(base / 'scripts/system' / helper_name), *args]

    def __init__(self, state: Path = STATE):
        self.preferences = Preferences(state)
        self.state = state
        self._active_backup_runner = None
        self._drive_folder_urls = {}

    def record(self, key, value):
        with self.preferences.transaction():
            data = self.preferences.read()
            data[key] = value
            self.preferences.save(data)

    def read(self, page: str) -> dict:
        return getattr(self, page)()

    def shell(self):
        from shell_preferences import validate
        return validate(self.preferences.read().get('shell', {}))

    def shell_change(self, *, display_position=None, display_visibility=None, connected_displays=(), **changes):
        from shell_preferences import valid_connector, validate
        with self.preferences.transaction():
            data = self.preferences.read()
            previous = validate(data.get('shell', {}))
            if (changes.get('show_on_all_displays') is False
                    and previous['visible_displays'] is None and connected_displays):
                changes['visible_displays'] = list(connected_displays)
            if display_position is not None:
                connector, position = display_position
                if not valid_connector(connector):
                    raise ValueError('Choose a display for the bar.')
                changes['display_positions'] = {**previous['display_positions'], connector: position}
            if display_visibility is not None:
                connector, visible = display_visibility
                if not valid_connector(connector) or type(visible) is not bool:
                    raise ValueError('Choose a display for the bar.')
                visible_displays = previous['visible_displays']
                selected = set(connected_displays if visible_displays is None else visible_displays)
                if visible:
                    selected.add(connector)
                else:
                    selected.discard(connector)
                changes['visible_displays'] = sorted(selected)
            settings = validate({**previous, **changes})
            data['shell'] = settings
            self.preferences.save(data)
        if {'translucent', 'blur_size'} & changes.keys():
            run('hyprctl', 'reload')
        if {'translucent', 'transparency'} & changes.keys():
            subprocess.run(['pkill', '-USR1', '-x', 'kitty'], check=False, capture_output=True)
        if previous['night_strength'] != settings['night_strength']:
            import sys
            run(sys.executable, str(self._script('night_light.py')), '--apply-strength', timeout=4)
            if set(changes) == {'night_strength'}:
                return
        if previous['keep_awake_lid'] != settings['keep_awake_lid']:
            run('systemctl', '--user', 'try-restart', 'kanso-keep-awake.service')
            if set(changes) == {'keep_awake_lid'}:
                return
        if previous['provider'] == settings['provider'] == 'custom' and shutil.which('gapplication'):
            try:
                run('gapplication', 'action', 'org.kanso_os.Shell', 'reload-preferences', timeout=3)
                return
            except SettingsError:
                pass
        # Only the owned unit is restarted. Never stop unrelated shell processes.
        run('systemctl', '--user', 'reset-failed', 'kanso-shell.service')
        run('systemctl', '--user', 'restart', 'kanso-shell.service')

    def updates(self):
        from system_updates import status
        return status(self.state)

    def updates_check(self):
        from system_updates import check
        return check(self.state)

    def updates_launch(self):
        from system_updates import launch
        return launch()

    def agent_access(self) -> dict:
        from cua_access import status
        return status()

    def agent_access_change(self, enabled: bool) -> None:
        import sys
        run(sys.executable, str(self._script('cua_access.py')), 'enable' if enabled else 'disable', timeout=35)
        try:
            import openclaw_runtime
            if openclaw_runtime.is_configured():
                openclaw_runtime.sync_config(include_cua=enabled)
        except Exception:
            pass

    def agent_access_install(self) -> None:
        import sys
        run(sys.executable, str(self._script('cua_access.py')), 'install', timeout=300)

    def agent_access_remove(self) -> None:
        import sys
        run(sys.executable, str(self._script('cua_access.py')), 'remove', timeout=35)

    def agent_access_log(self) -> str:
        return run('journalctl', '--user', '-u', 'kanso-cua-driver.service', '-n', '35', '--no-pager', timeout=10)

    def speech(self) -> dict:
        from companion_voice import local_status
        from companion_voice_config import DEFAULTS as VOICE_DEFAULTS, read_config
        from speech_to_text import status
        data = status(self.preferences.read().get('speech', {}))
        try:
            voice_cfg, voice_error = read_config(), ''
        except (OSError, ValueError) as problem:
            voice_cfg, voice_error = dict(VOICE_DEFAULTS), str(problem)
        voice_status = (
            local_status(voice_cfg['output_model'], voice=voice_cfg['output_voice'])
            if voice_cfg['output_provider'] == 'local'
            else {'installed': True}
        )
        data.update(voice_config=voice_cfg, voice_error=voice_error, voice_status=voice_status)
        return data

    def speech_change(self, **changes) -> None:
        from speech_to_text import notify_daemon_reload, validate
        current = validate(self.preferences.read().get('speech', {}))
        try:
            updated = validate({**current, **changes})
        except ValueError as error:
            raise SettingsError(str(error)) from error
        self.record('speech', updated)
        notify_daemon_reload()

    def speech_download_model(self, model_id: str) -> dict:
        from speech_to_text import SpeechError, download_model, is_model_installed, notify_daemon_reload, validate
        try:
            result = download_model(model_id)
        except SpeechError as error:
            raise SettingsError(str(error)) from error
        current = validate(self.preferences.read().get('speech', {}))
        if not is_model_installed(current['local_model']):
            self.record('speech', validate({**current, 'local_model': model_id}))
            notify_daemon_reload()
        return result

    def speech_remove_model(self, model_id: str) -> None:
        from speech_to_text import SpeechError, notify_daemon_reload, remove_model, resolve_local_model, validate
        try:
            remove_model(model_id)
        except SpeechError as error:
            raise SettingsError(str(error)) from error
        current = validate(self.preferences.read().get('speech', {}))
        if current['local_model'] == model_id:
            next_model, changed = resolve_local_model(current)
            if changed:
                self.record('speech', validate({**current, 'local_model': next_model}))
                notify_daemon_reload()

    def speech_api_key(self, provider: str, key: str) -> None:
        from speech_to_text import SpeechError, save_api_key
        try:
            save_api_key(provider, key)
        except SpeechError as error:
            raise SettingsError(str(error)) from error

    def speech_trigger(self, action: str = 'toggle') -> None:
        if action not in {'hold-start', 'hold-stop', 'toggle', 'cancel', 'reload'}:
            raise SettingsError('Unsupported speech action.')
        run('bash', str(self._script('speech_to_text.sh')), action, timeout=10)

    def backup(self) -> dict:
        import shutil
        from backup_service import (
            DEFAULTS as BACKUP_DEFAULTS,
            PROVIDERS,
            calculate_folder_size,
            default_folder_name,
            format_bytes,
            get_remote_quota,
            get_state_file,
            has_battery,
            is_keyring_active,
            is_on_ac_power,
            list_remotes,
            signed_in_drive_remotes,
        )
        prefs = self.preferences.read().get('backup', {})
        data = {**BACKUP_DEFAULTS, **prefs}
        snapshots = data['engine'] == 'restic'
        if snapshots:
            import backup_atomic
            import backup_snapshots
        if not data.get('folder_name'):
            data['folder_name'] = default_folder_name()
        state = {}
        state_file = get_state_file()
        if state_file.is_file():
            try:
                state = json.loads(state_file.read_text())
            except Exception:
                pass

        from backup_service import resolve_folder_path
        folders_with_sizes = []
        total_bytes = 0
        for f in data.get('folders', []):
            item = dict(f)
            resolved = resolve_folder_path(item)
            exists = (resolved is not None and resolved.exists())
            item['resolved_path'] = str(resolved) if resolved else ''
            item['path'] = str(resolved) if resolved else item.get('path', '')
            item['exists'] = exists
            if exists and not snapshots:
                size_bytes, size_str = calculate_folder_size(resolved)
            else:
                size_bytes, size_str = 0, '0 B'
            item['size_bytes'] = size_bytes
            item['size_str'] = size_str
            if exists and item.get('enabled', True) and size_bytes:
                total_bytes += size_bytes
            folders_with_sizes.append(item)

        remote_name = data.get('remote_name', '')
        quota = get_remote_quota(remote_name) if remote_name and not snapshots else None
        drive_remotes = signed_in_drive_remotes() if snapshots else []
        imported_drive = data.get('provider') == 'existing' and remote_name in drive_remotes

        return {
            'preferences': data,
            'configured': data.get('configured', False) and bool(remote_name),
            'remote_name': remote_name,
            'provider': 'drive' if imported_drive else data.get('provider', ''),
            'provider_type': 'drive' if imported_drive else data.get('provider_type', ''),
            'account_email': data.get('account_email', ''),
            'folder_name': data.get('folder_name', ''),
            'folders': folders_with_sizes,
            'total_size_bytes': total_bytes,
            'total_size_str': format_bytes(total_bytes),
            'smart_exclusions': data.get('smart_exclusions', True),
            'custom_exclusions': data.get('custom_exclusions', []),
            'archive_history': data.get('archive_history', True),
            'retention_days': data.get('retention_days', 90),
            'schedule': data.get('schedule', 'daily'),
            'only_on_ac': data.get('only_on_ac', True),
            'encrypt_new_folders': data.get('encrypt_new_folders', False),
            'encryption_enabled': data.get('encryption_enabled', False),
            'has_battery': has_battery(),
            'on_ac_power': is_on_ac_power(),
            'keyring_active': is_keyring_active(),
            'providers': PROVIDERS,
            'existing_remotes': list_remotes(),
            'signed_in_drive_remotes': drive_remotes,
            'state': state,
            'quota': quota,
            'rclone_installed': shutil.which('rclone') is not None,
            'restic_installed': shutil.which('restic') is not None,
            'snapshot_state': backup_snapshots.status(data) if snapshots else {},
            'atomic_state': backup_atomic.status(data) if snapshots else {},
            'scope_estimate': backup_snapshots.scope_estimate(data) if snapshots else 0,
            'previous_drive_setup': backup_snapshots.previous_drive_setup() if snapshots and not remote_name else {},
        }

    def backup_change(self, **changes) -> None:
        from backup_service import validate as validate_backup
        current = self.preferences.read().get('backup', {})
        if current.get('engine') == 'restic':
            if self.backup_transfer_active():
                raise SettingsError('Pause the upload before changing its settings.')
        if 'folders' in changes:
            cleaned = []
            for f in changes['folders']:
                item = dict(f)
                item.pop('size_bytes', None)
                item.pop('size_str', None)
                item.pop('exists', None)
                item.pop('resolved_path', None)
                if item.get('xdg_key'):
                    item.pop('path', None)
                cleaned.append(item)
            changes['folders'] = cleaned

        updated = {**current, **changes}
        try:
            validate_backup(updated)
        except ValueError as error:
            raise SettingsError(str(error)) from error
        self.record('backup', updated)
        if changes.keys() & {'configured', 'provider', 'provider_type', 'remote_name', 'folder_name', 'snapshot_directory'}:
            self._drive_folder_urls = {}
        if updated.get('engine') == 'restic' and current.get('engine') != 'sync':
            return

        # Handle systemd timer drop-in and enablement
        # Timer should be active only when backup is configured and schedule is not 'off'.
        configured = updated.get('configured', False)
        sched = updated.get('schedule', 'daily')
        should_enable = configured and updated.get('engine') == 'sync' and sched != 'off'

        config_home = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
        drop_in_dir = config_home / 'systemd/user/kanso-backup.timer.d'
        drop_in_conf = drop_in_dir / 'schedule.conf'

        if should_enable:
            try:
                drop_in_dir.mkdir(parents=True, exist_ok=True)
                new_cal = 'hourly' if sched == 'hourly' else 'daily'
                drop_in_conf.write_text(f"[Timer]\nOnCalendar=\nOnCalendar={new_cal}\n")
                subprocess.run(['systemctl', '--user', 'daemon-reload'], check=False, capture_output=True)
                subprocess.run(['systemctl', '--user', 'enable', '--now', 'kanso-backup.timer'], check=False, capture_output=True)
            except OSError:
                pass
        else:
            try:
                subprocess.run(['systemctl', '--user', 'stop', 'kanso-backup.timer'], check=False, capture_output=True)
                subprocess.run(['systemctl', '--user', 'disable', 'kanso-backup.timer'], check=False, capture_output=True)
                if drop_in_conf.is_file():
                    drop_in_conf.unlink()
                    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=False, capture_output=True)
            except OSError:
                pass

    def backup_connect_provider(self, provider_id: str, remote_name: str = '', options: dict | None = None) -> dict:
        from backup_atomic import reset_copy_receipts
        from backup_service import PROVIDERS, get_remote_user, redact_secrets, run_rclone
        if self.backup_transfer_active():
            raise SettingsError('Pause the upload before changing cloud storage.')
        prov = PROVIDERS.get(provider_id)
        if not prov:
            raise SettingsError(f"Unknown provider '{provider_id}'")
        remote_type = prov['type']
        if not remote_name:
            remote_name = f"backup-{provider_id}"
        args = ['config', 'create', remote_name, remote_type, '--no-output']
        opts = dict(options) if options else {}
        if provider_id == 'drive' and not opts.get('client_id'):
            opts['config_shared_client_id'] = 'true'
        # Ensure least-privilege scope is always requested unless explicitly specified
        if prov.get('scope') and 'scope' not in opts:
            opts['scope'] = prov['scope']
        for k, v in opts.items():
            if v is not None and v != '':
                args.append(f"{k}={v}")

        res = run_rclone(args, timeout=180)
        if res.returncode != 0:
            err = redact_secrets(res.stderr.strip() or res.stdout.strip())
            err_lower = err.lower()
            if provider_id == 'drive' and any(w in err_lower for w in ('rate', 'quota', 'access_denied', 'limit', '403', 'oauth')):
                msg = (
                    f"Failed to sign in with Google Drive: {err}\n\n"
                    "This may be caused by Google's limits on shared OAuth clients. "
                    "Try again using 'Use your own OAuth credentials' in the sign-in dialog. "
                    "Instructions: https://rclone.org/drive/#making-your-own-client-id"
                )
            else:
                msg = f"Failed to connect {prov['name']}: {err}"
            raise SettingsError(msg)

        reset_copy_receipts(remote_name)
        email = get_remote_user(remote_name)
        self.backup_change(
            configured=True,
            provider=provider_id,
            provider_type=remote_type,
            remote_name=remote_name,
            account_email=email,
        )
        return {'remote_name': remote_name, 'email': email}

    def backup_connect_existing(self, remote_name: str) -> None:
        from backup_atomic import reset_copy_receipts
        from backup_service import get_remote_user, import_existing_remote, signed_in_drive_remotes
        if self.backup_transfer_active():
            raise SettingsError('Pause the upload before changing cloud storage.')
        clean_name = remote_name.strip().rstrip(':')
        if not import_existing_remote(clean_name):
            raise SettingsError('Could not open the saved cloud connection.')
        reset_copy_receipts(clean_name)
        provider = 'drive' if clean_name in signed_in_drive_remotes() else 'existing'
        email = get_remote_user(clean_name)
        self.backup_change(
            configured=True,
            provider=provider,
            provider_type=provider,
            remote_name=clean_name,
            account_email=email,
        )

    def backup_disconnect(self) -> None:
        from backup_service import run_rclone
        current = self.preferences.read().get('backup', {})
        if current.get('engine') == 'restic' and self.backup_transfer_active():
            raise SettingsError('Pause the backup before disconnecting cloud storage.')
        remote = current.get('remote_name', '')
        if remote:
            try:
                run_rclone(['config', 'delete', remote], timeout=5)
                run_rclone(['config', 'delete', f"{remote}-crypt"], timeout=5)
            except Exception:
                pass
        self.backup_change(
            configured=False,
            provider='',
            provider_type='',
            remote_name='',
            account_email='',
        )

    def backup_rename_folder(self, new_name: str, move_existing: bool = True) -> None:
        from backup_service import rename_cloud_folder
        current = self.preferences.read().get('backup', {})
        old_name = current.get('folder_name', '')
        remote = current.get('remote_name', '')
        success, msg = rename_cloud_folder(remote, old_name, new_name, move_existing)
        if not success:
            raise SettingsError(msg)
        self.backup_change(folder_name=new_name)

    def backup_setup_encryption(self, passphrase: str | None = None) -> str:
        from backup_service import setup_crypt_remote
        current = self.preferences.read().get('backup', {})
        remote = current.get('remote_name', '')
        folder = current.get('folder_name', '') or 'My Computer'
        if not remote:
            raise SettingsError("Connect a storage provider before setting up encryption.")
        try:
            _, recovery_key = setup_crypt_remote(remote, folder, passphrase)
        except Exception as error:
            raise SettingsError(str(error)) from error
        self.backup_change(encryption_enabled=True)
        return recovery_key

    def backup_attach_drive_setup(self) -> None:
        from backup_atomic import reset_copy_receipts
        from backup_snapshots import attach_drive_setup
        current = self.preferences.read().get('backup', {})
        if current.get('configured') or current.get('engine') != 'restic':
            raise SettingsError('Disconnect the current cloud destination first.')
        attached = attach_drive_setup()
        reset_copy_receipts(attached['remote_name'])
        self.backup_change(**attached)

    def backup_transfer_active(self) -> bool:
        from backup_atomic import status as atomic_status
        from backup_snapshots import status as snapshot_status
        current = self.preferences.read().get('backup', {})
        return snapshot_status(current)['active'] or atomic_status(current)['active']

    def backup_transfer_state(self) -> tuple[dict, dict]:
        from backup_atomic import status as atomic_status
        from backup_snapshots import status as snapshot_status
        current = self.preferences.read().get('backup', {})
        return snapshot_status(current), atomic_status(current)

    def backup_atomic_start(self) -> None:
        from backup_atomic import directory, sources
        current = self.preferences.read().get('backup', {})
        if not current.get('configured'):
            raise SettingsError('Connect cloud storage first.')
        if self.backup_transfer_active():
            raise SettingsError('Pause the current upload before starting another.')
        if not sources(current):
            raise SettingsError('Choose files or folders to upload.')
        with (directory() / 'worker.log').open('ab') as log:
            subprocess.Popen([sys.executable, str(self._script('backup_service.py', self.preferences.repo)), 'run-atomic'],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)

    def backup_atomic_pause(self) -> None:
        from backup_atomic import pause
        pause(self.preferences.read().get('backup', {}))

    def backup_atomic_synced(self) -> bool:
        from backup_atomic import synced
        return synced(self.preferences.read().get('backup', {}))

    def backup_drive_folder_url(self, section: str, on_retry=None) -> str:
        from backup_atomic import destination
        from backup_service import drive_folder_url
        from backup_snapshots import repository
        prefs = self.preferences.read().get('backup', {})
        target = destination(prefs) if section == 'atomic' else repository(prefs).removeprefix('rclone:')
        cache = self._drive_folder_urls
        expiry, url = cache.get(target, (0, ''))
        if expiry > time.monotonic():
            return url
        url = drive_folder_url(target, on_retry)
        if cache is not self._drive_folder_urls:
            raise SettingsError('Your backup location changed. Open the folder from its new location.')
        cache[target] = (time.monotonic() + 300, url)
        return url

    def backup_set_cloud_folder(self, name: str) -> None:
        from backup_service import default_folder_name
        from backup_snapshots import repository
        current = self.preferences.read().get('backup', {})
        if name == (current.get('folder_name') or default_folder_name()):
            return
        target = {**current, 'folder_name': name, 'snapshot_directory': 'Full backup'}
        repository(target)
        self.backup_change(folder_name=name, snapshot_directory='Full backup')

    def backup_snapshot_state(self) -> dict:
        from backup_snapshots import status
        return status(self.preferences.read().get('backup', {}))

    def backup_snapshot_password(self, password: str, *, folder: str = '', existing: bool = False) -> None:
        from backup_snapshots import RepositoryNotFound, set_password
        current = self.preferences.read().get('backup', {})
        if self.backup_transfer_active():
            raise SettingsError('Pause the backup before changing the destination.')
        if folder:
            current['folder_name'] = folder
        if existing:
            for layout in ('Full backup', 'restic'):
                current['snapshot_directory'] = layout
                try:
                    set_password(current, password, existing=True)
                    break
                except RepositoryNotFound:
                    if layout == 'restic':
                        raise
        else:
            set_password(current, password)
        if folder:
            self.backup_change(folder_name=folder, snapshot_directory=current.get('snapshot_directory', 'Full backup'))

    def backup_snapshot_check_password(self, password: str) -> bool:
        import hmac
        from backup_snapshots import password_file
        current = self.preferences.read().get('backup', {})
        return hmac.compare_digest(password_file(current).read_bytes(), (password + '\n').encode())

    def backup_snapshot_start(self) -> None:
        from backup_snapshots import backup_arguments, private_state, status
        current = self.preferences.read().get('backup', {})
        state = status(current)
        if state['active']:
            return
        if self.backup_transfer_active():
            raise SettingsError('Pause the current upload before starting another.')
        if not state['ready'] or not current.get('configured'):
            raise SettingsError('Connect storage and set a backup password first.')
        backup_arguments(current)
        with (private_state() / 'restic.log').open('ab') as log:
            subprocess.Popen([sys.executable, str(self._script('backup_service.py', self.preferences.repo)), 'run-snapshot'],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)

    def backup_snapshot_pause(self) -> None:
        from backup_snapshots import pause
        pause(self.preferences.read().get('backup', {}))

    def backup_snapshot_list(self) -> list[dict]:
        from backup_snapshots import RepositoryNotFound, snapshots
        try:
            return snapshots(self.preferences.read().get('backup', {}))
        except RepositoryNotFound:
            return []

    def backup_snapshot_restore(self, snapshot: str, *, location: str | None = None) -> str:
        from backup_snapshots import repository, restore
        prefs = self.preferences.read().get('backup', {})
        if location is not None and repository(prefs) != location:
            raise SettingsError('Your backup location changed. Choose a version from its history.')
        return str(restore(prefs, snapshot))

    def backup_run(self) -> tuple[bool, str]:
        from backup_service import BackupRunner
        current = self.preferences.read().get('backup', {})
        self._active_backup_runner = BackupRunner(current)
        try:
            return self._active_backup_runner.run()
        finally:
            self._active_backup_runner = None

    def backup_cancel(self) -> None:
        if getattr(self, '_active_backup_runner', None):
            self._active_backup_runner.cancel()

    def backup_restore(self, remote_source: str, dest_dir: str | None = None) -> str:
        from backup_service import restore
        dest = Path(dest_dir).expanduser().resolve() if dest_dir else None
        success, msg = restore(remote_source, dest)
        if not success:
            raise SettingsError(msg)
        return msg

    @staticmethod
    def window_decorations(settings):
        rounded, radius = settings.get('rounded'), settings.get('radius')
        if rounded is None or radius is None:
            try:
                live = json.loads(run('hyprctl', '-j', 'getoption', 'decoration:rounding', timeout=2))
                current = int(live['int'])
            except (SettingsError, ValueError, TypeError, KeyError):
                current = WINDOW_RADIUS_DEFAULT
            if rounded is None:
                rounded = current > 0
            if radius is None:
                radius = min(current, WINDOW_RADIUS_MAX) if current > 0 else WINDOW_RADIUS_DEFAULT
        return {'rounded': rounded, 'radius': radius}

    def window_decorations_change(self, **changes):
        if not changes or changes.keys() - {'rounded', 'radius'}:
            raise SettingsError('Unsupported window decoration setting.')
        with self.preferences.transaction():
            data = self.preferences.read()
            appearance = data.setdefault('appearance', {})
            saved = appearance.get('window_decorations', {})
            settings = {**saved, **self.window_decorations(saved), **changes}
            appearance['window_decorations'] = settings
            if settings['rounded'] is None or settings['radius'] is None:
                raise SettingsError('Choose a corner radius and rounding state.')
            self.preferences.validate(data)
            radius = settings['radius'] if settings['rounded'] else 0
            result = run('hyprctl', 'eval', config_call({'decoration:rounding': radius}))
            if result != 'ok':
                raise SettingsError(result or 'Hyprland did not accept the window decoration settings.')
            self.preferences.save(data)

    def window_dimming_change(self, enabled: bool):
        with self.preferences.transaction():
            data = self.preferences.read()
            effects = data.setdefault('appearance', {}).setdefault('window_decorations', {})
            effects['dim_inactive'] = enabled
            self.preferences.validate(data)
            result = run('hyprctl', 'eval', config_call({
                'decoration:dim_inactive': str(enabled).lower(),
                'decoration:dim_strength': WINDOW_DIM_STRENGTH,
            }))
            if result != 'ok':
                raise SettingsError(result or 'Hyprland did not accept the window dimming setting.')
            self.preferences.save(data)

    def reset_window_decorations(self):
        with self.preferences.transaction():
            data = self.preferences.read()
            saved = data.setdefault('appearance', {}).setdefault('window_decorations', {})
            saved.update(self.preferences.defaults()['appearance']['window_decorations'])
            self.preferences.save(data)

    def appearance(self) -> dict:
        from shortcuts import load_shortcuts
        from shell_status import batteries
        from live_wallpaper import status as wallpaper_status
        from theme_engine import normalize_theme_id
        from render_icon_theme import DEFAULTS as ICON_DEFAULTS, validate_icon_style
        def text(name, fallback):
            try:
                return (self.state / name).read_text().strip()
            except OSError:
                return fallback
        prefs = self.preferences.read()
        appearance_prefs = prefs.get('appearance', {})
        raw_icon_style = appearance_prefs.get('icon_style', {})
        try:
            icon_style = validate_icon_style({**ICON_DEFAULTS, **(raw_icon_style if isinstance(raw_icon_style, dict) else {})})
        except ValueError:
            icon_style = dict(ICON_DEFAULTS)
        decorations = appearance_prefs.get('window_decorations', {})
        ambient_enabled = bool(prefs.get('idle', {}).get('screensaver') or (
            prefs.get('power', {}).get('battery_idle', {}).get('screensaver') and batteries()
        ))
        return {'theme': normalize_theme_id(text('active-theme', 'dot_mono')), 'mode': text('appearance-mode', 'dark'),
                'auto': text('auto-appearance', 'disabled') == 'enabled',
                'live_wallpaper': wallpaper_status(prefs.get('wallpaper', {})),
                'ambient_style': prefs.get('ambient_style', DEFAULT_AMBIENT_STYLE), 'ambient_enabled': ambient_enabled,
                'wallpaper': text('wallpaper-source', ''), 'shortcuts': load_shortcuts(REPO),
                'text_scale': self.interface_setting('text-scaling-factor'),
                'animations': self.interface_setting('enable-animations'),
                'system_background': appearance_prefs.get('system_background'),
                'distro_name': appearance_prefs.get('distro_name', ''),
                'icon_style': icon_style,
                'window_decorations': {**decorations, **self.window_decorations(decorations)}}

    def theme_change(self, theme: str, mode: str, disable_auto: bool = True, reset_wallpaper: bool = False) -> None:
        if mode not in {'dark', 'light'}:
            raise SettingsError('Choose an available theme and appearance mode.')
        from theme_engine import normalize_theme_id, theme_directory
        theme = normalize_theme_id(theme)
        theme_directory(theme, self.state)
        automatic = self.appearance()['auto']
        if disable_auto:
            run(str(self._script('appearance_scheduler.py')), '--disable')
            automatic = False
        args = ['--reset-wallpaper'] if reset_wallpaper else []
        run(str(self._script('switch_theme.sh')), *args, '--mode', mode, theme, timeout=45)
        with self.preferences.transaction():
            data = self.preferences.read()
            data.setdefault('appearance', {}).update(theme=theme, mode=mode, auto=automatic)
            self.preferences.save(data)

    def core_plugins(self) -> dict:
        from core_plugins import read
        return read(self.preferences.read())

    def core_plugin_change(self, plugin_id: str, enabled: bool) -> None:
        from companion import validate as validate_companion
        from core_plugins import apply_side_effects, validate as validate_core_plugins
        enabled = bool(enabled)
        with self.preferences.transaction():
            data = self.preferences.read()
            current = validate_core_plugins(data.get('core_plugins', {}))
            if plugin_id not in current:
                raise SettingsError(f'Unknown core plugin: {plugin_id}')
            current[plugin_id] = enabled
            data['core_plugins'] = current
            if plugin_id == 'companion':
                comp = validate_companion({**data.get('companion', {}), 'enabled': enabled})
                data['companion'] = comp
            self.preferences.save(data)
        apply_side_effects(plugin_id, enabled)

    def icon_style_change(self, *, mode: str | None = None, tint_color: str | None = None, shape: str | None = None) -> dict:
        """Compile and apply OS-wide icon tinting live, then persist preferences."""
        from render_icon_theme import (
            DEFAULTS as ICON_DEFAULTS,
            active_icon_theme_name,
            compile_icon_theme,
            refresh_kde_icons,
            should_use_custom_shell_icons,
            validate_icon_style,
        )
        from theme_engine import normalize_theme_id, theme_directory
        import tomllib

        current_prefs = self.preferences.read()
        current_appearance = current_prefs.get('appearance', {})
        merged = {**ICON_DEFAULTS, **(current_appearance.get('icon_style') or {})}
        if mode is not None:
            merged['mode'] = mode
        if tint_color is not None:
            merged['tint_color'] = tint_color
        if shape is not None:
            merged['shape'] = shape
        try:
            validated = validate_icon_style(merged)
        except ValueError as error:
            raise SettingsError(str(error)) from error

        try:
            active_theme = normalize_theme_id((self.state / 'active-theme').read_text().strip())
        except OSError:
            active_theme = normalize_theme_id(current_appearance.get('theme', 'dot_mono'))
        try:
            appearance_mode = (self.state / 'appearance-mode').read_text().strip()
        except OSError:
            appearance_mode = current_appearance.get('mode', 'dark')
        if appearance_mode not in {'dark', 'light'}:
            appearance_mode = 'dark'

        tdir = theme_directory(active_theme, self.state)
        palette_toml = tdir / ('palette-light.toml' if appearance_mode == 'light' else 'palette.toml')
        with palette_toml.open('rb') as handle:
            palette = tomllib.load(handle).get('styling', {}).get('palette', {})

        result = compile_icon_theme(
            mode=validated['mode'],
            appearance=appearance_mode,
            theme_id=active_theme,
            palette=palette,
            tint_color=validated['tint_color'],
            shape=validated['shape'],
            state_dir=self.state,
            update_cache=True,
        )
        active_icon_theme = active_icon_theme_name(validated['mode'], appearance_mode, active_theme)
        qt_icon_theme = 'WhiteSur' if active_icon_theme != 'kanso-custom' else active_icon_theme
        shell_dir = (
            str(self.state / 'icons/kanso-custom/shell')
            if should_use_custom_shell_icons(validated['mode'], active_theme)
            else ''
        )

        # Update gtk-apps-theme.json, qt6ct.conf, and kdeglobals in state dir if present.
        gtk_palette_path = self.state / 'gtk-apps-theme.json'
        if gtk_palette_path.is_file():
            try:
                doc = json.loads(gtk_palette_path.read_text(encoding='utf-8'))
                if isinstance(doc, dict):
                    if shell_dir:
                        doc['icon_shell_dir'] = shell_dir
                    else:
                        doc.pop('icon_shell_dir', None)
                    atomic_write(gtk_palette_path, json.dumps(doc) + '\n')
            except (OSError, ValueError):
                pass

        if (self.state / 'qt6ct.conf').is_file():
            qt_out = run(
                'python3',
                str(self._script('render_qt6ct_config.py')),
                str(self.state),
                appearance_mode,
                '--icon-theme',
                qt_icon_theme,
                timeout=10,
            )
            atomic_write(self.state / 'qt6ct.conf', qt_out)
        if (self.state / 'kdeglobals').is_file():
            kde_out = run(
                'python3',
                str(self._script('render_kdeglobals.py')),
                str(palette_toml),
                appearance_mode,
                '--icon-theme',
                active_icon_theme,
                timeout=10,
            )
            atomic_write(self.state / 'kdeglobals', kde_out)

        # Apply live via gsettings (toggle briefly when re-applying kanso-custom to bust GTK4 icon cache).
        if shutil.which('gsettings'):
            if active_icon_theme == 'kanso-custom':
                subprocess.run(
                    ['gsettings', 'set', 'org.gnome.desktop.interface', 'icon-theme', 'Adwaita'],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            subprocess.run(
                ['gsettings', 'set', 'org.gnome.desktop.interface', 'icon-theme', active_icon_theme],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )

        refresh_kde_icons()

        # Persist tracked preferences only after live compilation/application succeeded.
        with self.preferences.transaction():
            data = self.preferences.read()
            data.setdefault('appearance', {})['icon_style'] = validated
            self.preferences.save(data)

        # Refresh running custom bar icons live.
        if shutil.which('gapplication'):
            from shell_preferences import read as read_shell
            if read_shell().get('provider') == 'custom':
                subprocess.run(
                    ['gapplication', 'action', 'org.kanso_os.Shell', 'refresh-theme'],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )

        return {**result, 'icon_style': validated}

    def companion(self):
        from companion import validate
        from core_plugins import read as read_core_plugins
        import openclaw_runtime

        prefs_doc = self.preferences.read()
        comp_settings = validate(prefs_doc.get('companion', {}))
        core_state = read_core_plugins(prefs_doc)
        oc_status = openclaw_runtime.status(probe_gateway=True)
        oc_models = openclaw_runtime.cached_models() if oc_status.get('installed') else {'default': '', 'models': [], 'stale': False}
        thinking_default = openclaw_runtime.read_thinking_default() if oc_status.get('installed') else ''
        return {
            'settings': comp_settings,
            'core_enabled': bool(core_state.get('companion', False)),
            'openclaw': oc_status,
            'openclaw_models': oc_models,
            'thinking_default': thinking_default,
        }

    def companion_list_models(self) -> dict:
        import openclaw_runtime
        return openclaw_runtime.list_models()

    def companion_set_model(self, model_key: str) -> str:
        import openclaw_runtime
        try:
            return openclaw_runtime.set_default_model(model_key)
        except openclaw_runtime.OpenClawError as error:
            raise SettingsError(str(error)) from error

    def companion_set_thinking(self, level: str) -> str:
        import openclaw_runtime
        try:
            return openclaw_runtime.set_thinking_default(level)
        except openclaw_runtime.OpenClawError as error:
            raise SettingsError(str(error)) from error

    def companion_change(self, **changes):
        from companion import validate
        from core_plugins import validate as validate_core_plugins
        with self.preferences.transaction():
            data = self.preferences.read()
            updated = validate({**data.get('companion', {}), **changes})
            data['companion'] = updated
            if 'enabled' in changes:
                core_state = validate_core_plugins(data.get('core_plugins', {}))
                core_state['companion'] = bool(updated['enabled'])
                data['core_plugins'] = core_state
            self.preferences.save(data)
        if 'enabled' in changes and not updated['enabled']:
            try:
                import openclaw_runtime
                openclaw_runtime.stop_gateway(ignore_missing=True)
            except Exception:
                pass
        try:
            import openclaw_runtime
            if openclaw_runtime.is_configured():
                openclaw_runtime.sync_workspace(preferences=updated)
        except Exception:
            pass
        # Refresh in process so conversation and unrelated applications survive.
        from shell_preferences import read
        if read()['provider'] == 'custom':
            run('gapplication', 'action', 'org.kanso_os.Shell', 'refresh-companion')

    def companion_install_openclaw(self) -> dict:
        import openclaw_install
        import openclaw_runtime
        try:
            result = openclaw_install.install()
            openclaw_runtime.ensure_user_service()
            openclaw_runtime.sync_config()
            # Seed the cautious exec policy at install time (off the gateway
            # startup path; see openclaw_runtime.serve()).
            try:
                openclaw_runtime.ensure_cautious_exec_policy()
            except Exception:
                pass
            return result
        except openclaw_install.OpenClawError as error:
            raise SettingsError(str(error)) from error

    def companion_remove_openclaw(self) -> dict:
        import openclaw_install
        import openclaw_runtime
        try:
            openclaw_runtime.stop_gateway(ignore_missing=True)
            openclaw_runtime.remove_user_desktop_entry()
            return openclaw_install.remove()
        except openclaw_install.OpenClawError as error:
            raise SettingsError(str(error)) from error

    def companion_gateway_action(self, action: str) -> dict | None:
        import openclaw_install
        import openclaw_runtime
        try:
            if action in {'start', 'restart'}:
                return openclaw_runtime.start_gateway(wait_ready=True)
            if action == 'stop':
                openclaw_runtime.stop_gateway(ignore_missing=True)
                return None
            raise SettingsError('Unsupported Gateway action.')
        except openclaw_install.OpenClawError as error:
            raise SettingsError(str(error)) from error

    def companion_gateway_log(self) -> str:
        import openclaw_runtime
        return openclaw_runtime.gateway_log()

    def companion_open_tui(self) -> None:
        import openclaw_install
        import openclaw_runtime
        try:
            openclaw_runtime.launch_tui()
        except openclaw_install.OpenClawError as error:
            raise SettingsError(str(error)) from error

    def companion_open_onboard(self) -> None:
        import openclaw_install
        import openclaw_runtime
        try:
            openclaw_runtime.launch_onboard()
        except openclaw_install.OpenClawError as error:
            raise SettingsError(str(error)) from error

    def companion_open_control_ui(self) -> None:
        import openclaw_runtime
        openclaw_runtime.open_control_ui()

    def companion_open_workspace(self) -> None:
        import openclaw_runtime
        openclaw_runtime.open_workspace()

    def companion_reset_persona(self) -> None:
        import openclaw_runtime
        openclaw_runtime.reset_persona(self.preferences.read().get('companion', {}))

    def companion_clear_memory(self) -> None:
        import openclaw_runtime
        openclaw_runtime.clear_memory()

    def companion_install_voice(self, model: str) -> dict:
        from companion_voice import install_local
        try:
            return install_local(model)
        except ValueError as error:
            raise SettingsError(str(error)) from error

    def plugins(self):
        from core_plugins import list_plugins
        from desktop_plugins import Registry
        return {
            'core_plugins': list_plugins(self.preferences.read()),
            'plugins': Registry().list(),
        }

    def flex_theme(self, wallpaper, engine='builtin', accent=None):
        from theme_engine import flex_document, install_theme
        document = flex_document(wallpaper, engine, accent)
        install_theme(document, wallpaper, self.state)
        self.theme_change('flex', self.appearance()['mode'], disable_auto=False, reset_wallpaper=True)

    def system_background(self, color):
        if color is not None and (not isinstance(color, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', color)):
            raise SettingsError('Choose a valid background color.')
        with self.preferences.transaction():
            data = self.preferences.read()
            data.setdefault('appearance', {})['system_background'] = color
            self.preferences.save(data)

    def publish_system_appearance(self):
        with tempfile.TemporaryDirectory(prefix='kanso-login-appearance-') as staged:
            run('python3', str(self._script('render_greeter_assets.py')),
                '--repo', str(self.preferences.repo),
                '--palette', str(self.state / 'gtk-apps-theme.json'), '--output-dir', staged,
                '--include-profile', timeout=60)
            run(*self._pkexec('desktop_setup.sh', 'refresh', '--appearance-dir', staged), timeout=120)

    def startup_options(self, **changes):
        if not changes.keys() <= {'distro_name'}:
            raise SettingsError('Unsupported login appearance setting.')
        with self.preferences.transaction():
            data = self.preferences.read()
            data.setdefault('appearance', {}).update(changes)
            self.preferences.save(data)

    _interface_settings = None

    @classmethod
    def interface_setting(cls, key, value=None):
        from gi.repository import Gio
        if cls._interface_settings is None:
            cls._interface_settings = Gio.Settings.new('org.gnome.desktop.interface')
        settings = cls._interface_settings
        if value is None:
            return settings.get_value(key).unpack()
        if key == 'text-scaling-factor':
            if not 1 <= float(value) <= 1.5:
                raise SettingsError('Choose a text size between 100% and 150%.')
            if not settings.set_double(key, float(value)):
                raise SettingsError('Text size could not be changed.')
        elif key == 'enable-animations':
            if not settings.set_boolean(key, bool(value)):
                raise SettingsError('Animations could not be changed.')
        Gio.Settings.sync()

    def text_scale(self, value):
        self.interface_setting('text-scaling-factor', value / 100)
        self.record('text_scale', value / 100)

    def animations(self, enabled):
        self.preferences.input_change('animations:enabled', 'true' if enabled else 'false')
        self.interface_setting('enable-animations', enabled)

    def location(self, latitude, longitude):
        latitude, longitude = float(latitude), float(longitude)
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise SettingsError('Check the latitude and longitude ranges.')
        directory = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))) / 'kanso'
        atomic_write(directory / 'location.env', f'KANSO_LATITUDE={latitude}\nKANSO_LONGITUDE={longitude}\n')

    def automatic_appearance(self, enabled: bool) -> None:
        if enabled:
            from appearance_scheduler import load_coordinates
            try:
                load_coordinates()
            except ValueError:
                raise SettingsError('Set your location to use sunrise and sunset appearance changes.') from None
        status = json.loads(run(str(self._script('appearance_scheduler.py')), '--enable' if enabled else '--disable'))
        if enabled and status.get('error'):
            raise SettingsError(status['error'])
        with self.preferences.transaction():
            data = self.preferences.read()
            data.setdefault('appearance', {})['auto'] = enabled
            self.preferences.save(data)

    def sound(self) -> dict:
        result = {}
        for kind, plural in (('sink', 'outputs'), ('source', 'inputs')):
            try:
                raw_items = run('pactl', '-f', 'json', 'list', kind + 's')
                items = json.loads(raw_items) if raw_items else []
            except (SettingsError, json.JSONDecodeError):
                items = []
            try:
                default = run('pactl', 'get-default-' + kind)
            except SettingsError:
                default = ''
            result[plural] = [{'id': str(item.get('name') or ''),
                               'name': str(item.get('description') or item.get('name') or 'Audio device'),
                               'volume': percentage(item.get('volume', {})), 'mute': bool(item.get('mute', False)),
                               'default': item.get('name') == default,
                               'ports': audio_ports(item.get('ports')),
                               'port': item.get('active_port') or ''} for item in items
                              if isinstance(item, dict) and not str(item.get('name', '')).endswith('.monitor')]
        try:
            raw_apps = run('pactl', '-f', 'json', 'list', 'sink-inputs')
            app_items = json.loads(raw_apps) if raw_apps else []
        except (SettingsError, json.JSONDecodeError):
            app_items = []
        result['apps'] = [{'id': str(item.get('index', '')),
                           'name': str((item.get('properties') or {}).get('application.name') or 'Application'),
                           'volume': percentage(item.get('volume', {})), 'mute': bool(item.get('mute', False))}
                          for item in app_items if isinstance(item, dict)]
        return result

    def audio_change(self, kind: str, operation: str, target: str, value) -> None:
        if kind not in {'sink', 'source', 'sink-input'} or operation not in {'volume', 'mute', 'default', 'port'}:
            raise SettingsError('Unsupported sound control.')
        if operation == 'volume':
            try:
                vol = max(0, min(100, int(value)))
            except (ValueError, TypeError) as err:
                raise SettingsError('Invalid volume value.') from err
            run('pactl', 'set-' + kind + '-volume', target, f'{vol}%')
        elif operation == 'mute':
            run('pactl', 'set-' + kind + '-mute', target, '1' if value else '0')
        elif operation == 'default' and kind != 'sink-input':
            run('pactl', 'set-default-' + kind, target)
        elif operation == 'port' and kind != 'sink-input':
            run('pactl', 'set-' + kind + '-port', target, str(value))

    def network(self) -> dict:
        devices = [dict(zip(('device', 'type', 'state', 'connection'), nm_fields(line)))
                   for line in run('nmcli', '-t', '-f', 'DEVICE,TYPE,STATE,CONNECTION', 'device', 'status').splitlines()]
        airplane = self.airplane_state(devices)
        wifi = next((radio for radio in airplane['radios'] if radio.get('radio') == 'wifi'), None)
        wifi_present = any(item['type'] == 'wifi' for item in devices)
        wireless = wifi is not None or wifi_present
        enabled = wifi['enabled'] if wifi is not None else wifi_present and run('nmcli', 'radio', 'wifi') == 'enabled'
        networks, seen = [], set()
        if enabled and wifi_present:
            for line in run('nmcli', '-t', '-f', 'IN-USE,SSID,SIGNAL,SECURITY,BSSID,DEVICE', 'device', 'wifi', 'list', '--rescan', 'no').splitlines():
                fields = nm_fields(line)
                if len(fields) != 6:
                    continue
                active, ssid, signal, security, bssid, device = fields
                if security == '--':
                    security = ''
                if not ssid or (ssid, device) in seen:
                    continue
                seen.add((ssid, device))
                networks.append({'ssid': ssid, 'signal': int(signal or 0), 'security': security,
                                 'bssid': bssid, 'device': device, 'active': active == '*'})
        profiles = [dict(zip(('uuid', 'type', 'name', 'device'), nm_fields(line)))
                    for line in run('nmcli', '-t', '-f', 'UUID,TYPE,NAME,DEVICE', 'connection', 'show').splitlines()]
        return {'enabled': enabled, 'devices': devices,
                'networks': sorted(networks, key=lambda item: (not item['active'], -item['signal'])), 'profiles': profiles,
                'wireless': wireless, 'airplane': airplane}

    def airplane_state(self, devices=None) -> dict:
        """Read actual NetworkManager devices and BlueZ adapters without guessing hardware."""
        if devices is None:
            devices = [dict(zip(('device', 'type', 'state', 'connection'), nm_fields(line)))
                       for line in run('nmcli', '-t', '-f', 'DEVICE,TYPE,STATE,CONNECTION', 'device', 'status').splitlines()]
        fields = nm_fields(run('nmcli', '-t', '-f', 'WIFI-HW,WIFI,WWAN-HW,WWAN', 'radio'))
        if len(fields) != 4:
            raise SettingsError('NetworkManager returned an invalid radio state.')
        radios = []
        for name, radio, kernel_type, types, (hardware, software) in (
            ('Wi-Fi', 'wifi', 'wlan', {'wifi'}, fields[:2]),
            ('Mobile broadband', 'wwan', 'wwan', {'gsm', 'cdma'}, fields[2:]),
        ):
            switches = self._radio_switches(kernel_type)
            if not switches and not any(item['type'] in types for item in devices):
                continue
            blocked = bool(switches) and all(soft or hard for soft, hard in switches)
            if not blocked and (hardware not in {'enabled', 'disabled'} or software not in {'enabled', 'disabled'}):
                return {'available': False, 'enabled': False, 'radios': [],
                        'reason': f'{name} radio state is unknown.'}
            radios.append({'name': name, 'kind': 'network', 'radio': radio,
                           'enabled': not blocked and hardware == 'enabled' and software == 'enabled'})

        switches = self._radio_switches('bluetooth')
        if switches and all(soft or hard for soft, hard in switches):
            radios.append({'name': 'Bluetooth', 'kind': 'bluetooth', 'enabled': False})
        else:
            try:
                adapters = self.bluetooth()['adapters']
            except Exception:
                adapters = []
            if not adapters and any(Path('/sys/class/bluetooth').glob('hci*')):
                return {'available': False, 'enabled': False, 'radios': [],
                        'reason': 'Bluetooth adapter state is unknown.'}
            for adapter in adapters:
                radios.append({'name': adapter.get('Alias') or 'Bluetooth', 'kind': 'bluetooth',
                               'path': adapter['path'], 'enabled': bool(adapter.get('Powered'))})
        return {'available': bool(radios), 'enabled': bool(radios) and not any(r['enabled'] for r in radios),
                'radios': radios}

    @staticmethod
    def _radio_switches(kind: str, root=Path('/sys/class/rfkill')) -> list[tuple[bool, bool]]:
        switches = []
        for entry in root.glob('rfkill*'):
            try:
                if (entry / 'type').read_text().strip() != kind:
                    continue
                soft = (entry / 'soft').read_text().strip()
                hard = (entry / 'hard').read_text().strip()
            except OSError:
                continue
            if soft in {'0', '1'} and hard in {'0', '1'}:
                switches.append((soft == '1', hard == '1'))
        return switches

    def airplane_mode(self, enabled: bool) -> dict:
        """Set supported radios, then return the state reported by their live adapters."""
        before = self.airplane_state()
        if not before['available']:
            raise SettingsError(before.get('reason') or 'Airplane mode is unavailable: this device has no supported wireless radios.')
        failures = []
        if not enabled and any(soft for soft, _hard in self._radio_switches('bluetooth')):
            try:
                run('rfkill', 'unblock', 'bluetooth')
            except SettingsError as error:
                failures.append(str(error))
        for radio in before['radios']:
            if radio['kind'] == 'network':
                try:
                    run('nmcli', 'radio', radio['radio'], 'off' if enabled else 'on')
                except SettingsError as error:
                    failures.append(str(error))
        if any(radio['kind'] == 'bluetooth' for radio in before['radios']):
            try:
                for adapter in self.bluetooth()['adapters']:
                    if bool(adapter.get('Powered')) == enabled:
                        self.bluetooth_power(adapter['path'], not enabled)
            except Exception as error:
                failures.append(str(error))
        state = self.airplane_state()
        state['changed'] = (not failures and state['available']
                            and all(radio['enabled'] != enabled for radio in state['radios']))
        return state

    def wifi_enabled(self, enabled: bool) -> None:
        run('nmcli', 'radio', 'wifi', 'on' if enabled else 'off')

    def wifi_scan(self) -> None:
        run('nmcli', 'device', 'wifi', 'rescan')

    def wifi_connect(self, network: dict, password: str = '', hidden: bool = False) -> None:
        args = ['nmcli', '--wait', '35', 'device', 'wifi', 'connect', network['bssid'], 'ifname', network['device']]
        if hidden:
            args += ['hidden', 'yes']
        if not password:
            run(*args, timeout=40)
            return
        if '\n' in password or '\r' in password:
            raise SettingsError('The password contains an unsupported line break.')
        # wifi connect has no passwd-file option. Feed its password prompt through
        # a private pipe so credentials never appear in argv or temporary files.
        run('nmcli', '--ask', *args[1:], input=password + '\n', timeout=40)

    def wifi_hidden(self, ssid: str, device: str, password: str):
        if not ssid or len(ssid.encode()) > 32 or '\n' in ssid or '\r' in ssid:
            raise SettingsError('Enter a network name of up to 32 bytes.')
        network = {'bssid': ssid, 'device': device}
        self.wifi_connect(network, password, hidden=True)

    def vpn_import(self, filename: str, kind: str):
        if kind not in {'openvpn', 'wireguard'} or not Path(filename).is_file():
            raise SettingsError('Choose an OpenVPN or WireGuard configuration file.')
        run('nmcli', 'connection', 'import', 'type', kind, 'file', filename)

    def network_disconnect(self, device: str) -> None:
        run('nmcli', 'device', 'disconnect', device)

    def connection_details(self, uuid: str) -> dict:
        fields = ('connection.id', 'ipv4.method', 'ipv4.addresses', 'ipv4.gateway', 'ipv4.dns', 'connection.autoconnect')
        values = {}
        for field in fields:
            values[field] = run('nmcli', '-g', field, 'connection', 'show', uuid)
        return values

    def connection_update(self, uuid: str, method: str, address: str, gateway: str, dns: str, auto: bool) -> None:
        import ipaddress
        if method not in {'auto', 'manual'}:
            raise SettingsError('Choose automatic or manual addressing.')
        try:
            if method == 'manual':
                ipaddress.IPv4Interface(address)
            if gateway:
                ipaddress.IPv4Address(gateway)
            for value in re.split(r'[, ]+', dns):
                if value:
                    ipaddress.ip_address(value)
        except ValueError:
            raise SettingsError('Check the address, gateway, and DNS fields. Use an address like 192.168.1.10/24.') from None
        run('nmcli', 'connection', 'modify', uuid, 'ipv4.method', method,
            'ipv4.addresses', address if method == 'manual' else '',
            'ipv4.gateway', gateway if method == 'manual' else '', 'ipv4.dns', dns,
            'connection.autoconnect', 'yes' if auto else 'no')

    def connection_activate(self, uuid: str) -> None:
        run('nmcli', '--wait', '30', 'connection', 'up', 'uuid', uuid, timeout=35)

    def bluetooth(self) -> dict:
        # BlueZ deliberately stays stopped when no adapter exists. That is a
        # normal hardware state, rather than a broken service to ask users to fix.
        if not any(Path('/sys/class/bluetooth').glob('hci*')):
            return {'adapters': [], 'devices': []}
        from gi.repository import Gio
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        result = bus.call_sync('org.bluez', '/', 'org.freedesktop.DBus.ObjectManager', 'GetManagedObjects',
                               None, None, Gio.DBusCallFlags.NONE, 6000, None).unpack()[0]
        adapters, devices = [], []
        for path, interfaces in result.items():
            if 'org.bluez.Adapter1' in interfaces:
                adapters.append({'path': path, **interfaces['org.bluez.Adapter1']})
            if 'org.bluez.Device1' in interfaces:
                devices.append({'path': path, **interfaces['org.bluez.Device1']})
        return {'adapters': adapters, 'devices': sorted(devices, key=lambda item: (not item.get('Connected', False), not item.get('Paired', False), item.get('Alias', '')))}

    def bluez_call(self, path: str, interface: str, method: str, parameters=None, timeout=12000):
        from gi.repository import Gio
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        return bus.call_sync('org.bluez', path, interface, method, parameters, None, Gio.DBusCallFlags.NONE, timeout, None)

    def bluetooth_power(self, path: str, enabled: bool) -> None:
        from gi.repository import GLib
        self.bluez_call(path, 'org.freedesktop.DBus.Properties', 'Set', GLib.Variant('(ssv)', ('org.bluez.Adapter1', 'Powered', GLib.Variant('b', enabled))))

    def bluetooth_device(self, path: str, operation: str) -> None:
        from gi.repository import GLib
        if operation not in {'Pair', 'Connect', 'Disconnect', 'Remove'}:
            raise SettingsError('Unsupported Bluetooth action.')
        if operation == 'Remove':
            self.bluez_call(path.rsplit('/', 1)[0], 'org.bluez.Adapter1', 'RemoveDevice', GLib.Variant('(o)', (path,)))
        else:
            self.bluez_call(path, 'org.bluez.Device1', operation, timeout=60000)
            if operation == 'Pair':
                self.bluez_call(path, 'org.freedesktop.DBus.Properties', 'Set', GLib.Variant('(ssv)', ('org.bluez.Device1', 'Trusted', GLib.Variant('b', True))))
                self.bluez_call(path, 'org.bluez.Device1', 'Connect', timeout=20000)

    def displays(self) -> dict:
        monitors = json.loads(run('hyprctl', 'monitors', 'all', '-j'))
        brightness = None
        try:
            line = run('brightnessctl', '-c', 'backlight', '-m').splitlines()[0]
            brightness = int(line.split(',')[3].rstrip('%'))
        except (SettingsError, IndexError, ValueError):
            pass
        return {'monitors': [m for m in monitors if self.physical_display(m)], 'brightness': brightness}

    @staticmethod
    def physical_display(monitor):
        name = monitor.get('name', '').upper()
        return not name.startswith(('HEADLESS', 'WL-', 'X11-'))

    @staticmethod
    def display_name(monitor):
        if monitor.get('name', '').startswith(('eDP-', 'LVDS-', 'DSI-')):
            return 'Built-in display'
        model = monitor.get('model', '').strip()
        make = monitor.get('make', '').strip()
        if model and not re.fullmatch(r'0x[0-9A-Fa-f]+', model):
            return ' '.join(dict.fromkeys([value for value in (make, model) if value]))
        return 'External display · ' + monitor['name']

    def display_rule(self, monitor: dict, mode: str, scale: str, position: str, transform: int) -> str:
        if mode not in monitor.get('availableModes', []) and mode != 'preferred':
            raise SettingsError('Choose a supported display mode.')
        scales = {'0.5', '0.75', '1', '1.25', '1.5', '1.75', '2', f"{monitor.get('scale', 1):g}"}
        if scale not in scales or (position not in {'auto', '0x0', 'auto-left', 'auto-right', 'auto-up', 'auto-down'} and not re.fullmatch(r'-?\d+x-?\d+', position)) or transform not in {0, 1, 2, 3}:
            raise SettingsError('Choose supported scale, position, and rotation settings.')
        name = monitor['name']
        if not re.fullmatch(r'[\w.-]+', name):
            raise SettingsError('Invalid display connector.')
        return f'{name},{mode.removesuffix("Hz")},{position},{scale},transform,{transform}'

    def display_apply(self, rule: str) -> None:
        self.display_apply_many([rule])

    def display_save(self, name: str, rule: str) -> None:
        with self.preferences.transaction():
            data = self.preferences.read()
            data.setdefault('monitors', {})[name] = rule
            self.preferences.save(data)

    def display_save_many(self, rules):
        with self.preferences.transaction():
            data = self.preferences.read()
            data.setdefault('monitors', {}).update(rules)
            self.preferences.save(data)

    def display_apply_many(self, rules):
        rules = list(rules)
        for rule in rules:
            if not re.fullmatch(r'[\w.,@+ -]+', rule):
                raise SettingsError('Invalid display configuration.')
            monitor_call(rule)  # Validate every rule before changing any output.
        if any(rule.split(',')[1] == 'disable' for rule in rules):
            active = {m['name'] for m in self.displays()['monitors'] if not m.get('disabled')}
            for rule in rules:
                name, mode, *_ = rule.split(',')
                if mode == 'disable':
                    active.discard(name)
                else:
                    active.add(name)
            if not active:
                raise SettingsError('Keep at least one physical display on.')
        try:
            managed = run('kanshictl', 'status', timeout=3).startswith('Current profile:')
        except SettingsError:
            managed = False
        if managed:
            # A connected wlr-output-management client overrides Lua monitor
            # rules in Hyprland. Update that same manager instead of competing.
            from settings_displays import PROFILE, PROFILE_PATH, kanshi_profile
            monitors = json.loads(run('hyprctl', 'monitors', 'all', '-j'))
            try:
                content = kanshi_profile(monitors, rules)
            except ValueError as error:
                raise SettingsError(str(error)) from error
            path = (
                kanso_paths.kanshi_dir(repo=self.preferences.repo) / 'kanso-settings.conf'
                if kanso_paths is not None
                else (self.preferences.repo / PROFILE_PATH)
            )
            before = path.read_text() if path.exists() else ''
            atomic_write(path, content)
            try:
                run('kanshictl', 'reload')
                run('kanshictl', 'switch', PROFILE)
            except SettingsError:
                atomic_write(path, before)
                raise SettingsError('Automatic display profiles could not apply this layout. Check that your Kanshi config includes ~/.config/kanshi/kanso-settings.conf.') from None
            return
        for rule in rules:
            result = run('hyprctl', 'eval', monitor_call(rule))
            if result != 'ok':
                raise SettingsError(result or 'This display mode was rejected.')

    def display_wait_for_rules(self, rules, timeout=3):
        """Monitor commits are asynchronous; wait before offering confirmation."""
        deadline = time.monotonic() + timeout
        # Allow at least one compositor commit even when only scale changed.
        time.sleep(.2)
        previous = None
        while True:
            try:
                result = self.display_actual_rules(rules)
                if result == previous or time.monotonic() >= deadline:
                    return result
                previous = result
            except SettingsError:
                previous = None
                if time.monotonic() >= deadline:
                    raise
            time.sleep(.1)

    def display_actual_rules(self, rules):
        """Verify the requested mode and retain Hyprland's rounded scale."""
        monitors = {m['name']: m for m in json.loads(run('hyprctl', 'monitors', '-j'))}
        adjusted, notes = {}, []
        for name, rule in rules.items():
            parts = rule.split(',')
            monitor = monitors.get(name)
            if parts[1] == 'disable':
                if monitor and not monitor.get('disabled'):
                    raise SettingsError('The display could not be turned off.')
            else:
                if not monitor or monitor.get('disabled'):
                    raise SettingsError('The display did not become active. Check its connection or automatic display profile.')
                mode = re.fullmatch(r'(\d+)x(\d+)(?:@([\d.]+))?', parts[1].removesuffix('Hz'))
                if mode:
                    size = (monitor.get('width'), monitor.get('height'))
                    expected = (int(mode[1]), int(mode[2]))
                    if size != expected or (mode[3] and abs(float(monitor.get('refreshRate', 0))-float(mode[3])) > .1):
                        raise SettingsError('The requested resolution or refresh rate was not applied. Check your automatic display profile.')
                position = re.fullmatch(r'(-?\d+)x(-?\d+)', parts[2])
                if position and all(axis in monitor for axis in ('x', 'y')):
                    if (monitor['x'], monitor['y']) != (int(position[1]), int(position[2])):
                        raise SettingsError('The requested display position was not applied.')
                if len(parts) == 6 and monitor.get('transform', 0) != int(parts[5]):
                    raise SettingsError('The requested display rotation was not applied.')
                actual = float(monitor['scale'])
                if abs(actual-float(parts[3])) > .005:
                    notes.append(f"{self.display_name(monitor)} uses {actual*100:g}% scale, the closest supported size for this resolution.")
                parts[3] = f'{actual:g}'
            adjusted[name] = ','.join(parts)
        return adjusted, notes

    def brightness_change(self, value: int) -> None:
        run('brightnessctl', '-c', 'backlight', 'set', f'{max(5, min(100, int(value)))}%')

    def input(self) -> dict:
        import socket
        from shortcuts import load_shortcuts
        values = {}
        keys = list(INPUT_KEYS)
        queries = [key.replace(':', '.').replace('-', '_') for key in keys]
        runtime = os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'
        signature = os.environ.get('HYPRLAND_INSTANCE_SIGNATURE')
        if signature and run is globals().get('run'):
            socket_path = Path(runtime) / 'hypr' / signature / '.socket.sock'
            if socket_path.is_socket():
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                        sock.settimeout(1.0)
                        sock.connect(str(socket_path))
                        payload = '[[BATCH]]' + ';'.join(f'j/getoption {q}' for q in queries)
                        sock.sendall(payload.encode('utf-8'))
                        response = b''
                        while True:
                            chunk = sock.recv(65536)
                            if not chunk:
                                break
                            response += chunk
                    parts = [json.loads(p.strip()) for p in response.decode('utf-8').split('\n\n') if p.strip()]
                    if len(parts) == len(keys):
                        for key, option in zip(keys, parts):
                            values[key] = option.get('str', option.get('float', option.get('int')))
                except Exception:
                    values.clear()
        if not values:
            for key, query in zip(keys, queries):
                option = json.loads(run('hyprctl', 'getoption', query, '-j'))
                values[key] = option.get('str', option.get('float', option.get('int')))
        saved = self.preferences.read()
        pointer = saved.get('pointer') or {'speed': max(5, min(200, round((1 + (2 if float(values['input:sensitivity']) >= 0 else 1) * float(values['input:sensitivity'])) / 2 * 100))), 'acceleration': values['input:accel_profile'] == 'adaptive'}
        layout = saved.get('switcher', {}).get('layout', 'grid')
        from clipboard_store import normalize_clipboard_settings
        clipboard = normalize_clipboard_settings(saved.get('clipboard'))
        return {'values': values, 'pointer': pointer, 'shortcuts': load_shortcuts(self.preferences.repo),
                'switcher_layout': layout if layout in ('grid', 'gallery') else 'grid',
                'clipboard': clipboard}

    def switcher_layout_change(self, layout: str) -> None:
        if layout not in ('grid', 'gallery'):
            raise SettingsError('Choose Grid or Gallery for window switching.')
        with self.preferences.transaction():
            data = self.preferences.read()
            data.setdefault('switcher', {})['layout'] = layout
            self.preferences.save(data)

    def clipboard_change(self, **updates) -> dict:
        from clipboard_store import notify_clipboard_picker, validate_clipboard_settings
        with self.preferences.transaction():
            data = self.preferences.read()
            current = dict(data.get('clipboard') or {})
            current.update(updates)
            try:
                validated = validate_clipboard_settings(current)
            except ValueError as error:
                raise SettingsError(str(error)) from error
            data['clipboard'] = validated
            self.preferences.save(data)
        notify_clipboard_picker('reload-settings')
        return validated

    def shortcut_change(self, identity, modifiers, key):
        from settings_shortcuts import validate_chord
        try:
            validate_chord(self.preferences.repo, identity, modifiers, key)
        except ValueError as error:
            raise SettingsError(str(error)) from error
        self.write_shortcuts({identity: (modifiers, key)})

    def write_shortcuts(self, changes):
        from settings_shortcuts import replace_chords
        repo = self.preferences.repo
        hypr = kanso_paths.hypr_dir(repo=repo) if kanso_paths is not None else (repo / 'hypr/.config/hypr')
        path = hypr / 'hyprland.lua'
        shell = hypr / 'hyprshell.toml'
        before, shell_before = path.read_text(), shell.read_text()
        updated = replace_chords(repo, changes)
        shell_updated = shell_before
        if 'hyprshell-switch' in changes:
            modifiers, key = changes['hyprshell-switch']
            start = shell_updated.index('[windows.switch]')
            section = shell_updated[start:]
            section = re.sub(r'^modifier\s*=.*$', 'modifier = ' + json.dumps(modifiers.lower()), section, count=1, flags=re.M)
            section = re.sub(r'^key\s*=.*$', 'key = ' + json.dumps(key), section, count=1, flags=re.M)
            shell_updated = shell_updated[:start] + section
        descriptor, temporary = tempfile.mkstemp(prefix='.shortcut-check-', suffix='.lua', dir=path.parent)
        try:
            with os.fdopen(descriptor, 'w') as handle:
                handle.write(updated)
            run('Hyprland', '--verify-config', '--config', temporary)
        finally:
            os.unlink(temporary)
        try:
            atomic_write(path, updated)
            atomic_write(shell, shell_updated)
            run('hyprctl', 'reload')
            errors = run('hyprctl', 'configerrors')
            if errors:
                raise SettingsError('Hyprland rejected the shortcut. The previous shortcut has been restored.')
        except Exception:
            atomic_write(path, before)
            atomic_write(shell, shell_before)
            run('hyprctl', 'reload')
            raise

    def reset_keyboard(self):
        defaults_path = (
            kanso_paths.shortcuts_defaults_file(repo=self.preferences.repo)
            if kanso_paths is not None
            else (self.preferences.repo / 'settings/shortcuts-defaults.json')
        )
        defaults = json.loads(defaults_path.read_text())
        self.write_shortcuts(defaults)
        self.preferences.reset_input()
        from clipboard_store import notify_clipboard_picker
        notify_clipboard_picker('reload-settings')

    def pointer_change(self, speed=None, acceleration=None):
        with self.preferences.transaction():
            data = self.preferences.read()
            pointer = data.get('pointer', {'speed': 100, 'acceleration': False}).copy()
            if speed is not None:
                if type(speed) is not int or not 5 <= speed <= 200:
                    raise SettingsError('Choose a pointer speed from 5% to 200%.')
                pointer['speed'] = speed
            if acceleration is not None:
                pointer['acceleration'] = bool(acceleration)
            # libinput custom curves are output velocities at evenly spaced input
            # velocities. A line through zero gives flat gain, beyond its native cap.
            gain = 2 * pointer['speed'] / 100
            points = [gain * .65, gain * 2, gain * 3.9] if pointer['acceleration'] else [gain]
            profile = 'custom 1 0 ' + ' '.join(f'{point:g}' for point in points)
            result = run('hyprctl', 'eval', config_call({'input:accel_profile': profile}))
            if result != 'ok':
                raise SettingsError(result or 'This device did not accept the speed curve.')
            data['pointer'] = pointer
            data.setdefault('hyprland', {})['input:accel_profile'] = profile
            self.preferences.save(data)

    _system_bus = None

    @classmethod
    def _power_profiles_dbus(cls):
        from gi.repository import Gio, GLib
        if cls._system_bus is None:
            try:
                cls._system_bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            except GLib.Error:
                return None
        for name, path, iface in (
            ('org.freedesktop.UPower.PowerProfiles', '/org/freedesktop/UPower/PowerProfiles', 'org.freedesktop.UPower.PowerProfiles'),
            ('net.hadess.PowerProfiles', '/net/hadess/PowerProfiles', 'net.hadess.PowerProfiles'),
        ):
            try:
                props = cls._system_bus.call_sync(
                    name, path, 'org.freedesktop.DBus.Properties', 'GetAll',
                    GLib.Variant('(s)', (iface,)), GLib.VariantType('(a{sv})'),
                    Gio.DBusCallFlags.NONE, 1000, None,
                ).unpack()[0]
                active = str(props.get('ActiveProfile') or '')
                available = {str(item.get('Profile')) for item in props.get('Profiles', []) if isinstance(item, dict)}
                profiles = [p for p in ('power-saver', 'balanced', 'performance') if p in available]
                if active and profiles:
                    return active, profiles
            except Exception:
                continue
        return None

    def power(self, include_hibernate: bool = True) -> dict:
        dbus_profiles = self._power_profiles_dbus() if run is globals().get('run') else None
        if dbus_profiles is not None:
            current, profiles = dbus_profiles
        else:
            try:
                current = run('powerprofilesctl', 'get')
                listing = run('powerprofilesctl', 'list')
                profiles = [name for name in ('power-saver', 'balanced', 'performance')
                            if re.search(rf'\b{re.escape(name)}:', listing)]
            except SettingsError:
                current, profiles = '', []
        from shell_status import batteries as read_batteries
        from power_policy import (
            POWER_DEFAULTS,
            THERMAL_DEFAULTS,
            ULTRA_POWER_SAVER,
            detect_ac_online,
            detect_power_tuning_status,
            detect_profile_daemon,
            detect_sleep_modes,
            detect_wakeup_triggers,
            discover_batteries,
            is_ultra_power_saver_active,
            read_boost_state,
            read_temperatures,
            validate_power,
            validate_thermal,
        )
        if 'power-saver' in profiles:
            profiles = [ULTRA_POWER_SAVER, *profiles]
            if current == 'power-saver' and is_ultra_power_saver_active():
                current = ULTRA_POWER_SAVER
        batteries = read_batteries()
        battery_telemetry = discover_batteries() if batteries else []
        charging = self.charging(batteries)
        can_hibernate = False
        if include_hibernate:
            try:
                if run is globals().get('run'):
                    from gi.repository import Gio, GLib
                    if self._system_bus is None:
                        self.__class__._system_bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
                    reply = self._system_bus.call_sync(
                        'org.freedesktop.login1', '/org/freedesktop/login1',
                        'org.freedesktop.login1.Manager', 'CanHibernate',
                        None, GLib.VariantType('(s)'), Gio.DBusCallFlags.NONE, 1000, None,
                    ).unpack()[0]
                    can_hibernate = reply in {'yes', 'challenge'}
                else:
                    can_hibernate = run('busctl', 'call', 'org.freedesktop.login1', '/org/freedesktop/login1',
                                        'org.freedesktop.login1.Manager', 'CanHibernate') in {'s "yes"', 's "challenge"'}
            except Exception:
                can_hibernate = False
        prefs = self.preferences.read()
        try:
            from shell_preferences import validate as validate_shell
            keep_awake_lid = bool(validate_shell(prefs.get('shell', {}))['keep_awake_lid'])
        except Exception:
            keep_awake_lid = False
        try:
            power_policy = validate_power(prefs.get('power', {}))
        except ValueError:
            power_policy = dict(POWER_DEFAULTS)
        try:
            thermal = validate_thermal(prefs.get('thermal', {}))
        except ValueError:
            thermal = dict(THERMAL_DEFAULTS)
        runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
        thermal_live = {}
        try:
            raw_live = json.loads((runtime / 'kanso-thermal-state.json').read_text(encoding='utf-8'))
            if isinstance(raw_live, dict):
                thermal_live = raw_live
        except (OSError, ValueError):
            thermal_live = {}
        wakeups = detect_wakeup_triggers()
        usb_wakeup_enabled = sum(1 for item in wakeups if item['is_usb'] and item['enabled'])
        return {
            'current': current,
            'profiles': profiles,
            'batteries': batteries,
            'battery_telemetry': battery_telemetry,
            'charging': charging,
            'can_hibernate': can_hibernate,
            'idle': prefs.get('idle', {'lock': 300, 'screen': 600, 'sleep': 1800}),
            'form_factor': 'laptop' if batteries else 'desktop',
            'ac_online': detect_ac_online(),
            'power_policy': power_policy,
            'thermal': thermal,
            'temperatures': read_temperatures(),
            'thermal_live': thermal_live,
            'boost': read_boost_state(),
            'sleep_modes': detect_sleep_modes(),
            'keep_awake_lid': keep_awake_lid,
            'usb_wakeup_enabled': usb_wakeup_enabled,
            'power_tuning': detect_power_tuning_status(),
            'profile_daemon': detect_profile_daemon(),
        }

    def charging(self, batteries, power_root=None, platform_root=None):
        if not batteries:
            return None
        power_root = power_root if power_root is not None else Path('/sys/class/power_supply')
        platform_root = platform_root if platform_root is not None else Path('/sys/bus/platform/drivers/ideapad_acpi')
        ordered_names = [candidate for candidate in ('BAT0', 'BAT1') if any(item.get('name') == candidate for item in batteries)]
        ordered_names += [item['name'] for item in batteries if item.get('name') and item['name'] not in ordered_names]
        name = None
        cap_mode = 'none'
        for candidate in ordered_names:
            path = power_root / candidate
            if (any((path / key).is_file() for key in ('charge_control_start_threshold', 'charge_start_threshold'))
                    and any((path / key).is_file() for key in ('charge_control_end_threshold', 'charge_stop_threshold'))):
                name = candidate
                cap_mode = 'start_end'
                break
        if name is None:
            for candidate in ordered_names:
                path = power_root / candidate
                if any((path / key).is_file() for key in ('charge_control_end_threshold', 'charge_stop_threshold')):
                    name = candidate
                    cap_mode = 'end_only'
                    break
        conservation_path = None
        conservation_enabled = None
        if cap_mode == 'none' and platform_root.is_dir():
            for entry in sorted(platform_root.iterdir()):
                cand = entry / 'conservation_mode'
                if cand.is_file():
                    conservation_path = cand
                    try:
                        conservation_enabled = int(cand.read_text().strip()) == 1
                    except (OSError, ValueError):
                        conservation_enabled = False
                    cap_mode = 'conservation'
                    name = ordered_names[0] if ordered_names else None
                    break
        battery = power_root / name if name else None
        def threshold(names):
            if battery is None:
                return None
            for key in names:
                try:
                    value = int((battery / key).read_text().strip())
                    if 0 <= value <= 100:
                        return value
                except (OSError, ValueError):
                    continue
            return None
        start = threshold(('charge_control_start_threshold', 'charge_start_threshold')) if cap_mode == 'start_end' else None
        end = threshold(('charge_control_end_threshold', 'charge_stop_threshold')) if cap_mode in {'start_end', 'end_only'} else None
        prefs = self.preferences.read().get('charging', {'smart': True, 'limit': 100})
        helper = Path('/usr/lib/kanso/libexec/battery-mode-root')
        try:
            source = helper.read_text()
            if cap_mode == 'start_end':
                supports_target = (name == 'BAT0' or 'Battery discovery v1' in source
                                   or 'ordered_batteries()' in source)
            elif cap_mode == 'end_only':
                supports_target = 'end_only' in source
            elif cap_mode == 'conservation':
                supports_target = 'conservation' in source
            else:
                supports_target = False
            ready = (cap_mode != 'none' and 'manual:*' in source and supports_target
                     and run('systemctl', 'is-active', 'battery-mode.service') == 'active')
        except (OSError, SettingsError):
            ready = False
        try:
            emergency = run(str(self._script('device_mode.sh')), 'emergency') == 'yes'
        except SettingsError:
            emergency = False
        if cap_mode == 'start_end':
            supported = start is not None and end is not None and start <= end
        elif cap_mode == 'end_only':
            supported = end is not None
        elif cap_mode == 'conservation':
            supported = conservation_path is not None
        else:
            supported = False
        selected = next((item for item in batteries if item.get('name') == name), None)
        detail = selected.get('status', '') if selected else ''
        charging = detail.casefold() == 'charging'
        compact_detail = None
        # The start threshold applies only when initiating a new charge cycle.
        if supported and selected and 'capacity' in selected and detail.casefold() == 'not charging':
            connected = False
            for supply in power_root.glob('*'):
                try:
                    if ((supply / 'type').read_text().strip() != 'Battery'
                            and (supply / 'online').read_text().strip() == '1'):
                        connected = True
                        break
                except OSError:
                    continue
            if connected:
                capacity = selected['capacity']
                if cap_mode == 'conservation' and conservation_enabled:
                    detail = 'Plugged in · conservation mode active'
                    compact_detail = 'Plugged in · conservation'
                elif end is not None and capacity >= end:
                    detail = 'Plugged in · at charge limit'
                elif start is not None and capacity >= start:
                    detail = f'Plugged in · waiting to drop below {start}%'
                    compact_detail = 'Plugged in · waiting'
                else:
                    detail = 'Plugged in · not charging'

        return {**prefs, 'battery': name, 'mode': cap_mode, 'supported': supported,
                'ready': ready, 'start': start, 'end': end, 'emergency': emergency,
                'conservation_enabled': conservation_enabled,
                'charging': charging, 'detail': detail, 'compact_detail': compact_detail or detail,
                'policy': 'smart' if prefs['smart'] else 'fixed',
                'options': [('smart', 'Smart charging'), ('fixed', 'Fixed limit')]}

    def charging_mode_change(self, mode):
        if mode not in {'smart', 'fixed'}:
            raise SettingsError('Choose an available charging mode.')
        self.charging_change(smart=mode == 'smart')

    def charging_setup(self):
        run(*self._pkexec('battery_mode_setup.sh', 'apply'), timeout=120)
        self.restart_charging_controller()

    def restart_charging_controller(self):
        # Refresh the user controller too: a running shell has already loaded
        # its old functions. Match its exact script argument, never a broad kill.
        import signal
        import time
        script = self._script('battery_mode_controller.sh')
        if kanso_paths is None or kanso_paths.is_checkout(REPO):
            installed = Path.home() / '.local/share/kanso/source/scripts/battery_mode_controller.sh'
            if installed.exists() and installed.resolve() == script.resolve():
                script = installed
        stopped = []
        for process in Path('/proc').glob('[0-9]*'):
            try:
                if process.stat().st_uid != os.getuid():
                    continue
                arguments = (process / 'cmdline').read_bytes().split(b'\0')
                if charging_controller_process(arguments, script):
                    pid = int(process.name)
                    os.kill(pid, signal.SIGTERM)
                    stopped.append(process)
            except (OSError, ValueError):
                continue
        for _ in range(20):
            if not any(process.exists() for process in stopped):
                break
            time.sleep(.05)
        # A shell child can retain the flock briefly after its parent exits.
        # Wait for that lock instead of silently starting a controller that exits.
        import fcntl
        runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
        with (runtime / 'battery-mode.lock').open('a') as handle:
            deadline = time.monotonic() + 10
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(handle, fcntl.LOCK_UN)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise SettingsError('The charging controller is still shutting down. Try again.')
                    time.sleep(.1)
        subprocess.Popen([str(script)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def charging_change(self, smart=None, limit=None):
        from shell_status import batteries as read_batteries

        if limit is not None and (type(limit) is not int or not 40 <= limit <= 100):
            raise SettingsError('Choose a charge limit from 40% to 100%.')
        with self.preferences.transaction():
            batteries = read_batteries()
            status = self.charging(batteries)
            if not status or not status['supported'] or not status['ready']:
                raise SettingsError('Enable charge controls before changing the limit.')
            data = self.preferences.read()
            prefs = data['charging']
            if smart is not None:
                prefs['smart'] = bool(smart)
            if limit is not None:
                prefs['limit'] = limit
            request = run(str(self._script('device_mode.sh')), 'request',
                          'true' if prefs['smart'] else 'false', str(prefs['limit']))
            runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
            path = Path(os.environ.get('DOTFILES_BATTERY_MODE_STATE_FILE') or runtime / 'battery-mode.state')
            try:
                previous = path.read_text()
            except FileNotFoundError:
                previous = None
            atomic_write(path, request + '\n')
            try:
                self._wait_for_charge_limit(batteries, request)
                self.preferences.save(data)
            except (OSError, SettingsError):
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write(path, previous)
                raise

    def _wait_for_charge_limit(self, batteries, request):
        # The root service remains the only threshold writer.
        if request == 'emergency':
            return
        if request in {'conservation:0', 'conservation:1'}:
            expected = request.endswith(':1')
            for _ in range(30):
                current = self.charging(batteries)
                if current and current.get('conservation_enabled') is expected:
                    return
                time.sleep(.1)
            raise SettingsError('The battery did not apply conservation mode.')
        start, end = map(int, request.split(':')[1:])
        for _ in range(30):
            current = self.charging(batteries)
            if current:
                if current.get('mode') == 'end_only':
                    if current.get('end') == end:
                        return
                elif (current.get('start'), current.get('end')) == (start, end):
                    return
            time.sleep(.1)
        raise SettingsError('The battery did not apply the requested charging limits.')

    def conservation_mode_change(self, enabled: bool) -> None:
        from shell_status import batteries as read_batteries
        batteries = read_batteries()
        status = self.charging(batteries)
        if not status or status.get('mode') != 'conservation' or not status['ready']:
            raise SettingsError('Enable charge controls before changing conservation mode.')
        runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
        path = Path(os.environ.get('DOTFILES_BATTERY_MODE_STATE_FILE') or runtime / 'battery-mode.state')
        request = 'conservation:1' if enabled else 'conservation:0'
        atomic_write(path, request + '\n')
        self._wait_for_charge_limit(batteries, request)

    def power_profile(self, value: str) -> None:
        from power_policy import (
            ULTRA_POWER_SAVER,
            is_ultra_power_saver_active,
            set_boost_enabled,
            set_power_profile_dbus,
            set_ultra_power_saver_flag,
        )
        if value not in {ULTRA_POWER_SAVER, 'power-saver', 'balanced', 'performance'}:
            raise SettingsError('Unsupported power profile.')
        if value == ULTRA_POWER_SAVER:
            applied = set_power_profile_dbus('power-saver') if run is globals().get('run') else False
            if not applied:
                run('powerprofilesctl', 'set', 'power-saver')
            set_boost_enabled(False)
            set_ultra_power_saver_flag(True)
            self.record('power_profile', 'power-saver')
            return
        was_ultra = is_ultra_power_saver_active()
        set_ultra_power_saver_flag(False)
        applied = set_power_profile_dbus(value) if run is globals().get('run') else False
        if not applied:
            run('powerprofilesctl', 'set', value)
        if was_ultra:
            set_boost_enabled(True)
        self.record('power_profile', value)

    def tuned_migrate(self) -> None:
        run(*self._pkexec('power_tuning_setup.sh', 'migrate-tuned'), timeout=180)

    def power_policy_change(self, **updates) -> None:
        from power_policy import validate_power
        with self.preferences.transaction():
            data = self.preferences.read()
            current = dict(data.get('power', {}))
            for legacy_key, list_key in (
                ('lower_refresh_on_battery', 'lower_refresh_profiles'),
            ):
                if legacy_key in updates and list_key not in updates:
                    current.pop(list_key, None)
            merged = {**current, **updates}
            try:
                validated = validate_power(merged)
            except ValueError as error:
                raise SettingsError(str(error)) from error
            data['power'] = validated
            self.preferences.save(data)

    def battery_idle_change(self, key: str, value: int) -> None:
        from power_policy import IDLE_KEYS, validate_power
        if key not in IDLE_KEYS or type(value) is not int or not 0 <= value <= 86400:
            raise SettingsError('Invalid battery sleep timeout.')
        with self.preferences.transaction():
            data = self.preferences.read()
            power = validate_power(data.get('power', {}))
            power['battery_idle'][key] = value
            if value and key in {'sleep', 'hibernate'}:
                power['battery_idle']['hibernate' if key == 'sleep' else 'sleep'] = 0
            data['power'] = power
            self.preferences.save(data)

    def thermal_change(self, **updates) -> None:
        from power_policy import validate_thermal
        with self.preferences.transaction():
            data = self.preferences.read()
            current = data.get('thermal', {})
            try:
                validated = validate_thermal({**current, **updates})
            except ValueError as error:
                raise SettingsError(str(error)) from error
            data['thermal'] = validated
            self.preferences.save(data)

    def sleep_mode_change(self, mode: str) -> None:
        if mode not in {'auto', 's2idle', 'deep'}:
            raise SettingsError('Choose an available sleep mode.')
        run(*self._pkexec('sleep_setup.sh', 'set-sleep-mode', mode), timeout=60)

    def hibernate_setup(self, enable: bool = True, delay_min: int | None = None) -> None:
        if enable:
            args = ['enable-hibernate']
            if delay_min is not None:
                args += ['--delay', str(int(delay_min))]
            run(*self._pkexec('sleep_setup.sh', *args), timeout=180)
        else:
            run(*self._pkexec('sleep_setup.sh', 'disable-hibernate'), timeout=60)

    def hibernate_delay_change(self, minutes: int) -> None:
        if type(minutes) is not int or not 5 <= minutes <= 720:
            raise SettingsError('Choose a hibernation delay from 5 to 720 minutes.')
        run(*self._pkexec('sleep_setup.sh', 'set-hibernate-delay', str(minutes)), timeout=60)
        self.power_policy_change(hibernate_delay_min=minutes)

    def usb_wakeup_hygiene(self) -> None:
        run(*self._pkexec('sleep_setup.sh', 'disable-usb-wakeup'), timeout=60)

    def power_tuning_setup(self, enable: bool = True) -> None:
        action = 'apply' if enable else 'rollback'
        run(*self._pkexec('power_tuning_setup.sh', action), timeout=90)

    def notifications(self) -> dict:
        if not self.glass_notification_service():
            raise SettingsError('The desktop notification service is not running.')
        values = json.loads(run('busctl', '--user', '--json=short', 'call',
            'org.kanso_os.Shell', '/org/kanso_os/Shell',
            'org.kanso_os.Shell', 'GetState'))['data']
        return {'dnd': values[0], 'duration': values[1]}

    @staticmethod
    def glass_notification_service() -> bool:
        try:
            result = json.loads(run('busctl', '--user', '--json=short', 'call',
                'org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                'NameHasOwner', 's', 'org.kanso_os.Shell'))
            return result.get('data') == [True]
        except (SettingsError, ValueError):
            return False

    def dnd_change(self, enabled: bool) -> None:
        if self.notifications()['dnd'] != enabled:
            run('busctl', '--user', 'call', 'org.kanso_os.Shell',
                '/org/kanso_os/Shell', 'org.kanso_os.Shell',
                'SetDnd', 'b', 'true' if enabled else 'false')
        if self.notifications()['dnd'] != enabled:
            raise SettingsError('The notification service could not change Do Not Disturb.')

    def notification_duration(self, value: int) -> None:
        try:
            value = int(value)
        except (TypeError, ValueError, OverflowError):
            raise SettingsError('Choose a notification duration between 1 and 30 seconds.') from None
        if not 1000 <= value <= 30000:
            raise SettingsError('Choose a notification duration between 1 and 30 seconds.')
        if not self.glass_notification_service():
            raise SettingsError('The desktop notification service is not running.')
        run('busctl', '--user', 'call', 'org.kanso_os.Shell',
            '/org/kanso_os/Shell', 'org.kanso_os.Shell',
            'SetDuration', 'u', str(value))
        with self.preferences.transaction():
            data = self.preferences.read()
            data.setdefault('shell', {})['notification_duration'] = value
            self.preferences.save(data)

    def applications(self) -> dict:
        from gi.repository import Gio
        groups = [
            ('Web browser', 'x-scheme-handler/https', ()),
            ('Email', 'x-scheme-handler/mailto', ()),
            ('File manager', 'inode/directory', ()),
            ('Markdown (.md)', 'text/markdown', ('text/x-markdown', 'text/plain')),
            ('Text files', 'text/plain', ()),
            ('PDF documents', 'application/pdf', ()),
            ('Images', 'image/png', ()),
            ('Video', 'video/mp4', ()),
            ('Music', 'audio/mpeg', ()),
            ('Archives', 'application/zip', ()),
        ]
        result = []
        for name, mime, extra_mimes in groups:
            apps, seen = [], set()
            for candidate_mime in (mime, *extra_mimes):
                for app in Gio.AppInfo.get_all_for_type(candidate_mime):
                    app_id = app.get_id()
                    if app.should_show() and app_id not in seen:
                        seen.add(app_id)
                        apps.append(app)
            result.append({
                'name': name,
                'mime': mime,
                'apps': apps,
                'default': Gio.AppInfo.get_default_for_type(mime, False),
            })
        return {'groups': result}

    def default_application(self, app, mime: str) -> None:
        if not app.set_as_default_for_type(mime):
            raise SettingsError('Could not change the default application.')
        related = {
            'x-scheme-handler/https': ('x-scheme-handler/http',),
            'text/markdown': ('text/x-markdown',),
            'image/png': ('image/jpeg', 'image/webp', 'image/gif', 'image/avif'),
            'video/mp4': ('video/x-matroska', 'video/webm', 'video/quicktime'),
            'audio/mpeg': ('audio/flac', 'audio/ogg', 'audio/wav', 'audio/mp4'),
        }
        for extra in related.get(mime, ()):
            app.set_as_default_for_type(extra)

    def profile_picture_path(self) -> Path:
        return self.state / 'profile-picture.png'

    def _refresh_hyprlock(self) -> None:
        appearance = self.preferences.read().get('appearance', {})
        theme_file = self.state / 'active-theme'
        mode_file = self.state / 'appearance-mode'
        theme = theme_file.read_text().strip() if theme_file.is_file() else appearance.get('theme', '')
        mode = mode_file.read_text().strip() if mode_file.is_file() else appearance.get('mode', 'dark')
        if not theme or mode not in {'light', 'dark'}:
            return
        from theme_engine import theme_directory
        import render_hyprlock
        try:
            palette_name = 'palette-light.toml' if mode == 'light' else 'palette.toml'
            toml_path = theme_directory(theme, state=self.state, repo=self.preferences.repo) / palette_name
        except ValueError:
            return
        if not toml_path.is_file():
            return
        avatar = self.profile_picture_path()
        rendered = render_hyprlock.render(toml_path, mode, avatar, state_dir=self.state)
        self.state.mkdir(parents=True, exist_ok=True)
        atomic_write(self.state / 'hyprlock.conf', rendered)

    def set_profile_picture(self, source: str) -> str:
        from PIL import Image, ImageOps, UnidentifiedImageError
        try:
            candidate = Path(source).expanduser().resolve(strict=True)
        except OSError as exc:
            raise SettingsError('Choose an existing image file for your profile picture.') from exc
        if not candidate.is_file():
            raise SettingsError('Choose a regular image file for your profile picture.')
        self.state.mkdir(parents=True, exist_ok=True)
        destination = self.profile_picture_path()
        descriptor, temp_name = tempfile.mkstemp(prefix='.profile-picture-', suffix='.png', dir=self.state)
        os.close(descriptor)
        try:
            with Image.open(candidate) as img:
                prepared = ImageOps.exif_transpose(img).convert('RGBA')
                squared = ImageOps.fit(prepared, (512, 512), method=Image.Resampling.LANCZOS)
                squared.save(temp_name, format='PNG')
            os.replace(temp_name, destination)
        except (OSError, ValueError, UnidentifiedImageError) as exc:
            Path(temp_name).unlink(missing_ok=True)
            raise SettingsError('Choose a supported image file (PNG, JPG, or WebP).') from exc
        self._refresh_hyprlock()
        return str(destination)

    def clear_profile_picture(self) -> None:
        self.profile_picture_path().unlink(missing_ok=True)
        self._refresh_hyprlock()

    def about(self) -> dict:
        import platform
        from project_metadata import version
        release = {}
        for line in Path('/etc/os-release').read_text().splitlines():
            if '=' in line:
                key, value = line.split('=', 1)
                release[key] = value.strip('"')
        total_memory = next((int(line.split()[1]) * 1024 for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemTotal:')), 0)
        cpu = next((line.split(':', 1)[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines() if line.startswith('model name')), platform.machine())
        usage = shutil.disk_usage(Path.home())
        avatar = self.profile_picture_path()
        return {'os': release.get('PRETTY_NAME', 'Linux'), 'kernel': platform.release(), 'cpu': cpu,
                'memory': f'{total_memory / 1024**3:.1f} GB', 'storage': f'{usage.free / 1024**3:.1f} GB available of {usage.total / 1024**3:.1f} GB',
                'storage_used_fraction': (usage.total - usage.free) / usage.total if usage.total else 0.0,
                'profile_picture': str(avatar) if avatar.is_file() else '',
                'hostname': platform.node(), 'desktop_version': version(self.preferences.repo)}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument('--initialize', action='store_true')
    operation.add_argument('--charging-state', action='store_true')
    operation.add_argument('--charging-mode', choices=['smart', 'fixed'])
    args = parser.parse_args()
    try:
        if args.initialize:
            Preferences().initialize()
        elif args.charging_state:
            from shell_status import batteries
            print(json.dumps(Backend().charging(batteries())))
        elif args.charging_mode:
            Backend().charging_mode_change(args.charging_mode)
    except (OSError, SettingsError) as error:
        parser.exit(1, f'{error}\n')
