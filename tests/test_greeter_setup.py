from __future__ import annotations

import importlib.util
import os
import json
import stat
import tempfile
import textwrap
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "scripts/system/greeter_setup.py"
SPEC = importlib.util.spec_from_file_location("greeter_setup", MODULE_PATH)
greeter_setup = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(greeter_setup)


VENDOR_GREETER = """[Unit]
Description=Greeter daemon
After=systemd-user-sessions.service plymouth-quit-wait.service
After=getty@tty1.service
Conflicts=getty@tty1.service

[Service]
Type=simple
ExecStart=greetd
IgnoreSIGPIPE=no
SendSIGHUP=yes
TimeoutStopSec=30s
KeyringMode=shared
Restart=always
RestartSec=1
StartLimitBurst=5
StartLimitInterval=30

[Install]
Alias=display-manager.service
"""
VENDOR_LY = """[Unit]
Description=TUI display manager
After=getty@%i.service
Conflicts=getty@%i.service
[Service]
ExecStart=/usr/bin/ly-dm
[Install]
WantedBy=multi-user.target
"""


class GreeterSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="greeter-setup-test-")
        self.root = Path(self.temp.name)
        (self.root / "usr/lib").mkdir(parents=True)
        (self.root / "usr/lib/os-release").write_text('ID=arch\nNAME="Arch Linux"\n')
        (self.root / "usr/lib/systemd/system").mkdir(parents=True)
        (self.root / "usr/lib/systemd/system/greetd.service").write_text(VENDOR_GREETER)
        (self.root / "usr/lib/systemd/system/ly@.service").write_text(VENDOR_LY)
        (self.root / "usr/lib/systemd/system/getty@.service").write_text("[Unit]\nDescription=Getty\n")
        (self.root / "usr/bin").mkdir()
        for program in ("greetd", "regreet", "cage", "dbus-run-session"):
            path = self.root / "usr/bin" / program
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        (self.root / "etc/pam.d").mkdir(parents=True)
        source_pam = b'auth include login\naccount include login\npassword include login\nsession include login\nsession optional pam_gnome_keyring.so auto_start\n'
        (self.root / "etc/pam.d/ly").write_bytes(source_pam)
        (self.root / "etc/passwd").parent.mkdir(parents=True, exist_ok=True)
        (self.root / "etc/passwd").write_text("root:x:0:0:root:/root:/bin/sh\ngreeter:x:971:971:greeter:/:/usr/bin/nologin\n")
        self.units_dir = self.root / "etc/systemd/system"
        self.units_dir.mkdir(parents=True, exist_ok=True)
        self.log = self.root / "systemctl.log"
        self.systemctl = self.root / "fake-systemctl"
        self.systemctl.write_text(
            textwrap.dedent(
                """\
                #!/usr/bin/env python3
                import os, pathlib, sys
                args = sys.argv[1:]
                root_arg = next(value for value in args if value.startswith('--root='))
                root = pathlib.Path(root_arg.split('=', 1)[1])
                args.remove(root_arg)
                verb, unit = args
                with open(os.environ['FAKE_SYSTEMCTL_LOG'], 'a') as log:
                    log.write(verb + ' ' + unit + '\\n')
                if os.environ.get('FAKE_SYSTEMCTL_FAIL') == verb:
                    raise SystemExit(1)
                if verb == 'disable' and unit == 'ly@tty2.service':
                    base = root / 'etc/systemd/system'
                    for current, dirs, files in os.walk(base, followlinks=False):
                        for name in files:
                            link = pathlib.Path(current) / name
                            if name == 'ly@tty2.service' and link.is_symlink():
                                link.unlink()
                elif verb == 'enable' and unit == 'greetd.service':
                    link = root / 'etc/systemd/system/display-manager.service'
                    link.parent.mkdir(parents=True, exist_ok=True)
                    link.symlink_to('/etc/systemd/system/greetd.service')
                else:
                    raise SystemExit(2)
                """
            )
        )
        self.systemctl.chmod(0o755)
        self.old_env = os.environ.copy()
        os.environ["KANSO_GREETER_TESTING"] = "1"
        os.environ["KANSO_GREETER_ROOT"] = str(self.root)
        os.environ["KANSO_GREETER_SYSTEMCTL"] = str(self.systemctl)
        os.environ["FAKE_SYSTEMCTL_LOG"] = str(self.log)
        os.environ.pop("FAKE_SYSTEMCTL_FAIL", None)
        self.setup = greeter_setup.GreeterSetup(self.root, testing=True)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old_env)
        self.temp.cleanup()

    def symlink(self, rel: str, target: str):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)

    def test_dry_run_is_non_mutating_and_does_not_call_package_manager(self):
        before = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        with patch("builtins.print"):
            self.assertEqual(self.setup.dry_run(), 0)
        after = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        self.assertEqual(after, before)
        self.assertFalse(self.log.exists())

    def test_ly_session_registration_is_normalized_without_changing_authentication(self):
        pam = self.root / 'etc/pam.d/ly'
        original = pam.read_bytes()
        legacy = original.replace(b'session include login', b'-session optional pam_systemd.so class=greeter\n-session optional pam_elogind.so\nsession include login')
        pam.write_bytes(legacy)
        self.setup.apply(skip_packages=True)
        current = self.root / 'etc/pam.d/greetd'
        self.assertEqual(original, current.read_bytes())
        self.assertEqual(legacy, pam.read_bytes())
        # Model an old complete receipt with the original copied Ly session rules.
        state = self.setup._state()
        current.write_bytes(legacy)
        state['files_written']['etc/pam.d/greetd']['sha256'] = greeter_setup.digest(legacy)
        self.setup._atomic_state(state)
        self.setup.refresh()
        self.assertEqual(original, current.read_bytes())
        self.assertEqual(legacy, pam.read_bytes())
        self.assertEqual(['disable ly@tty2.service', 'enable greetd.service'], self.log.read_text().splitlines())

    def test_fresh_arch_without_ly_uses_standard_greetd_pam_and_rolls_back(self):
        (self.root / 'etc/pam.d/ly').unlink()
        (self.root / 'usr/lib/systemd/system/ly@.service').unlink()
        (self.root / 'etc/pam.d/system-local-login').write_text('auth include system-login\n')
        (self.root / 'etc/pam.d/greetd').write_bytes(greeter_setup.STOCK_GREETD_PAM)
        self.setup.dry_run()
        self.setup.apply(skip_packages=True)
        self.assertEqual(['enable greetd.service'], self.log.read_text().splitlines())
        self.assertEqual(greeter_setup.STOCK_GREETD_PAM, (self.root / 'etc/pam.d/greetd').read_bytes())
        self.setup.rollback()
        self.assertFalse((self.root / 'etc/systemd/system/display-manager.service').exists())
        self.assertEqual(greeter_setup.STOCK_GREETD_PAM, (self.root / 'etc/pam.d/greetd').read_bytes())

    def test_fresh_arch_refuses_unrecognized_authentication_stack(self):
        (self.root / 'etc/pam.d/ly').unlink()
        (self.root / 'usr/lib/systemd/system/ly@.service').unlink()
        (self.root / 'etc/pam.d/system-local-login').write_text('auth include system-login\n')
        original = b'auth sufficient pam_permit.so\n'
        (self.root / 'etc/pam.d/greetd').write_bytes(original)
        with self.assertRaises(greeter_setup.SetupError):
            self.setup.apply(skip_packages=True)
        self.assertFalse(self.log.exists())
        self.assertEqual(original, (self.root / 'etc/pam.d/greetd').read_bytes())
        self.assertFalse(self.setup.state_dir.exists())

    def test_apply_and_rollback_restore_config_pam_assets_and_exact_links(self):
        original_config = b"operator config\n"
        original_pam = b"operator PAM\n"
        original_image = b"operator image bytes"
        targets = {
            "etc/greetd/config.toml": original_config,
            "etc/pam.d/greetd": original_pam,
            "usr/share/backgrounds/kanso-mark.png": original_image,
        }
        for rel, data in targets.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o600)
        self.symlink("etc/systemd/system/multi-user.target.wants/ly@tty2.service", "../../../../usr/lib/systemd/system/ly@.service")
        self.symlink("etc/systemd/system/getty.target.wants/getty@tty1.service", "../../../../usr/lib/systemd/system/getty@.service")
        ly_link = self.root / "etc/systemd/system/multi-user.target.wants/ly@tty2.service"
        getty_link = self.root / "etc/systemd/system/getty.target.wants/getty@tty1.service"
        dm_link = self.root / "etc/systemd/system/display-manager.service"
        ly_target, getty_target = os.readlink(ly_link), os.readlink(getty_link)

        self.assertEqual(self.setup.apply(skip_packages=True), 0)
        installed_config = (self.root / "etc/greetd/config.toml").read_text()
        self.assertIn("vt = 1", installed_config)
        self.assertIn("user = \"greeter\"", installed_config)
        self.assertNotIn("initial_session", installed_config)
        self.assertEqual((self.root / "etc/pam.d/greetd").read_bytes(), (self.root / "etc/pam.d/ly").read_bytes())
        service = (self.root / "etc/systemd/system/greetd.service").read_text()
        self.assertIn("Conflicts=getty@tty1.service getty@tty2.service", service)
        self.assertIn("After=getty@tty1.service", service)
        self.assertFalse(ly_link.exists())
        self.assertTrue((self.root / "etc/systemd/system/display-manager.service").is_symlink())
        self.assertEqual(os.readlink(getty_link), getty_target)
        self.assertEqual(os.readlink(dm_link), "/etc/systemd/system/greetd.service")
        calls = self.log.read_text().splitlines()
        self.assertEqual(calls, ["disable ly@tty2.service", "enable greetd.service"])
        self.assertTrue(all("--now" not in call and "start" not in call for call in calls))

        self.assertEqual(self.setup.rollback(), 0)
        for rel, data in targets.items():
            self.assertEqual((self.root / rel).read_bytes(), data)
            self.assertEqual(stat.S_IMODE((self.root / rel).stat().st_mode), 0o600)
        self.assertFalse((self.root / "etc/systemd/system/greetd.service").exists())
        self.assertFalse((self.root / "etc/systemd/system/display-manager.service").exists())
        self.assertFalse((self.root / "etc/greetd/regreet.toml").exists())
        self.assertEqual(os.readlink(ly_link), ly_target)
        self.assertEqual(os.readlink(getty_link), getty_target)
        self.assertFalse(dm_link.exists())
        self.assertFalse(self.setup.state_dir.exists())

    def test_previous_complete_receipt_refreshes_with_the_new_shared_visual(self):
        self.setup.apply(skip_packages=True)
        state = json.loads(self.setup.state_file.read_text())
        added = [
            'usr/local/lib/kanso-greeter/scene_visuals.py',
            'usr/local/lib/kanso-greeter/login_style.py',
            'usr/local/lib/kanso-greeter/login_clock.py',
            'usr/local/lib/kanso-greeter/clock-fonts.zip',
        ]
        for rel in added:
            state['files_before'].pop(rel)
            state['files_written'].pop(rel)
            (self.root / rel).unlink()
        self.setup._atomic_state(state)
        before = state['files_before'].copy()
        self.setup.refresh()
        upgraded = json.loads(self.setup.state_file.read_text())
        self.assertEqual({k: v for k, v in upgraded['files_before'].items() if k not in added}, before)
        for rel in added:
            self.assertFalse(upgraded['files_before'][rel]['exists'])
            self.assertTrue((self.root / rel).is_file())
        with zipfile.ZipFile(self.root / added[-1]) as fonts:
            for name in ('Manrope[wght].ttf', 'OFL.txt', 'FONTLOG.txt'):
                relative = f'y2k/fonts/manrope/{name}'
                self.assertEqual(fonts.read(relative), (REPO_ROOT / 'themes' / relative).read_bytes())
        self.setup.rollback()
        for rel in added:
            self.assertFalse((self.root / rel).exists())

    def test_published_appearance_replaces_old_palette_and_survives_refresh(self):
        self.setup.apply(skip_packages=True)
        state = self.setup._state()
        for relative in greeter_setup.MANAGED_FILES[-2:]:
            state['files_before'].pop(relative)
            state['files_written'].pop(relative)
            (self.root / relative).unlink()
        self.setup._atomic_state(state)
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            for relative, name in greeter_setup.APPEARANCE_FILES.items():
                (staged / name).write_bytes((self.root / relative).read_bytes())
            saved = staged / 'appearance.json'
            appearance = json.loads(saved.read_text())
            appearance['colors']['theme'] = 'dot_mono'
            appearance['name'] = 'Desktop'
            saved.write_text(json.dumps(appearance))
            self.setup.refresh(staged)
            self.assertTrue((self.root / greeter_setup.MANAGED_FILES[-1]).is_file())
            self.setup.refresh()
            self.assertEqual(appearance, json.loads((self.root / 'etc/greetd/appearance.json').read_text()))
            self.assertIn('greeting_msg = "Desktop"', (self.root / 'etc/greetd/regreet.toml').read_text())
            saved.unlink()
            saved.symlink_to(self.root / 'etc/greetd/appearance.json')
            with self.assertRaises(greeter_setup.SetupError):
                self.setup.refresh(staged)
        self.setup.rollback()
        self.assertFalse((self.root / 'etc/greetd/appearance.json').exists())

    def test_refresh_retains_original_rollback_and_does_not_restart_login(self):
        config = self.root / 'etc/greetd/config.toml'
        config.parent.mkdir(parents=True)
        config.write_text('original operator configuration\n')
        self.setup.apply(skip_packages=True)
        original = self.setup._state()['files_before']
        self.setup.refresh()
        self.assertEqual(original, self.setup._state()['files_before'])
        self.assertIn('/usr/local/libexec/kanso-greeter', config.read_text())
        self.assertEqual(0o755, stat.S_IMODE((self.root / 'usr/local/libexec/kanso-greeter').stat().st_mode))
        self.assertEqual(['disable ly@tty2.service', 'enable greetd.service'], self.log.read_text().splitlines())
        self.setup.rollback()
        self.assertEqual('original operator configuration\n', config.read_text())
        self.assertFalse((self.root / 'usr/local/libexec/kanso-greeter').exists())

    def test_legacy_installation_refresh_extends_rollback_receipt(self):
        self.setup.apply(skip_packages=True)
        state = self.setup._state()
        for rel in greeter_setup.MANAGED_FILES[7:]:
            state['files_before'].pop(rel)
            state['files_written'].pop(rel)
            (self.root / rel).unlink()
        self.setup._atomic_state(state)
        self.setup.refresh()
        self.assertFalse(self.setup._state()['files_before']['usr/local/libexec/kanso-greeter']['exists'])
        self.setup.rollback()
        self.assertFalse((self.root / 'usr/local/libexec/kanso-greeter').exists())

    def test_refresh_upgrades_the_boot_terminal_handoff_without_restarting_login(self):
        fixed = self.setup._unit_for_login()
        old = fixed.replace(b'Conflicts=getty@tty1.service getty@tty2.service', b'Conflicts=getty@tty2.service').replace(b'After=getty@tty1.service', b'After=getty@tty2.service')
        with patch.object(self.setup, '_unit_for_login', return_value=old):
            self.setup.apply(skip_packages=True)
        self.setup.refresh()
        self.assertEqual(fixed, (self.root/'etc/systemd/system/greetd.service').read_bytes())
        self.assertIn('vt = 1', (self.root/'etc/greetd/config.toml').read_text())
        self.assertEqual(['disable ly@tty2.service', 'enable greetd.service'], self.log.read_text().splitlines())
        self.setup.rollback()
        self.assertFalse((self.root/'etc/systemd/system/greetd.service').exists())

    def test_failed_enable_recovers_files_and_ly_enablement(self):
        self.symlink("etc/systemd/system/multi-user.target.wants/ly@tty2.service", "../../../../usr/lib/systemd/system/ly@.service")
        original_link = self.root / "etc/systemd/system/multi-user.target.wants/ly@tty2.service"
        original_target = os.readlink(original_link)
        os.environ["FAKE_SYSTEMCTL_FAIL"] = "enable"
        with self.assertRaisesRegex(greeter_setup.SetupError, "changes were rolled back"):
            self.setup.apply(skip_packages=True)
        self.assertEqual(os.readlink(original_link), original_target)
        self.assertFalse((self.root / "etc/systemd/system/greetd.service").exists())
        self.assertFalse((self.root / "etc/greetd/config.toml").exists())
        self.assertFalse(self.setup.state_dir.exists())

    def test_rollback_recovers_a_preparing_state_after_ly_was_disabled(self):
        self.symlink("etc/systemd/system/multi-user.target.wants/ly@tty2.service", "../../../../usr/lib/systemd/system/ly@.service")
        ly_link = self.root / "etc/systemd/system/multi-user.target.wants/ly@tty2.service"
        original_target = os.readlink(ly_link)
        atomic_state = self.setup._atomic_state

        def interrupt_after_disable(state):
            if state.get("phase") == "preparing" and state.get("links_applied") != state.get("links_before"):
                raise KeyboardInterrupt("simulated process interruption")
            atomic_state(state)

        with patch.object(self.setup, "_atomic_state", side_effect=interrupt_after_disable):
            with self.assertRaises(KeyboardInterrupt):
                self.setup.apply(skip_packages=True)
        self.assertFalse(ly_link.exists())
        self.assertTrue(self.setup.state_file.exists())

        self.setup.rollback()
        self.assertEqual(os.readlink(ly_link), original_target)
        self.assertFalse((self.root / "etc/systemd/system/greetd.service").exists())
        self.assertFalse((self.root / "etc/greetd/config.toml").exists())
        self.assertFalse(self.setup.state_dir.exists())

    def test_rollback_refuses_modified_file_without_changing_other_state(self):
        self.setup.apply(skip_packages=True)
        config = self.root / "etc/greetd/config.toml"
        config.write_text("administrator change\n")
        before_links = self.setup._link_map()
        with self.assertRaisesRegex(greeter_setup.SetupError, "created or changed outside setup"):
            self.setup.rollback()
        self.assertEqual(config.read_text(), "administrator change\n")
        self.assertEqual(self.setup._link_map(), before_links)
        self.assertTrue(self.setup.state_file.exists())

    def test_existing_display_manager_alias_is_preserved_and_refused(self):
        self.symlink("etc/systemd/system/display-manager.service", "/usr/lib/systemd/system/sddm.service")
        alias = self.root / "etc/systemd/system/display-manager.service"
        with self.assertRaisesRegex(greeter_setup.SetupError, "Existing display-manager.service alias collision"):
            self.setup.apply(skip_packages=True)
        self.assertEqual(os.readlink(alias), "/usr/lib/systemd/system/sddm.service")
        self.assertFalse(self.setup.state_dir.exists())

    def test_greetd_alias_collision_is_rejected_before_any_change(self):
        self.symlink("etc/systemd/system/display-manager.service", "/usr/lib/systemd/system/greetd.service")
        before = self.setup._link_map()
        with self.assertRaisesRegex(greeter_setup.SetupError, "Existing display-manager.service alias collision"):
            self.setup.dry_run()
        self.assertEqual(self.setup._link_map(), before)
        self.assertFalse(self.setup.state_dir.exists())

    def test_apply_failure_after_partial_package_install_restores_package_configs(self):
        # Fake pacman has created the package defaults before returning failure.
        fake_pacman = self.root / "fake-pacman"
        fake_pacman.write_text(
            "#!/usr/bin/env python3\n"
            "from pathlib import Path\n"
            "import os, sys\n"
            "root=Path(os.environ['KANSO_GREETER_ROOT'])\n"
            "(root/'etc/greetd').mkdir(parents=True, exist_ok=True)\n"
            "(root/'etc/greetd/config.toml').write_text('vendor default')\n"
            "(root/'etc/pam.d/greetd').write_text('vendor pam')\n"
            "raise SystemExit(1)\n"
        )
        fake_pacman.chmod(0o755)
        os.environ["KANSO_GREETER_PACMAN"] = str(fake_pacman)
        with self.assertRaises(greeter_setup.SetupError):
            self.setup.apply(skip_packages=False)
        self.assertFalse((self.root / "etc/greetd/config.toml").exists())
        self.assertFalse((self.root / "etc/pam.d/greetd").exists())
        self.assertFalse(self.setup.state_dir.exists())

    def test_packaged_kanso_os_release_refresh_updates_appearance_without_state(self):
        (self.root / "usr/lib/os-release").write_text('ID=kanso\nID_LIKE=arch\nNAME="Kanso OS"\n')
        libexec = self.root / "usr/lib/kanso/libexec"
        libexec.mkdir(parents=True)
        packaged_greeter = libexec / "kanso-greeter"
        packaged_greeter.write_text("#!/bin/sh\nexit 0\n")
        packaged_greeter.chmod(0o755)
        (self.root / "etc/greetd").mkdir(parents=True, exist_ok=True)
        (self.root / "etc/greetd/config.toml").write_text('[default_session]\ncommand = "/usr/lib/kanso/libexec/kanso-greeter"\n')
        (self.root / "usr/share/kanso/greeter").mkdir(parents=True, exist_ok=True)
        (self.root / "usr/share/kanso/greeter/regreet.toml").write_text('[appearance]\ngreeting_msg = "Welcome"\n')
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            appearance = {
                "name": "Sea Glass",
                "mode": "dark",
                "colors": {"bg": "#0b1416", "surface": "#122124", "elevated": "#1a3034", "fg": "#eef7f8", "fg-muted": "#9cb9bd", "primary": "#58d1c9", "red": "#f7768e", "theme": "sea_glass"},
            }
            (staged / "appearance.json").write_text(json.dumps(appearance))
            (staged / "regreet.css").write_text("window { background: #0b1416; }\n")
            (staged / "kanso-login.png").write_bytes((REPO_ROOT / "system/greeter/kanso-login.png").read_bytes())
            (staged / "kanso-mark.png").write_bytes((REPO_ROOT / "system/greeter/kanso-mark.png").read_bytes())
            self.setup.refresh(staged)
            self.assertEqual(appearance, json.loads((self.root / "etc/greetd/appearance.json").read_text()))
            self.assertIn("Sea Glass", (self.root / "etc/greetd/regreet.toml").read_text())
            self.assertFalse(self.setup.state_file.exists())

    def test_greeter_appearance_sync_helper_rejects_unexpected_arguments(self):
        import subprocess

        helper = REPO_ROOT / "scripts/system/greeter_appearance_sync.sh"
        for argv in (
            [],
            ["--repair-power"],
            ["--appearance-dir", "/tmp/a", "--repair-power"],
            ["--appearance-dir", ""],
        ):
            result = subprocess.run(["bash", str(helper), *argv], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, (argv, result.stdout, result.stderr))


if __name__ == "__main__":
    unittest.main()
