#!/usr/bin/env python3
"""Standalone native desktop application window for the local OpenClaw dashboard."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

try:
    import gi

    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    gi.require_version('WebKit2', '4.1')
    from gi.repository import Gdk, Gio, GLib, Gtk, WebKit2
except (ImportError, ValueError):
    Gdk = Gio = GLib = Gtk = WebKit2 = None

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import openclaw_runtime  # noqa: E402

APP_ID = 'ai.openclaw.Desktop'
DEFAULT_PALETTE = {
    'bg': '#0c1828',
    'surface': '#13263d',
    'elevated': '#1d3654',
    'fg': '#eef6ff',
    'fg-muted': '#96b4cf',
    'primary': '#62d6f5',
}


def _load_theme_palette() -> dict[str, str]:
    path = Path.home() / '.local/state/kanso/gtk-apps-theme.json'
    palette = dict(DEFAULT_PALETTE)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return palette
    if isinstance(data, dict):
        for key in DEFAULT_PALETTE:
            val = data.get(key)
            if isinstance(val, str) and val.startswith('#') and len(val) in (7, 9):
                palette[key] = val[:7]
    return palette


def _is_loopback_url(uri: str, port: int) -> bool:
    try:
        parsed = urlparse(uri)
    except ValueError:
        return False
    if parsed.scheme in ('about', 'blob', 'data'):
        return True
    if parsed.scheme not in ('http', 'https', 'ws', 'wss'):
        return False
    host = (parsed.hostname or '').lower()
    if host not in ('127.0.0.1', 'localhost', '::1'):
        return False
    return parsed.port in (None, port)


def _open_external(uri: str) -> None:
    if not uri or not uri.startswith(('http://', 'https://')):
        return
    try:
        from desktop_launch import launch
        opener = 'xdg-open' if shutil.which('xdg-open') else 'gio'
        argv = ['xdg-open', uri] if opener == 'xdg-open' else ['gio', 'open', uri]
        launch(argv)
    except Exception:
        pass


def _open_companion_settings() -> None:
    try:
        from desktop_launch import launch
        import kanso_paths
        script = kanso_paths.script_path('desktop_menu.sh', repo=openclaw_runtime.REPO)
        launch(['bash', str(script), '--page', 'companion'])
    except Exception:
        pass


def _ensure_private_dir(path: Path) -> Path:
    if path.is_symlink():
        raise RuntimeError(f'Refusing symlink path: {path}')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


def _webview_data_dirs() -> tuple[Path, Path]:
    root = _ensure_private_dir(openclaw_runtime.state_root() / 'webview')
    data_dir = _ensure_private_dir(root / 'data')
    cache_dir = _ensure_private_dir(root / 'cache')
    return data_dir, cache_dir


_APP_BASE = Gtk.Application if Gtk is not None else object


class OpenClawApp(_APP_BASE):
    def __init__(self) -> None:
        if Gtk is None or WebKit2 is None:
            raise RuntimeError('GTK 3 and WebKit2 4.1 are required to run OpenClawApp.')
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE | Gio.ApplicationFlags.ALLOW_REPLACEMENT,
        )
        self.window: Gtk.ApplicationWindow | None = None
        self.stack: Gtk.Stack | None = None
        self.header: Gtk.HeaderBar | None = None
        self.webview: WebKit2.WebView | None = None
        self.loading_spinner: Gtk.Spinner | None = None
        self.loading_label: Gtk.Label | None = None
        self.error_detail: Gtk.Label | None = None
        self.palette = _load_theme_palette()
        self.port = openclaw_runtime.DEFAULT_PORT
        self.session_key: str | None = None
        self.show_sidebar: bool = False
        self._needs_navigate: bool = False
        self.current_url: str = ''
        self._booting = False

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        argv = list(command_line.get_arguments())[1:]
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument('--session', default=None)
        parser.add_argument('--sidebar', action='store_true')
        parsed, _ = parser.parse_known_args(argv)
        if parsed.session:
            self.session_key = parsed.session
            self.show_sidebar = False
            self._needs_navigate = True
        elif parsed.sidebar:
            self.session_key = None
            self.show_sidebar = True
            self._needs_navigate = True
        self.activate()
        return 0

    def _install_css(self) -> None:
        p = self.palette
        css = f'''
        window.openclaw-app {{
            background-color: {p['bg']};
            color: {p['fg']};
        }}
        window.openclaw-app headerbar {{
            background-color: {p['surface']};
            background-image: none;
            color: {p['fg']};
            border-bottom: 1px solid alpha({p['primary']}, 0.22);
            box-shadow: none;
        }}
        window.openclaw-app headerbar .title {{
            font-weight: 700;
            color: {p['fg']};
        }}
        window.openclaw-app headerbar .subtitle {{
            font-size: 11px;
            color: {p['fg-muted']};
        }}
        window.openclaw-app headerbar button {{
            background-color: transparent;
            background-image: none;
            border: 1px solid transparent;
            border-radius: 8px;
            color: {p['fg']};
            box-shadow: none;
            padding: 4px 8px;
        }}
        window.openclaw-app headerbar button:hover {{
            background-color: alpha({p['primary']}, 0.16);
            border-color: alpha({p['primary']}, 0.28);
        }}
        .openclaw-status-page {{
            background-color: {p['bg']};
            color: {p['fg']};
        }}
        .openclaw-status-title {{
            font-size: 20px;
            font-weight: 700;
            color: {p['fg']};
        }}
        .openclaw-status-detail {{
            font-size: 13px;
            color: {p['fg-muted']};
        }}
        .openclaw-primary-btn {{
            background-color: {p['primary']};
            background-image: none;
            color: {p['bg']};
            border: none;
            border-radius: 999px;
            padding: 8px 18px;
            font-weight: 700;
            box-shadow: none;
        }}
        .openclaw-secondary-btn {{
            background-color: {p['elevated']};
            background-image: none;
            color: {p['fg']};
            border: 1px solid alpha({p['primary']}, 0.30);
            border-radius: 999px;
            padding: 8px 18px;
            box-shadow: none;
        }}
        '''
        provider = Gtk.CssProvider()
        provider.load_from_data(css.encode('utf-8'))
        screen = Gdk.Screen.get_default()
        if screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                screen,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

    def _build_window(self) -> None:
        self._install_css()
        settings = Gtk.Settings.get_default()
        if settings is not None:
            light = sum(int(self.palette['fg'][i:i + 2], 16) for i in (1, 3, 5)) < 380
            settings.set_property('gtk-application-prefer-dark-theme', not light)

        win = Gtk.ApplicationWindow(application=self)
        win.set_title('OpenClaw')
        win.set_icon_name('openclaw')
        icon_candidates = [
            Path.home() / '.local/share/icons/hicolor/256x256/apps/openclaw.png',
            Path.home() / '.local/share/icons/hicolor/scalable/apps/openclaw.svg',
        ]
        try:
            pkg = openclaw_runtime.installed_entrypoint().parent
            icon_candidates.extend([
                pkg / 'dist/control-ui/apple-touch-icon.png',
                pkg / 'dist/control-ui/favicon.svg',
            ])
        except Exception:
            pass
        for candidate in icon_candidates:
            if candidate.is_file():
                try:
                    win.set_icon_from_file(str(candidate))
                    break
                except GLib.Error:
                    pass
        win.set_default_size(1240, 820)
        win.set_size_request(640, 480)
        win.set_position(Gtk.WindowPosition.CENTER)
        win.get_style_context().add_class('openclaw-app')

        header = Gtk.HeaderBar()
        header.set_show_close_button(False)
        header.set_title('OpenClaw')

        back_btn = Gtk.Button.new_from_icon_name('go-previous-symbolic', Gtk.IconSize.BUTTON)
        back_btn.set_tooltip_text('Back')
        back_btn.connect('clicked', lambda *_: self.webview.go_back() if self.webview and self.webview.can_go_back() else None)
        header.pack_start(back_btn)

        reload_btn = Gtk.Button.new_from_icon_name('view-refresh-symbolic', Gtk.IconSize.BUTTON)
        reload_btn.set_tooltip_text('Reload (Ctrl+R)')
        reload_btn.connect('clicked', lambda *_: self._reload_or_boot())
        header.pack_start(reload_btn)

        settings_btn = Gtk.Button.new_from_icon_name('emblem-system-symbolic', Gtk.IconSize.BUTTON)
        settings_btn.set_tooltip_text('Companion settings')
        settings_btn.connect('clicked', lambda *_: _open_companion_settings())
        header.pack_end(settings_btn)

        browser_btn = Gtk.Button.new_from_icon_name('web-browser-symbolic', Gtk.IconSize.BUTTON)
        browser_btn.set_tooltip_text('Open in web browser')
        browser_btn.connect('clicked', lambda *_: _open_external(self.current_url) if self.current_url else None)
        header.pack_end(browser_btn)

        win.set_titlebar(header)
        self.header = header

        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        stack.set_transition_duration(180)
        self.stack = stack

        # Loading page
        loading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        loading_box.set_halign(Gtk.Align.CENTER)
        loading_box.set_valign(Gtk.Align.CENTER)
        loading_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        loading_wrap.get_style_context().add_class('openclaw-status-page')
        loading_wrap.pack_start(loading_box, True, True, 0)

        spinner = Gtk.Spinner()
        spinner.set_size_request(36, 36)
        spinner.start()
        self.loading_spinner = spinner
        loading_box.pack_start(spinner, False, False, 0)

        loading_label = Gtk.Label(label='Starting OpenClaw…')
        loading_label.get_style_context().add_class('openclaw-status-title')
        self.loading_label = loading_label
        loading_box.pack_start(loading_label, False, False, 0)

        sub_label = Gtk.Label(label='Connecting to your local private OpenClaw runtime.')
        sub_label.get_style_context().add_class('openclaw-status-detail')
        loading_box.pack_start(sub_label, False, False, 0)
        stack.add_named(loading_wrap, 'loading')

        # Error / setup page
        error_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        error_box.set_halign(Gtk.Align.CENTER)
        error_box.set_valign(Gtk.Align.CENTER)
        error_box.set_margin_start(32)
        error_box.set_margin_end(32)
        error_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        error_wrap.get_style_context().add_class('openclaw-status-page')
        error_wrap.pack_start(error_box, True, True, 0)

        err_title = Gtk.Label(label='OpenClaw needs attention')
        err_title.get_style_context().add_class('openclaw-status-title')
        error_box.pack_start(err_title, False, False, 0)

        err_detail = Gtk.Label(label='')
        err_detail.set_line_wrap(True)
        err_detail.set_max_width_chars(56)
        err_detail.set_justify(Gtk.Justification.CENTER)
        err_detail.get_style_context().add_class('openclaw-status-detail')
        self.error_detail = err_detail
        error_box.pack_start(err_detail, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions.set_halign(Gtk.Align.CENTER)
        retry_btn = Gtk.Button(label='Retry')
        retry_btn.get_style_context().add_class('openclaw-primary-btn')
        retry_btn.connect('clicked', lambda *_: self._boot_async())
        actions.pack_start(retry_btn, False, False, 0)

        cfg_btn = Gtk.Button(label='Open Companion Settings')
        cfg_btn.get_style_context().add_class('openclaw-secondary-btn')
        cfg_btn.connect('clicked', lambda *_: _open_companion_settings())
        actions.pack_start(cfg_btn, False, False, 0)
        error_box.pack_start(actions, False, False, 6)
        stack.add_named(error_wrap, 'error')

        # Embedded WebKit2 view with private persistent data
        data_dir, cache_dir = _webview_data_dirs()
        manager = WebKit2.WebsiteDataManager(
            base_data_directory=str(data_dir),
            base_cache_directory=str(cache_dir),
        )
        context = WebKit2.WebContext.new_with_website_data_manager(manager)
        webview = WebKit2.WebView.new_with_context(context)
        wk_settings = webview.get_settings()
        wk_settings.set_enable_javascript(True)
        wk_settings.set_enable_smooth_scrolling(True)
        wk_settings.set_enable_webgl(True)
        wk_settings.set_javascript_can_access_clipboard(True)
        wk_settings.set_enable_developer_extras(False)

        bg_rgba = Gdk.RGBA()
        if bg_rgba.parse(self.palette['bg']):
            webview.set_background_color(bg_rgba)

        webview.connect('decide-policy', self._on_decide_policy)
        webview.connect('create', self._on_create_window)
        webview.connect('load-changed', self._on_load_changed)
        webview.connect('load-failed', self._on_load_failed)
        self.webview = webview
        stack.add_named(webview, 'web')

        win.add(stack)
        win.connect('key-press-event', self._on_key_press)
        win.show_all()
        self.window = win

    def _on_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        key = event.keyval
        if (ctrl and key in (Gdk.KEY_r, Gdk.KEY_R)) or key == Gdk.KEY_F5:
            self._reload_or_boot()
            return True
        if ctrl and key in (Gdk.KEY_q, Gdk.KEY_Q):
            self.quit()
            return True
        if self.webview is not None and ctrl:
            if key in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
                self.webview.set_zoom_level(min(2.0, self.webview.get_zoom_level() + 0.1))
                return True
            if key in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
                self.webview.set_zoom_level(max(0.6, self.webview.get_zoom_level() - 0.1))
                return True
            if key in (Gdk.KEY_0, Gdk.KEY_KP_0):
                self.webview.set_zoom_level(1.0)
                return True
        return False

    def _on_decide_policy(
        self,
        _webview: WebKit2.WebView,
        decision: WebKit2.PolicyDecision,
        decision_type: WebKit2.PolicyDecisionType,
    ) -> bool:
        if decision_type in (
            WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
            WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION,
        ):
            nav = decision.get_navigation_action()
            uri = nav.get_request().get_uri() if nav and nav.get_request() else ''
            if uri and not _is_loopback_url(uri, self.port):
                _open_external(uri)
                decision.ignore()
                return True
        return False

    def _on_create_window(self, webview: WebKit2.WebView, navigation_action: WebKit2.NavigationAction):
        uri = navigation_action.get_request().get_uri() if navigation_action and navigation_action.get_request() else ''
        if uri:
            if _is_loopback_url(uri, self.port):
                webview.load_uri(uri)
            else:
                _open_external(uri)
        return None

    def _on_load_changed(self, webview: WebKit2.WebView, event: WebKit2.LoadEvent) -> None:
        if event in (WebKit2.LoadEvent.COMMITTED, WebKit2.LoadEvent.FINISHED) and self.stack is not None:
            self.stack.set_visible_child_name('web')
            if self.loading_spinner is not None:
                self.loading_spinner.stop()
        if event == WebKit2.LoadEvent.FINISHED and self.show_sidebar:
            self.show_sidebar = False
            js = (
                "setTimeout(() => {"
                "try {"
                "  const btn = document.querySelector("
                "    'button[aria-expanded=\"false\"][aria-label*=\"sidebar\" i], "
                "     button[aria-expanded=\"false\"][aria-label*=\"history\" i], "
                "     button[aria-expanded=\"false\"][aria-label*=\"navigation\" i], "
                "     button[data-sidebar-toggle][aria-expanded=\"false\"]'"
                "  );"
                "  if (btn) btn.click();"
                "} catch (_) {}"
                "}, 450);"
            )
            try:
                webview.run_javascript(js, None, None, None)
            except Exception:
                pass

    def _on_load_failed(
        self,
        _webview: WebKit2.WebView,
        _event: WebKit2.LoadEvent,
        _failing_uri: str,
        error: GLib.Error,
    ) -> bool:
        # Ignore cancelled navigations when switching sessions/reloading.
        if error and getattr(error, 'code', None) == 302:
            return True
        msg = error.message if error else 'Could not connect to the local OpenClaw Gateway.'
        self._show_error(msg)
        return True

    def _show_loading(self, text: str) -> None:
        if self.loading_label is not None:
            self.loading_label.set_text(text)
        if self.loading_spinner is not None:
            self.loading_spinner.start()
        if self.stack is not None:
            self.stack.set_visible_child_name('loading')

    def _show_error(self, message: str) -> None:
        if self.loading_spinner is not None:
            self.loading_spinner.stop()
        if self.error_detail is not None:
            self.error_detail.set_text(message)
        if self.stack is not None:
            self.stack.set_visible_child_name('error')

    def _reload_or_boot(self) -> None:
        if self.stack is not None and self.stack.get_visible_child_name() == 'web' and self.webview is not None:
            self.webview.reload()
        else:
            self._boot_async()

    def _boot_async(self) -> None:
        if self._booting:
            return
        self._booting = True
        self._show_loading('Starting OpenClaw…')
        session_key = self.session_key

        def worker() -> None:
            try:
                openclaw_runtime.installed_entrypoint()
                openclaw_runtime.ensure_user_service()
                openclaw_runtime.sync_config()
                port = openclaw_runtime.read_port()
                if not openclaw_runtime.probe_gateway(port, openclaw_runtime.read_gateway_token()):
                    GLib.idle_add(self._show_loading, 'Starting local OpenClaw service…')
                    openclaw_runtime.start_gateway(wait_ready=True)
                url = openclaw_runtime._dashboard_browser_url(session_key)
                GLib.idle_add(self._on_boot_ready, port, url)
            except Exception as err:
                GLib.idle_add(self._on_boot_error, str(err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_boot_ready(self, port: int, url: str) -> bool:
        self._booting = False
        self.port = port
        self.current_url = url
        if self.webview is not None:
            self.webview.load_uri(url)
        return False

    def _on_boot_error(self, message: str) -> bool:
        self._booting = False
        self._show_error(message)
        return False

    def do_activate(self) -> None:
        try:
            if self.window is None:
                self._build_window()
                self._boot_async()
            else:
                self.window.present()
                if (self.session_key or self._needs_navigate) and not self._booting:
                    self._needs_navigate = False
                    self._boot_async()
        except Exception:
            import traceback
            traceback.print_exc(file=sys.stderr)
            self.quit()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv if argv is None else ['openclaw_app.py', *argv]
    app = OpenClawApp()
    return int(app.run(args))


if __name__ == '__main__':
    raise SystemExit(main())
