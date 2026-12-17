"""kanso-welcome: onboarding state machine, marker lifecycle, live discovery.

Everything here exercises ``welcome_backend`` (display-free) plus the static
wiring (service, bin wrapper, desktop entry, ISO installer) — no GTK window
is opened.
"""
from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path

import welcome_backend as wb
from theme_engine import BUILTINS, RETIRED_THEMES, catalog

ROOT = Path(__file__).resolve().parents[1]


class FakePrefs:
    def __init__(self, previous="us", fail_codes=()):
        self.previous = previous
        self.fail_codes = set(fail_codes)
        self.calls: list[tuple[str, str]] = []

    def read(self):
        return {"hyprland": {"input:kb_layout": self.previous}}

    def input_change(self, key, value):
        self.calls.append((key, value))
        if value in self.fail_codes:
            raise RuntimeError("Hyprland rejected the layout")
        self.previous = value


class FakeDisplayBackend:
    def __init__(self):
        self.saved = None
        self.applied = None

    def display_rule(self, monitor, mode, scale, position, transform):
        return f"{monitor['name']},{mode},{position},{scale},transform,{transform}"

    def display_save_many(self, rules):
        self.saved = rules

    def display_apply_many(self, rules):
        self.applied = list(rules)


class StateMachineTests(unittest.TestCase):
    def test_navigation_and_visited_only_stepper(self):
        state = wb.OnboardingState()
        self.assertEqual(state.step, 1)
        self.assertFalse(state.go_back())
        self.assertFalse(state.go_to(3))  # unvisited steps are not clickable
        self.assertTrue(state.go_next())
        self.assertEqual(state.step, 2)
        self.assertTrue(state.go_to(1))
        self.assertFalse(state.go_to(5))
        self.assertTrue(state.go_to(2))
        for _ in range(3):
            self.assertTrue(state.go_next())
        self.assertEqual(state.step, 5)
        self.assertTrue(state.is_last)
        self.assertFalse(state.go_next())
        self.assertTrue(state.go_to(1))  # everything visited now

    def test_tried_keys_and_summary(self):
        state = wb.OnboardingState()
        self.assertTrue(state.mark_tried("terminal"))
        self.assertFalse(state.mark_tried("terminal"))
        state.set_choice("layout", "German (de)")
        state.set_choice("theme", "Sea Glass")
        self.assertEqual(state.summary(), [("Keyboard", "German (de)"), ("Theme", "Sea Glass")])


