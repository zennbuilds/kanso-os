import base64
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from render_greeter_assets import render_greeter_assets
from settings_backend import Backend, Preferences, SettingsError

spec = importlib.util.spec_from_file_location("boot_config", REPO / "scripts/system/boot_config.py")
boot_config = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(boot_config)


class StartupTests(unittest.TestCase):
    def test_boot_config_removes_plymouth_and_manages_zswap_without_dropping_hardware_args(self):
        hooks_before = "HOOKS=(base systemd plymouth autodetect filesystems)\n"
        self.assertEqual(
            boot_config.remove_plymouth_hooks(hooks_before),
            "HOOKS=(base systemd autodetect filesystems)\n",
        )
        grub_before = (
            'GRUB_CMDLINE_LINUX_DEFAULT="resume=UUID=fixture resume_offset=10 i915.enable_psr=0 quiet splash"\n'
            'GRUB_BACKGROUND="/usr/share/plymouth/themes/zen-transition/background-bloom.png"\n'
        )
        cleaned = boot_config.remove_grub_plymouth(grub_before)
        self.assertIn("resume=UUID=fixture resume_offset=10 i915.enable_psr=0 quiet", cleaned)
        self.assertNotIn("splash", cleaned)
        self.assertNotIn("GRUB_BACKGROUND", cleaned)

        tuned = boot_config.disable_zswap_grub(cleaned)
        self.assertIn("zswap.enabled=0", tuned)
        self.assertEqual(tuned, boot_config.disable_zswap_grub(tuned))
        self.assertNotIn("zswap.enabled=0", boot_config.restore_zswap_grub(tuned))

        custom_bg = 'GRUB_CMDLINE_LINUX_DEFAULT="quiet"\nGRUB_BACKGROUND="/boot/custom.png"\n'
        self.assertIn('GRUB_BACKGROUND="/boot/custom.png"', boot_config.remove_grub_plymouth(custom_bg))

    def test_login_options_are_tracked_reject_control_characters_and_tolerate_legacy_loading_style(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo / "settings").mkdir()
            (repo / "settings/preferences.json").write_text(
                json.dumps({"appearance": {"loading_style": "dots", "theme": "monochrome", "mode": "dark"}})
            )
            backend = Backend(repo / "state")
            backend.preferences = Preferences(repo / "state", repo)
            backend.startup_options(distro_name="Future name")
            self.assertEqual("Future name", backend.preferences.read()["appearance"]["distro_name"])
            before = backend.preferences.path.read_bytes()
            with self.assertRaises(SettingsError):
                backend.startup_options(distro_name="Bad\nname")
            self.assertEqual(before, backend.preferences.path.read_bytes())

    def test_render_greeter_assets_uses_theme_wallpaper_or_custom_color(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            (repo / "settings").mkdir(parents=True)
            (repo / "themes/dot_mono").mkdir(parents=True)
            (repo / "themes/dot_mono/palette.toml").write_bytes((REPO / "themes/dot_mono/palette.toml").read_bytes())
            (repo / "system/greeter").mkdir(parents=True)
            (repo / "system/greeter/regreet.css.in").write_bytes((REPO / "system/greeter/regreet.css.in").read_bytes())
            (repo / "system/greeter/regreet.toml").write_bytes((REPO / "system/greeter/regreet.toml").read_bytes())
            (repo / "settings/preferences.json").write_text(
                json.dumps({"appearance": {"theme": "dot_mono", "mode": "dark", "distro_name": "Kanso OS"}})
            )
            wallpaper = root / "wp.png"
            Image.new("RGB", (640, 360), (40, 120, 190)).save(wallpaper)

            meta = render_greeter_assets(repo=repo, wallpaper_path=wallpaper)
            self.assertEqual(meta["background"], "wallpaper")
            self.assertEqual(meta["name"], "Kanso OS")
            with Image.open(repo / "system/greeter/kanso-login.png") as rendered:
                self.assertEqual(rendered.size, (1920, 1080))
                pixel = rendered.getpixel((960, 540))
                self.assertGreater(pixel[2], pixel[0])  # preserves wallpaper blue hue
            with Image.open(repo / "system/greeter/kanso-mark.png") as mark:
                self.assertEqual(mark.size, (256, 256))
                self.assertEqual(mark.mode, "RGBA")
                self.assertGreater(mark.getpixel((60, 128))[3], 200)  # solid Kanso left pillar
                self.assertEqual(mark.getpixel((10, 10))[3], 0)  # transparent outer margin

            (repo / "settings/preferences.json").write_text(
                json.dumps({"appearance": {"theme": "dot_mono", "mode": "dark", "system_background": "#121820"}})
            )
            solid_meta = render_greeter_assets(repo=repo, wallpaper_path=wallpaper)
            self.assertEqual(solid_meta["background"], "color")
            self.assertEqual(solid_meta["colors"]["bg"], "#121820")

    def test_login_publish_uses_active_palette_and_exports_current_account_photo(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "settings").mkdir()
            (root / "settings/preferences.json").write_text(json.dumps({
                "appearance": {"theme": "previous_custom_theme", "mode": "dark"},
            }))
            active = root / "gtk-apps-theme.json"
            colors = json.loads((REPO / "system/greeter/appearance.json").read_text())["colors"]
            colors.update(theme="dot_spectrum", bg="#fafafa")
            active.write_text(json.dumps(colors))
            (root / "appearance-mode").write_text("light\n")
            photo = root / "profile-picture.png"
            Image.new("RGB", (512, 512), (40, 120, 190)).save(photo)

            published = render_greeter_assets(repo=root, palette_path=active, output_dir=root / "staging", include_profile=True)
            self.assertEqual(published["colors"], colors)
            self.assertEqual(published["mode"], "light")
            self.assertEqual(published["profile"]["uid"], os.getuid())
            with Image.open(io.BytesIO(base64.b64decode(published["profile"]["png"]))) as avatar:
                self.assertEqual(avatar.size, (352, 352))
            photo.unlink()
            published = render_greeter_assets(repo=root, palette_path=active, output_dir=root / "staging", include_profile=True)
            self.assertNotIn("profile", published)

    def test_kanso_brand_defaults_and_fastfetch_config(self):
        defaults = json.loads((REPO / "settings/defaults.json").read_text(encoding="utf-8"))
        self.assertEqual(defaults["appearance"]["distro_name"], "Kanso OS")
        self.assertTrue((REPO / "assets/brand/kanso-logo.svg").is_file())
        self.assertTrue((REPO / "assets/brand/kanso-ascii.txt").is_file())
        self.assertTrue((REPO / "assets/shell/icons/kanso-logo-symbolic.svg").is_file())
        self.assertTrue((REPO / "configs/fastfetch/.config/fastfetch/kanso-ascii.txt").is_file())
        ff_logo = (REPO / "configs/fastfetch/.config/fastfetch/kanso-ascii.txt").read_text(encoding="utf-8")
        self.assertFalse(ff_logo.endswith("\n"))
        self.assertEqual(len(ff_logo.split("\n")), 14)
        self.assertIn("\x1b[1;38;2;244;250;255m", ff_logo)
        self.assertIn("█", ff_logo)
        raw_ff = (REPO / "configs/fastfetch/.config/fastfetch/config.jsonc").read_text(encoding="utf-8")
        self.assertNotIn("by Bina", raw_ff)
        self.assertIn("~/.config/fastfetch/kanso-ascii.txt", raw_ff)
        self.assertIn('"type": "file"', raw_ff)
        self.assertIn('"top": 1', raw_ff)
        self.assertIn("╭", raw_ff)
        self.assertIn("├", raw_ff)
        self.assertIn("╰", raw_ff)
        self.assertIn("system", raw_ff)
        self.assertIn("hardware", raw_ff)
        self.assertIn("●", raw_ff)
        self.assertIn("Theme", raw_ff)
        self.assertIn("Kanso OS", raw_ff)
        self.assertIn("", raw_ff)
        self.assertNotIn('"type": "kernel"', raw_ff)
        self.assertNotIn('"type": "colors"', raw_ff)
        self.assertNotIn("bright_black", raw_ff)
        self.assertNotIn("{#90}", raw_ff)
        parsed_ff = json.loads("\n".join(line for line in raw_ff.splitlines() if not line.lstrip().startswith("//")))
        self.assertEqual(len(parsed_ff["modules"]), 15)

    def test_render_fastfetch_theme_and_mode_aware(self):
        import re
        import subprocess
        import sys
        import tomllib

        renderer = REPO / "scripts/render_fastfetch.py"
        sys.path.insert(0, str(REPO / "scripts"))
        from render_fastfetch import contrast_ratio, hex_to_rgb

        themes = ("y2k_air", "dot_mono", "dot_spectrum", "sea_glass", "catppuccin_mocha")
        rgb_re = re.compile(r"38;2;(\d+);(\d+);(\d+)m")
        for theme in themes:
            dark_toml = REPO / "themes" / theme / "palette.toml"
            light_toml = REPO / "themes" / theme / "palette-light.toml"
            dark_logo = subprocess.check_output(
                [sys.executable, str(renderer), str(dark_toml), "dark", "--theme", theme, "--logo"],
                text=True,
            )
            light_logo = subprocess.check_output(
                [sys.executable, str(renderer), str(light_toml), "light", "--theme", theme, "--logo"],
                text=True,
            )
            self.assertFalse(dark_logo.endswith("\n"))
            self.assertFalse(light_logo.endswith("\n"))
            self.assertEqual(len(dark_logo.split("\n")), 14)
            self.assertEqual(len(light_logo.split("\n")), 14)
            self.assertNotEqual(dark_logo, light_logo)

            # Verify light mode top logo color and dark mode bottom logo color stay crisp.
            light_pal = tomllib.loads(light_toml.read_text(encoding="utf-8"))["styling"]["palette"]
            top_match = rgb_re.search(light_logo.split("\n")[0])
            self.assertIsNotNone(top_match)
            top_rgb = tuple(int(c) for c in top_match.groups())
            self.assertGreaterEqual(contrast_ratio(top_rgb, hex_to_rgb(light_pal["bg"])), 3.6)

            dark_pal = tomllib.loads(dark_toml.read_text(encoding="utf-8"))["styling"]["palette"]
            bot_match = rgb_re.search(dark_logo.split("\n")[-1])
            self.assertIsNotNone(bot_match)
            bot_rgb = tuple(int(c) for c in bot_match.groups())
            self.assertGreaterEqual(contrast_ratio(bot_rgb, hex_to_rgb(dark_pal["bg"])), 2.4)

            for mode, toml_path, label in (("dark", dark_toml, "(Dark)"), ("light", light_toml, "(Light)")):
                raw_cfg = subprocess.check_output(
                    [sys.executable, str(renderer), str(toml_path), mode, "--theme", theme, "--config"],
                    text=True,
                )
                self.assertNotIn("bright_black", raw_cfg)
                self.assertNotIn("{#90}", raw_cfg)
                self.assertNotIn("{{", raw_cfg)
                cfg = json.loads("\n".join(l for l in raw_cfg.splitlines() if not l.lstrip().startswith("//")))
                self.assertEqual(len(cfg["modules"]), 15)
                self.assertEqual(cfg["logo"]["padding"]["top"], 1)
                theme_mod = next(m for m in cfg["modules"] if "Theme" in m.get("key", ""))
                self.assertIn(label, theme_mod["format"])
                self.assertNotIn("·", theme_mod["format"])
                for mod_type in ("memory", "disk"):
                    mod = next(m for m in cfg["modules"] if m["type"] == mod_type)
                    self.assertNotIn("/{#}", mod["format"])
                    self.assertIn("/{#38;2;", mod["format"])

    def test_direct_idle_hibernation_replaces_suspend_timer(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo / "settings").mkdir()
            (repo / "settings/preferences.json").write_text(
                json.dumps({"idle": {"lock": 600, "screen": 600, "sleep": 1800}})
            )
            preferences = Preferences(repo / "state", repo)
            with patch.object(preferences, "idle_running", return_value=False), patch("settings_backend.subprocess.Popen"):
                preferences.idle_change("hibernate", 3600)
            idle = (repo / "configs/hypr/.config/hypr/hypridle.conf").read_text()
            self.assertIn("power_transition.sh hibernate", idle)
            self.assertNotIn("suspend-then-hibernate", idle)
            self.assertEqual(0, preferences.read()["idle"]["sleep"])
            with patch.object(preferences, "idle_running", return_value=False), patch("settings_backend.subprocess.Popen"):
                preferences.idle_change("sleep", 1800)
            self.assertEqual(0, preferences.read()["idle"]["hibernate"])
            self.assertIn("suspend-then-hibernate", (repo / "configs/hypr/.config/hypr/hypridle.conf").read_text())
