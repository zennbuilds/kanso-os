"""Tests for Theme Picker category grouping and expansion."""
from pathlib import Path
import tempfile
import unittest

from gtk_menu import load_themes, ThemeEntry

ROOT = Path(__file__).resolve().parents[1]


class ThemePickerCategoryTests(unittest.TestCase):
    def test_load_themes_groups_y2k_series(self):
        entries, mode = load_themes(ROOT / "themes", ROOT / "themes")
        by_name = {e.name: e for e in entries}

        self.assertIn("category_y2k", by_name)
        cat = by_name["category_y2k"]
        self.assertTrue(cat.is_category)
        self.assertEqual(cat.label, "Y2K")
        self.assertIsNone(cat.parent_category)
        self.assertEqual(cat.detail, "")

        sub_entries = [e.name for e in entries if e.parent_category == "category_y2k"]
        self.assertEqual(sub_entries, ["y2k_air", "y2k_light", "y2k"])

        for sub_id in ("y2k_air", "y2k_light", "y2k"):
            self.assertIn(sub_id, by_name)
            sub = by_name[sub_id]
            self.assertFalse(sub.is_category)
            self.assertEqual(sub.parent_category, "category_y2k")

        self.assertIsNone(by_name["sea_glass"].parent_category)
        for retired in ("golden", "ice", "violet"):
            self.assertNotIn(retired, by_name)
        self.assertEqual(
            [entry.label for entry in entries if entry.is_category],
            ["Y2K", "Dot", "Cloud", "Catppuccin"],
        )
        self.assertEqual(
            [entry.label for entry in entries if entry.parent_category == "category_cloud"],
            ["Real", "Ink"],
        )

        # Catppuccin category groups Mocha, Macchiato, and Frappe
        self.assertIn("category_catppuccin", by_name)
        cat_cat = by_name["category_catppuccin"]
        self.assertTrue(cat_cat.is_category)
        self.assertEqual(cat_cat.label, "Catppuccin")
        cat_subs = [e.name for e in entries if e.parent_category == "category_catppuccin"]
        self.assertEqual(cat_subs, ["catpuccin_mocha", "catppuccin_macchiato", "catppuccin_frappe"])

        # Dot category groups Monochrome and Spectrum
        self.assertIn("category_dot", by_name)
        dot_cat = by_name["category_dot"]
        self.assertTrue(dot_cat.is_category)
        self.assertEqual(dot_cat.label, "Dot")
        dot_subs = [e.name for e in entries if e.parent_category == "category_dot"]
        self.assertEqual(dot_subs, ["dot_mono", "dot_spectrum"])

    def test_catppuccin_family_previews_the_first_variant(self):
        for mode in ("light", "dark"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmpdir:
                state = Path(tmpdir)
                (state / "appearance-mode").write_text(mode)
                (state / "active-theme").write_text("catppuccin_macchiato")
                entries, _ = load_themes(ROOT / "themes", state)
                flavors = [entry for entry in entries if entry.parent_category == "category_catppuccin"]
                family = next(entry for entry in entries if entry.name == "category_catppuccin")
                self.assertEqual(len({entry.colors for entry in flavors}), 3)
                self.assertEqual(family.colors, flavors[0].colors)
                self.assertEqual(family.wallpaper, ROOT / "themes" / "catpuccin_mocha" / f"wp-{mode}.png")
                self.assertEqual(family.wallpaper, flavors[0].wallpaper)
                self.assertEqual([entry.wallpaper.parent.name for entry in flavors], [entry.name for entry in flavors])
                self.assertTrue(family.wallpaper.is_file())

    def test_load_themes_category_label_reflects_active_subtheme(self):
        for theme_id, expected_variant in (
            ("y2k", "Max"),
            ("y2k_light", "Light"),
            ("y2k_air", "Air"),
        ):
            with tempfile.TemporaryDirectory() as tmpdir:
                state_dir = Path(tmpdir)
                (state_dir / "active-theme").write_text(theme_id)
                (state_dir / "appearance-mode").write_text("dark")
                entries, _ = load_themes(ROOT / "themes", state_dir)
                by_name = {e.name: e for e in entries}
                cat = by_name["category_y2k"]
                self.assertEqual(cat.label, f"Y2K ({expected_variant})")
                self.assertTrue(cat.active)

        # Inactive Y2K should be plain "Y2K"
        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = Path(tmpdir)
            (state_dir / "active-theme").write_text("sea_glass")
            (state_dir / "appearance-mode").write_text("dark")
            entries, _ = load_themes(ROOT / "themes", state_dir)
            by_name = {e.name: e for e in entries}
            cat = by_name["category_y2k"]
            self.assertEqual(cat.label, "Y2K")
            self.assertFalse(cat.active)

    def test_y2k_searchable_keywords(self):
        entries, _ = load_themes(ROOT / "themes", ROOT / "themes")
        by_name = {e.name: e for e in entries}

        self.assertIn("y2k", by_name["category_y2k"].searchable)
        self.assertIn("air", by_name["y2k_air"].searchable)
        self.assertIn("max", by_name["y2k"].searchable)
        self.assertIn("light", by_name["y2k_light"].searchable)

    def test_filter_and_toggle_category_logic(self):
        from unittest.mock import Mock
        from gtk_menu import KansoMenu

        entries, _ = load_themes(ROOT / "themes", ROOT / "themes")
        by_name = {e.name: e for e in entries}

        row_cat = Mock()
        row_cat._category_arrow = Mock()
        row_cat._family_wallpaper = Mock()
        row_air = Mock()
        row_sea = Mock()

        menu = Mock(spec=KansoMenu)
        menu.rows = {
            row_cat: by_name["category_y2k"],
            row_air: by_name["y2k_air"],
            row_sea: by_name["sea_glass"],
        }
        menu.expanded_categories = {}
        menu.query = ""
        menu.active_theme = "y2k_air"
        menu.filter_row = lambda row: KansoMenu.filter_row(menu, row)
        menu.sync_theme_row_indicators = lambda: KansoMenu.sync_theme_row_indicators(menu)
        menu.listbox = Mock()
        menu.status = Mock()
        menu.refresh_status = Mock()
        menu.toggle_category = lambda name: KansoMenu.toggle_category(menu, name)

        # Collapsed by default: category and normal theme are visible, subtheme is hidden
        self.assertTrue(KansoMenu.filter_row(menu, row_cat))
        self.assertTrue(KansoMenu.filter_row(menu, row_sea))
        self.assertFalse(KansoMenu.filter_row(menu, row_air))
        menu.sync_theme_row_indicators()
        row_cat._active_marker.set_visible.assert_called_with(True)
        row_cat._category_title.set_text.assert_called_with("Y2K (Air)")
        row_air._active_marker.set_visible.assert_called_with(False)

        # Activate category row toggles category
        KansoMenu.activate_row(menu, None, row_cat)
        self.assertTrue(menu.expanded_categories.get("category_y2k"))
        row_cat._category_arrow.set_from_icon_name.assert_called_with("go-down-symbolic")
        row_cat._active_marker.set_visible.assert_called_with(False)
        row_cat._category_title.set_text.assert_called_with("Y2K")
        row_air._active_marker.set_visible.assert_called_with(True)
        menu.listbox.select_row.assert_called_with(row_air)
        row_air.grab_focus.assert_called_once_with()
        row_cat._family_wallpaper.set_visible.assert_called_with(False)

        KansoMenu.activate_row(menu, None, row_cat)
        row_cat._category_arrow.set_from_icon_name.assert_called_with("go-next-symbolic")
        row_cat._family_wallpaper.set_visible.assert_called_with(True)
        row_cat._active_marker.set_visible.assert_called_with(True)
        row_air._active_marker.set_visible.assert_called_with(False)

        # Query "air" matches subtheme even without manual expansion
        menu.expanded_categories = {}
        menu.query = "air"
        menu.sync_theme_row_indicators()
        row_cat._active_marker.set_visible.assert_called_with(False)
        row_air._active_marker.set_visible.assert_called_with(True)
        self.assertTrue(KansoMenu.filter_row(menu, row_air))
        self.assertFalse(KansoMenu.filter_row(menu, row_sea))

        # Activating subtheme runs switcher in-place without closing the picker
        menu.arguments = Mock(switcher=Path("/fake/switch_theme.sh"))
        menu.auto_enabled = False
        menu.run_theme_switch = Mock()
        KansoMenu.activate_row(menu, None, row_air)
        menu.run_theme_switch.assert_called_once_with(
            ["/fake/switch_theme.sh", "y2k_air"],
            target_theme="y2k_air",
            disable_auto=False,
            toggling_mode=False,
        )
        menu.quit.assert_not_called()