class MarkerLifecycleTests(unittest.TestCase):
    def test_create_clear_and_missing_ok(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "state" / "kanso" / "onboarding-pending"
            self.assertFalse(wb.marker_exists(marker))
            wb.create_pending_marker(marker)
            self.assertTrue(wb.marker_exists(marker))
            self.assertTrue(wb.clear_pending_marker(marker))
            self.assertFalse(wb.marker_exists(marker))
            self.assertFalse(wb.clear_pending_marker(marker))  # missing is fine

    def test_preview_preserves_finish_and_skip_clear(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "onboarding-pending"
            wb.create_pending_marker(marker)
            self.assertFalse(wb.complete_onboarding(marker, preview=True))
            self.assertTrue(marker.is_file())
            self.assertTrue(wb.complete_onboarding(marker))
            self.assertFalse(marker.is_file())
            wb.create_pending_marker(marker)  # --reset-onboarding path
            self.assertTrue(marker.is_file())


class VersionTests(unittest.TestCase):
    def test_pill_is_derived_from_version_file(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "VERSION").write_text("0.2.1-beta.3\n")
            self.assertEqual(wb.display_version(repo), "0.2 Public Beta")
            (repo / "VERSION").write_text("1.0.0\n")
            self.assertEqual(wb.display_version(repo), "1.0")
            (repo / "VERSION").write_text("2.4.0-rc.1\n")
            self.assertEqual(wb.display_version(repo), "2.4 Release Candidate")
            (repo / "VERSION").write_text("0.1.0-dev.1\n")
            self.assertEqual(wb.display_version(repo), "0.1 Development")
            (repo / "VERSION").write_text("0.1.0-alpha.2\n")
            self.assertEqual(wb.display_version(repo), "0.1 Alpha")
            (repo / "VERSION").write_text("0.1.0-beta.1\n")
            self.assertEqual(wb.display_version(repo), "0.1 Public Beta")

    def test_repo_version_matches_project_metadata(self):
        from project_metadata import version

        self.assertTrue(wb.display_version(ROOT).startswith(version(ROOT).split(".")[0] + "."))


class ThemeGalleryTests(unittest.TestCase):
    def test_gallery_comes_from_engine_catalog(self):
        entries = catalog(wb.Path.home() / ".local/state/kanso", ROOT)
        for mode in ("dark", "light"):
            cards = wb.theme_gallery(mode=mode)
            ids = [card.theme_id for card in cards]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertLessEqual(len(ids), 6)
            for card in cards:
                self.assertIn(card.theme_id, entries)
                self.assertNotIn(card.theme_id, RETIRED_THEMES)
                self.assertNotEqual(card.theme_id, "liquid_glass")
                self.assertEqual(card.name, BUILTINS.get(card.theme_id, card.name))
                for color in card.colors:
                    self.assertRegex(color, r"^#[0-9a-fA-F]{6}$")
                if card.wallpaper is not None:
                    self.assertTrue(card.wallpaper.is_file())

    def test_flagship_themes_present_and_modes_differ(self):
        dark = {c.theme_id: c for c in wb.theme_gallery(mode="dark")}
        light = {c.theme_id: c for c in wb.theme_gallery(mode="light")}
        # Mocha lives under the catalog's own (misspelled) id; resolve via catalog.
        mocha = next(k for k in dark if k.endswith("mocha"))
        self.assertEqual(list(dark), ["y2k_air", "dot_mono", "dot_spectrum", "cloud_ink", "sea_glass", mocha])
        self.assertNotEqual(dark["sea_glass"].colors, light["sea_glass"].colors)


class ShortcutDiscoveryTests(unittest.TestCase):
    def test_essentials_match_live_bindings(self):
        essentials = {item.shortcut_id: item for item in wb.essential_shortcuts(ROOT)}
        self.assertEqual(set(essentials), {"launcher", "settings", "terminal", "switcher", "shortcuts"})
        self.assertTrue(essentials["launcher"].tap_super)
        self.assertEqual(essentials["terminal"].modifiers, ("Super",))
        self.assertEqual(essentials["terminal"].key, "Enter")
        self.assertEqual(essentials["switcher"].key, "Tab")
        for item in essentials.values():
            self.assertTrue(item.chord)

    def test_missing_and_custom_bindings_degrade_and_reflect(self):
        class Entry:
            def __init__(self, name, shortcut):
                self.name = name
                self.shortcut = shortcut
                self.detail = "x"

        entries = [Entry("Terminal", "Super + K"), Entry("Applications", "Super (tap)")]
        essentials = {i.shortcut_id: i for i in wb.essential_shortcuts(ROOT, entries)}
        self.assertEqual(set(essentials), {"launcher", "terminal"})
        self.assertEqual(essentials["terminal"].chord, "Super + K")  # live, not hardcoded
        self.assertEqual(wb.essential_shortcuts(ROOT, []), [])

    def test_chord_parts(self):
        self.assertEqual(wb.chord_parts("Super (tap)"), ((), "Super_L", True))
        self.assertEqual(wb.chord_parts("Super + Shift + Space"), (("Super", "Shift"), "Space", False))
        self.assertEqual(wb.chord_parts("Print"), ((), "Print", False))


class KeyboardApplyTests(unittest.TestCase):
    def test_apply_and_rollback_on_failure(self):
        class Backend:
            pass

        backend = Backend()
        backend.preferences = FakePrefs("de")
        previous = wb.apply_keyboard_layout(backend, "fr")
        self.assertEqual(previous, "de")
        self.assertEqual(backend.preferences.previous, "fr")

        backend.preferences = FakePrefs("de", fail_codes={"xx"})
        with self.assertRaises(RuntimeError):
            wb.apply_keyboard_layout(backend, "xx")
        self.assertEqual(backend.preferences.calls[-1], ("input:kb_layout", "de"))  # rolled back

    def test_popular_layouts_include_current_first(self):
        layouts = [("us", "English (US)"), ("de", "German"), ("fr", "French"), ("zz", "Zed")]
        picked = wb.popular_layouts("fr", layouts)
        self.assertEqual(picked[0][0], "fr")
        self.assertEqual([c for c, _ in picked], ["fr", "us", "de"])


class DisplayScaleTests(unittest.TestCase):
    MONITOR = {"name": "eDP-1", "width": 1920, "height": 1080, "x": 0, "y": 0,
               "scale": 1.0, "refreshRate": 60, "transform": 0}

    def test_scale_options_filter_and_include_current(self):
        self.assertEqual(wb.scale_options(self.MONITOR), [1.0, 1.25, 1.5, 1.75, 2.0])
        small = {**self.MONITOR, "width": 1024}
        self.assertNotIn(2.0, wb.scale_options(small))
        odd = {**self.MONITOR, "scale": 1.333}
        self.assertIn(1.33, wb.scale_options(odd))
        self.assertEqual(wb.scale_percent_label(1.25), "125%")
        self.assertEqual(wb.format_scale(1.0), "1")

    def test_scale_preview_keeps_the_current_mode_and_targets_one_display(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = FakeDisplayBackend()
            monitor = {**self.MONITOR, "availableModes": ["1920x1080@144.00Hz", "1920x1080@60.00Hz"]}
            preview = wb.prepare_display_preview(backend, monitor, 1.25, Path(directory) / "guard.json")
            self.assertEqual(list(preview["rules"]), ["eDP-1"])
            self.assertIn("1920x1080@60.00Hz", preview["rules"]["eDP-1"])

    def test_preview_confirm_and_revert_write_guard_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "guard.json"
            backend = FakeDisplayBackend()
            preview = wb.prepare_display_preview(backend, {**self.MONITOR, "scale": 1.25}, 1.5, marker)
            state = json.loads(marker.read_text())
            self.assertFalse(state["confirmed"])
            self.assertEqual(state["original"], preview["originals"])
            self.assertIn(",1.5,", preview["rules"]["eDP-1"])
            wb.confirm_display_preview(backend, preview)
            self.assertTrue(json.loads(marker.read_text())["confirmed"])
            self.assertEqual(backend.saved, preview["rules"])
            wb.revert_display_preview(backend, preview)
            self.assertEqual(backend.applied, preview["originals"])


class NetworkCardTests(unittest.TestCase):
    def test_visibility_rules(self):
        wifi = {"type": "wifi", "state": "disconnected"}
        online = {"devices": [{"type": "wifi", "state": "connected"}]}
        offline_wifi = {"devices": [wifi], "wireless": True}
        offline_ethernet = {"devices": [{"type": "ethernet", "state": "unavailable"}]}
        self.assertFalse(wb.wifi_card_visible(online))
        self.assertTrue(wb.wifi_card_visible(offline_wifi))
        self.assertFalse(wb.wifi_card_visible(offline_ethernet))
        self.assertFalse(wb.wifi_card_visible(None))
        self.assertTrue(wb.network_online(online))
        self.assertFalse(wb.network_online(offline_wifi))


class PowerUpCardTests(unittest.TestCase):
    def test_honest_states(self):
        self.assertEqual(wb.speech_card({"ready": True})["state"], "ready")
        speech = wb.speech_card({"ready": False, "runtime_installed": False})
        self.assertEqual(speech["state"], "setup")
        self.assertEqual(wb.companion_card({"settings": {"enabled": True},
                                            "openclaw": {"installed": True}})["state"], "ready")
        pending = wb.companion_card({"settings": {"enabled": False}, "openclaw": {"installed": False}})
        self.assertEqual(pending["state"], "setup")
        self.assertFalse(pending["installed"])


class CoordinatorTests(unittest.TestCase):
    def test_latest_selection_wins(self):
        coordinator = wb.ThemeSwitchCoordinator()
        first = coordinator.submit()
        second = coordinator.submit()
        self.assertFalse(coordinator.is_latest(first))
        self.assertTrue(coordinator.is_latest(second))


class BarOptionTests(unittest.TestCase):
    def test_options_derive_from_shell_preferences(self):
        from shell_preferences import POSITIONS

        self.assertEqual(dict(wb.bar_position_options()), POSITIONS)

    def test_onboarding_reads_and_writes_the_existing_output_override(self):
        from unittest.mock import Mock

        shell = {"position": "top", "display_positions": {"DP-1": "right", "DP-2": "bottom"}}
        self.assertEqual(wb.effective_bar_position(shell, "DP-1"), "right")
        self.assertEqual(wb.effective_bar_position(shell, "eDP-1"), "top")

        backend = Mock()
        wb.apply_bar_position(backend, "DP-1", "left")
        backend.shell_change.assert_called_once_with(display_position=("DP-1", "left"))
        backend.reset_mock()
        wb.apply_bar_position(backend, None, "bottom")
        backend.shell_change.assert_called_once_with(position="bottom")


class WiringTests(unittest.TestCase):
    def test_service_runs_standalone_entrypoint_with_marker_condition(self):
        service = (ROOT / "configs/kanso/.config/systemd/user/kanso-welcome.service").read_text()
        self.assertIn("ConditionPathExists=%h/.local/state/kanso/onboarding-pending", service)
        self.assertIn("PartOf=kanso-desktop-session.target", service)
        self.assertIn("ExecStart=%h/.local/bin/kanso-welcome", service)
        self.assertNotIn("settings_app.py --page welcome", service)

    def test_bin_wrapper_and_desktop_entry(self):
        wrapper = ROOT / "configs/kanso/.local/bin/kanso-welcome"
        self.assertTrue(wrapper.stat().st_mode & stat.S_IXUSR)
        text = wrapper.read_text()
        self.assertIn("kanso_welcome.py", text)
        self.assertIn("KANSO_SOURCE_ROOT", text)
        desktop = (ROOT / "configs/kanso/.local/share/applications/org.kanso_os.Welcome.desktop").read_text()
        self.assertIn("Name=Welcome to Kanso OS", desktop)
        self.assertIn("Exec=kanso-welcome", desktop)
        self.assertIn("StartupWMClass=org.kanso_os.Welcome", desktop)
        for keyword in ("welcome", "onboarding", "setup", "kanso"):
            self.assertIn(keyword, desktop)

    def test_welcome_is_not_a_settings_page(self):
        import settings_app

        pages = [entry[0] for entry in settings_app.PAGES]
        self.assertNotIn("welcome", pages)

    def test_iso_installer_creates_marker_for_new_users(self):
        engine = (ROOT / "packaging/iso/airootfs/usr/share/kanso-iso/kanso_installer/engine.py").read_text()
        self.assertIn('"onboarding-pending"', engine)
        # Written inside user_state beside the other pre-seeded kanso state files,
        # before the recursive chown of the new home — so ownership lands correctly.
        marker_at = engine.index('"onboarding-pending"')
        self.assertLess(marker_at, engine.index('"chown"', marker_at))

    def test_packaged_pkgbuild_and_check_install_include_welcome(self):
        pkgbuild = (ROOT / "packaging/kanso/kanso-settings/PKGBUILD").read_text()
        self.assertIn("/usr/bin/kanso-welcome", pkgbuild)
        self.assertIn("org.kanso_os.Welcome.desktop", pkgbuild)
        self.assertIn("sed 's|%h/\\.local/bin/|/usr/bin/|g'", pkgbuild)
        check_install = (ROOT / "scripts/check_install.sh").read_text()
        self.assertIn("configs/kanso/.local/bin/kanso-welcome", check_install)

    def test_no_stale_wayle_references(self):
        for rel in (
            "scripts/welcome_backend.py",
            "scripts/kanso_welcome.py",
            "configs/kanso/.config/systemd/user/kanso-welcome.service",
            "configs/kanso/.local/bin/kanso-welcome",
        ):
            self.assertNotIn("wayle", (ROOT / rel).read_text().lower(), rel)


class WelcomeUiTests(unittest.TestCase):
    def test_practice_gates_continue_until_each_shortcut_has_been_pressed(self):
        from unittest.mock import Mock, patch
        import kanso_welcome as kw

        window = Mock()
        window.state = wb.OnboardingState(step=4)
        window._finished = False
        window._practice_return_timeout = None
        window._keys_loaded = True
        window._essential_cards = {
            item.shortcut_id: {"check": Mock(), "wrap": Mock()}
            for item in wb.essential_shortcuts(ROOT)
        }
        window._update_keys_counter = lambda: kw.WelcomeWindow._update_keys_counter(window)
        window._show_practice_return = lambda shortcut_id, count: kw.WelcomeWindow._show_practice_return(window, shortcut_id, count)
        window.run_async.side_effect = lambda _work, done: done(None)
        window._update_keys_counter()
        window.next_button.set_sensitive.assert_called_once_with(False)

        with patch.object(kw.Gio.Subprocess, "new") as notify, \
             patch.object(kw.GLib, "timeout_add", return_value=1) as schedule, \
             patch.object(kw.GLib, "source_remove"):
            for shortcut_id in window._essential_cards:
                kw.WelcomeWindow.practice_shortcut(window, shortcut_id)
                kw.WelcomeWindow.practice_shortcut(window, shortcut_id)
                window._essential_cards[shortcut_id]["check"].set_text.assert_called_once_with("✓")
            self.assertEqual(notify.call_count, len(window._essential_cards))
            self.assertEqual(schedule.call_count, len(window._essential_cards))
        window.next_button.set_sensitive.assert_called_with(True)
        window.set_title.assert_called_with(kw.APP_TITLE)

    def test_flowbox_wrappers_do_not_steal_keyboard_focus(self):
        # GtkFlowBoxChild is the focusable unit in a FlowBox. Leaving the
        # wrapped button focusable too doubled every Tab stop on the layout
        # chips and theme cards, and the wrapper stop had no visible
        # indicator, Space did nothing there, and Enter hit the default
        # button. The wrapper must be the single stop and must activate its
        # button.
        import kanso_welcome as kw
        from unittest.mock import Mock

        wrappers = [Mock(), Mock()]
        buttons = [Mock(), Mock()]
        flow = Mock()
        flow.get_child_at_index.side_effect = wrappers.__getitem__
        kw._wire_flowbox_activation(flow, buttons)
        for wrapper, button in zip(wrappers, buttons):
            button.set_can_focus.assert_called_once_with(False)
            wrapper.connect.assert_called_once()
            signal, handler = wrapper.connect.call_args.args
            self.assertEqual(signal, "activate")
            handler(wrapper)
            button.activate.assert_called_once_with()

        source = (ROOT / "scripts" / "kanso_welcome.py").read_text()
        self.assertIn("_wire_flowbox_activation(self.layout_chips_box, buttons)", source)
        self.assertIn("_wire_flowbox_activation(self.theme_flow, buttons)", source)
        for palette in (kw.FALLBACK_DARK, kw.FALLBACK_LIGHT):
            css = kw.build_css(palette)
            self.assertNotIn("flowboxchild:focus-visible { outline: none", css)
            self.assertIn("flowboxchild:focus-visible { outline: 2px solid", css)

    def test_guard_banner_buttons_leave_tab_chain_while_hidden(self):
        import kanso_welcome as kw
        from unittest.mock import Mock

        window = Mock()
        window._guard_revert_button = Mock()
        window._guard_keep_button = Mock()
        kw.WelcomeWindow._set_guard_buttons_focusable(window, True)
        window._guard_revert_button.set_can_focus.assert_called_with(True)
        window._guard_keep_button.set_can_focus.assert_called_with(True)
        kw.WelcomeWindow._set_guard_buttons_focusable(window, False)
        window._guard_revert_button.set_can_focus.assert_called_with(False)
        window._guard_keep_button.set_can_focus.assert_called_with(False)

        # Page scrollers are Tab stops (keyboard scrolling) but showed no
        # indicator when focused (verified live: Skip -> Get Started ->
        # ScrolledWindow -> Skip); they must draw a visible ring. They
        # cannot simply leave the Tab chain: can-focus=False on the
        # scroller removes its whole subtree from the chain.
        for palette in (kw.FALLBACK_DARK, kw.FALLBACK_LIGHT):
            self.assertIn("scrolledwindow:focus-visible { outline: 2px solid",
                          kw.build_css(palette))
        source = (ROOT / "scripts" / "kanso_welcome.py").read_text()
        self.assertIn("revert.set_can_focus(False)", source)
        self.assertIn("keep.set_can_focus(False)", source)
        self.assertIn("self._guard_keep_button.grab_focus()", source)

    def test_guard_window_fit_only_when_overflowing(self):
        import kanso_welcome as kw
        from unittest.mock import Mock

        # 860x620 window on a 1024x768@133% logical screen (768x576)
        self.assertEqual(kw._logical_screen_size(1024, 768, 1.3333334), (768, 576))
        self.assertEqual(kw._logical_screen_size(1600, 1000, 1.25), (1280, 800))
        self.assertEqual(kw._logical_screen_size(1024, 768, 0), (1024, 768))
        self.assertTrue(kw._window_overflows(860, 620, 768, 576))
        self.assertTrue(kw._window_overflows(860, 620, 1280, 576))
        self.assertFalse(kw._window_overflows(860, 620, 1280, 800))
        self.assertFalse(kw._window_overflows(860, 620, 860, 620))

        for fits, keep in ((False, True), (False, False), (True, False)):
            with self.subTest(fits=fits, keep=keep):
                window = Mock(_guard_maximized=False)
                window.get_width.return_value = 720 if fits else 860
                window.get_height.return_value = 460 if fits else 620
                window.is_maximized.return_value = True
                kw.WelcomeWindow._fit_window_for_guard(window, 1024, 768, 1.3333334)
                self.assertEqual(window.maximize.called, not fits)
                kw.WelcomeWindow._finish_guard_window(window, keep=keep)
                self.assertEqual(window.unmaximize.called, not fits and not keep)
                self.assertFalse(window._guard_maximized)

    def test_build_css_is_valid_and_brand_svg_resolves(self):
        import kanso_welcome as kw

        for palette in (kw.FALLBACK_DARK, kw.FALLBACK_LIGHT):
            css = kw.build_css(palette)
            self.assertNotIn("flowboxcss", css)
            self.assertIn("flowboxchild", css)
        svg = kw._resolve_brand_svg()
        self.assertIsNotNone(svg)
        self.assertTrue(svg.is_file())

    def test_open_store_falls_back_when_wrapper_not_on_path(self):
        from unittest import mock
        import kanso_welcome as kw

        calls: list[list[str]] = []

        def fake_launch(argv: list[str]) -> str:
            calls.append(list(argv))
            if argv == ["kanso-store"]:
                raise RuntimeError("kanso-store is not installed.")
            return "app-kanso-store.service"

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            wrapper = fake_home / ".local" / "bin" / "kanso-store"
            wrapper.parent.mkdir(parents=True)
            wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
            with mock.patch.object(kw.WelcomeWindow, "_launch_sync", side_effect=fake_launch), \
                 mock.patch.object(kw.Path, "home", return_value=fake_home):
                unit = kw.WelcomeWindow._launch_store_sync()
            self.assertEqual(unit, "app-kanso-store.service")
            self.assertEqual(calls, [["kanso-store"], [str(wrapper)]])

            calls.clear()
            wrapper.unlink()
            with mock.patch.object(kw.WelcomeWindow, "_launch_sync", side_effect=fake_launch), \
                 mock.patch.object(kw.Path, "home", return_value=fake_home):
                unit = kw.WelcomeWindow._launch_store_sync()
            self.assertEqual(unit, "app-kanso-store.service")
            self.assertEqual(calls[0], ["kanso-store"])
            self.assertEqual(calls[1][1], str(kw.SCRIPTS_DIR / "kanso_store.py"))


class CheckDiagnosticsTests(unittest.TestCase):
    def test_run_check_reports_live_discovery(self):
        import kanso_welcome

        info = kanso_welcome.run_check()
        self.assertEqual(info["app"], "org.kanso_os.Welcome")
        self.assertIn("sea_glass", info["themes"])
        self.assertEqual(info["essentials"], ["launcher", "settings", "terminal", "switcher", "shortcuts"])
        self.assertTrue(info["version"])


if __name__ == "__main__":
    unittest.main()
