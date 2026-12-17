"""Regression coverage for applying a wallpaper in the open picker."""

from concurrent.futures import Future
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from wallpaper_library import WallpaperLibrary
from wallpaper_picker import WallpaperPicker


class WallpaperPickerTests(unittest.TestCase):
    def test_filter_does_not_preselect_the_first_wallpaper(self):
        flow = Mock()
        reference = Mock()
        reference.get_parent.return_value = flow
        picker = SimpleNamespace(
            sections=[(Mock(), flow)], library=object(),
            visible_children=lambda *_args: [reference], selected_child=Mock(return_value=None),
            active_color="all", query="", empty_title=Mock(), gallery_stack=Mock(), status=Mock(),
        )

        WallpaperPicker.apply_filter(picker)
        flow.select_child.assert_not_called()
        flow.unselect_all.assert_not_called()

        picker.selected_child.return_value = Mock()
        WallpaperPicker.apply_filter(picker)
        flow.select_child.assert_not_called()
        flow.unselect_all.assert_called_once_with()

    def test_apply_moves_active_badge_without_closing_or_reloading(self):
        with TemporaryDirectory() as directory:
            state = Path(directory)
            current = state / "old.png"
            selected = state / "new.png"
            library = WallpaperLibrary("cloud", "Cloud", "dark", state, current, current, (current, selected), ())
            old_card, new_card = Mock(), Mock()
            picker = SimpleNamespace(
                library=library, cards={str(current): old_card, str(selected): new_card},
                theme_path=state / "gtk-apps-theme.json", switcher=Path("switch_wallpaper.sh"),
                pending_apply=None, theme_reload_timer=0, file_worker=Mock(), status=Mock(), preview=Mock(),
                reload_library=Mock(), dismiss=Mock(), is_reference_preview=lambda _image: False, visible_children=lambda: [old_card, new_card],
            )
            picker.reload_theme = lambda: WallpaperPicker.refresh_active_wallpaper(picker)
            picker.finish_apply = lambda future: WallpaperPicker.finish_apply(picker, future)

            for image, command in (
                (selected, ["switch_wallpaper.sh", str(selected)]),
                (current, ["switch_theme.sh", "--reset-wallpaper"]),
            ):
                with self.subTest(image=image):
                    future = Future()
                    picker.file_worker.submit.return_value = future
                    with patch("wallpaper_picker.GLib.idle_add") as idle_add:
                        WallpaperPicker.choose(picker, str(image))
                        self.assertIs(picker.pending_apply, future)
                        # Video setup can briefly publish its poster as the source.
                        WallpaperPicker.reload_theme(picker)
                        self.assertEqual(picker.file_worker.submit.call_args.args, (subprocess.run, command))
                        (state / "wallpaper-source").write_text(f"{image}\n")
                        future.set_result(subprocess.CompletedProcess(command, 0))
                        idle_add.assert_called_once_with(picker.finish_apply, future)
                    picker.finish_apply(future)
                    self.assertIsNone(picker.pending_apply)
                    self.assertEqual(picker.library.active, image)
                    picker.status.set_text.assert_called_with("2 wallpapers")

            new_card.active_badge.set_visible.assert_any_call(True)
            new_card.active_badge.set_visible.assert_called_with(False)
            old_card.active_badge.set_visible.assert_called_with(True)
            picker.reload_library.assert_not_called()
            picker.dismiss.assert_not_called()

    def test_failed_apply_keeps_the_current_wallpaper_and_surfaces_the_error(self):
        future = Future()
        future.set_result(subprocess.CompletedProcess([], 1, stderr="Wallpaper unavailable\n"))
        picker = SimpleNamespace(
            pending_apply=future, theme_reload_timer=0, status=Mock(), reload_theme=Mock(), dismiss=Mock(),
        )

        WallpaperPicker.finish_apply(picker, future)

        self.assertIsNone(picker.pending_apply)
        picker.status.set_text.assert_called_once_with("Wallpaper unavailable")
        picker.reload_theme.assert_called_once_with()
        picker.dismiss.assert_not_called()
