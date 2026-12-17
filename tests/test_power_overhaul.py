"""Comprehensive regression tests for Kanso OS cross-vendor power, thermal, deep sleep, and battery efficiency."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import power_bench  # noqa: E402
import power_daemon  # noqa: E402
import power_policy  # noqa: E402
from settings_backend import Backend, Preferences, SettingsError  # noqa: E402
from settings_schema import CURRENT_SCHEMA, migrate  # noqa: E402
import thermal_guard  # noqa: E402


class PowerPolicyCapabilityTests(unittest.TestCase):
    def test_multi_vendor_charge_capabilities_and_telemetry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. End-only laptop battery (ASUS/Framework/MSI style, non-BAT0 name, current*voltage fallback)
            supply = root / 'asus'
            bat = supply / 'BATC'
            bat.mkdir(parents=True)
            for k, v in {
                'type': 'Battery',
                'scope': 'System',
                'present': '1',
                'capacity': '72',
                'status': 'Discharging',
                'voltage_now': '12000000',
                'current_now': '750000',
                'charge_now': '3000000',
                'charge_full': '4000000',
                'charge_full_design': '4500000',
                'cycle_count': '118',
                'charge_control_end_threshold': '80',
            }.items():
                (bat / k).write_text(v + '\n', encoding='utf-8')
            # Peripheral battery must be ignored.
            mouse = supply / 'hidpp_battery_0'
            mouse.mkdir()
            (mouse / 'type').write_text('Battery\n', encoding='utf-8')
            (mouse / 'scope').write_text('Device\n', encoding='utf-8')
            (mouse / 'capacity').write_text('40\n', encoding='utf-8')

            bats = power_policy.discover_batteries(supply)
            self.assertEqual(len(bats), 1)
            self.assertEqual(bats[0]['name'], 'BATC')
            self.assertAlmostEqual(bats[0]['power_watts'], 9.0, places=2)
            self.assertEqual(bats[0]['health_pct'], 89)
            self.assertEqual(bats[0]['cycle_count'], 118)
            self.assertEqual(bats[0]['time_remaining_min'], 240)

            cap = power_policy.detect_charge_capability(supply, root / 'no-ideapad')
            self.assertEqual(cap['mode'], 'end_only')
            self.assertEqual(cap['battery'], 'BATC')
            self.assertEqual(cap['end'], 80)
            self.assertIsNone(cap['start'])

            # 2. Lenovo IdeaPad/Legion conservation_mode
            ideapad_sup = root / 'ideapad'
            (ideapad_sup / 'BAT0').mkdir(parents=True)
            (ideapad_sup / 'BAT0/type').write_text('Battery\n', encoding='utf-8')
            (ideapad_sup / 'BAT0/capacity').write_text('60\n', encoding='utf-8')
            plat = root / 'platform/VPC2004:00'
            plat.mkdir(parents=True)
            (plat / 'conservation_mode').write_text('1\n', encoding='utf-8')

            cap2 = power_policy.detect_charge_capability(ideapad_sup, root / 'platform')
            self.assertEqual(cap2['mode'], 'conservation')
            self.assertTrue(cap2['conservation_enabled'])

            # 3. Desktop with only a wireless keyboard battery
            desktop_sup = root / 'desktop'
            kb = desktop_sup / 'hid-kb'
            kb.mkdir(parents=True)
            (kb / 'type').write_text('Battery\n', encoding='utf-8')
            (kb / 'scope').write_text('Device\n', encoding='utf-8')
            (kb / 'capacity').write_text('90\n', encoding='utf-8')
            self.assertEqual(power_policy.discover_batteries(desktop_sup), [])
            self.assertEqual(power_policy.detect_form_factor(desktop_sup, root / 'no-dmi'), 'desktop')

    def test_cross_vendor_temperatures_sleep_modes_wakeups_and_refresh_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hwmon = root / 'hwmon'
            cpu = hwmon / 'hwmon0'
            cpu.mkdir(parents=True)
            (cpu / 'name').write_text('nct6798\n', encoding='utf-8')
            (cpu / 'temp1_input').write_text('64500\n', encoding='utf-8')
            gpu = hwmon / 'hwmon1'
            gpu.mkdir()
            (gpu / 'name').write_text('amdgpu\n', encoding='utf-8')
            (gpu / 'temp1_input').write_text('51000\n', encoding='utf-8')
            temps = power_policy.read_temperatures(hwmon)
            self.assertEqual(temps['cpu_c'], 64.5)
            self.assertEqual(temps['cpu_sensor'], 'nct6798')
            self.assertEqual(temps['gpu_c'], 51.0)

            # mem_sleep detection
            pdir = root / 'sys_power'
            pdir.mkdir()
            (pdir / 'mem_sleep').write_text('[s2idle] deep\n', encoding='utf-8')
            dropin = root / '60-kanso-sleep-mode.conf'
            dropin.write_text('[Sleep]\nMemorySleepMode=deep\n', encoding='utf-8')
            sleep = power_policy.detect_sleep_modes(pdir, dropin)
            self.assertEqual(sleep['active'], 's2idle')
            self.assertTrue(sleep['can_switch'])
            self.assertEqual(sleep['configured'], 'deep')

            # ACPI wakeup parsing
            wk = root / 'wakeup'
            wk.write_text(
                'Device\tS-state\t  Status   Sysfs node\n'
                'XHC0\t  S3\t*enabled   pci:0000:00:14.0\n'
                'LID0\t  S4\t*enabled   platform:PNP0C0D:00\n'
                'TXHC\t  S3\t*disabled  pci:0000:00:0d.0\n',
                encoding='utf-8',
            )
            triggers = power_policy.detect_wakeup_triggers(wk)
            self.assertEqual([t['device'] for t in triggers if t['is_usb'] and t['enabled']], ['XHC0'])

            # High-refresh internal display mode selection
            monitors = [
                {
                    'name': 'eDP-1',
                    'width': 2560,
                    'height': 1600,
                    'refreshRate': 165.0,
                    'scale': 1.25,
                    'x': 0,
                    'y': 0,
                    'transform': 0,
                    'availableModes': ['2560x1600@165.00Hz', '2560x1600@60.00Hz', '1920x1200@60.00Hz'],
                },
                {
                    'name': 'HDMI-A-1',
                    'width': 1920,
                    'height': 1080,
                    'refreshRate': 144.0,
                    'availableModes': ['1920x1080@144.00Hz', '1920x1080@60.00Hz'],
                },
            ]
            plans = power_policy.select_internal_battery_mode(monitors)
            self.assertEqual(len(plans), 1)
            self.assertEqual(plans[0]['name'], 'eDP-1')
            self.assertIn('@60.00', plans[0]['battery_rule'])
            self.assertIn('@165.00', plans[0]['restore_rule'])

            # Hypridle battery dim rendering
            rendered = power_policy.render_hypridle_config(
                {'screensaver': 180, 'lock': 300, 'screen': 300, 'sleep': 900, 'hibernate': 0},
                dim_on_battery=True,
                on_battery=True,
            )
            self.assertIn('brightnessctl -s -c backlight set 20%', rendered)
            self.assertIn('timeout = 150', rendered)


    def test_ultra_aggressive_sysfs_apply_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            aspm = root / 'policy'
            aspm.write_text('[default] performance powersave powersupersave \n', encoding='utf-8')
            panel = root / 'drm/card1-eDP-1/amdgpu/panel_power_savings'
            panel.parent.mkdir(parents=True)
            panel.write_text('0\n', encoding='utf-8')

            saved = power_policy.apply_ultra_aggressive_sysfs(aspm, root / 'drm')
            self.assertEqual(aspm.read_text().strip(), 'powersave')
            self.assertEqual(panel.read_text().strip(), '3')
            self.assertEqual(saved, {str(aspm): 'default', str(panel): '0'})

            power_policy.restore_ultra_aggressive_sysfs(saved)
            self.assertEqual(aspm.read_text().strip(), 'default')
            self.assertEqual(panel.read_text().strip(), '0')

    def test_hypridle_skips_screensaver_at_or_after_screen_off_and_validate_drops_effects(self):
        hidden = power_policy.render_hypridle_config(
            {'screensaver': 300, 'lock': 300, 'screen': 300, 'sleep': 900, 'hibernate': 0},
            on_battery=True,
        )
        self.assertNotIn('idle_scene.py', hidden)
        visible = power_policy.render_hypridle_config(
            {'screensaver': 180, 'lock': 300, 'screen': 300, 'sleep': 900, 'hibernate': 0},
            on_battery=True,
        )
        self.assertIn('idle_scene.py', visible)

        validated = power_policy.validate_power({
            'reduce_effects_profiles': ['power-saver'],
            'reduce_effects_on_battery': True,
        })
        self.assertNotIn('reduce_effects_profiles', validated)
        self.assertNotIn('reduce_effects_on_battery', validated)
        self.assertEqual(validated['lower_refresh_profiles'], ['power-saver'])


class ThermalGuardTests(unittest.TestCase):
    def test_adaptive_throttle_boost_cap_and_clean_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'thermal.json'
            profile = ['performance']
            boost = [True]
            notes: list[tuple[str, str, str]] = []

            guard = thermal_guard.ThermalGuard(
                get_profile=lambda: profile[0],
                set_profile=lambda p: (profile.__setitem__(0, p) or True),
                set_boost=lambda en: (boost.__setitem__(0, en) or True),
                read_boost=lambda: {'supported': True, 'enabled': boost[0], 'writable': True},
                notify=lambda u, t, m: notes.append((u, t, m)),
                state_path=state,
            )
            cfg = power_policy.validate_thermal({'enabled': True, 'max_temp_c': 80})

            # Cold (< max - 20) -> 5s, moderate (max - 20 .. max - 8) -> 2s, warm (>= max - 8) -> 1s
            self.assertEqual(guard.step({'cpu_c': 55.0, 'cpu_sensor': 'k10temp'}, cfg), thermal_guard.COLD_POLL_SECONDS)
            self.assertEqual(guard.step({'cpu_c': 68.0, 'cpu_sensor': 'k10temp'}, cfg), thermal_guard.MODERATE_POLL_SECONDS)
            self.assertEqual(guard.step({'cpu_c': 75.0, 'cpu_sensor': 'k10temp'}, cfg), thermal_guard.WARM_POLL_SECONDS)

            # Single mild spike (<= max + 2) does NOT immediately throttle
            self.assertEqual(guard.step({'cpu_c': 81.0, 'cpu_sensor': 'k10temp'}, cfg), thermal_guard.WARM_POLL_SECONDS)
            self.assertEqual(profile[0], 'performance')
            self.assertTrue(boost[0])

            # 2nd sustained hot sample -> Stage 1: performance -> balanced
            guard.step({'cpu_c': 81.5, 'cpu_sensor': 'k10temp'}, cfg)
            self.assertEqual(profile[0], 'balanced')
            self.assertEqual(guard.stage, 1)

            # Sustained heat -> Stage 2: steps to power-saver + pauses boost
            for _ in range(2):
                guard.step({'cpu_c': 82.0, 'cpu_sensor': 'k10temp'}, cfg)
            self.assertEqual(guard.stage, 2)
            self.assertFalse(boost[0])
            self.assertEqual(profile[0], 'power-saver')

            # Cooling below max_temp_c - 8 (<=72C) for 4 samples restores boost AND performance
            for _ in range(4):
                guard.step({'cpu_c': 70.0, 'cpu_sensor': 'k10temp'}, cfg)
            self.assertEqual(guard.stage, 0)
            self.assertTrue(boost[0])
            self.assertEqual(profile[0], 'performance')
            live = json.loads(state.read_text(encoding='utf-8'))
            self.assertFalse(live['throttling'])
            self.assertGreaterEqual(live['throttle_events'], 2)

            # Large overshoot (>= max + 3C) engages Stage 2 immediately on 1st sample (profile first, then boost cap)
            order: list[str] = []
            fast_guard = thermal_guard.ThermalGuard(
                get_profile=lambda: profile[0],
                set_profile=lambda p: (order.append(f'profile:{p}'), profile.__setitem__(0, p), True)[-1],
                set_boost=lambda en: (order.append(f'boost:{en}'), boost.__setitem__(0, en), True)[-1],
                read_boost=lambda: {'supported': True, 'enabled': boost[0], 'writable': True},
                notify=lambda u, t, m: None,
                state_path=state,
            )
            fast_guard.step({'cpu_c': 84.0, 'cpu_sensor': 'k10temp'}, cfg)
            self.assertEqual(fast_guard.stage, 2)
            self.assertEqual(order, ['profile:power-saver', 'boost:False'])


class PowerAutomatorTests(unittest.TestCase):
    def test_ac_to_battery_optimizes_and_ac_restores_exact_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'settings').mkdir()
            (root / 'hypr/.config/hypr').mkdir(parents=True)
            defaults = json.loads((ROOT / 'settings/defaults.json').read_text(encoding='utf-8'))
            (root / 'settings/preferences.json').write_text(json.dumps(defaults), encoding='utf-8')

            batches: list[list[str]] = []
            profiles: list[str] = []
            active_profile = ['balanced']
            reloads: list[Path] = []
            monitors = [{
                'name': 'eDP-1',
                'width': 1920,
                'height': 1080,
                'refreshRate': 144.0,
                'scale': 1,
                'x': 0,
                'y': 0,
                'transform': 0,
                'availableModes': ['1920x1080@144.00Hz', '1920x1080@60.00Hz'],
            }]

            def _apply_prof(p: str) -> bool:
                profiles.append(p)
                active_profile[0] = p
                return True

            auto = power_daemon.PowerAutomator(
                repo=root,
                state_path=root / 'power-state.json',
                run_batch=lambda cmds: (batches.append(cmds) or True),
                read_monitors=lambda: monitors,
                get_profile=lambda: active_profile[0],
                set_profile=_apply_prof,
                emergency_active=lambda: False,
                reload_hypridle=lambda p: reloads.append(p),
                shadow_is_enabled=lambda: False,
            )

            # Transition to battery -> auto_profile switches to power-saver -> 60 Hz engages,
            # but blur/shadows stay on (effects reduction is Ultra-only: no measured wattage gain)
            snap_bat = auto.reconcile(True)
            self.assertFalse(snap_bat['effects_reduced'])
            self.assertEqual(profiles, ['power-saver'])
            self.assertFalse(any('["decoration.blur.enabled"] = false' in cmd for batch in batches for cmd in batch))
            self.assertTrue(any('1920x1080@60.00' in cmd for batch in batches for cmd in batch))
            self.assertIn('brightnessctl -s -c backlight set 20%', (root / 'hypr/.config/hypr/hypridle.conf').read_text())

            # Switching manually to balanced while still on battery restores 144 Hz!
            batches.clear()
            active_profile[0] = 'balanced'
            snap_bat_bal = auto.reconcile(True, active_profile='balanced')
            self.assertFalse(snap_bat_bal['effects_reduced'])
            self.assertEqual(snap_bat_bal['saved_monitor_rules'], {})
            self.assertTrue(any('1920x1080@144.00' in cmd for batch in batches for cmd in batch))

            # Switching manually to power-saver while plugged in engages 60 Hz (still no blur reduction)
            batches.clear()
            auto.reconcile(False)
            batches.clear()
            active_profile[0] = 'power-saver'
            snap_ac_ps = auto.reconcile(False, active_profile='power-saver')
            self.assertFalse(snap_ac_ps['effects_reduced'])
            self.assertFalse(any('["decoration.blur.enabled"] = false' in cmd for batch in batches for cmd in batch))
            self.assertTrue(any('1920x1080@60.00' in cmd for batch in batches for cmd in batch))
            self.assertNotIn('brightnessctl -s -c backlight set 20%', (root / 'hypr/.config/hypr/hypridle.conf').read_text())

            # Selecting balanced for 60 Hz works via the refresh picker alone
            defaults['power']['lower_refresh_profiles'] = ['power-saver', 'balanced']
            (root / 'settings/preferences.json').write_text(json.dumps(defaults), encoding='utf-8')
            batches.clear()
            active_profile[0] = 'balanced'
            snap_custom = auto.reconcile(False, active_profile='balanced')
            self.assertFalse(snap_custom['effects_reduced'])
            self.assertIn('eDP-1', snap_custom['saved_monitor_rules'])

            # Ultra Power Saver forces shadows off (never blur: legibility), 60 Hz, boost pause, and aggressive sysfs
            boost_calls: list[bool] = []
            sysfs_events: list[tuple[str, dict]] = []
            defaults['power']['lower_refresh_profiles'] = []
            (root / 'settings/preferences.json').write_text(json.dumps(defaults), encoding='utf-8')
            auto.set_boost = lambda enabled: (boost_calls.append(enabled) or True)
            auto.ultra_sysfs_apply = lambda: (sysfs_events.append(('apply', {})), {'/fake/aspm': 'default'})[1]
            auto.ultra_sysfs_restore = lambda saved: sysfs_events.append(('restore', dict(saved)))
            auto.ultra_active = lambda: True
            batches.clear()
            active_profile[0] = 'power-saver'
            snap_ultra = auto.reconcile(True, active_profile='ultra-power-saver')
            self.assertEqual(snap_ultra['active_profile'], 'ultra-power-saver')
            self.assertTrue(snap_ultra['effects_reduced'])
            self.assertTrue(any('["decoration.shadow.enabled"] = false' in cmd for batch in batches for cmd in batch))
            self.assertFalse(any('decoration.blur.enabled' in cmd for batch in batches for cmd in batch))
            self.assertIn('eDP-1', snap_ultra['saved_monitor_rules'])
            self.assertEqual(boost_calls, [False])
            self.assertEqual(sysfs_events, [('apply', {})])
            # Reconciling again while still Ultra must not re-apply the sysfs toggles,
            # but a compositor reload re-enabling shadows must be re-reduced
            auto.shadow_is_enabled = lambda: True
            batches.clear()
            auto.reconcile(True, active_profile='ultra-power-saver')
            self.assertEqual(sysfs_events, [('apply', {})])
            self.assertTrue(any('["decoration.shadow.enabled"] = false' in cmd for batch in batches for cmd in batch))
            auto.shadow_is_enabled = lambda: False
            # Leaving Ultra restores the aggressive sysfs values and the shadow/blur preferences
            auto.ultra_active = lambda: False
            batches.clear()
            active_profile[0] = 'balanced'
            snap_after = auto.reconcile(False, active_profile='balanced')
            self.assertFalse(snap_after['effects_reduced'])
            self.assertTrue(any('["decoration.blur.enabled"] = true' in cmd for batch in batches for cmd in batch))
            self.assertTrue(any('["decoration.shadow.enabled"] = true' in cmd for batch in batches for cmd in batch))
            self.assertEqual(sysfs_events, [('apply', {}), ('restore', {'/fake/aspm': 'default'})])
            self.assertIsNone(snap_after['ultra_sysfs_saved'])

            # Empty-dict latch fix: entering Ultra when sysfs is not yet writable ({})
            # must reset ultra_sysfs_saved to None on exit so a later Ultra entry after
            # power_tuning_setup.sh apply actually applies and restores sysfs.
            sysfs_events.clear()
            auto.ultra_sysfs_apply = lambda: (sysfs_events.append(('apply_empty', {})), {})[1]
            auto.ultra_active = lambda: True
            snap_empty = auto.reconcile(True, active_profile='ultra-power-saver')
            self.assertEqual(snap_empty['ultra_sysfs_saved'], {})
            auto.ultra_active = lambda: False
            snap_exit = auto.reconcile(False, active_profile='balanced')
            self.assertIsNone(snap_exit['ultra_sysfs_saved'])
            self.assertEqual(sysfs_events, [('apply_empty', {})])

            # Re-entering Ultra once sysfs is writable applies it; a TuneD profile_changed
            # event while in Ultra re-applies without losing the original baseline;
            # restore_all() restores and persists cleared state.
            sysfs_events.clear()
            apply_results = iter([{'/fake/aspm': 'default'}, {'/fake/aspm': 'performance', '/fake/panel': '0'}])
            auto.ultra_sysfs_apply = lambda: (sysfs_events.append(('apply', {})), next(apply_results))[1]
            auto.ultra_active = lambda: True
            snap_u2 = auto.reconcile(True, active_profile='ultra-power-saver')
            self.assertEqual(snap_u2['ultra_sysfs_saved'], {'/fake/aspm': 'default'})
            snap_u2_tuned = auto.reconcile(True, active_profile='power-saver', profile_changed=True)
            self.assertEqual(snap_u2_tuned['ultra_sysfs_saved'], {'/fake/aspm': 'default', '/fake/panel': '0'})
            auto.restore_all()
            self.assertEqual(
                sysfs_events,
                [('apply', {}), ('apply', {}), ('restore', {'/fake/aspm': 'default', '/fake/panel': '0'})],
            )
            persisted = json.loads((root / 'power-state.json').read_text(encoding='utf-8'))
            self.assertIsNone(persisted['ultra_sysfs_saved'])
            self.assertFalse(persisted['effects_reduced'])


class SystemHelpersIsolatedTests(unittest.TestCase):
    def test_sleep_setup_btrfs_limine_deep_sleep_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'sys/power').mkdir(parents=True)
            (root / 'sys/power/mem_sleep').write_text('[s2idle] deep\n', encoding='utf-8')
            (root / 'sys/class/power_supply/BAT0').mkdir(parents=True)
            (root / 'sys/class/power_supply/BAT0/type').write_text('Battery\n', encoding='utf-8')
            (root / 'proc').mkdir(parents=True)
            (root / 'proc/meminfo').write_text('MemTotal:       16384000 kB\n', encoding='utf-8')
            (root / 'etc/kernel').mkdir(parents=True)
            (root / 'etc/kernel/cmdline').write_text('rootflags=subvol=@ rw quiet splash\n', encoding='utf-8')
            (root / 'boot').mkdir(parents=True)
            (root / 'boot/limine.conf').write_text('/Kanso OS\n    protocol: linux\n    cmdline: rootflags=subvol=@ rw quiet\n', encoding='utf-8')
            (root / 'etc/fstab').write_text('UUID=abc / btrfs defaults 0 0\n', encoding='utf-8')

            env = {
                **os.environ,
                'KANSO_SLEEP_TEST_MODE': '1',
                'KANSO_SLEEP_TEST_ROOT': str(root),
                'KANSO_SLEEP_TEST_FSTYPE': 'btrfs',
                'KANSO_SLEEP_TEST_UUID': 'deadbeef-1234',
                'KANSO_SLEEP_TEST_OFFSET': '987654',
            }
            script = str(ROOT / 'scripts/system/sleep_setup.sh')

            # Switch to deep sleep
            res = subprocess.run(['bash', script, 'set-sleep-mode', 'deep'], env=env, capture_output=True, text=True, check=True)
            self.assertIn('deep', res.stdout)
            self.assertIn('MemorySleepMode=deep', (root / 'etc/systemd/sleep.conf.d/60-kanso-sleep-mode.conf').read_text())

            # Enable Btrfs + Limine hibernation
            res2 = subprocess.run(['bash', script, 'enable-hibernate', '--delay', '60'], env=env, capture_output=True, text=True, check=True)
            self.assertIn('btrfs / limine', res2.stdout)
            self.assertIn('resume=UUID=deadbeef-1234 resume_offset=987654 zswap.enabled=0', (root / 'etc/kernel/cmdline').read_text())
            self.assertIn('resume=UUID=deadbeef-1234 resume_offset=987654 zswap.enabled=0', (root / 'boot/limine.conf').read_text())
            hibernate_conf = (root / 'etc/systemd/sleep.conf.d/60-kanso-hibernate.conf').read_text()
            self.assertIn('HibernateMode=shutdown', hibernate_conf)
            self.assertIn('HibernateDelaySec=60min', hibernate_conf)
            self.assertIn('vm.page-cluster = 2', (root / 'etc/sysctl.d/60-kanso-memory.conf').read_text())
            self.assertIn('HandleLidSwitch=suspend-then-hibernate', (root / 'etc/systemd/logind.conf.d/60-kanso-lid.conf').read_text())
            self.assertIn('/swap/swapfile none swap', (root / 'etc/fstab').read_text())

            # Updating delay preserves HibernateMode=shutdown
            subprocess.run(['bash', script, 'set-hibernate-delay', '30'], env=env, capture_output=True, text=True, check=True)
            hibernate_conf_updated = (root / 'etc/systemd/sleep.conf.d/60-kanso-hibernate.conf').read_text()
            self.assertIn('HibernateMode=shutdown', hibernate_conf_updated)
            self.assertIn('HibernateDelaySec=30min', hibernate_conf_updated)

            # USB wakeup hygiene unit uses clean bash without broken awk escapes
            subprocess.run(['bash', script, 'disable-usb-wakeup'], env=env, capture_output=True, text=True, check=True)
            unit_text = (root / 'etc/systemd/system/kanso-wakeup-hygiene.service').read_text()
            self.assertIn('while read -r dev _s state _rest', unit_text)
            self.assertNotIn('\\$3', unit_text)
            # Execute the extracted command against a mock wakeup table to prove it selects XHCI + TXHC only
            mock_in = root / 'mock-wakeup-in'
            mock_out = root / 'mock-wakeup-out'
            mock_in.write_text(
                'Device\tS-state\t  Status   Sysfs node\n'
                'XHCI\t  S3\t*enabled   pci:0000:00:14.0\n'
                'XDCI\t  S4\t*disabled\n'
                'TXHC\t  S4\t*enabled   pci:0000:00:0d.0\n'
                'LID\t  S4\t*enabled   platform:PNP0C0D:00\n',
                encoding='utf-8',
            )
            exec_line = next(line for line in unit_text.splitlines() if line.startswith('ExecStart='))
            inner_cmd = exec_line.split("'", 1)[1].rsplit("'", 1)[0]
            test_cmd = inner_cmd.replace('> /proc/acpi/wakeup', f'>> {mock_out}').replace('< /proc/acpi/wakeup', f'< {mock_in}')
            subprocess.run(['/bin/bash', '-c', test_cmd], check=True)
            self.assertEqual(mock_out.read_text().splitlines(), ['XHCI', 'TXHC'])

            # Rollback cleanly restores original files and removes drop-ins
            subprocess.run(['bash', script, 'rollback'], env=env, capture_output=True, text=True, check=True)
            self.assertFalse((root / 'etc/systemd/sleep.conf.d/60-kanso-sleep-mode.conf').exists())
            self.assertFalse((root / 'etc/systemd/sleep.conf.d/60-kanso-hibernate.conf').exists())
            self.assertEqual((root / 'etc/kernel/cmdline').read_text(), 'rootflags=subvol=@ rw quiet splash\n')

    def test_sleep_setup_refuses_deep_when_firmware_only_has_s2idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'sys/power').mkdir(parents=True)
            (root / 'sys/power/mem_sleep').write_text('[s2idle]\n', encoding='utf-8')
            env = {**os.environ, 'KANSO_SLEEP_TEST_MODE': '1', 'KANSO_SLEEP_TEST_ROOT': str(root)}
            res = subprocess.run(
                ['bash', str(ROOT / 'scripts/system/sleep_setup.sh'), 'set-sleep-mode', 'deep'],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('does not advertise "deep"', res.stderr)

    def test_power_tuning_setup_laptop_vs_desktop_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'sys/class/power_supply/BAT0').mkdir(parents=True)
            (root / 'sys/class/power_supply/BAT0/type').write_text('Battery\n', encoding='utf-8')
            (root / 'proc').mkdir(parents=True)
            (root / 'proc/cpuinfo').write_text('vendor_id : GenuineIntel\n', encoding='utf-8')
            env = {
                **os.environ,
                'KANSO_POWER_TEST_MODE': '1',
                'KANSO_POWER_TEST_ROOT': str(root),
                'KANSO_POWER_TEST_NVIDIA': '1',
                'KANSO_POWER_TEST_IWLWIFI': '1',
                'KANSO_POWER_TEST_I915': '1',
            }
            script = str(ROOT / 'scripts/system/power_tuning_setup.sh')
            subprocess.run(['bash', script, 'apply'], env=env, capture_output=True, text=True, check=True)
            self.assertIn('ATTR{class}!="0x0c03*"', (root / 'etc/udev/rules.d/85-kanso-power.rules').read_text())
            sysctl_txt = (root / 'etc/sysctl.d/65-kanso-power.conf').read_text()
            self.assertNotIn('vm.laptop_mode', sysctl_txt)
            self.assertIn('vm.stat_interval = 10', sysctl_txt)
            fstrim_txt = (root / 'etc/systemd/system/fstrim.service.d/60-kanso-power.conf').read_text()
            self.assertIn('ConditionACPower=true', fstrim_txt)
            self.assertIn('IOSchedulingClass=idle', fstrim_txt)
            modprobe = (root / 'etc/modprobe.d/65-kanso-power.conf').read_text()
            self.assertIn('snd_hda_intel power_save=1', modprobe)
            self.assertIn('iwlwifi power_save=1', modprobe)
            self.assertIn('iwlmvm power_scheme=3', modprobe)
            self.assertIn('i915 enable_fbc=1 enable_psr=1 enable_guc=2', modprobe)
            self.assertIn('NVreg_DynamicPowerManagement=0x02', modprobe)
            self.assertIn('wifi.powersave = 3', (root / 'etc/NetworkManager/conf.d/65-kanso-wifi-powersave.conf').read_text())
            self.assertIn('intel_pstate/no_turbo 0664 root wheel', (root / 'etc/tmpfiles.d/65-kanso-cpu-boost.conf').read_text())
            self.assertIn('z /sys/module/pcie_aspm/parameters/policy 0664 root wheel -', (root / 'etc/tmpfiles.d/65-kanso-cpu-boost.conf').read_text())
            self.assertIn('z /sys/class/drm/card*-*/amdgpu/panel_power_savings 0664 root wheel -', (root / 'etc/tmpfiles.d/65-kanso-cpu-boost.conf').read_text())

            subprocess.run(['bash', script, 'rollback'], env=env, capture_output=True, text=True, check=True)
            self.assertFalse((root / 'etc/udev/rules.d/85-kanso-power.rules').exists())
            self.assertFalse((root / 'etc/sysctl.d/65-kanso-power.conf').exists())
            script_txt = Path(script).read_text(encoding='utf-8')
            rollback_block = script_txt.split('rollback() {', 1)[1]
            self.assertIn('/sys/module/pcie_aspm/parameters/policy', rollback_block)
            self.assertIn('/sys/class/drm/card*-*/amdgpu/panel_power_savings', rollback_block)

    def test_power_tuning_migrate_tuned_installs_kanso_profiles_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'sys/class/power_supply/BAT0').mkdir(parents=True)
            (root / 'sys/class/power_supply/BAT0/type').write_text('Battery\n', encoding='utf-8')
            (root / 'proc').mkdir(parents=True)
            (root / 'proc/cpuinfo').write_text('vendor_id : AuthenticAMD\n', encoding='utf-8')
            (root / 'etc/tuned').mkdir(parents=True)
            (root / 'etc/tuned/ppd.conf').write_text('[main]\ndefault=balanced\n', encoding='utf-8')
            (root / 'etc/tuned/active_profile').write_text('kanso-powersave\n', encoding='utf-8')
            (root / 'usr/lib/systemd/system').mkdir(parents=True)
            (root / 'usr/lib/systemd/system/tuned-ppd.service').write_text('[Unit]\n', encoding='utf-8')
            env = {
                **os.environ,
                'KANSO_POWER_TEST_MODE': '1',
                'KANSO_POWER_TEST_ROOT': str(root),
            }
            script = str(ROOT / 'scripts/system/power_tuning_setup.sh')
            subprocess.run(['bash', script, 'migrate-tuned'], env=env, capture_output=True, text=True, check=True)
            ppd_conf = (root / 'etc/tuned/ppd.conf').read_text(encoding='utf-8')
            self.assertIn('power-saver=kanso-powersave', ppd_conf)
            self.assertIn('balanced=kanso-balanced-battery', ppd_conf)
            self.assertIn('performance=kanso-performance', ppd_conf)
            for name in ('kanso-powersave', 'kanso-balanced', 'kanso-balanced-battery', 'kanso-performance'):
                self.assertTrue((root / 'etc/tuned/profiles' / name / 'tuned.conf').is_file(), name)
            powersave_conf = (root / 'etc/tuned/profiles/kanso-powersave/tuned.conf').read_text(encoding='utf-8')
            balanced_conf = (root / 'etc/tuned/profiles/kanso-balanced/tuned.conf').read_text(encoding='utf-8')
            balanced_bat_conf = (root / 'etc/tuned/profiles/kanso-balanced-battery/tuned.conf').read_text(encoding='utf-8')
            perf_conf = (root / 'etc/tuned/profiles/kanso-performance/tuned.conf').read_text(encoding='utf-8')
            self.assertIn('/sys/module/pcie_aspm/parameters/policy=default', powersave_conf)
            self.assertIn('boost=1', powersave_conf)
            self.assertNotIn('include=powersave', powersave_conf)
            self.assertIn('panel_power_savings=0', powersave_conf)
            self.assertIn('transparent_hugepages=madvise', powersave_conf)
            self.assertIn('hwp_dynamic_boost=0', powersave_conf)
            self.assertIn('boost=1', balanced_conf)
            self.assertIn('transparent_hugepages=madvise', balanced_conf)
            self.assertIn('kernel.sched_autogroup_enabled=1', balanced_conf)
            self.assertIn('hwp_dynamic_boost=1', balanced_conf)
            for conf_text in (powersave_conf, balanced_conf, balanced_bat_conf, perf_conf):
                self.assertNotIn('vm.laptop_mode', conf_text)
                self.assertNotIn('powersupersave', conf_text)
                self.assertIn('/sys/kernel/mm/transparent_hugepage/khugepaged/scan_sleep_millisecs=60000', conf_text)
            # kanso-performance must stay responsive under desktop load (no server throughput traps)
            self.assertNotIn('include=throughput-performance', perf_conf)
            self.assertNotIn('force_latency=', perf_conf)
            self.assertNotIn('min_perf_pct=100', perf_conf)
            self.assertNotIn('vm.dirty_ratio=40', perf_conf)
            self.assertIn('governor=schedutil|powersave', perf_conf)
            self.assertIn('platform_profile=performance', perf_conf)
            self.assertIn('transparent_hugepages=madvise', perf_conf)
            self.assertIn('vm.dirty_bytes=268435456', perf_conf)
            self.assertIn('vm.dirty_background_bytes=67108864', perf_conf)
            self.assertIn('vm.watermark_boost_factor=0', perf_conf)
            self.assertIn('hwp_dynamic_boost=1', perf_conf)
            # TuneD owns dynamic sysctls; static sysctl drop-in should not conflict.
            self.assertFalse((root / 'etc/sysctl.d/65-kanso-power.conf').exists())

            daemon = power_policy.detect_profile_daemon(root / 'etc', root / 'usr/lib')
            self.assertEqual(daemon['engine'], 'tuned-ppd')
            self.assertEqual(daemon['tuned_profile'], 'kanso-powersave')
            self.assertTrue(daemon['kanso_profiles_mapped'])
            tuning = power_policy.detect_power_tuning_status(root / 'etc', root / 'sys/devices/system/cpu')
            self.assertTrue(tuning['tuned_configured'])
            self.assertTrue(tuning['active'])

            subprocess.run(['bash', script, 'rollback'], env=env, capture_output=True, text=True, check=True)
            self.assertEqual((root / 'etc/tuned/ppd.conf').read_text(encoding='utf-8'), '[main]\ndefault=balanced\n')
            self.assertFalse((root / 'etc/tuned/profiles/kanso-powersave/tuned.conf').exists())


class SchemaSettingsAndBenchTests(unittest.TestCase):
    def test_schema_twenty_migrates_preserving_power_profile_and_validates_bounds(self):
        legacy = {
            'schema_version': 20,
            'power_profile': 'performance',
            'appearance': {'theme': 'sea_glass', 'mode': 'dark', 'distro_name': 'Kanso OS'},
            'extension': {'keep': True},
        }
        migrated = migrate(legacy)
        self.assertEqual(migrated['schema_version'], CURRENT_SCHEMA)
        self.assertEqual(migrated['power']['ac_profile'], 'performance')
        self.assertEqual(migrated['power']['battery_profile'], 'power-saver')
        self.assertNotIn('reduce_effects_profiles', migrated['power'])
        self.assertEqual(migrated['power']['lower_refresh_profiles'], ['power-saver'])
        self.assertEqual(migrated['thermal']['max_temp_c'], 85)
        self.assertEqual(migrated['extension'], {'keep': True})
        self.assertEqual(migrate(migrated), migrated)

        # Schema 21 -> 22 preserves explicit opt-outs cleanly
        schema21 = {
            'schema_version': 21,
            'power': {
                'ac_profile': 'balanced',
                'battery_profile': 'power-saver',
                'auto_profile': True,
                'reduce_effects_on_battery': False,
                'lower_refresh_on_battery': True,
                'dim_on_battery': True,
                'hibernate_delay_min': 45,
            },
        }
        migrated21 = migrate(schema21)
        self.assertEqual(migrated21['schema_version'], CURRENT_SCHEMA)
        self.assertNotIn('reduce_effects_profiles', migrated21['power'])

        # Schema 28 -> 29 retires the effects preference entirely
        migrated28 = migrate({'schema_version': 28, 'power': {'reduce_effects_profiles': ['power-saver', 'balanced']}})
        self.assertEqual(migrated28['schema_version'], CURRENT_SCHEMA)
        self.assertNotIn('reduce_effects_profiles', migrated28['power'])
        self.assertEqual(migrated21['power']['lower_refresh_profiles'], ['power-saver'])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'settings').mkdir()
            backend = Backend(state=root / 'state')
            backend.preferences = Preferences(state=root / 'state', repo=root)
            backend.preferences.save(migrated)
            backend.thermal_change(max_temp_c=78)
            self.assertEqual(backend.preferences.read()['thermal']['max_temp_c'], 78)
            with self.assertRaises(SettingsError):
                backend.thermal_change(max_temp_c=40)
            with self.assertRaises(SettingsError):
                backend.thermal_change(max_temp_c=110)
            backend.power_policy_change(
                battery_profile='balanced',
                lower_refresh_profiles=['balanced', 'power-saver'],
            )
            saved = backend.preferences.read()['power']
            self.assertEqual(saved['battery_profile'], 'balanced')
            self.assertNotIn('reduce_effects_profiles', saved)
            self.assertEqual(saved['lower_refresh_profiles'], ['power-saver', 'balanced'])
            with self.assertRaises(SettingsError):
                backend.power_policy_change(lower_refresh_profiles=['turbo-invalid'])

    def test_power_page_renders_for_desktop_and_all_laptop_vendors(self):
        import gi
        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk
        import settings_app
        import settings_power

        class DummyApp:
            def __init__(self):
                self.sections: list[str] = []
                self.rows: list[tuple[str, str, object]] = []
                self.backend = Backend()
            def section(self, box, title):
                self.sections.append(title)
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                box.append(card)
                return card
            def row(self, card, name, detail='', control=None, aliases=''):
                self.rows.append((name, detail, control))
                return Gtk.Box()
            def toggle(self, value, cb):
                return Gtk.Switch(active=bool(value))
            def dropdown(self, labels, index, cb):
                return Gtk.DropDown.new_from_strings(list(labels))
            def slider(self, value, cb, low, high, suffix='%'):
                return Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, low, high, 1)
            def button(self, label, cb):
                return Gtk.Button(label=label)
            def change(self, fn, refresh=True):
                return None

        base = {
            'current': 'balanced',
            'profiles': ['power-saver', 'balanced', 'performance'],
            'profile_daemon': {'engine': 'tuned-ppd', 'tuned_installed': True, 'tuned_profile': 'kanso-balanced', 'kanso_profiles_mapped': True},
            'can_hibernate': False,
            'idle': {'screensaver': 300, 'lock': 600, 'screen': 600, 'sleep': 1800, 'hibernate': 0},
            'power_policy': power_policy.POWER_DEFAULTS,
            'thermal': power_policy.THERMAL_DEFAULTS,
            'temperatures': {'cpu_c': 33.0, 'cpu_sensor': 'thinkpad', 'gpu_c': None},
            'thermal_live': {'throttling': False, 'boost_capped': False},
            'boost': {'supported': True, 'enabled': False, 'writable': True},
            'sleep_modes': {'available': ['s2idle'], 'active': 's2idle', 'can_switch': False, 'configured': 'auto'},
            'usb_wakeup_enabled': 1,
            'power_tuning': {'active': True},
        }

        # Desktop: zero Battery/Charging/On-battery/Efficiency cards (all laptop-only)
        desktop_app = DummyApp()
        settings_power.build_power(desktop_app, Gtk.Box(), {**base, 'batteries': [], 'battery_telemetry': [], 'charging': None})
        self.assertNotIn('Battery', desktop_app.sections)
        self.assertNotIn('Charging', desktop_app.sections)
        self.assertNotIn('Efficiency', desktop_app.sections)
        self.assertFalse(any(name == 'Reduce visual effects' for name, _, _ in desktop_app.rows))
        self.assertIn('Thermal guard', desktop_app.sections)
        self.assertIn('Sleep & hibernation', desktop_app.sections)
        self.assertIn('When inactive', desktop_app.sections)
        # No TuneD jargon, no System power tuning row, no (thinkpad) sensor noise, no false Boost paused at 33C
        all_details = ' '.join(detail for _, detail, _ in desktop_app.rows)
        self.assertNotIn('TuneD', all_details)
        self.assertNotIn('thinkpad', all_details)
        self.assertNotIn('Boost paused', all_details)
        self.assertIn('Optimized Kanso power schemes active', all_details)
        self.assertFalse(any(name == 'System power tuning' for name, _, _ in desktop_app.rows))
        sleep_row = next((detail, ctrl) for name, detail, ctrl in desktop_app.rows if name == 'Sleep mode')
        self.assertEqual(sleep_row[0], '')
        self.assertIsNotNone(sleep_row[1])
        _, s2idle_body = settings_power._sleep_mode_info_copy(base['sleep_modes'], '#1f8a4c')
        self.assertIn('<b><i><span foreground="#1f8a4c">choose Hibernate</span></i></b>', s2idle_body)
        # No lid on a desktop: the lid-closed Keep awake option stays hidden
        self.assertFalse(any(name == 'Keep awake with the lid closed' for name, _, _ in desktop_app.rows))
        self.assertTrue(any(name == 'Ambient screen' for name, _, _ in desktop_app.rows))
        self.assertFalse(any(name == 'Ambient style' for name, _, _ in desktop_app.rows))

        # Laptop with IdeaPad conservation_mode + hibernation enabled
        ideapad_app = DummyApp()
        settings_power.build_power(ideapad_app, Gtk.Box(), {
            **base,
            'can_hibernate': True,
            'batteries': [{'name': 'BAT0', 'capacity': 62, 'status': 'Discharging'}],
            'battery_telemetry': [{'name': 'BAT0', 'power_watts': 7.5, 'health_pct': 94, 'cycle_count': 42, 'time_remaining_min': 310}],
            'charging': {'mode': 'conservation', 'supported': True, 'ready': True, 'conservation_enabled': True, 'battery': 'BAT0', 'detail': 'Discharging', 'charging': False},
        })
        self.assertIn('Battery', ideapad_app.sections)
        self.assertIn('Charging', ideapad_app.sections)
        self.assertIn('Efficiency', ideapad_app.sections)
        self.assertIn('When inactive (On battery)', ideapad_app.sections)
        self.assertTrue(any(name == 'Battery conservation' for name, _, _ in ideapad_app.rows))
        self.assertTrue(any(name == 'Max CPU temperature' for name, _, _ in ideapad_app.rows))
        self.assertTrue(any(name == 'Sleep mode' for name, _, _ in ideapad_app.rows))
        self.assertTrue(any(name == 'Hibernate after suspend' for name, _, _ in ideapad_app.rows))
        usb_row = next((name, detail) for name, detail, _ in ideapad_app.rows if name == 'Block USB sleep wakeups')
        self.assertIn('prevents accidental wakeups', usb_row[1])
        self.assertNotIn('in a bag', usb_row[1])

        # Laptop: lid-closed Keep awake lives with Sleep, default off
        lid_row = next(ctrl for name, _, ctrl in ideapad_app.rows if name == 'Keep awake with the lid closed')
        self.assertFalse(lid_row.get_active())

        # Automatic AC/battery rows follow the toggle above them
        auto_names = [name for name, _, _ in ideapad_app.rows]
        self.assertIn('On battery', auto_names)
        self.assertIn('Plugged in', auto_names)
        manual_app = DummyApp()
        settings_power.build_power(manual_app, Gtk.Box(), {
            **base,
            'batteries': [{'name': 'BAT0', 'capacity': 62, 'status': 'Discharging'}],
            'battery_telemetry': [],
            'charging': None,
            'power_policy': {**power_policy.POWER_DEFAULTS, 'auto_profile': False},
        })
        manual_names = [name for name, _, _ in manual_app.rows]
        self.assertNotIn('On battery', manual_names)
        self.assertNotIn('Plugged in', manual_names)

        # Profile selectors are the custom dot+tick pickers, not GtkDropDown
        profile_ctrl = next(ctrl for name, _, ctrl in ideapad_app.rows if name == 'Power profile')
        self.assertIsInstance(profile_ctrl, Gtk.MenuButton)
        self.assertTrue(profile_ctrl.has_css_class('profile-picker'))
        tick = settings_power._profile_check(True)
        tick.set_profile_active(False)
        tick.set_profile_active(True)

        # The single selector still offers Ultra (Settings is its enable path)
        picker = settings_power._profile_single_select(
            DummyApp(), ['ultra-power-saver', 'power-saver', 'balanced'], 'power-saver', lambda prof: True)
        menu = picker.get_popover().get_child()
        row_labels = []
        child = menu.get_first_child()
        while child is not None:
            parts = child.get_child()
            texts = []
            part = parts.get_first_child()
            while part is not None:
                if isinstance(part, Gtk.Label):
                    texts.append(part.get_text())
                part = part.get_next_sibling()
            row_labels.append(texts[0] if texts else '')
            child = child.get_next_sibling()
        self.assertEqual(row_labels, ['Ultra power saver', 'Power saver', 'Balanced'])

        # Searching "awake" finds the Power page and the lid row on it
        power_aliases = next(aliases for key, _, _, aliases in settings_app.PAGES if key == 'power')
        self.assertTrue(settings_app.search_matches(['awake'], power_aliases))
        probe_box = Gtk.Box()
        probe_row = Gtk.Box()
        probe_row._search_text = 'keep awake with the lid closed lid closed shut suspend keep awake downloads agents background work'
        probe_box.append(probe_row)
        match, _ = settings_app.Settings._find_search_match(probe_box, ['awake'])
        self.assertIs(match, probe_row)

        # Indented automatic-profile group has no guide line; search clear is round/transparent
        app_src = (Path(__file__).resolve().parents[1] / 'scripts/settings_app.py').read_text(encoding='utf-8')
        auto_block = app_src.split('.power-auto-group')[1].split('}}')[0]
        self.assertNotIn('border-left', auto_block)
        self.assertIn('button.search-clear', app_src)

        # Ultra Power Saver active state renders clear turbo-paused status in Settings
        ultra_app = DummyApp()
        settings_power.build_power(ultra_app, Gtk.Box(), {
            **base,
            'current': 'ultra-power-saver',
            'profiles': ['ultra-power-saver', 'power-saver', 'balanced', 'performance'],
            'batteries': [{'name': 'BAT0', 'capacity': 40, 'status': 'Discharging'}],
            'battery_telemetry': [],
            'charging': None,
        })
        ultra_detail = next(detail for name, detail, _ in ultra_app.rows if name == 'Power profile')
        self.assertIn('Turbo Boost paused', ultra_detail)

        # Profile multi-select summary labels
        self.assertEqual(settings_power.format_profile_selection([]), 'Off')
        self.assertEqual(settings_power.format_profile_selection(['power-saver']), 'Power saver')
        self.assertEqual(settings_power.format_profile_selection(['power-saver', 'balanced']), 'Saver, Balanced')
        self.assertEqual(settings_power.format_profile_selection(['power-saver', 'balanced', 'performance']), 'All profiles')

        # Concise non-truncating battery status + full tooltip
        short, tip = settings_power._battery_status_display(
            {'name': 'BAT0', 'capacity': 80, 'status': 'Not charging'},
            {'battery': 'BAT0', 'start': 40, 'detail': 'Plugged in · waiting to drop below 40%'},
        )
        self.assertEqual(short, 'Paused until 40%')
        self.assertEqual(tip, 'Plugged in · waiting to drop below 40%')

        specs = settings_power._battery_specs(
            {'name': 'BAT0', 'capacity': 62, 'status': 'Discharging'},
            {'power_watts': 7.5, 'health_pct': 72, 'energy_full_wh': 30.0, 'energy_full_design_wh': 42.0, 'cycle_count': 441, 'time_remaining_min': 208},
            None,
        )
        self.assertEqual(
            specs,
            [
                ('Status', 'Discharging', 'Discharging'),
                ('Power draw', '7.5 W', '7.5 W'),
                ('Health', '72%', '72%'),
                ('Capacity', '30.0 / 42.0 Wh', '30.0 / 42.0 Wh'),
                ('Cycles', '441', '441'),
            ],
        )
        self.assertEqual(
            settings_power._battery_estimate_text(
                {'status': 'Discharging'},
                {'time_remaining_min': 208},
            ),
            'Estimated 3h 28m remaining',
        )
        self.assertIsNotNone(settings_app.Settings.build_power)

    def test_power_bench_suite_summary_and_svg_chart(self):
        import power_bench_suite
        with tempfile.TemporaryDirectory() as tmp:
            suite_dir = Path(tmp)
            for label, w, c in (
                ('stock_balanced_idle', 7.2, 44.0),
                ('stock_powersaver_idle', 5.8, 40.0),
                ('opt_idle', 4.4, 35.0),
                ('stock_balanced_youtube', 12.1, 52.0),
                ('stock_powersaver_youtube', 9.5, 45.0),
                ('opt_sw_youtube', 7.8, 38.0),
                ('opt_vaapi_youtube', 6.4, 36.0),
            ):
                (suite_dir / f'{label}.json').write_text(
                    json.dumps({
                        'label': label,
                        'duration_sec': 300.0,
                        'avg_watts': w,
                        'avg_watts_instant': w,
                        'min_watts': round(w - 0.5, 2),
                        'max_watts': round(w + 0.8, 2),
                        'projected_battery_hours': round(30.0 / w, 2),
                        'avg_cpu_c': c,
                        'max_cpu_c': c + 2.0,
                        'meta': {'avg_browser_cpu_pct': 8.0, 'avg_rdd_cpu_pct': 1.2, 'avg_antigravity_cpu_pct': 0.0},
                    }),
                    encoding='utf-8',
                )
            summary = power_bench_suite.build_suite_summary(suite_dir)
            self.assertEqual(len(summary['rows']), 7)
            self.assertEqual(summary['missing'], [])
            svg = power_bench_suite.render_comparison_svg(summary, dark=True)
            self.assertIn('<svg', svg)
            self.assertIn('Kanso OS Tuned + VA-API', svg)
            self.assertIn('6.40 W', svg)
        # Ensure argparse help strings parse cleanly on Python 3.14 (no unescaped '%').
        self.assertEqual(power_bench_suite.main(['run', '--phase', 'stock', '--close-apps', '--dry-run']), 0)

    def test_battery_controller_releases_lock_immediately_on_sigterm(self):
        import fcntl
        import signal
        import time

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bat = root / 'supplies/BAT0'
            bat.mkdir(parents=True)
            (bat / 'type').write_text('Battery\n', encoding='utf-8')
            (bat / 'capacity').write_text('70\n', encoding='utf-8')
            (bat / 'status').write_text('Discharging\n', encoding='utf-8')
            runtime = root / 'runtime'
            runtime.mkdir()
            env = {
                **os.environ,
                'XDG_RUNTIME_DIR': str(runtime),
                'DOTFILES_POWER_SUPPLY_ROOT': str(root / 'supplies'),
                'DOTFILES_BATTERY_MODE_INTERVAL': '30',
            }
            proc = subprocess.Popen(
                ['bash', str(ROOT / 'scripts/battery_mode_controller.sh')],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                lock_path = runtime / 'battery-mode.lock'
                for _ in range(40):
                    if (runtime / 'battery-mode.state').is_file():
                        break
                    time.sleep(0.05)
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=2)
                with lock_path.open('a') as handle:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(handle, fcntl.LOCK_UN)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_battery_controller_discovers_bat1_only_and_desktop_setup_is_battery_agnostic(self):
        # BAT1-only laptop: the session controller must find the battery (not
        # assume BAT0) and publish its mode state without error.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bat = root / 'supplies/BAT1'
            bat.mkdir(parents=True)
            for key, value in {
                'type': 'Battery', 'capacity': '65', 'status': 'Discharging',
                'charge_control_start_threshold': '40', 'charge_control_end_threshold': '85',
            }.items():
                (bat / key).write_text(value + '\n', encoding='utf-8')
            runtime = root / 'runtime'
            runtime.mkdir()
            env = {
                **os.environ,
                'XDG_RUNTIME_DIR': str(runtime),
                'DOTFILES_POWER_SUPPLY_ROOT': str(root / 'supplies'),
                'DOTFILES_BATTERY_MODE_ONCE': '1',
            }
            proc = subprocess.run(
                ['bash', str(ROOT / 'scripts/battery_mode_controller.sh')],
                env=env, capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            state_path = runtime / 'battery-mode.state'
            self.assertTrue(state_path.is_file())
            mode_val = state_path.read_text(encoding='utf-8').strip()
            # Match hardware thresholds to the saved mode: a repeat poll must skip rewriting
            # battery-mode.state so battery-mode-root's inotifywait stays asleep.
            if mode_val.startswith('manual:'):
                _, start_v, stop_v = mode_val.split(':')
                (bat / 'charge_control_start_threshold').write_text(start_v + '\n', encoding='utf-8')
                (bat / 'charge_control_end_threshold').write_text(stop_v + '\n', encoding='utf-8')
            inode_before = state_path.stat().st_ino
            proc2 = subprocess.run(
                ['bash', str(ROOT / 'scripts/battery_mode_controller.sh')],
                env=env, capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(proc2.returncode, 0, proc2.stderr)
            self.assertEqual(state_path.stat().st_ino, inode_before)
            # Simulate firmware resetting charge thresholds on suspend/resume: even though
            # the mode string is unchanged, write_mode_state must rewrite to wake root.
            if mode_val.startswith('manual:'):
                (bat / 'charge_control_end_threshold').write_text('100\n', encoding='utf-8')
                proc3 = subprocess.run(
                    ['bash', str(ROOT / 'scripts/battery_mode_controller.sh')],
                    env=env, capture_output=True, text=True, timeout=20,
                )
                self.assertEqual(proc3.returncode, 0, proc3.stderr)
                self.assertNotEqual(state_path.stat().st_ino, inode_before)

        # No-battery desktop: controller exits cleanly with no state spam.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'supplies').mkdir()
            runtime = root / 'runtime'
            runtime.mkdir()
            env = {
                **os.environ,
                'XDG_RUNTIME_DIR': str(runtime),
                'DOTFILES_POWER_SUPPLY_ROOT': str(root / 'supplies'),
                'DOTFILES_BATTERY_MODE_ONCE': '1',
            }
            proc = subprocess.run(
                ['bash', str(ROOT / 'scripts/battery_mode_controller.sh')],
                env=env, capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

        # desktop_setup.sh must discover any battery's thresholds, not BAT0 only.
        desktop_setup = (ROOT / 'scripts/system/desktop_setup.sh').read_text(encoding='utf-8')
        self.assertNotIn('/sys/class/power_supply/BAT0/', desktop_setup)
        self.assertIn('/sys/class/power_supply/*', desktop_setup)
        self.assertIn('charge_stop_threshold', desktop_setup)

    def test_thermal_guard_daemon_wakes_immediately_on_sigterm(self):
        import signal
        import time

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = root / 'runtime'
            runtime.mkdir()
            prefs = root / 'preferences.json'
            prefs.write_text(json.dumps({'thermal': {'enabled': False}}), encoding='utf-8')
            env = {
                **os.environ,
                'XDG_RUNTIME_DIR': str(runtime),
            }
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / 'scripts/thermal_guard.py'), '--prefs', str(prefs)],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                state_path = runtime / 'kanso-thermal-state.json'
                for _ in range(40):
                    if state_path.is_file():
                        break
                    time.sleep(0.05)
                self.assertTrue(state_path.is_file())
                t0 = time.monotonic()
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=2)
                self.assertLess(time.monotonic() - t0, 1.0)
                self.assertEqual(proc.returncode, 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_power_benchmark_summary_and_comparison(self):
        before_samples = [
            {'t': 0.0, 'capacity': 80, 'power_watts': 14.0, 'energy_now_wh': 40.0, 'energy_full_wh': 50.0, 'cpu_c': 72.0},
            {'t': 900.0, 'capacity': 73, 'power_watts': 14.0, 'energy_now_wh': 36.5, 'energy_full_wh': 50.0, 'cpu_c': 96.0},
        ]
        after_samples = [
            {'t': 0.0, 'capacity': 80, 'power_watts': 8.0, 'energy_now_wh': 40.0, 'energy_full_wh': 50.0, 'cpu_c': 58.0},
            {'t': 900.0, 'capacity': 76, 'power_watts': 8.0, 'energy_now_wh': 38.0, 'energy_full_wh': 50.0, 'cpu_c': 74.0},
        ]
        r_before = power_bench.summarize_samples(before_samples, label='baseline', duration_sec=900.0)
        r_after = power_bench.summarize_samples(after_samples, label='optimized', duration_sec=900.0)
        diff = power_bench.compare_reports(r_before, r_after)
        self.assertEqual(r_before['avg_watts'], 14.0)
        self.assertEqual(r_after['avg_watts'], 8.0)
        self.assertEqual(diff['watt_savings_pct'], 42.9)
        self.assertEqual(diff['max_cpu_c_before'], 96.0)
        self.assertEqual(diff['max_cpu_c_after'], 74.0)

        # Short 5-minute runs where EC energy_now quantizes identically to 0.75 Wh
        # must use milliwatt-resolution power_now averages instead of flat 9.0 W.
        q_before = power_bench.summarize_samples([
            {'t': 0.0, 'capacity': 53, 'power_watts': 9.52, 'energy_now_wh': 15.80, 'energy_full_wh': 29.8, 'cpu_c': 45.4},
            {'t': 300.0, 'capacity': 50, 'power_watts': 9.52, 'energy_now_wh': 15.05, 'energy_full_wh': 29.8, 'cpu_c': 48.0},
        ], label='q1', duration_sec=300.0)
        q_after = power_bench.summarize_samples([
            {'t': 0.0, 'capacity': 18, 'power_watts': 8.28, 'energy_now_wh': 5.29, 'energy_full_wh': 29.4, 'cpu_c': 37.1},
            {'t': 300.0, 'capacity': 15, 'power_watts': 8.28, 'energy_now_wh': 4.54, 'energy_full_wh': 29.4, 'cpu_c': 38.0},
        ], label='q2', duration_sec=300.0)
        q_diff = power_bench.compare_reports(q_before, q_after)
        self.assertEqual(q_diff['watts_before'], 9.52)
        self.assertEqual(q_diff['watts_after'], 8.28)
        self.assertEqual(q_diff['watt_savings_pct'], 13.0)


if __name__ == '__main__':
    unittest.main()
